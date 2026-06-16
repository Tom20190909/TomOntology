from __future__ import annotations

import hashlib
import json
from typing import Any
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from pydantic import BaseModel

from app.config import settings

MAX_BATCH_KEY_LENGTH = 128
BATCH_DIGEST_LENGTH = 16
MAX_REST_BYTES = 10 * 1024 * 1024


class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise PermissionError("rest source redirects are not allowed")


urlopen = build_opener(_NoRedirectHandler).open


class RestPullResult(BaseModel):
    batch_key: str
    rows: list[dict[str, Any]]
    provenance: dict[str, Any]


def pull_rest_source(source_key: str, config: dict[str, Any]) -> RestPullResult:
    endpoint = _endpoint(config)
    parsed = urlsplit(endpoint)
    _validate_endpoint(parsed)

    request = Request(endpoint, headers={"Accept": "application/json"})
    with urlopen(request, timeout=30) as response:
        final_url = getattr(response, "geturl", lambda: endpoint)()
        if final_url != endpoint:
            raise PermissionError("rest source redirects are not allowed")
        _validate_endpoint(urlsplit(final_url))
        content = response.read()
    if len(content) > MAX_REST_BYTES:
        raise ValueError("rest source response exceeds max size")

    payload = json.loads(content.decode("utf-8"))
    rows = _rows_from_payload(payload, config.get("data_path"))
    canonical_rows = _canonical_rows(rows, config.get("row_identity"))
    canonical = json.dumps(canonical_rows, sort_keys=True, separators=(",", ":"), default=str).encode()
    digest = hashlib.sha256(endpoint.encode() + b"\0" + canonical).hexdigest()

    return RestPullResult(
        batch_key=_batch_key(source_key, digest[:BATCH_DIGEST_LENGTH]),
        rows=rows,
        provenance={
            "connector": "rest",
            "endpoint_host": parsed.hostname,
            "endpoint_path": parsed.path or "/",
            "data_path": config.get("data_path"),
            "sha256": digest,
        },
    )


def _endpoint(config: dict[str, Any]) -> str:
    endpoint = config.get("endpoint")
    if not isinstance(endpoint, str) or not endpoint:
        raise ValueError("rest source config requires endpoint")
    return endpoint


def _validate_endpoint(parsed) -> None:
    if parsed.scheme != "https":
        raise ValueError("rest source endpoint must use https")
    if parsed.username or parsed.password:
        raise ValueError("rest source endpoint must not include credentials")
    allowed = {host.strip().lower() for host in settings.rest_allowed_hosts.split(",") if host.strip()}
    if not allowed:
        raise ValueError("REST_ALLOWED_HOSTS must be configured")
    host = (parsed.hostname or "").lower()
    if host not in allowed:
        raise PermissionError("rest source host is not allowlisted")


def _rows_from_payload(payload: Any, data_path: Any) -> list[dict[str, Any]]:
    value = payload
    if data_path is not None:
        if not isinstance(data_path, str) or not data_path:
            raise ValueError("rest source data_path must be a non-empty string")
        for part in data_path.split("."):
            if not isinstance(value, dict) or part not in value:
                raise ValueError("rest source data_path did not resolve")
            value = value[part]
    if not isinstance(value, list) or not all(isinstance(row, dict) for row in value):
        raise ValueError("rest source response must resolve to a list of objects")
    if not value:
        raise ValueError("rest source produced no rows")
    return [dict(row) for row in value]


def _canonical_rows(rows: list[dict[str, Any]], row_identity: Any) -> list[dict[str, Any]]:
    if not isinstance(row_identity, str) or not row_identity:
        raise ValueError("rest source row_identity is required")
    missing_identity = [row for row in rows if row_identity not in row]
    if missing_identity:
        raise ValueError("rest source row_identity is missing from at least one row")
    identities = [str(row[row_identity]) for row in rows]
    if len(set(identities)) != len(identities):
        raise ValueError("rest source row_identity values must be unique")
    return sorted(rows, key=lambda row: str(row[row_identity]))


def _batch_key(source_key: str, digest: str) -> str:
    prefix_length = MAX_BATCH_KEY_LENGTH - len(digest) - 1
    return f"{source_key[:prefix_length]}:{digest}"
