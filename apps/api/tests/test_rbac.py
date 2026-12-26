"""RBAC (LLD §16.3-16.4, §17.1): the matrix, require(), approval rules, route coverage."""

from __future__ import annotations

import importlib.util
import re
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any

import pytest
from auth_fakes import US, auth_app
from fastapi import Depends
from fastapi.routing import APIRoute, APIWebSocketRoute
from fastapi.testclient import TestClient

from app.api.deps import REQUIRED_PERMISSIONS, Caller, Principal, require
from app.core.errors import Forbidden
from app.core.security import rbac
from app.core.security.tokens import AccessClaims
from app.main import API_PREFIX

API_DIR = Path(__file__).resolve().parents[1]
LLD = API_DIR.parents[1] / "docs" / "04-LLD.md"


def lld_section(heading: str, until: str) -> str:
    text = LLD.read_text(encoding="utf-8")
    return text.split(heading, 1)[1].split(until, 1)[0]


# ---------------------------------------------------------------- the matrix matches the LLD


def lld_matrix() -> dict[str, set[str]]:
    """Permission -> roles, parsed from the LLD §16.3 table."""
    rows = [
        [c.strip() for c in line.strip().strip("|").split("|")]
        for line in lld_section("### 16.3 RBAC Matrix", "### 16.4").splitlines()
        if line.startswith("|")
    ]
    header, body = rows[0], rows[2:]
    roles = [{"knowledge_mgr": rbac.KNOWLEDGE}.get(r, r) for r in header[1:]]
    matrix: dict[str, set[str]] = {}
    for row in body:
        codes = expand_codes(row[0])
        for role, cell in zip(roles, row[1:], strict=True):
            for code in codes:
                granted = cell.startswith("✔") or (cell == "read" and code.endswith(":read"))
                if granted:
                    matrix.setdefault(code, set()).add(role)
                else:
                    matrix.setdefault(code, set())
    return matrix


def expand_codes(cell: str) -> list[str]:
    if cell.startswith("admin:*"):
        return re.findall(r"`(admin:\w+)`", cell)
    cell = re.sub(r"\(.*?\)", "", cell).strip()
    parts = [p.strip() for p in cell.split("/")]
    first = parts[0]
    prefix = first.rsplit(":", 1)[0]
    return [first] + [p if ":" in p else f"{prefix}:{p}" for p in parts[1:]]


def test_matrix_matches_the_lld_table() -> None:
    expected = lld_matrix()
    actual = {
        code: {r for r in rbac.ROLES if code in rbac.ROLE_PERMISSIONS[r]}
        for code in rbac.PERMISSIONS
    }
    assert actual == expected


def test_matrix_spot_checks() -> None:
    assert rbac.permissions_for([rbac.KNOWLEDGE]) >= {"kb:publish", "kb:manage"}
    assert "kb:publish" not in rbac.permissions_for([rbac.ADMIN])  # RULE-08: not admin
    assert not {p for p in rbac.permissions_for([rbac.ADMIN]) if p.startswith("approvals:decide")}
    auditor = rbac.permissions_for([rbac.AUDITOR])
    assert all(p.endswith(":read") for p in auditor)  # read-only
    assert rbac.permissions_for(["no-such-role"]) == frozenset()


def test_every_permission_in_the_api_table_exists() -> None:
    table = lld_section("### 7.2 Endpoints", "### 7.3")
    codes = set()
    for line in table.splitlines():
        if line.startswith("|"):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            codes |= set(re.findall(r"`([a-z_]+:[a-z_:{}]+)`", cells[-1]))
    expanded = {c.replace("{level}", level) for c in codes for level in ("medium", "high")}
    assert expanded, "parsed no permissions"
    assert expanded <= set(rbac.PERMISSIONS)


def test_seed_migration_matches_the_code() -> None:
    path = API_DIR / "app" / "db" / "migrations" / "versions" / "0004_seed_rbac.py"
    spec = importlib.util.spec_from_file_location("seed", path)
    assert spec is not None and spec.loader is not None
    seed: Any = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(seed)
    assert set(seed.ROLES) == set(rbac.ROLES)
    assert set(seed.PERMISSIONS) == set(rbac.PERMISSIONS)
    assert set(seed.GRANTS) == {(r, p) for r in rbac.ROLES for p in rbac.ROLE_PERMISSIONS[r]}


