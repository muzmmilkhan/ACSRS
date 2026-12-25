"""Tests for the data audit script. Run: python3 -m unittest discover -s scripts/data_audit"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import audit


def write_jsonl(path: Path, rows: list[dict[str, object]]) -> None:
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")


def ticket(when: datetime, **extra: object) -> dict[str, object]:
    row: dict[str, object] = {
        "id": f"t-{when.isoformat()}",
        "created_at": when.isoformat(),
        "channel": "chat",
        "text": f"My hub stopped syncing on {when.date()}",
        "category": "technical",
        "intent": "device_issue",
        "severity": "P3",
        "language": "en",
        "resolution": "Restarted the hub",
        "customer_id": "c1",
    }
    row.update(extra)
    return row


class PiiTests(unittest.TestCase):
    def test_detects_kinds(self) -> None:
        self.assertEqual(audit.pii_kinds("mail me at jane.doe@example.com"), {"email"})
        self.assertEqual(audit.pii_kinds("card 4111 1111 1111 1111"), {"card"})
        self.assertEqual(audit.pii_kinds("call +1 415 555 0100"), {"phone"})
        self.assertIn("iban", audit.pii_kinds("IBAN DE89 3704 0044 0532 0130 00"))
        self.assertEqual(audit.pii_kinds("server 10.0.0.12 is down"), {"ip"})

    def test_org_domain_addresses_are_not_pii(self) -> None:
        orgs = frozenset({"nimbus.example"})
        self.assertEqual(
            audit.pii_kinds("write to security@nimbus.example", orgs), set()
        )
        self.assertEqual(
            audit.pii_kinds("security@nimbus.example or jo@mail.com", orgs), {"email"}
        )

    def test_ignores_non_luhn_numbers_and_plain_text(self) -> None:
        self.assertNotIn("card", audit.pii_kinds("order 1234 5678 9012 3456"))
        self.assertEqual(audit.pii_kinds("I was charged twice for INV-20931"), set())


class TicketTests(unittest.TestCase):
    def test_full_year_clean_export_passes(self) -> None:
        start = datetime(2026, 1, 15, 9, 0)
        rows = [ticket(start + timedelta(days=30 * i)) for i in range(12)]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "export.jsonl"
            write_jsonl(path, rows)
            rep = audit.audit_tickets(path, {}, date(2026, 12, 25))
        self.assertTrue(rep.passed, [c for c in rep.checks if not c.passed])
        self.assertEqual(rep.data["months_covered"], 12)

    def test_flags_gaps_pii_duplicates_and_unknown_labels(self) -> None:
        when = datetime(2026, 11, 1, 10, 0)
        rows = [
            ticket(when, text="email me: a@b.co", intent="hub_broken"),
            ticket(
                when + timedelta(minutes=3),
                text="email me: a@b.co",
                intent="hub_broken",
            ),
            ticket(when + timedelta(days=1), resolution=""),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "export.jsonl"
            write_jsonl(path, rows)
            rep = audit.audit_tickets(path, {}, date(2026, 12, 25))
        failed = {c.name for c in rep.checks if not c.passed}
        self.assertIn("12 months of history", failed)
        self.assertIn("No PII left in the export", failed)
        self.assertIn("Intent labels map to the taxonomy (≥ 80%)", failed)
        self.assertEqual(rep.data["duplicates"], 1)
        self.assertEqual(rep.data["rows_with_pii"], 2)

    def test_csv_with_column_mapping(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "export.csv"
            path.write_text(
                "opened,source,body\n2026-12-01 10:00:00,email,Where is my order?\n",
                encoding="utf-8",
            )
            mapping = {"created_at": "opened", "channel": "source", "text": "body"}
            rep = audit.audit_tickets(path, mapping, date(2026, 12, 25))
        self.assertEqual(rep.data["rows"], 1)
        self.assertEqual(rep.data["channels"], {"email": 1})
        self.assertEqual(rep.data["completeness_pct"]["text"], 100.0)

    def test_report_never_contains_ticket_text(self) -> None:
        body = "Sensitive complaint about Mr Example"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "export.jsonl"
            write_jsonl(
                path, [ticket(datetime(2026, 12, 1), text=body, customer_id="cust-777")]
            )
            rep = audit.audit_tickets(path, {}, date(2026, 12, 25))
        md = rep.markdown()
        self.assertNotIn(body, md)
        self.assertNotIn("cust-777", md)


class DocTests(unittest.TestCase):
    def test_docs_checks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.md").write_text(
                "---\ntitle: A\nvisibility: public\nupdated_at: 2026-11-01\n---\n"
                "# A\nSee [b](b.md).\n",
                encoding="utf-8",
            )
            (root / "b.md").write_text(
                "# B\nContact ops@example.com\n[x](missing.md)\n", encoding="utf-8"
            )
            rep = audit.audit_docs(root, date(2026, 12, 25))
        failed = {c.name for c in rep.checks if not c.passed}
        self.assertEqual(rep.data["documents"], 2)
        self.assertEqual(rep.data["broken_links"], 1)
        self.assertIn("Visibility set on every doc", failed)
        self.assertNotIn(
            "No PII in public docs", failed
        )  # the PII is in a doc without visibility


if __name__ == "__main__":
    unittest.main()
