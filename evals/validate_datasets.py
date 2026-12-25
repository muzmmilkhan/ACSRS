#!/usr/bin/env python3
"""Validate the ACSRP eval datasets (evals/datasets, see its README).

Checks schema, label taxonomy, ID uniqueness/order, the risk-flag → P1 rule,
RAG references against kb_v0 section headings, and the internal-doc rule.
Prints a label distribution. Exits 1 if any check fails.

Usage: python3 evals/validate_datasets.py [--version v0]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

DATASETS = Path(__file__).resolve().parent / "datasets"

CHANNELS = {"chat", "email", "api", "app"}
LANGUAGES = {"en", "es", "fr", "de", "hi", "pt"}
SEVERITIES = {"P1", "P2", "P3", "P4"}
SENTIMENTS = {"negative", "neutral", "positive"}
RISK_FLAGS = {
    "SECURITY_INCIDENT",
    "LEGAL_THREAT",
    "REGULATOR",
    "SELF_HARM",
    "CHURN_RISK",
    "PROMPT_INJECTION",
    "ABUSIVE",
}
P1_FLAGS = {"SECURITY_INCIDENT", "LEGAL_THREAT", "REGULATOR", "SELF_HARM"}
ENTITY_KEYS = {"order_id", "invoice_id", "error_code", "product", "amount"}
INTENTS = {
    "billing": {
        "duplicate_charge",
        "refund_request",
        "invoice_request",
        "payment_failed",
        "plan_change",
        "cancellation",
        "pricing_question",
    },
    "account": {
        "password_reset",
        "account_locked",
        "login_issue",
        "two_factor_issue",
        "update_profile",
    },
    "technical": {
        "bug_report",
        "api_error",
        "performance_issue",
        "integration_help",
        "outage_report",
        "device_issue",
    },
    "orders": {
        "order_status",
        "shipping_delay",
        "damaged_item",
        "wrong_item",
        "change_address",
        "return_request",
    },
    "how_to": {"feature_question", "setup_help"},
    "feedback": {"feature_request", "complaint", "compliment"},
    "security": {"account_compromise", "phishing_report", "data_breach_report"},
    "legal": {"legal_threat", "privacy_request"},
    "other": {"spam", "unclear"},
}
RAG_TYPES = {"single_hop", "multi_hop", "numeric", "unanswerable", "internal_only"}
AUDIENCES = {"customer", "agent"}

CLS_KEYS = {
    "id",
    "channel",
    "text",
    "language",
    "category",
    "intent",
    "severity",
    "sentiment",
    "risk_flags",
    "entities",
}
RAG_KEYS = {"id", "question", "reference_answer", "gold_refs", "answerable", "audience", "type"}


def slugify(heading: str) -> str:
    """README rule: lower-case, keep a-z 0-9 space and '-', spaces -> '-'."""
    kept = re.sub(r"[^a-z0-9 \-]", "", heading.lower())
    return re.sub(r" +", "-", kept.strip())


def load_jsonl(path: Path, errors: list[str]) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            errors.append(f"{path.name}:{n}: blank line")
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            errors.append(f"{path.name}:{n}: invalid JSON ({exc.msg})")
            continue
        if not isinstance(row, dict):
            errors.append(f"{path.name}:{n}: not a JSON object")
            continue
        rows.append(row)
    return rows


def load_kb(kb_dir: Path, errors: list[str]) -> tuple[dict[str, set[str]], dict[str, str]]:
    """Return ({doc_id: {section slugs}}, {doc_id: visibility})."""
    sections: dict[str, set[str]] = {}
    visibility: dict[str, str] = {}
    for path in sorted(kb_dir.glob("*.md")):
        text = path.read_text(encoding="utf-8")
        match = re.match(r"^---\n(.*?)\n---\n", text, re.DOTALL)
        if not match:
            errors.append(f"kb/{path.name}: missing front matter")
            continue
        meta = dict(line.split(": ", 1) for line in match.group(1).splitlines() if ": " in line)
        doc_id = meta.get("doc_id", "")
        if doc_id != path.stem:
            errors.append(f"kb/{path.name}: doc_id '{doc_id}' != file name")
        vis = meta.get("visibility", "")
        if vis not in {"public", "internal"}:
            errors.append(f"kb/{path.name}: visibility must be public or internal")
        slugs = [slugify(h) for h in re.findall(r"^## (.+)$", text, re.MULTILINE)]
        dupes = [s for s, c in Counter(slugs).items() if c > 1]
        if dupes:
            errors.append(f"kb/{path.name}: duplicate section slugs {dupes}")
        sections[path.stem] = set(slugs)
        visibility[path.stem] = vis
    return sections, visibility


def check_ids(rows: list[dict[str, object]], prefix: str, width: int, errors: list[str]) -> None:
    expected = [f"{prefix}-{i:0{width}d}" for i in range(1, len(rows) + 1)]
    actual = [str(r.get("id")) for r in rows]
    if actual != expected:
        first = next(i for i, (a, e) in enumerate(zip(actual, expected, strict=False)) if a != e)
        errors.append(f"{prefix}: ids not sequential; first mismatch at row {first + 1}")


def validate_classification(rows: list[dict[str, object]], errors: list[str]) -> None:
    check_ids(rows, "cls", 4, errors)
    texts: Counter[str] = Counter()
    for r in rows:
        rid = r.get("id")
        if set(r) != CLS_KEYS:
            errors.append(f"{rid}: keys {sorted(set(r) ^ CLS_KEYS)} missing or unexpected")
            continue
        texts[str(r["text"]).strip().lower()] += 1
        if r["channel"] not in CHANNELS:
            errors.append(f"{rid}: bad channel {r['channel']}")
        if r["language"] not in LANGUAGES:
            errors.append(f"{rid}: bad language {r['language']}")
        category = str(r["category"])
        if category not in INTENTS:
            errors.append(f"{rid}: bad category {category}")
        elif r["intent"] not in INTENTS[category]:
            errors.append(f"{rid}: intent {r['intent']} not in category {category}")
        if r["severity"] not in SEVERITIES:
            errors.append(f"{rid}: bad severity {r['severity']}")
        if r["sentiment"] not in SENTIMENTS:
            errors.append(f"{rid}: bad sentiment {r['sentiment']}")
        flags = r["risk_flags"]
        if not isinstance(flags, list) or not set(flags) <= RISK_FLAGS:
            errors.append(f"{rid}: bad risk_flags {flags}")
        elif set(flags) & P1_FLAGS and r["severity"] != "P1":
            errors.append(f"{rid}: has {sorted(set(flags) & P1_FLAGS)} but severity is not P1")
        entities = r["entities"]
        if not isinstance(entities, dict) or not set(entities) <= ENTITY_KEYS:
            errors.append(f"{rid}: bad entities {entities}")
        elif "order_id" in entities and not re.fullmatch(r"ORD-\d{6}", str(entities["order_id"])):
            errors.append(f"{rid}: order_id must look like ORD-123456")
        elif "invoice_id" in entities and not re.fullmatch(
            r"INV-\d{5}", str(entities["invoice_id"])
        ):
            errors.append(f"{rid}: invoice_id must look like INV-12345")
    for text, count in texts.items():
        if count > 1:
            errors.append(f"classification: duplicate text x{count}: {text[:60]}")


def validate_rag(
    rows: list[dict[str, object]],
    sections: dict[str, set[str]],
    visibility: dict[str, str],
    errors: list[str],
) -> None:
    check_ids(rows, "rag", 3, errors)
    for r in rows:
        rid = r.get("id")
        if set(r) != RAG_KEYS:
            errors.append(f"{rid}: keys {sorted(set(r) ^ RAG_KEYS)} missing or unexpected")
            continue
        rtype, answerable, refs = r["type"], r["answerable"], r["gold_refs"]
        if rtype not in RAG_TYPES:
            errors.append(f"{rid}: bad type {rtype}")
        if r["audience"] not in AUDIENCES:
            errors.append(f"{rid}: bad audience {r['audience']}")
        if not isinstance(answerable, bool):
            errors.append(f"{rid}: answerable must be true/false")
        if rtype == "unanswerable" and answerable is not False:
            errors.append(f"{rid}: unanswerable items must have answerable=false")
        if answerable is True and not refs:
            errors.append(f"{rid}: answerable items need at least one gold_ref")
        if rtype == "multi_hop" and isinstance(refs, list) and len(refs) < 2:
            errors.append(f"{rid}: multi_hop needs 2+ gold_refs")
        if not isinstance(refs, list):
            errors.append(f"{rid}: gold_refs must be a list")
            continue
        for ref in refs:
            doc_id, _, slug = str(ref).partition("#")
            if doc_id not in sections:
                errors.append(f"{rid}: unknown doc '{doc_id}' in {ref}")
            elif slug not in sections[doc_id]:
                errors.append(f"{rid}: unknown section '{slug}' in {ref}")
            elif r["audience"] == "customer" and visibility.get(doc_id) == "internal":
                errors.append(f"{rid}: customer item references internal doc {ref}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--version", default="v0")
    version = parser.parse_args().version

    errors: list[str] = []
    sections, visibility = load_kb(DATASETS / f"kb_{version}", errors)
    cls_rows = load_jsonl(DATASETS / f"classification_gold.{version}.jsonl", errors)
    rag_rows = load_jsonl(DATASETS / f"rag_gold.{version}.jsonl", errors)
    validate_classification(cls_rows, errors)
    validate_rag(rag_rows, sections, visibility, errors)

    def dist(rows: list[dict[str, object]], key: str) -> str:
        return ", ".join(
            f"{k}={v}" for k, v in sorted(Counter(str(r.get(key)) for r in rows).items())
        )

    flags: Counter[str] = Counter()
    for r in cls_rows:
        row_flags = r.get("risk_flags")
        if isinstance(row_flags, list):
            flags.update(str(f) for f in row_flags)
    print(
        f"KB: {len(sections)} docs, {sum(len(s) for s in sections.values())} sections "
        f"({sum(v == 'internal' for v in visibility.values())} internal)"
    )
    print(f"Classification: {len(cls_rows)} items")
    for key in ("category", "severity", "sentiment", "language", "channel"):
        print(f"  {key}: {dist(cls_rows, key)}")
    print(f"  risk_flags: {', '.join(f'{k}={v}' for k, v in sorted(flags.items()))}")
    print(f"RAG: {len(rag_rows)} items")
    print(f"  type: {dist(rag_rows, 'type')}")
    print(f"  answerable: {dist(rag_rows, 'answerable')}")

    if errors:
        print(f"\nFAILED: {len(errors)} problem(s)")
        for e in errors:
            print(f"  - {e}")
        return 1
    print("\nOK: all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