# ---------------------------------------------------------------- require()


def test_require_rejects_unknown_permissions_when_the_route_is_defined() -> None:
    with pytest.raises(ValueError, match="Unknown permission"):
        require("tickets:raed")
    with pytest.raises(ValueError):
        require()


def rbac_client() -> tuple[TestClient, Any]:
    a = auth_app()

    @a.app.get(f"{API_PREFIX}/_probe/read")
    async def read(p: Annotated[Caller, Depends(require("tickets:read"))]) -> dict[str, Any]:
        return {"perms": sorted(p.permissions)}

    @a.app.get(f"{API_PREFIX}/_probe/both", dependencies=[Depends(require("kb:read", "kb:manage"))])
    async def both() -> dict[str, str]:
        return {"ok": "yes"}

    def headers(*roles: str) -> dict[str, str]:
        import asyncio

        user = uuid.uuid4()
        fid, _ = asyncio.run(a.app.state.sessions.start(user, US))
        token, _ = a.app.state.access_tokens.issue(
            user_id=user, tenant_id=US, roles=list(roles), perms_ver=0, family_id=fid
        )
        return {"Authorization": f"Bearer {token}"}

    return TestClient(a.app), headers


def test_require_allows_and_denies() -> None:
    c, headers = rbac_client()
    ok = c.get(f"{API_PREFIX}/_probe/read", headers=headers(rbac.AGENT))
    assert ok.status_code == 200
    assert "tickets:read" in ok.json()["perms"]
    denied = c.get(f"{API_PREFIX}/_probe/read", headers=headers(rbac.KNOWLEDGE))
    assert denied.status_code == 403
    assert denied.json()["detail"] == "Missing permission tickets:read"
    assert c.get(f"{API_PREFIX}/_probe/read").status_code == 401


def test_require_needs_every_permission() -> None:
    c, headers = rbac_client()
    assert c.get(f"{API_PREFIX}/_probe/both", headers=headers(rbac.AGENT)).status_code == 403
    assert c.get(f"{API_PREFIX}/_probe/both", headers=headers(rbac.KNOWLEDGE)).status_code == 200
    # Permissions from several roles add up.
    assert (
        c.get(f"{API_PREFIX}/_probe/both", headers=headers(rbac.AGENT, rbac.ADMIN)).status_code
        == 200
    )


def test_principal_resolves_permissions_from_roles() -> None:
    claims = AccessClaims(uuid.uuid4(), uuid.uuid4(), ("auditor",), 0, "f" * 32, "j", 0)
    p = Principal.from_claims(claims)
    assert p.permissions == rbac.ROLE_PERMISSIONS[rbac.AUDITOR]
    assert p.user_id == claims.user_id and p.family_id == claims.family_id


# ---------------------------------------------------------------- every route is protected

# Routes under /api/v1 that are deliberately not permission-gated (§7.2).
UNGATED = {
    ("POST", f"{API_PREFIX}/auth/nonce"),  # public
    ("POST", f"{API_PREFIX}/auth/token/exchange"),  # login cookie
    ("POST", f"{API_PREFIX}/auth/refresh"),  # refresh cookie
    ("POST", f"{API_PREFIX}/auth/logout"),  # authenticated or refresh cookie
    ("GET", f"{API_PREFIX}/me"),  # authenticated
    ("POST", f"{API_PREFIX}/widget/sessions"),  # public: site key + Origin, rate-limited
    ("POST", f"{API_PREFIX}/widget/sessions/{{sid}}/messages"),  # widget session
    ("GET", f"{API_PREFIX}/widget/sessions/{{sid}}/messages"),  # widget session
    ("POST", f"{API_PREFIX}/channels/email/inbound"),  # provider HMAC signature (§17.3)
}
# WebSockets authenticate inside the handler (first message), so the route check cannot see it.
WEBSOCKETS = {f"{API_PREFIX}/ws/widget/{{sid}}"}  # widget session (first message)


