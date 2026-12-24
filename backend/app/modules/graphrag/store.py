"""The graph in Neo4j (FR-GRF-07, ADR-0011). All Cypher of the application is in this file: fixed
text with parameters. Isolation (BR-GRF-01): a node's `uid` holds tenant, department and name, a
relation is only ever created between two nodes of one department, and every read names tenant,
department and classifications again."""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, LiteralString, Protocol

from neo4j import READ_ACCESS, WRITE_ACCESS, AsyncDriver, AsyncGraphDatabase, AsyncTransaction
from neo4j.exceptions import DriverError, Neo4jError

from app.core.config import Settings
from app.modules.graphrag.extract import Edge, key

_WRITE_TIMEOUT_S = 60.0
_WRITE_BATCH = 500
_SEED_CANDIDATES = 40


class GraphUnavailable(Exception):  # noqa: N818  # Neo4j down, refused or too slow
    pass


@dataclass(frozen=True)
class Partition:
    """One department of one tenant, and what the caller may read there."""

    tenant_id: uuid.UUID
    department_id: uuid.UUID
    classifications: tuple[str, ...]


@dataclass(frozen=True)
class FoundRelation:
    source: str
    type: str
    target: str
    source_uid: str
    target_uid: str
    department_id: uuid.UUID
    document_id: uuid.UUID
    version_id: uuid.UUID
    chunk_index: int
    text_hash: str


class GraphReader(Protocol):
    async def candidates(self, part: Partition, words: Sequence[str]) -> list[tuple[str, str]]: ...
    async def titles(self, part: Partition, uids: Sequence[str]) -> list[FoundRelation]: ...
    async def neighbours(
        self,
        part: Partition,
        uids: Sequence[str],
        visited: Sequence[str],
        mentions: bool,
        limit: int,
    ) -> list[FoundRelation]: ...


_SCHEMA: tuple[LiteralString, ...] = (
    "CREATE CONSTRAINT entity_uid IF NOT EXISTS FOR (e:Entity) REQUIRE e.uid IS UNIQUE",
    "CREATE INDEX entity_partition IF NOT EXISTS FOR (e:Entity) ON (e.tenant_id, e.department_id)",
    "CREATE INDEX rel_document IF NOT EXISTS FOR ()-[r:REL]-() ON (r.document_id)",
    "CREATE FULLTEXT INDEX entity_search IF NOT EXISTS FOR (e:Entity) ON EACH [e.name, e.part]",
)

_DELETE_DOCUMENT: LiteralString = """
MATCH (a:Entity)-[r:REL {document_id: $document_id}]->(b:Entity)
WHERE r.tenant_id = $tenant_id
WITH collect(DISTINCT a) + collect(DISTINCT b) AS ends, collect(r) AS rels
FOREACH (r IN rels | DELETE r)
WITH ends UNWIND ends AS e
WITH DISTINCT e
RETURN collect(e.uid) AS uids
"""

_DELETE_ORPHANS: LiteralString = """
UNWIND $uids AS uid
MATCH (e:Entity {uid: uid}) WHERE NOT (e)--()
DELETE e
"""

_WRITE: LiteralString = """
UNWIND $rows AS row
MERGE (a:Entity {uid: row.source_uid})
  ON CREATE SET a.name = row.source, a.type = row.source_type, a.part = $part,
    a.tenant_id = $tenant_id, a.department_id = $department_id
MERGE (b:Entity {uid: row.target_uid})
  ON CREATE SET b.name = row.target, b.type = row.target_type, b.part = $part,
    b.tenant_id = $tenant_id, b.department_id = $department_id
CREATE (a)-[:REL {type: row.type, tenant_id: $tenant_id, department_id: $department_id,
  classification: $classification, document_id: $document_id, version_id: $version_id,
  chunk_index: row.chunk_index, text_hash: row.text_hash}]->(b)
"""

_DELETE_DEPARTMENT: LiteralString = """
MATCH (e:Entity {tenant_id: $tenant_id, department_id: $department_id})
WITH e LIMIT 5000
DETACH DELETE e
RETURN count(*) AS deleted
"""

