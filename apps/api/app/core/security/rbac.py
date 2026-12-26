"""Roles and permissions (LLD §16.3-16.4, BR-22, FR-ADM-02).

This module is the runtime source of truth: a principal's permissions are resolved from the roles
in its access token through ROLE_PERMISSIONS, with no database round trip. Migration 0004 seeds
the same data into roles / permissions / role_permissions, and a unit test fails if the two drift.
Changing the matrix therefore means a new migration plus a change here.

Role names follow PRD FR-ADM-02 (`knowledge_manager`; the LLD matrix header shortens it). The PRD's
`customer` is not a staff role: customers act through widget sessions (§16.2).
"""

from __future__ import annotations

from collections.abc import Iterable
from decimal import Decimal
from typing import Final

from app.core.errors import Forbidden

AGENT, SENIOR, SUPERVISOR = "agent", "senior_agent", "supervisor"
KNOWLEDGE, ADMIN, AUDITOR, SERVICE = "knowledge_manager", "admin", "auditor", "service"
ROLES: Final = (AGENT, SENIOR, SUPERVISOR, KNOWLEDGE, ADMIN, AUDITOR, SERVICE)

_STAFF = (AGENT, SENIOR, SUPERVISOR)

# Permission -> roles, row by row from the LLD §16.3 matrix ("read" cells grant the read code only).
_MATRIX: Final[dict[str, tuple[str, ...]]] = {
    "tickets:read": (*_STAFF, ADMIN, AUDITOR, SERVICE),
    "tickets:reply": (*_STAFF, ADMIN, SERVICE),
    "tickets:update": (*_STAFF, ADMIN, SERVICE),
    "tickets:create": (*_STAFF, ADMIN, SERVICE),
    "agent_runs:read": (*_STAFF, ADMIN, AUDITOR),
    "agent_runs:create": (*_STAFF, ADMIN, SERVICE),
    "agent_runs:cancel": (SENIOR, SUPERVISOR, ADMIN),
    "approvals:read": (*_STAFF, ADMIN, AUDITOR),
    "approvals:decide:medium": _STAFF,
    "approvals:decide:high": (SENIOR, SUPERVISOR),  # senior: senior_agent requests <= USD 1,000
    "escalations:read": (*_STAFF, ADMIN, AUDITOR),
    "escalations:update": (*_STAFF, ADMIN),
    "customers:read": (*_STAFF, ADMIN, AUDITOR, SERVICE),
    "memory:read": (*_STAFF, ADMIN, AUDITOR),
    "memory:write": (SENIOR, SUPERVISOR, ADMIN),
    "memory:erase": (SUPERVISOR, ADMIN),
    "privacy:export": (SUPERVISOR, ADMIN),
    "privacy:erase": (SUPERVISOR, ADMIN),
    "feedback:create": (*_STAFF, KNOWLEDGE, ADMIN, SERVICE),
    "kb:read": (*_STAFF, KNOWLEDGE, ADMIN, AUDITOR),
    "kb:manage": (KNOWLEDGE, ADMIN),
    "kb:publish": (KNOWLEDGE,),  # RULE-08: AI-generated articles; not admin
    "analytics:read": (SENIOR, SUPERVISOR, KNOWLEDGE, ADMIN, AUDITOR),
    "evals:run": (SUPERVISOR, KNOWLEDGE, ADMIN),
    "evals:read": (SUPERVISOR, KNOWLEDGE, ADMIN, AUDITOR),
    "admin:policies": (ADMIN,),
    "admin:users": (ADMIN,),
    "admin:api_keys": (ADMIN,),
    "admin:autopilot": (ADMIN,),
    "admin:templates": (ADMIN,),
    "audit:read": (SUPERVISOR, ADMIN, AUDITOR),
}

PERMISSIONS: Final = tuple(_MATRIX)
ROLE_PERMISSIONS: Final[dict[str, frozenset[str]]] = {
    role: frozenset(p for p, roles in _MATRIX.items() if role in roles) for role in ROLES
}


def permissions_for(roles: Iterable[str]) -> frozenset[str]:
    """Union of the roles' permissions. Unknown role names grant nothing."""
    granted: set[str] = set()
    for role in roles:
        granted |= ROLE_PERMISSIONS.get(role, frozenset())
    return frozenset(granted)


def missing(granted: frozenset[str], *perms: str) -> list[str]:
    unknown = [p for p in perms if p not in _MATRIX]
    if unknown:  # a typo in a route must fail loudly, not silently deny everyone
        raise ValueError(f"Unknown permission(s): {', '.join(unknown)}")
    return [p for p in perms if p not in granted]


def ensure(granted: frozenset[str], *perms: str) -> None:
    gaps = missing(granted, *perms)
    if gaps:
        raise Forbidden(f"Missing permission {','.join(gaps)}")


# ---------------------------------------------------------------- approvals (LLD §16.4, RULE-01)

ROLE_RANK: Final = {AGENT: 0, SENIOR: 1, SUPERVISOR: 2}
SENIOR_LIMIT_USD: Final = Decimal("1000")


def ensure_can_decide(
    roles: Iterable[str],
    granted: frozenset[str],
    required_role: str,
    amount_usd: Decimal | None,
) -> None:
    """May a principal decide an approval that needs `required_role` (set by the policy engine)?

    RULE-01's USD 1,000 cap applies to approvals the policy engine routed to senior_agent; an
    approval it routed to agent has no amount cap here (an agent may decide it too).
    """
    if required_role not in ROLE_RANK:
        raise ValueError(f"Unknown approval role {required_role!r}")
    if amount_usd is not None and (not amount_usd.is_finite() or amount_usd < 0):
        raise Forbidden("The approval amount is not valid")
    roles = set(roles)
    ensure(
        granted, "approvals:decide:medium" if required_role == AGENT else "approvals:decide:high"
    )
    if max((ROLE_RANK.get(r, -1) for r in roles), default=-1) < ROLE_RANK[required_role]:
        raise Forbidden(f"This approval needs the {required_role} role")
    if (
        required_role == SENIOR
        and SUPERVISOR not in roles
        and (amount_usd is None or amount_usd > SENIOR_LIMIT_USD)
    ):
        raise Forbidden("Senior agents can approve up to USD 1,000 (RULE-01)")  # defence in depth