def api_routes() -> tuple[dict[tuple[str, str], Any], list[str]]:
    """(method, path) -> route for every route under the prefix, and any that are not API routes.

    FastAPI 0.168 keeps included routers as _IncludedRouter, so app.routes does not list their
    routes; effective_route_contexts() does (with the router's own dependencies applied).
    """
    from fastapi.routing import _IncludedRouter

    app = auth_app().app  # auth configured, so the auth routes are mounted
    docs = {app.openapi_url, app.docs_url, app.redoc_url}
    flat: list[Any] = []
    for r in app.routes:
        flat.extend(r.effective_route_contexts() if isinstance(r, _IncludedRouter) else [r])
    found: dict[tuple[str, str], Any] = {}
    other: list[str] = []
    for r in flat:
        path = getattr(r, "path", "")
        if not path.startswith(API_PREFIX) or path in docs:
            continue
        if isinstance(getattr(r, "original_route", r), APIRoute):
            found.update({(m, path): r for m in r.methods})
        elif isinstance(getattr(r, "original_route", r), APIWebSocketRoute) and path in WEBSOCKETS:
            continue
        else:
            other.append(f"{type(r).__name__} {path}")
    return found, other


def _calls(route: Any) -> set[Any]:
    calls, stack = set(), list(route.dependant.dependencies)
    while stack:
        dep = stack.pop()
        calls.add(dep.call)
        stack.extend(dep.dependencies)
    return calls


def gated(route: Any) -> bool:
    return any(getattr(call, REQUIRED_PERMISSIONS, None) for call in _calls(route))


def test_every_api_route_names_a_permission() -> None:
    found, other = api_routes()
    assert not other, f"mounted apps or websockets hide routes from this check: {other}"
    assert found, "no routes found under the API prefix"
    assert set(found) >= UNGATED, f"stale UNGATED entries: {sorted(UNGATED - set(found))}"
    unprotected = {key for key, r in found.items() if not gated(r)}
    assert unprotected <= UNGATED, f"add require(...) to: {sorted(unprotected - UNGATED)}"


def test_ungated_routes_that_need_a_login_still_authenticate() -> None:
    from app.api.deps import get_principal
    from app.api.v1.auth import optional_principal

    found, _ = api_routes()
    assert get_principal in _calls(found[("GET", f"{API_PREFIX}/me")])
    assert optional_principal in _calls(found[("POST", f"{API_PREFIX}/auth/logout")])


def test_widget_session_routes_check_the_session() -> None:
    from app.api.v1.widget import widget_session

    found, _ = api_routes()
    for method, path in UNGATED:
        if "/widget/sessions/" in path:
            assert widget_session in _calls(found[(method, path)]), (method, path)


def test_route_check_sees_a_route_without_require() -> None:
    # Guards against the walk above going blind again.
    route = APIRoute(f"{API_PREFIX}/_probe/open", lambda: None, methods=["GET"])
    assert not gated(route)
    route = APIRoute(
        f"{API_PREFIX}/_probe/closed", lambda: None, dependencies=[Depends(require("kb:read"))]
    )
    assert gated(route)


# ---------------------------------------------------------------- approvals (RULE-01)

ALL = frozenset(rbac.PERMISSIONS)


