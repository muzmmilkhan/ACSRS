"""Declarative base shared by every model.

The naming convention reproduces the names PostgreSQL gives unnamed constraints
(`<table>_pkey`, `<table>_<col>_fkey`, `<table>_<cols>_key`, `<table>_<col>_check`).
The initial migration is the LLD §4.2 DDL, which leaves constraints unnamed, so
models and database agree on names and Alembic comparisons stay clean.

A check constraint is named after the column it guards: `CheckConstraint(..., name="status")`
becomes `tickets_status_check`.
"""

from __future__ import annotations

from sqlalchemy import MetaData
from sqlalchemy.orm import DeclarativeBase

NAMING_CONVENTION = {
    "pk": "%(table_name)s_pkey",
    "fk": "%(table_name)s_%(column_0_name)s_fkey",
    "uq": "%(table_name)s_%(column_0_N_name)s_key",
    "ck": "%(table_name)s_%(constraint_name)s_check",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


def in_list(column: str, *values: str) -> str:
    """SQL for `column IN ('a','b')`, the form the LLD DDL uses for enum-like TEXT columns."""
    quoted = ",".join(f"'{v}'" for v in values)
    return f"{column} IN ({quoted})"
