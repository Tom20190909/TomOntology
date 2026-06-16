"""SQLAlchemy ORM — the System of Record.

Two layers:
  1. Ontology definition (metamodel): ObjectType / PropertyType / LinkType / ActionType
  2. Object instances + the event-sourced Edit log + immutable Audit log

For the scaffold, object properties are stored as JSON on `obj`. In production
(see the engineering spec, section "DDL") properties are additionally projected
into normalized/search/graph read models via CQRS.
"""

from __future__ import annotations

import datetime as dt
import uuid

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


def _uuid() -> str:
    return uuid.uuid4().hex


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


# ---------------------------------------------------------------- metamodel
class ObjectTypeModel(Base):
    __tablename__ = "ontology_object_type"
    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    display_name: Mapped[str] = mapped_column(String(256))
    definition: Mapped[dict] = mapped_column(JSON, default=dict)  # full JSON spec


class PropertyTypeModel(Base):
    __tablename__ = "ontology_property_type"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    object_type_key: Mapped[str] = mapped_column(ForeignKey("ontology_object_type.key"))
    key: Mapped[str] = mapped_column(String(128))
    data_type: Mapped[str] = mapped_column(String(64))  # string|int|float|bool|datetime
    classification: Mapped[str] = mapped_column(String(32), default="internal")
    write_mode: Mapped[str] = mapped_column(String(32), default="pipeline-backed")  # pipeline|action|derived
    derived_expr: Mapped[str | None] = mapped_column(Text, nullable=True)  # function key for derived


class LinkTypeModel(Base):
    __tablename__ = "ontology_link_type"
    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    from_type: Mapped[str] = mapped_column(String(128))
    to_type: Mapped[str] = mapped_column(String(128))
    cardinality: Mapped[str] = mapped_column(String(32), default="many")


class ActionTypeModel(Base):
    __tablename__ = "ontology_action_type"
    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    display_name: Mapped[str] = mapped_column(String(256))
    target_type: Mapped[str] = mapped_column(String(128))
    definition: Mapped[dict] = mapped_column(JSON, default=dict)  # input schema, approval, function key


# ---------------------------------------------------------------- instances
class ObjectModel(Base):
    __tablename__ = "obj"
    rid: Mapped[str] = mapped_column(String(64), primary_key=True, default=_uuid)
    type: Mapped[str] = mapped_column(String(128), index=True)
    primary_key: Mapped[dict] = mapped_column(JSON, default=dict)
    properties: Mapped[dict] = mapped_column(JSON, default=dict)
    security: Mapped[dict] = mapped_column(JSON, default=dict)  # {classification, policyTags:[]}
    provenance: Mapped[dict] = mapped_column(JSON, default=dict)
    version: Mapped[int] = mapped_column(Integer, default=1)
    deleted: Mapped[bool] = mapped_column(Boolean, default=False)
    valid_time: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)
    system_time: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)


class LinkModel(Base):
    __tablename__ = "obj_link"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    from_rid: Mapped[str] = mapped_column(String(64), index=True)
    link_type: Mapped[str] = mapped_column(String(128), index=True)
    to_rid: Mapped[str] = mapped_column(String(64), index=True)


# ---------------------------------------------------------------- event store
class EditLogModel(Base):
    """Append-only event store. Every change to a fact is one typed Edit."""

    __tablename__ = "edit_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    op: Mapped[str] = mapped_column(String(32))  # create|modify|link|unlink|delete
    target_rid: Mapped[str | None] = mapped_column(String(64), nullable=True)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    action_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    actor: Mapped[str] = mapped_column(String(128))
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    ts: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)


class AuditLogModel(Base):
    """Immutable audit. One row per Action invocation (human or AI agent)."""

    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)
    actor: Mapped[str] = mapped_column(String(128))
    action_key: Mapped[str] = mapped_column(String(128))
    purpose: Mapped[str | None] = mapped_column(String(128), nullable=True)
    decision: Mapped[dict] = mapped_column(JSON, default=dict)  # policy decision detail
    edits: Mapped[list] = mapped_column(JSON, default=list)  # applied edits
    simulation: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(32))  # applied|simulated|denied|pending_approval
