"""Which database objects the ORM metadata describes, for Alembic comparisons."""

from __future__ import annotations

from typing import Any

# Partitions of messages and audit_log are created at runtime (DEFAULT now, monthly later)
# and have no model of their own.
PARTITIONED_PARENTS = ("messages", "audit_log")


def is_partition(table_name: str | None) -> bool:
    return table_name is not None and any(
        table_name.startswith(f"{parent}_") for parent in PARTITIONED_PARENTS
    )


def include_name(name: str | None, type_: str, parent_names: Any) -> bool:
    """Alembic `include_name` hook: skip partitions and the version table."""
    if type_ == "table":
        return name != "alembic_version" and not is_partition(name)
    return True
