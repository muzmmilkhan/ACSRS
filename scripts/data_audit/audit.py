#!/usr/bin/env python3
"""Profile a historical ticket export or a documentation folder (tracker P0-03).

The method and the readiness criteria are in docs/08-DATA-AUDIT.md.
The report holds counts, rates and label names only. It never prints ticket
text, subjects, customer identifiers or document content, so it can be shared
outside the secure environment where the raw data lives.

Usage:
  python3 scripts/data_audit/audit.py tickets EXPORT.jsonl|EXPORT.csv
      [--map canonical=source ...] [--as-of YYYY-MM-DD] [--out REPORT.md] [--json REPORT.json]
  python3 scripts/data_audit/audit.py docs FOLDER
      [--as-of YYYY-MM-DD] [--org-domain DOMAIN ...] [--out REPORT.md] [--json REPORT.json]

Exit code: 0 if every readiness check passes, 1 if any fails, 2 on usage errors.
Standard library only.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import importlib.util
import json
import re
import statistics
import sys
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
VALIDATOR = REPO / "evals" / "validate_datasets.py"

# Canonical ticket fields. Use --map to point them at the export's own column names.
TICKET_FIELDS = (
    "id",
    "created_at",
    "channel",
    "subject",
    "text",
    "category",
    "intent",
    "severity",
    "language",
    "status",
    "resolution",
    "resolution_type",
    "customer_id",
    "csat",
)
REQUIRED_TICKET_FIELDS = ("created_at", "channel", "text")

# --- PII detectors (counts only; see LLD §10.3 for the production masker) ---
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
PHONE = re.compile(r"(?<!\w)\+?\d[\d ().-]{7,}\d(?!\w)")
CARD = re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)")
IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,4})?\b")
DATE_LIKE = re.compile(r"\d{4}[-/.]\d{1,2}[-/.]\d{1,2}|\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4}")
IPV4 = re.compile(
    r"\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b"
)


def luhn_ok(digits: str) -> bool:
    total, parity = 0, len(digits) % 2
    for i, ch in enumerate(digits):
        d = int(ch)
        if i % 2 == parity:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def pii_kinds(text: str, org_domains: frozenset[str] = frozenset()) -> set[str]:
    """PII kinds in text. Emails on the organisation's own domains (support@, privacy@) don't count."""
    kinds: set[str] = set()
    for m in EMAIL.finditer(text):
        if m.group().rsplit("@", 1)[1].lower() not in org_domains:
            kinds.add("email")
            break
    for m in CARD.finditer(text):
        digits = re.sub(r"\D", "", m.group())
        if 13 <= len(digits) <= 19 and luhn_ok(digits):
            kinds.add("card")
            break
    if IBAN.search(text):
        kinds.add("iban")
    if IPV4.search(text):
        kinds.add("ip")
    if "card" not in kinds:
        for m in PHONE.finditer(text):
            candidate = m.group()
            if DATE_LIKE.search(candidate):
                continue
            if 9 <= len(re.sub(r"\D", "", candidate)) <= 15:
                kinds.add("phone")
                break
    return kinds


# --- helpers ---


def load_intents() -> dict[str, set[str]]:
    """Intent taxonomy from the eval validator, so there is one source of labels."""
    spec = importlib.util.spec_from_file_location("validate_datasets", VALIDATOR)
    if spec is None or spec.loader is None:
        return {}
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    intents: dict[str, set[str]] = module.INTENTS
    return intents


def parse_when(value: str) -> datetime | None:
    value = value.strip()
    if not value:
        return None
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%d/%m/%Y %H:%M", "%m/%d/%Y %H:%M", "%Y/%m/%d"):
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue
    return None


def pct(part: int, whole: int) -> float:
    return round(100.0 * part / whole, 1) if whole else 0.0


def text_of(value: Any) -> str:
    return "" if value is None else str(value)


def norm_text(text: str) -> str:
    return re.sub(r"\s+", " ", text.lower()).strip()


@dataclass
class Check:
    name: str
    passed: bool
    detail: str


@dataclass
class Report:
    title: str
    sections: list[tuple[str, list[tuple[str, str]]]] = field(default_factory=list)
    checks: list[Check] = field(default_factory=list)
    data: dict[str, Any] = field(default_factory=dict)

    def section(self, name: str, rows: Iterable[tuple[str, Any]]) -> None:
        self.sections.append((name, [(k, str(v)) for k, v in rows]))

    def check(self, name: str, passed: bool, detail: str) -> None:
        self.checks.append(Check(name, passed, detail))

    @property
    def passed(self) -> bool:
        return all(c.passed for c in self.checks)

    def markdown(self) -> str:
        out = [f"# {self.title}", ""]
        out += [
            "## Readiness checks",
            "",
            "| Check | Result | Detail |",
            "|---|---|---|",
        ]
        out += [
            f"| {c.name} | {'✅ pass' if c.passed else '❌ fail'} | {c.detail} |"
            for c in self.checks
        ]
        for name, rows in self.sections:
            out += ["", f"## {name}", "", "| Item | Value |", "|---|---|"]
            out += [f"| {k} | {v} |" for k, v in rows]
        out.append("")
        return "\n".join(out)


def dist(counter: Counter[str], total: int, top: int = 20) -> list[tuple[str, str]]:
    rows = [
        (k or "(empty)", f"{n} ({pct(n, total)}%)") for k, n in counter.most_common(top)
    ]
    rest = len(counter) - top
    if rest > 0:
        rows.append((f"… {rest} more values", ""))
    return rows


# --- tickets ---


def read_rows(path: Path) -> Iterator[dict[str, Any]]:
    if path.suffix.lower() == ".csv":
        with path.open(newline="", encoding="utf-8") as f:
            yield from csv.DictReader(f)
        return
    with path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                yield {"__parse_error__": True}
                continue
            yield row if isinstance(row, dict) else {"__parse_error__": True}


def audit_tickets(
    path: Path,
    mapping: dict[str, str],
    as_of: date,
    org_domains: frozenset[str] = frozenset(),
) -> Report:
    intents = load_intents()
    known_intents = {i for group in intents.values() for i in group}
    rep = Report(f"Ticket export audit: {path.name}")

    total = parse_errors = 0
    present: Counter[str] = Counter()
    channels: Counter[str] = Counter()
    categories: Counter[str] = Counter()
    intent_labels: Counter[str] = Counter()
    unknown_intents: Counter[str] = Counter()
    severities: Counter[str] = Counter()
    languages: Counter[str] = Counter()
    resolution_types: Counter[str] = Counter()
    statuses: Counter[str] = Counter()
    months: Counter[str] = Counter()
    pii: Counter[str] = Counter()
    rows_with_pii = bad_dates = with_resolution = 0
    lengths: list[int] = []
    csat: list[float] = []
    first: datetime | None = None
    last: datetime | None = None
    seen: dict[tuple[str, str], datetime] = {}
    duplicates = 0

    def get(row: dict[str, Any], name: str) -> str:
        return text_of(row.get(mapping.get(name, name))).strip()

    for row in read_rows(path):
        if row.get("__parse_error__"):
            parse_errors += 1
            continue
        total += 1
        for name in TICKET_FIELDS:
            if get(row, name):
                present[name] += 1
        channels[get(row, "channel").lower()] += 1
        categories[get(row, "category").lower()] += 1
        intent = get(row, "intent").lower()
        if intent:
            intent_labels[intent] += 1
            if intent not in known_intents:
                unknown_intents[intent] += 1
        severities[get(row, "severity").upper()] += 1
        languages[get(row, "language").lower()] += 1
        statuses[get(row, "status").lower()] += 1
        resolution_types[get(row, "resolution_type").lower()] += 1
        if get(row, "resolution"):
            with_resolution += 1
        score = get(row, "csat")
        if score:
            try:
                csat.append(float(score))
            except ValueError:
                pass

        text = get(row, "text")
        lengths.append(len(text))
        kinds = pii_kinds(f"{get(row, 'subject')}\n{text}", org_domains)
        if kinds:
            rows_with_pii += 1
            pii.update(kinds)

        raw_when = get(row, "created_at")
        when = parse_when(raw_when) if raw_when else None
        if raw_when and when is None:
            bad_dates += 1
        if when is not None:
            naive = when.replace(tzinfo=None)
            first = naive if first is None or naive < first else first
            last = naive if last is None or naive > last else last
            months[naive.strftime("%Y-%m")] += 1
            if text:
                key = (
                    get(row, "customer_id"),
                    hashlib.sha256(norm_text(text).encode()).hexdigest(),
                )
                prev = seen.get(key)
                if prev is not None and abs(naive - prev) <= timedelta(minutes=10):
                    duplicates += 1
                seen[key] = naive

    # Months covered in the 12 months up to the latest ticket.
    window_months: set[str] = set()
    if last is not None:
        y, m = last.year, last.month
        for _ in range(12):
            window_months.add(f"{y:04d}-{m:02d}")
            y, m = (y, m - 1) if m > 1 else (y - 1, 12)
    covered = len(window_months & set(months))
    monthly = [months[m] for m in sorted(months)]
    peak_ratio = round(max(monthly) / statistics.median(monthly), 2) if monthly else 0.0
    labelled = sum(intent_labels.values())
    mapped = labelled - sum(unknown_intents.values())

    rep.section(
        "Volume and time coverage",
        [
            ("Rows read", total),
            ("Unparseable rows", parse_errors),
            ("First ticket", first.date() if first else "n/a"),
            ("Last ticket", last.date() if last else "n/a"),
            ("Months with tickets (last 12 to latest)", f"{covered}/12"),
            ("Unparseable dates", bad_dates),
            ("Peak month / median month", peak_ratio),
            ("Days since latest ticket", (as_of - last.date()).days if last else "n/a"),
        ],
    )
    rep.section("Monthly volume", [(m, months[m]) for m in sorted(months)])
    rep.section(
        "Field completeness",
        [(name, f"{pct(present[name], total)}%") for name in TICKET_FIELDS],
    )
    rep.section("Channel mix", dist(channels, total))
    rep.section("Category labels", dist(categories, total))
    rep.section("Intent labels", dist(intent_labels, max(labelled, 1)))
    rep.section(
        "Intent labels not in the taxonomy", dist(unknown_intents, max(labelled, 1))
    )
    rep.section("Severity", dist(severities, total))
    rep.section("Language", dist(languages, total))
    rep.section("Status", dist(statuses, total))
    rep.section("Resolution type", dist(resolution_types, total))
    rep.section(
        "Text and quality",
        [
            (
                "Median text length (chars)",
                int(statistics.median(lengths)) if lengths else 0,
            ),
            (
                "p95 text length (chars)",
                sorted(lengths)[int(0.95 * (len(lengths) - 1))] if lengths else 0,
            ),
            ("Empty text", f"{pct(sum(1 for n in lengths if n == 0), total)}%"),
            ("Rows with a resolution", f"{pct(with_resolution, total)}%"),
            ("Duplicates (same customer and text within 10 min)", duplicates),
            ("CSAT responses", len(csat)),
            ("Mean CSAT", round(statistics.mean(csat), 2) if csat else "n/a"),
        ],
    )
    rep.section(
        "PII found in subject/text (counts only)",
        [("Rows with any PII", f"{rows_with_pii} ({pct(rows_with_pii, total)}%)")]
        + [(k, f"{n} rows") for k, n in sorted(pii.items())],
    )

    missing = [f for f in REQUIRED_TICKET_FIELDS if pct(present[f], total) < 95.0]
    rep.check(
        "Rows readable",
        total > 0 and parse_errors == 0,
        f"{total} rows, {parse_errors} unparseable",
    )
    rep.check(
        "12 months of history",
        covered == 12,
        f"{covered}/12 months up to the latest ticket",
    )
    rep.check(
        "Required fields ≥ 95% filled",
        not missing,
        "missing: " + ", ".join(missing)
        if missing
        else ", ".join(REQUIRED_TICKET_FIELDS),
    )
    rep.check(
        "Intent labels map to the taxonomy (≥ 80%)",
        labelled > 0 and pct(mapped, labelled) >= 80.0,
        f"{pct(mapped, labelled)}% of {labelled} labelled rows"
        if labelled
        else "no intent labels: relabel a sample",
    )
    rep.check(
        "Resolutions for retrieval (≥ 70%)",
        pct(with_resolution, total) >= 70.0,
        f"{pct(with_resolution, total)}% of rows have a resolution",
    )
    rep.check(
        "No PII left in the export",
        rows_with_pii == 0,
        f"{rows_with_pii} rows with PII: anonymise before the data leaves the secure environment"
        if rows_with_pii
        else "none detected",
    )
    rep.data = {
        "rows": total,
        "parse_errors": parse_errors,
        "months_covered": covered,
        "peak_to_median": peak_ratio,
        "monthly": dict(sorted(months.items())),
        "completeness_pct": {n: pct(present[n], total) for n in TICKET_FIELDS},
        "channels": dict(channels),
        "categories": dict(categories),
        "intents": dict(intent_labels),
        "unknown_intents": dict(unknown_intents),
        "severity": dict(severities),
        "language": dict(languages),
        "duplicates": duplicates,
        "rows_with_pii": rows_with_pii,
        "pii": dict(pii),
    }
    return rep


# --- docs ---

DOC_SUFFIXES = {".md", ".markdown", ".txt", ".html", ".htm", ".rst"}
FRONT_MATTER = re.compile(r"\A---\n(.*?)\n---\n", re.DOTALL)
MD_LINK = re.compile(r"\]\((?!https?://|mailto:|#)([^)#\s]+)")
HEADING = re.compile(r"^#{1,6} \S", re.MULTILINE)


def front_matter(text: str) -> dict[str, str]:
    m = FRONT_MATTER.match(text)
    if not m:
        return {}
    meta: dict[str, str] = {}
    for line in m.group(1).splitlines():
        if ":" in line:
            key, _, value = line.partition(":")
            meta[key.strip()] = value.strip()
    return meta


def audit_docs(
    folder: Path, as_of: date, org_domains: frozenset[str] = frozenset()
) -> Report:
    rep = Report(f"Documentation audit: {folder.name}")
    files = sorted(
        p for p in folder.rglob("*") if p.is_file() and p.suffix.lower() in DOC_SUFFIXES
    )
    suffixes: Counter[str] = Counter(p.suffix.lower() for p in files)
    visibility: Counter[str] = Counter()
    freshness: Counter[str] = Counter()
    hashes: Counter[str] = Counter()
    titles: Counter[str] = Counter()
    tokens: list[int] = []
    no_headings = broken_links = public_with_pii = docs_with_pii = with_meta = (
        long_docs
    ) = 0

    for path in files:
        text = path.read_text(encoding="utf-8", errors="replace")
        meta = front_matter(text)
        if meta:
            with_meta += 1
        vis = meta.get("visibility", "").lower() or "(not set)"
        visibility[vis] += 1
        titles[meta.get("title", path.stem).lower()] += 1
        hashes[
            hashlib.sha256(norm_text(FRONT_MATTER.sub("", text)).encode()).hexdigest()
        ] += 1
        n_tokens = len(text) // 4
        tokens.append(n_tokens)
        if n_tokens > 20_000:
            long_docs += 1
        if path.suffix.lower() in {".md", ".markdown"} and not HEADING.search(text):
            no_headings += 1
        for target in MD_LINK.findall(text):
            if not (path.parent / target).exists():
                broken_links += 1
        updated = parse_when(meta.get("updated_at", ""))
        if updated is None:
            freshness["unknown"] += 1
        else:
            age = (as_of - updated.date()).days
            freshness[
                "< 6 months"
                if age < 183
                else "6-12 months"
                if age < 366
                else "> 12 months"
            ] += 1
        if pii_kinds(FRONT_MATTER.sub("", text), org_domains):
            docs_with_pii += 1
            if vis == "public":
                public_with_pii += 1

    total = len(files)
    dup_content = sum(n - 1 for n in hashes.values() if n > 1)
    dup_titles = sum(n - 1 for n in titles.values() if n > 1)
    rep.section(
        "Inventory",
        [
            ("Documents", total),
            ("With front matter", f"{with_meta} ({pct(with_meta, total)}%)"),
            ("Total tokens (≈ chars / 4)", sum(tokens)),
            ("Median tokens per doc", int(statistics.median(tokens)) if tokens else 0),
            ("Docs over 20k tokens", long_docs),
        ],
    )
    rep.section("File types", dist(suffixes, total))
    rep.section("Visibility", dist(visibility, total))
    rep.section("Freshness (updated_at)", dist(freshness, total))
    rep.section(
        "Quality",
        [
            ("Exact duplicate content", dup_content),
            ("Duplicate titles", dup_titles),
            ("Markdown docs without headings", no_headings),
            ("Broken relative links", broken_links),
            ("Docs with PII", docs_with_pii),
            ("Public docs with PII", public_with_pii),
        ],
    )

    unknown_vis = visibility["(not set)"]
    rep.check("Documents found", total > 0, f"{total} files")
    rep.check(
        "Visibility set on every doc",
        unknown_vis == 0,
        f"{unknown_vis} docs without visibility",
    )
    rep.check(
        "updated_at on ≥ 90% of docs",
        pct(total - freshness["unknown"], total) >= 90.0,
        f"{pct(total - freshness['unknown'], total)}%",
    )
    rep.check("No duplicate content", dup_content == 0, f"{dup_content} duplicates")
    rep.check(
        "No PII in public docs",
        public_with_pii == 0,
        f"{public_with_pii} public docs with PII",
    )
    rep.check(
        "No broken relative links", broken_links == 0, f"{broken_links} broken links"
    )
    rep.data = {
        "documents": total,
        "tokens": sum(tokens),
        "visibility": dict(visibility),
        "freshness": dict(freshness),
        "duplicates": dup_content,
        "docs_with_pii": docs_with_pii,
        "public_docs_with_pii": public_with_pii,
        "broken_links": broken_links,
    }
    return rep


# --- CLI ---


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="kind", required=True)
    t = sub.add_parser("tickets", help="profile a ticket export (JSONL or CSV)")
    t.add_argument("path", type=Path)
    t.add_argument("--map", action="append", default=[], metavar="canonical=source")
    d = sub.add_parser("docs", help="profile a documentation folder")
    d.add_argument("path", type=Path)
    for p in (t, d):
        p.add_argument("--as-of", type=date.fromisoformat, default=date.today())
        p.add_argument(
            "--org-domain",
            action="append",
            default=[],
            help="the organisation's own email domain; its addresses are not counted as PII",
        )
        p.add_argument("--out", type=Path, help="write the Markdown report here")
        p.add_argument("--json", type=Path, help="write the metrics as JSON here")
    args = parser.parse_args(argv)

    if not args.path.exists():
        print(f"error: {args.path} does not exist", file=sys.stderr)
        return 2
    orgs = frozenset(d.lower() for d in args.org_domain)
    if args.kind == "tickets":
        mapping: dict[str, str] = {}
        for item in args.map:
            canonical, sep, source = item.partition("=")
            if not sep or canonical not in TICKET_FIELDS:
                print(
                    f"error: bad --map {item!r}; fields: {', '.join(TICKET_FIELDS)}",
                    file=sys.stderr,
                )
                return 2
            mapping[canonical] = source
        report = audit_tickets(args.path, mapping, args.as_of, orgs)
    else:
        if not args.path.is_dir():
            print(f"error: {args.path} is not a folder", file=sys.stderr)
            return 2
        report = audit_docs(args.path, args.as_of, orgs)

    text = report.markdown()
    for target in (args.out, args.json):
        if target:
            target.parent.mkdir(parents=True, exist_ok=True)
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    else:
        print(text)
    if args.json:
        args.json.write_text(
            json.dumps(
                {"checks": [c.__dict__ for c in report.checks], **report.data}, indent=2
            ),
            encoding="utf-8",
        )
    return 0 if report.passed else 1


if __name__ == "__main__":
    sys.exit(main())
