from __future__ import annotations

import hashlib
import json
import os
import re
from typing import Any, Literal
from urllib.parse import parse_qs, parse_qsl, urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import URL, create_engine, text

_CREDENTIAL_PARAM_PATTERN = re.compile(r"(?:^|[;&])(?:user|username|password|passwd)=", re.IGNORECASE)
_SIDE_EFFECT_QUERY_PATTERN = re.compile(
    r"\b(into|nextval|setval|pg_advisory_lock|pg_advisory_xact_lock|dblink_exec)\b",
    re.IGNORECASE,
)
MAX_JDBC_ROWS = 10_000
MAX_BATCH_KEY_LENGTH = 128
BATCH_DIGEST_LENGTH = 16


class JdbcPullContract(BaseModel):
    model_config = ConfigDict(extra="forbid")

    driver: Literal["postgresql"]
    dsn: str = Field(..., min_length=1)
    query: str = Field(..., min_length=1)
    auth_ref: str = Field(..., min_length=1)
    row_identity: str = Field(..., min_length=1)

    @field_validator("dsn")
    @classmethod
    def reject_dsn_credentials(cls, value: str) -> str:
        if not value.startswith("jdbc:"):
            raise ValueError("jdbc dsn must start with jdbc:")
        inner = value.removeprefix("jdbc:")
        parsed = urlsplit(inner)
        if parsed.username or parsed.password:
            raise ValueError("jdbc dsn must not include credentials")
        query = parse_qs(parsed.query, keep_blank_values=True)
        if any(key.lower() in {"user", "username", "password", "passwd"} for key in query):
            raise ValueError("jdbc dsn must not include credential parameters")
        if _CREDENTIAL_PARAM_PATTERN.search(parsed.path):
            raise ValueError("jdbc dsn must not include credential parameters")
        return value

    @field_validator("query")
    @classmethod
    def require_readonly_select(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped.lower().startswith("select "):
            raise ValueError("jdbc query must be a SELECT statement")
        if ";" in stripped:
            raise ValueError("jdbc query must not contain semicolons")
        if _SIDE_EFFECT_QUERY_PATTERN.search(stripped):
            raise ValueError("jdbc query contains a disallowed side-effect expression")
        return stripped

    @field_validator("auth_ref")
    @classmethod
    def require_secret_ref(cls, value: str) -> str:
        if urlsplit(value).scheme not in {"vault", "aws-secretsmanager", "azure-keyvault", "gcp-secret-manager"}:
            raise ValueError("jdbc auth_ref must reference an approved secret store")
        return value


def build_jdbc_pull_contract(config: dict[str, Any]) -> JdbcPullContract:
    return JdbcPullContract.model_validate(config)


class JdbcPullResult(BaseModel):
    batch_key: str
    rows: list[dict[str, Any]]
    provenance: dict[str, Any]


def pull_jdbc_source(source_key: str, config: dict[str, Any]) -> JdbcPullResult:
    contract = build_jdbc_pull_contract(config)
    parsed = urlsplit(contract.dsn.removeprefix("jdbc:"))
    auth = _resolve_auth(contract.auth_ref)
    engine = create_engine(_sqlalchemy_url(parsed, auth))

    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        result = conn.execute(text(contract.query)).mappings().all()
    rows = [dict(row) for row in result]
    canonical_rows = _canonical_rows(rows, contract.row_identity)
    canonical = json.dumps(canonical_rows, sort_keys=True, separators=(",", ":"), default=str).encode()
    digest = hashlib.sha256(contract.dsn.encode() + b"\0" + contract.query.encode() + b"\0" + canonical).hexdigest()

    return JdbcPullResult(
        batch_key=_batch_key(source_key, digest[:BATCH_DIGEST_LENGTH]),
        rows=rows,
        provenance={
            "connector": "jdbc",
            "driver": contract.driver,
            "dsn_host": parsed.hostname,
            "database": parsed.path.lstrip("/"),
            "query_sha256": hashlib.sha256(contract.query.encode()).hexdigest(),
            "row_identity": contract.row_identity,
            "sha256": digest,
        },
    )


def _resolve_auth(auth_ref: str) -> dict[str, str]:
    raw = os.environ.get("JDBC_AUTH_SECRETS_JSON")
    if not raw:
        raise NotImplementedError("jdbc secret resolver is not configured")
    try:
        registry = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError("JDBC_AUTH_SECRETS_JSON must be valid JSON") from exc
    if not isinstance(registry, dict):
        raise ValueError("JDBC_AUTH_SECRETS_JSON must be an object")
    secret = registry.get(auth_ref)
    if not isinstance(secret, dict):
        raise PermissionError("jdbc auth_ref was not resolved")
    username = secret.get("username")
    password = secret.get("password")
    if not isinstance(username, str) or not isinstance(password, str):
        raise ValueError("jdbc secret must include username and password")
    return {"username": username, "password": password}


def _sqlalchemy_url(parsed, auth: dict[str, str]) -> URL:
    if parsed.scheme != "postgresql":
        raise ValueError("only postgresql jdbc sources are supported")
    return URL.create(
        "postgresql+psycopg",
        username=auth["username"],
        password=auth["password"],
        host=parsed.hostname,
        port=parsed.port,
        database=parsed.path.lstrip("/") or None,
        query={key: value for key, value in parse_qsl(parsed.query, keep_blank_values=True)},
    )


def _canonical_rows(rows: list[dict[str, Any]], row_identity: str) -> list[dict[str, Any]]:
    if not rows:
        raise ValueError("jdbc source produced no rows")
    if len(rows) > MAX_JDBC_ROWS:
        raise ValueError("jdbc source produced too many rows")
    missing_identity = [row for row in rows if row_identity not in row]
    if missing_identity:
        raise ValueError("jdbc source row_identity is missing from at least one row")
    identities = [str(row[row_identity]) for row in rows]
    if len(set(identities)) != len(identities):
        raise ValueError("jdbc source row_identity values must be unique")
    return sorted(rows, key=lambda row: str(row[row_identity]))


def _batch_key(source_key: str, digest: str) -> str:
    prefix_length = MAX_BATCH_KEY_LENGTH - len(digest) - 1
    return f"{source_key[:prefix_length]}:{digest}"