@pytest.mark.parametrize(
    ("roles", "required", "amount", "allowed"),
    [
        ([rbac.AGENT], rbac.AGENT, Decimal("50"), True),
        ([rbac.AGENT], rbac.SENIOR, Decimal("50"), False),
        ([rbac.SENIOR], rbac.SENIOR, Decimal("1000"), True),
        ([rbac.SENIOR], rbac.SENIOR, Decimal("1000.01"), False),
        ([rbac.SENIOR], rbac.SENIOR, None, False),
        ([rbac.SENIOR], rbac.SUPERVISOR, Decimal("10"), False),
        ([rbac.SUPERVISOR], rbac.SENIOR, Decimal("5000"), True),
        ([rbac.SUPERVISOR], rbac.SUPERVISOR, Decimal("5000"), True),
        ([rbac.ADMIN], rbac.AGENT, Decimal("1"), False),  # admin has no decide permission
        ([], rbac.AGENT, Decimal("1"), False),
        # Several roles: the highest rank decides, and the senior limit still applies.
        ([rbac.AGENT, rbac.SENIOR], rbac.SENIOR, Decimal("999"), True),
        ([rbac.AGENT, rbac.SENIOR], rbac.SENIOR, Decimal("1001"), False),
        ([rbac.SENIOR, rbac.KNOWLEDGE], rbac.SENIOR, Decimal("500"), True),
        ([rbac.SENIOR, rbac.SUPERVISOR], rbac.SENIOR, Decimal("5000"), True),
        ([rbac.ADMIN, rbac.AUDITOR], rbac.AGENT, Decimal("1"), False),
        # Invalid amounts are refused, never compared (NaN would raise, negatives would pass).
        ([rbac.SENIOR], rbac.SENIOR, Decimal("NaN"), False),
        ([rbac.SENIOR], rbac.SENIOR, Decimal("-5"), False),
        ([rbac.SUPERVISOR], rbac.SUPERVISOR, Decimal("Infinity"), False),
    ],
)
def test_ensure_can_decide(
    roles: list[str], required: str, amount: Decimal | None, allowed: bool
) -> None:
    granted = rbac.permissions_for(roles)
    if allowed:
        rbac.ensure_can_decide(roles, granted, required, amount)
    else:
        with pytest.raises(Forbidden):
            rbac.ensure_can_decide(roles, granted, required, amount)


def test_ensure_can_decide_needs_the_permission_not_only_the_role() -> None:
    # A token claiming the supervisor role without the permission (e.g. a stale matrix) is refused.
    with pytest.raises(Forbidden, match="approvals:decide:high"):
        rbac.ensure_can_decide([rbac.SUPERVISOR], frozenset(), rbac.SUPERVISOR, Decimal("1"))
    with pytest.raises(ValueError):
        rbac.ensure_can_decide([rbac.SUPERVISOR], ALL, "admin", Decimal("1"))


def test_role_change_bump_stops_existing_tokens() -> None:
    import asyncio

    c, headers = rbac_client()
    a_headers = headers(rbac.AGENT)
    assert c.get(f"{API_PREFIX}/_probe/read", headers=a_headers).status_code == 200
    app = c.app
    token = a_headers["Authorization"].split()[1]
    claims = app.state.access_tokens.verify(token)  # type: ignore[attr-defined]
    asyncio.run(app.state.sessions.bump_perms_ver(claims.user_id))  # type: ignore[attr-defined]
    assert c.get(f"{API_PREFIX}/_probe/read", headers=a_headers).status_code == 401


@pytest.mark.parametrize(
    ("name", "email"), [("Acme", "no-at-sign"), ("Acme", "a@b"), ("  ", "a@acme.test")]
)
def test_bootstrap_rejects_bad_input_before_touching_the_database(name: str, email: str) -> None:
    import asyncio

    from app.cli import bootstrap

    def factory() -> Any:
        raise AssertionError("database opened")

    with pytest.raises(ValueError):
        asyncio.run(bootstrap(factory, tenant_name=name, region="us", admin_email=email))  # type: ignore[arg-type]


def test_perms_ver_bump_failure_is_reported_not_raised(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    from app import cli

    monkeypatch.delenv("REDIS_URL", raising=False)
    assert asyncio.run(cli._bump_perms_ver(uuid.uuid4())) == "REDIS_URL is not set"
    monkeypatch.setenv("REDIS_URL", "redis://127.0.0.1:1/0")  # nothing listens on port 1
    assert (asyncio.run(cli._bump_perms_ver(uuid.uuid4())) or "").startswith("Redis failed")
    monkeypatch.setenv("REDIS_URL", "not-a-url")
    assert (asyncio.run(cli._bump_perms_ver(uuid.uuid4())) or "").startswith("Redis failed")
