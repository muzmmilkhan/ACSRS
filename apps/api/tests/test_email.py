"""Email channel pieces that need no database (FR-INT-02, LLD §17.3).

Threading, dedup and outbound delivery run against Postgres in
tests/integration/test_email_stack.py.
"""

from __future__ import annotations

import json
import smtplib
import time
from typing import Any

import pytest
from auth_fakes import auth_app
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core import webhooks
from app.core.config import Settings
from app.core.errors import AuthError
from app.main import API_PREFIX
from app.schemas.email import InboundEmailIn
from app.services import email_outbound
from app.services.email_inbound import (
    body_of,
    html_to_text,
    is_auto_reply,
    message_id,
    references,
    strip_quoted,
)
from app.services.email_outbound import OutgoingEmail, SmtpSender, reply_subject

SECRET = "s3cret-for-tests"  # noqa: S105 - test value


def mail(**changes: Any) -> InboundEmailIn:
    base: dict[str, Any] = {
        "recipient": "support@acme.example",
        "message_id": "<m1@client.example>",
        "from": "jane@example.com",
        "text": "Hello",
    }
    return InboundEmailIn.model_validate({**base, **changes})


# ---------------------------------------------------------------- signatures


def signed(body: bytes, *, secret: str = SECRET, at: int | None = None) -> dict[str, str]:
    ts = int(time.time()) if at is None else at
    return {
        webhooks.TIMESTAMP_HEADER: str(ts),
        webhooks.SIGNATURE_HEADER: webhooks.sign(secret, ts, body),
    }


def test_signatures_check_secret_body_and_time() -> None:
    body, now = b'{"a":1}', 1_800_000_000
    h = signed(body, at=now)
    ts, sig = h[webhooks.TIMESTAMP_HEADER], h[webhooks.SIGNATURE_HEADER]
    webhooks.verify([SECRET], ts, sig, body, tolerance_s=300, now=now + 299)
    webhooks.verify(["new", SECRET], ts, sig, body, tolerance_s=300, now=now)  # rotation
    webhooks.verify([SECRET], ts, f"v1=deadbeef, {sig}", body, tolerance_s=300, now=now)
    for args in (
        (["other"], ts, sig, body),
        ([SECRET], ts, sig, body + b" "),
        ([SECRET], ts, sig.replace("v1=", "v0="), body),
        ([SECRET], None, sig, body),
        ([SECRET], "12a", sig, body),
        ([SECRET], ts, None, body),
    ):
        with pytest.raises(AuthError):
            webhooks.verify(*args, tolerance_s=300, now=now)
    for skew in (301, -301):  # replayed later, or from the future
        with pytest.raises(AuthError):
            webhooks.verify([SECRET], ts, sig, body, tolerance_s=300, now=now + skew)


# ---------------------------------------------------------------- parsing


def test_message_ids_and_references_best_first() -> None:
    assert message_id(" <abc@x> ") == "abc@x"
    m = mail(in_reply_to="<p3@x>", references=["<root@x> <p1@x>", "<p2@x>", "<p3@x>"])
    assert references(m) == ["p3@x", "p2@x", "p1@x", "root@x"]
    assert references(mail()) == []


@pytest.mark.parametrize(
    ("headers", "sender", "auto"),
    [
        ({}, "jane@example.com", False),
        ({"Auto-Submitted": "no"}, "jane@example.com", False),
        ({"Auto-Submitted": ""}, "jane@example.com", False),
        ({"Auto-Submitted": "auto-replied"}, "jane@example.com", True),
        ({"precedence": "Bulk"}, "jane@example.com", True),
        ({"X-Autoreply": "yes"}, "jane@example.com", True),
        ({}, "MAILER-DAEMON@mx.example", True),
        ({}, "postmaster@example.com", True),
    ],
)
def test_auto_replies_and_bounces(headers: dict[str, str], sender: str, auto: bool) -> None:
    assert is_auto_reply(mail(headers=headers, **{"from": sender})) is auto


def test_html_becomes_text_without_scripts() -> None:
    html = (
        "<html><head><style>p{}</style></head><body><p>Hi &amp; thanks</p>"
        "<script>alert(1)</script><div>Order&nbsp;#42</div><br>Bye</body></html>"
    )
    assert html_to_text(html) == "Hi & thanks\n\nOrder #42\n\nBye"


@pytest.mark.parametrize(
    ("body", "kept"),
    [
        ("Still broken.\n\nOn Mon, 1 Dec 2026, Support wrote:\n> Try again", "Still broken."),
        ("Thanks\n-----Original Message-----\nFrom: x", "Thanks"),
        ("Yes please\n\n> earlier\n> more\n", "Yes please"),
        ("> only a quote\n> nothing new", "> only a quote\n> nothing new"),  # nothing left: keep
        ("A > B is fine\nreally", "A > B is fine\nreally"),
    ],
)
def test_quoted_history_is_stripped(body: str, kept: str) -> None:
    assert strip_quoted(body) == kept


def test_body_prefers_text_and_is_capped() -> None:
    assert body_of(mail(text=" ", html="<p>From html</p>")) == "From html"
    assert len(body_of(mail(text="x" * 200_000))) == 100_000


def test_payload_validation() -> None:
    for bad in (
        {"from": "not-an-address"},
        {"from": "x,victim@a.example"},  # two recipients in a To header
        {"from": "<x@a.example>"},
        {"message_id": ""},
        {"references": ["<a@b>"] * 101},
        {"text": "a\x00b"},
        {"unknown": 1},
        {"attachments": [{"filename": "a.pdf", "content": "base64..."}]},  # metadata only
    ):
        with pytest.raises(ValidationError):
            mail(**bad)


