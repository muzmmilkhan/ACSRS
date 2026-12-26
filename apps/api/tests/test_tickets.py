"""Ticket state machine and channel input rules (LLD §3.3, FR-INT-04). DB behaviour:
tests/integration/test_tickets_stack.py."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.services.channels import InboundMessage, InvalidInbound, _validate
from app.services.tickets import OPEN, TRANSITIONS

LLD = Path(__file__).resolve().parents[3] / "docs" / "04-LLD.md"

# Edges the P1-09 decisions add to the §3.3 diagram: takeover from every open status, and a
# customer reply going back to the human when mode = human.
ADDED = {(s, "human_handling") for s in OPEN if s not in ("escalated", "human_handling")}


def diagram_edges() -> set[tuple[str, str]]:
    text = LLD.read_text()
    section = text[text.index("### 3.3 Ticket State Machine") :]
    section = section[: section.index("```", section.index("```mermaid") + 3)]
    return {
        (a, b) for a, b in re.findall(r"^\s+(\w+) --> (\w+)", section, re.M) if "[*]" not in (a, b)
    }


def test_transitions_are_the_lld_diagram_plus_the_approved_edges() -> None:
    code = {(a, b) for a, targets in TRANSITIONS.items() for b in targets}
    assert diagram_edges() <= code, sorted(diagram_edges() - code)
    assert code - diagram_edges() <= ADDED, sorted(code - diagram_edges() - ADDED)


def test_closed_is_final_and_every_open_status_can_be_taken_over() -> None:
    assert TRANSITIONS["closed"] == frozenset()
    statuses = set(TRANSITIONS)
    assert OPEN == statuses - {"closed"}
    for status in OPEN - {"escalated", "human_handling"}:
        assert "human_handling" in TRANSITIONS[status], status
    assert TRANSITIONS["escalated"] == frozenset({"human_handling"})


def test_statuses_match_the_ddl_check() -> None:
    from app.db.models import Ticket

    check = next(
        c for c in Ticket.__table__.constraints if getattr(c, "name", "") == "tickets_status_check"
    )
    assert set(re.findall(r"'(\w+)'", str(check.sqltext))) == set(TRANSITIONS)


@pytest.mark.parametrize(
    "inbound",
    [
        InboundMessage("chat", "   "),
        InboundMessage("email", "x" * 100_001),
        InboundMessage("email", "hi", external_ref="  "),
    ],
)
def test_inbound_messages_are_validated(inbound: InboundMessage) -> None:
    with pytest.raises(InvalidInbound):
        _validate(inbound)


def test_an_attachment_alone_is_a_message() -> None:
    _validate(InboundMessage("email", "", attachments=[{"name": "receipt.pdf"}]))
