from __future__ import annotations

import json
import os
from typing import Protocol


class SecretResolver(Protocol):
    def resolve_auth(self, auth_ref: str) -> dict[str, str]:
        """Resolve an auth_ref to username/password without exposing raw secrets."""


class EnvJsonSecretResolver:
    """Local/test resolver backed by an env JSON fixture.

    This is intentionally not a production secret manager. Production must bind a
    real provider at the deployment boundary instead of passing credential blobs
    through process environment variables.
    """

    def __init__(self, env_var: str = "JDBC_AUTH_SECRETS_JSON") -> None:
        self.env_var = env_var

    def resolve_auth(self, auth_ref: str) -> dict[str, str]:
        raw = os.environ.get(self.env_var)
        if not raw:
            raise NotImplementedError("jdbc secret resolver is not configured")
        try:
            registry = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{self.env_var} must be valid JSON") from exc
        if not isinstance(registry, dict):
            raise ValueError(f"{self.env_var} must be an object")
        secret = registry.get(auth_ref)
        if not isinstance(secret, dict):
            raise PermissionError("jdbc auth_ref was not resolved")
        username = secret.get("username")
        password = secret.get("password")
        if not isinstance(username, str) or not isinstance(password, str):
            raise ValueError("jdbc secret must include username and password")
        return {"username": username, "password": password}
