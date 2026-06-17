"""Actor resolution. In production this is the auth/token layer; here we resolve
an in-memory user directory from the X-Actor-Id header so policy is demonstrable.
"""

from __future__ import annotations

from fastapi import Header

from app.schemas import Actor

USERS: dict[str, Actor] = {
    "alice": Actor(id="alice", roles=["security-analyst"], clearance="internal", compartments=[]),
    "bob": Actor(id="bob", roles=["security-admin", "admin"], clearance="secret", compartments=["project-x"]),
    "carol": Actor(id="carol", roles=["auditor"], clearance="internal", compartments=[]),
    "dave": Actor(id="dave", roles=["admin"], clearance="secret", compartments=[]),
}


def current_actor(x_actor_id: str = Header(default="alice"), x_tenant_id: str = Header(default="default")) -> Actor:
    actor = USERS.get(x_actor_id, Actor(id=x_actor_id, roles=[], clearance="public"))
    return actor.model_copy(update={"tenant_id": x_tenant_id})