# `part` in the search text, not only in WHERE: other departments must not use up the limit.
_CANDIDATES: LiteralString = """
CALL db.index.fulltext.queryNodes('entity_search', $query, {limit: $limit}) YIELD node, score
WHERE node.tenant_id = $tenant_id AND node.department_id = $department_id
RETURN node.uid AS uid, node.name AS name
"""

_RETURN: LiteralString = """
RETURN startNode(r).name AS source, r.type AS type, endNode(r).name AS target,
  startNode(r).uid AS source_uid, endNode(r).uid AS target_uid, r.document_id AS document_id,
  r.version_id AS version_id, r.chunk_index AS chunk_index, r.text_hash AS text_hash
"""

_VISIBLE: LiteralString = """
WHERE e.uid IN $uids AND e.tenant_id = $tenant_id AND e.department_id = $department_id
  AND r.tenant_id = $tenant_id AND r.department_id = $department_id
  AND r.classification IN $classifications
"""

_TITLES: LiteralString = (
    "MATCH (e:Entity)-[r:REL]-(:Entity)"
    + _VISIBLE
    + " AND r.type = 'titled' WITH DISTINCT r"
    + _RETURN
    + " LIMIT 100"
)

_NEIGHBOURS: LiteralString = (
    "MATCH (e:Entity)-[r:REL]-(o:Entity)"
    + _VISIBLE
    + " AND r.type <> 'titled' AND ($mentions OR r.type <> 'mentions') AND NOT o.uid IN $visited"
    # A document that says one thing in many places must not use up the limit.
    + " WITH DISTINCT r ORDER BY r.chunk_index"
    + " WITH startNode(r) AS a, r.type AS t, endNode(r) AS b, r.document_id AS d,"
    + " collect(r)[..3] AS places UNWIND places AS r"
    + _RETURN
    + " ORDER BY r.type = 'mentions', document_id, chunk_index LIMIT $limit"
)


def _part(tenant_id: uuid.UUID, department_id: uuid.UUID) -> str:
    return f"p{tenant_id.hex}{department_id.hex}"


def uid(tenant_id: uuid.UUID, department_id: uuid.UUID, name: str) -> str:
    return f"{_part(tenant_id, department_id)}:{key(name)}"


