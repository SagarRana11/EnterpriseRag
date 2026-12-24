"""Public types of the graphrag module (spec 019)."""

import enum
import uuid

from pydantic import BaseModel, ConfigDict


class EntityType(enum.StrEnum):
    ORGANIZATION = "organization"
    ROLE = "role"
    DOCUMENT = "document"
    PRODUCT = "product"
    PROCESS = "process"
    REGULATION = "regulation"
    SYSTEM = "system"
    LOCATION = "location"
    CONCEPT = "concept"


class RelationType(enum.StrEnum):
    REFERENCES = "references"
    SUPERSEDES = "supersedes"
    APPLIES_TO = "applies_to"
    REQUIRES = "requires"
    APPROVES = "approves"
    RESPONSIBLE_FOR = "responsible_for"
    PART_OF = "part_of"
    REPORTS_TO = "reports_to"
    RELATED_TO = "related_to"
    # Made by us, never asked from the LLM.
    MENTIONS = "mentions"  # a document names an entity
    TITLED = "titled"  # a document code and its title are one thing


class GraphStatus(enum.StrEnum):
    INDEXED = "indexed"
    PENDING = "pending"
    FAILED = "failed"


class DepartmentGraph(BaseModel):
    """FR-GRF-01: the switch and how far extraction is."""

    model_config = ConfigDict(from_attributes=True)

    department_id: uuid.UUID
    name: str
    enabled: bool
    documents: int
    indexed: int
    failed: int


class GraphSwitch(BaseModel):
    enabled: bool
