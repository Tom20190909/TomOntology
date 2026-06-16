from __future__ import annotations

import re
from typing import Any, Literal
from urllib.parse import parse_qs, urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

_CREDENTIAL_PARAM_PATTERN = re.compile(r"(?:^|[;&])(?:user|username|password|passwd)=", re.IGNORECASE)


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

    @field_validator("auth_ref")
    @classmethod
    def require_secret_ref(cls, value: str) -> str:
        if urlsplit(value).scheme not in {"vault", "aws-secretsmanager", "azure-keyvault", "gcp-secret-manager"}:
            raise ValueError("jdbc auth_ref must reference an approved secret store")
        return value


def build_jdbc_pull_contract(config: dict[str, Any]) -> JdbcPullContract:
    return JdbcPullContract.model_validate(config)


def pull_jdbc_source(source_key: str, config: dict[str, Any]) -> None:
    build_jdbc_pull_contract(config)
    raise NotImplementedError("jdbc connector runtime is not installed")