# ---------------------------------------------------------------- outbound


def test_reply_subjects_keep_one_re_and_one_tag() -> None:
    assert reply_subject("Charged twice", 104) == "Re: Charged twice [#104]"
    assert reply_subject("RE: Fwd: re: Charged twice [#104]", 104) == "Re: Charged twice [#104]"
    assert reply_subject(None, 7) == "Re: Your request [#7]"
    assert (
        reply_subject("Line one\r\nBcc: x@evil.example", 7)
        == "Re: Line one Bcc: x@evil.example [#7]"
    )
    assert len(reply_subject("x" * 1000, 7)) < 220


def outgoing(**changes: Any) -> OutgoingEmail:
    base: dict[str, Any] = {
        "to": "jane@example.com",
        "from_address": "support@acme.example",
        "from_name": "Acme Support",
        "subject": "Re: Hi [#1]",
        "body": "Hello Jane",
        "message_id": "r1@mail.acsrp.invalid",
        "in_reply_to": "m1@client.example",
        "references": ("root@client.example", "m1@client.example"),
        "auto_generated": False,
    }
    return OutgoingEmail(**{**base, **changes})


def test_mime_carries_the_threading_headers() -> None:
    mime = outgoing().to_mime()
    assert mime["Message-ID"] == "<r1@mail.acsrp.invalid>"
    assert mime["In-Reply-To"] == "<m1@client.example>"
    assert mime["References"] == "<root@client.example> <m1@client.example>"
    assert mime["From"] == "Acme Support <support@acme.example>"
    assert mime["Auto-Submitted"] is None
    assert outgoing(auto_generated=True).to_mime()["Auto-Submitted"] == "auto-generated"
    folded = outgoing(subject="a\r\nb", from_name="Acme\nSupport").to_mime()
    assert folded["Subject"] == "a b" and folded["From"] == "Acme Support <support@acme.example>"


def test_webhook_secrets_must_be_real() -> None:
    assert Settings(app_env="test", email_webhook_secret="  ").email_webhook_secret is None  # noqa: S106
    with pytest.raises(ValidationError):
        Settings(app_env="test", email_webhook_secret="short")  # noqa: S106


@pytest.mark.parametrize(
    ("timestamp", "signature"), [("\u00b2", "v1=00"), (None, "v1=\u00e9\u00e9")]
)
def test_odd_signature_headers_are_refused_not_crashed(
    timestamp: str | None, signature: str
) -> None:
    ts = timestamp or str(int(time.time()))
    with pytest.raises(AuthError):
        webhooks.verify([SECRET], ts, signature, BODY, tolerance_s=300)


def test_smtp_sender_uses_starttls_and_login(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[Any] = []

    class FakeSMTP:
        def __init__(self, host: str, port: int, timeout: float) -> None:
            calls.append(("connect", host, port, timeout))

        def quit(self) -> None:
            calls.append(("quit",))
            raise smtplib.SMTPServerDisconnected("gone")  # after acceptance: not an error

        def close(self) -> None:
            calls.append(("close",))

        def starttls(self, context: Any) -> None:
            calls.append(("starttls",))

        def login(self, user: str, password: str) -> None:
            calls.append(("login", user, password))

        def send_message(self, msg: Any) -> None:
            calls.append(("send", msg["To"], msg["Message-ID"]))

    monkeypatch.setattr(email_outbound.smtplib, "SMTP", FakeSMTP)
    settings = Settings(
        app_env="test", email_backend="smtp", smtp_host="smtp.example", smtp_username="u",
        smtp_password="p",  # noqa: S106 - test value
    )  # fmt: skip
    import asyncio

    asyncio.run(email_outbound.sender_from(settings).send(outgoing()))
    assert calls == [
        ("connect", "smtp.example", 587, 10.0),
        ("starttls",),
        ("login", "u", "p"),
        ("send", "jane@example.com", "<r1@mail.acsrp.invalid>"),
        ("quit",),
        ("close",),
    ]
    with pytest.raises(ValueError):
        SmtpSender(Settings(app_env="test", email_backend="smtp"))


# ---------------------------------------------------------------- webhook


def webhook(**settings: Any) -> TestClient:
    a = auth_app(settings=Settings(app_env="test", cell_region="us", **settings))
    a.app.state.db_sessionmaker = object()  # never reached: these requests fail earlier
    return TestClient(a.app)


URL = f"{API_PREFIX}/channels/email/inbound"
BODY = json.dumps(
    {"recipient": "s@a.example", "message_id": "<m@x>", "from": "c@d.example"}
).encode()


def test_webhook_needs_configuration_and_a_valid_signature() -> None:
    with webhook() as c:
        assert c.post(URL, content=BODY, headers=signed(BODY)).status_code == 503
    with webhook(email_webhook_secret=SECRET) as c:
        assert c.post(URL, content=BODY).status_code == 401
        bad = c.post(URL, content=BODY, headers=signed(BODY, secret="wrong"))  # noqa: S106
        assert bad.status_code == 401 and bad.json()["type"].endswith("unauthorized")
        stale = signed(BODY, at=int(time.time()) - 3600)
        assert c.post(URL, content=BODY, headers=stale).status_code == 401
        junk = b'{"recipient": 1}'
        r = c.post(URL, content=junk, headers=signed(junk))
        assert r.status_code == 422 and r.json()["errors"]


def test_webhook_refuses_oversized_bodies() -> None:
    with webhook(email_webhook_secret=SECRET, email_webhook_max_bytes=100) as c:
        big = b"{" + b" " * 200 + b"}"
        assert c.post(URL, content=big, headers=signed(big)).status_code == 413