class Neo4jGraphStore:
    """Connects on first use, so the API and the worker start with Neo4j down (NFR-GRF-03)."""

    def __init__(self, settings: Settings) -> None:
        self._driver: AsyncDriver = AsyncGraphDatabase.driver(
            settings.neo4j_url,
            auth=(settings.neo4j_user, settings.neo4j_password.get_secret_value()),
            connection_timeout=5,
            connection_acquisition_timeout=5,
            max_transaction_retry_time=5,
            notifications_min_severity="OFF",  # they repeat query parameters in the log
        )
        self._read_timeout = settings.graph_query_timeout_s
        self._ready = False

    async def close(self) -> None:
        await self._driver.close()

    async def _run(
        self, steps: Any, access: str = WRITE_ACCESS, timeout: float = _WRITE_TIMEOUT_S
    ) -> Any:
        try:
            async with (
                self._driver.session(default_access_mode=access) as session,
                await session.begin_transaction(timeout=timeout) as tx,
            ):
                result = await steps(tx)
                await tx.commit()
                return result
        except (Neo4jError, DriverError, OSError) as exc:
            # The message can hold names from documents; only the type and status code go on.
            code = getattr(exc, "code", None)
            raise GraphUnavailable(f"{type(exc).__name__} {code or ''}".strip()) from None

    async def ensure_schema(self) -> None:
        if self._ready:
            return
        for statement in _SCHEMA:

            async def create(tx: AsyncTransaction, cypher: LiteralString = statement) -> None:
                await (await tx.run(cypher)).consume()

            await self._run(create)
        self._ready = True

    # --- write --------------------------------------------------------------------------------
    async def write_document(
        self,
        tenant_id: uuid.UUID,
        document_id: uuid.UUID,
        version_id: uuid.UUID,
        department_ids: Sequence[uuid.UUID],
        classification: str,
        edges: Sequence[Edge],
    ) -> None:
        """Replaces what the document had, in every department, in one transaction. With no
        departments this is a delete."""
        await self.ensure_schema()

        async def steps(tx: AsyncTransaction) -> None:
            ids = {"tenant_id": str(tenant_id), "document_id": str(document_id)}
            record = await (await tx.run(_DELETE_DOCUMENT, ids)).single()
            old = record["uids"] if record else []
            for dept in department_ids:
                rows = [
                    {
                        "source": e.source,
                        "source_type": e.source_type.value,
                        "source_uid": uid(tenant_id, dept, e.source),
                        "type": e.type.value,
                        "target": e.target,
                        "target_type": e.target_type.value,
                        "target_uid": uid(tenant_id, dept, e.target),
                        "chunk_index": e.chunk_index,
                        "text_hash": e.text_hash,
                    }
                    for e in edges
                ]
                shared = {
                    **ids,
                    "version_id": str(version_id),
                    "department_id": str(dept),
                    "classification": classification,
                    "part": _part(tenant_id, dept),
                }
                for i in range(0, len(rows), _WRITE_BATCH):
                    batch = {**shared, "rows": rows[i : i + _WRITE_BATCH]}
                    await (await tx.run(_WRITE, batch)).consume()
            if old:
                await (await tx.run(_DELETE_ORPHANS, {"uids": old})).consume()

        await self._run(steps)

    async def delete_document(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> None:
        await self.write_document(tenant_id, document_id, document_id, [], "", [])

    async def delete_department(self, tenant_id: uuid.UUID, department_id: uuid.UUID) -> None:
        await self.ensure_schema()
        ids = {"tenant_id": str(tenant_id), "department_id": str(department_id)}

        async def step(tx: AsyncTransaction) -> int:
            record = await (await tx.run(_DELETE_DEPARTMENT, ids)).single()
            return int(record["deleted"]) if record else 0

        while await self._run(step):  # batches keep each transaction small
            pass

    # --- read ---------------------------------------------------------------------------------
    async def _read(self, cypher: LiteralString, params: dict[str, Any]) -> list[dict[str, Any]]:
        async def steps(tx: AsyncTransaction) -> list[dict[str, Any]]:
            return await (await tx.run(cypher, params)).data()

        rows: list[dict[str, Any]] = await self._run(steps, READ_ACCESS, self._read_timeout)
        return rows

    async def candidates(self, part: Partition, words: Sequence[str]) -> list[tuple[str, str]]:
        """(uid, name) of entities that share a word with the question. `words` must be plain
        lower-case word tokens: the full-text query language has operators."""
        if not words:
            return []
        await self.ensure_schema()  # the graph can be on before anything was written
        query = f"part:{_part(part.tenant_id, part.department_id)} AND name:({' OR '.join(words)})"
        params = {**_ids(part), "query": query, "limit": _SEED_CANDIDATES}
        return [(r["uid"], r["name"]) for r in await self._read(_CANDIDATES, params)]

    async def titles(self, part: Partition, uids: Sequence[str]) -> list[FoundRelation]:
        return await self._relations(part, _TITLES, {"uids": list(uids)})

    async def neighbours(
        self,
        part: Partition,
        uids: Sequence[str],
        visited: Sequence[str],
        mentions: bool,
        limit: int,
    ) -> list[FoundRelation]:
        """Relations of `uids`, except those back to `visited` entities."""
        params = {
            "uids": list(uids),
            "visited": list(visited),
            "mentions": mentions,
            "limit": limit,
        }
        return await self._relations(part, _NEIGHBOURS, params)

    async def _relations(
        self, part: Partition, cypher: LiteralString, params: dict[str, Any]
    ) -> list[FoundRelation]:
        rows = await self._read(
            cypher, {**_ids(part), "classifications": list(part.classifications), **params}
        )
        return [
            FoundRelation(
                source=r["source"],
                type=r["type"],
                target=r["target"],
                source_uid=r["source_uid"],
                target_uid=r["target_uid"],
                department_id=part.department_id,
                document_id=uuid.UUID(r["document_id"]),
                version_id=uuid.UUID(r["version_id"]),
                chunk_index=r["chunk_index"],
                text_hash=r["text_hash"],
            )
            for r in rows
        ]


def _ids(part: Partition) -> dict[str, str]:
    return {"tenant_id": str(part.tenant_id), "department_id": str(part.department_id)}
