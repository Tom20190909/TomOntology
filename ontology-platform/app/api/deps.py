"""Actor resolution. In production this is the auth/token layer; here we resolve
an in-memory user directory from the X-Actor-Id header so policy is demonstrable.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Header, HTTPException
from sqlalchemy.orm import Session

from app.config import settings
from app.db import get_db
from app.models import TenantMembershipModel
from app.schemas import Actor

USERS: dict[str, Actor] = {
    "alice": Actor(id="alice", roles=["security-analyst"], clearance="internal", compartments=[]),
    "bob": Actor(id="bob", roles=["security-admin", "admin"], clearance="secret", compartments=["project-x"]),
    "carol": Actor(id="carol", roles=["auditor"], clearance="internal", compartments=[]),
    "dave": Actor(id="dave", roles=["admin"], clearance="secret", compartments=[]),
}


def current_actor(
    db: Annotated[Session, Depends(get_db)],
    x_actor_id: str = Header(default="alice"),
    x_tenant_id: str = Header(default="default"),
) -> Actor:
    if settings.app_env == "production":
        raise HTTPException(501, "production actor resolver is not configured")
    actor = USERS.get(x_actor_id, Actor(id=x_actor_id, roles=[], clearance="public"))
    membership = db.get(TenantMembershipModel, {"tenant_key": x_tenant_id, "actor_id": actor.id})
    if membership is None:
        if settings.app_env != "production" and x_tenant_id == "default" and x_actor_id in USERS:
            return actor.model_copy(update={"tenant_id": x_tenant_id})
        raise HTTPException(403, "actor is not a member of tenant")
    roles = [str(role) for role in membership.roles]
    return actor.model_copy(update={"tenant_id": x_tenant_id, "roles": roles})
