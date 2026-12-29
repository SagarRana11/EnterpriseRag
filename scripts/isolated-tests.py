#!/usr/bin/env python3
"""Run integration tests on throwaway stores of the running containers (TD-0007): an own
Postgres database, Redis database, Qdrant prefix and S3 bucket, removed afterwards. The .env
database is not touched. Extra arguments go to pytest. Usage, from backend/:
  uv run --env-file ../.env python ../scripts/isolated-tests.py --redis-db 9 tests/integration/x.py
"""

import argparse
import asyncio
import os
import sys
import uuid
from urllib.parse import urlsplit, urlunsplit


def with_path(url: str, path: str) -> str:
    return urlunsplit(urlsplit(url)._replace(path=f"/{path}"))


async def sql(url: str, statement: str) -> None:
    import asyncpg

    conn = await asyncpg.connect(url.replace("+asyncpg", ""))
    try:
        await conn.execute(statement)
    finally:
        await conn.close()


def s3():
    import boto3

    return boto3.client(
        "s3",
        endpoint_url=os.environ["S3_ENDPOINT_URL"],
        aws_access_key_id=os.environ["S3_ACCESS_KEY"],
        aws_secret_access_key=os.environ["S3_SECRET_KEY"],
        region_name="us-east-1",
    )


def clean(name: str, redis_url: str) -> None:
    import httpx
    import redis

    redis.Redis.from_url(redis_url).flushdb()
    base = os.environ["QDRANT_URL"]
    for c in httpx.get(f"{base}/collections").json()["result"]["collections"]:
        if c["name"].startswith(name):
            httpx.delete(f"{base}/collections/{c['name']}")
    client = s3()
    bucket = os.environ["S3_BUCKET"]
    for page in client.get_paginator("list_objects_v2").paginate(Bucket=bucket):
        for obj in page.get("Contents", []):
            client.delete_object(Bucket=bucket, Key=obj["Key"])
    client.delete_bucket(Bucket=bucket)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--redis-db", type=int, default=9, help="an empty Redis database; flushed")
    args, rest = ap.parse_known_args()
    if args.redis_db < 2:
        ap.error("Redis databases 0 and 1 belong to the app and Langfuse")
    import redis

    if redis.Redis.from_url(
        with_path(os.environ["REDIS_URL"], str(args.redis_db))
    ).dbsize():
        ap.error(f"Redis database {args.redis_db} is not empty; choose another --redis-db")
    name = f"itest_{uuid.uuid4().hex[:8]}"
    admin = os.environ["DATABASE_URL"]
    redis_url = with_path(os.environ["REDIS_URL"], str(args.redis_db))
    asyncio.run(sql(admin, f'CREATE DATABASE "{name}"'))
    os.environ.update(
        DATABASE_URL=with_path(admin, name),
        REDIS_URL=redis_url,
        QDRANT_COLLECTION=name,
        S3_BUCKET=name.replace("_", "-"),
    )
    try:
        s3().create_bucket(Bucket=os.environ["S3_BUCKET"])
        import pytest

        sys.path.insert(0, os.getcwd())
        return int(pytest.main(["-m", "integration", *rest]))
    finally:
        try:
            clean(name, redis_url)
        finally:
            asyncio.run(sql(admin, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


if __name__ == "__main__":
    sys.exit(main())
