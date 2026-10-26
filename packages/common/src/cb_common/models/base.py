"""Declarative bases, one per Postgres schema, sharing a constraint naming convention."""

from datetime import datetime

from sqlalchemy import DateTime, MetaData
from sqlalchemy.orm import DeclarativeBase

NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

_TYPE_MAP: dict[type, DateTime] = {datetime: DateTime(timezone=True)}


class ControlBase(DeclarativeBase):
    """Base for tables in the `control` schema."""

    metadata = MetaData(schema="control", naming_convention=NAMING_CONVENTION)
    type_annotation_map = _TYPE_MAP


class BrainBase(DeclarativeBase):
    """Base for tables in the `brain` schema."""

    metadata = MetaData(schema="brain", naming_convention=NAMING_CONVENTION)
    type_annotation_map = _TYPE_MAP


class AgentBase(DeclarativeBase):
    """Base for tables in the `agent` schema (the agent service's own state)."""

    metadata = MetaData(schema="agent", naming_convention=NAMING_CONVENTION)
    type_annotation_map = _TYPE_MAP


class ObsBase(DeclarativeBase):
    """Base for tables in the `obs` schema (trace spans; never text)."""

    metadata = MetaData(schema="obs", naming_convention=NAMING_CONVENTION)
    type_annotation_map = _TYPE_MAP
