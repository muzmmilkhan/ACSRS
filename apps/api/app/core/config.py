"""Application settings, read from environment variables (LLD §24).

Secrets come from the cloud secret manager in deployed environments and from
the git-ignored `infra/compose/.env` locally. Nothing here has a real secret
as a default.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app import __version__

Env = Literal["local", "test", "dev", "staging", "prod"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore", frozen=True)

    app_env: Env = "local"
    service_name: str = "api"
    version: str = __version__
    log_level: Literal["debug", "info", "warning", "error"] = "info"
    cell_region: Literal["us", "eu"] = "us"

    # Data stores. Local defaults match infra/compose (see its README); passwords are
    # not defaulted, so a missing secret fails the readiness check instead of using a guess.
    database_url: SecretStr | None = None
    redis_url: SecretStr | None = None
    qdrant_url: str = "http://localhost:6333"
    qdrant_api_key: SecretStr | None = None

    # Readiness probe: per-dependency timeout.
    readiness_timeout_s: float = Field(default=2.0, gt=0, le=10)
    # /readyz is unauthenticated: reuse a result for this long so probes can't flood the stores.
    readiness_cache_s: float = Field(default=2.0, ge=0, le=30)

    # Staff SSO (LLD §16.1): one platform IdP; users are invited per tenant, bound on first login.
    oidc_issuer: str | None = None
    oidc_audience: str | None = None  # the web app's OIDC client id
    # IdP `amr` values of which at least one must be present (e.g. ["mfa"]); empty = not checked.
    oidc_required_amr: list[str] = Field(default_factory=list)

    # API access tokens (RS256). The signing key is a PEM here; KMS signing comes with deploy.
    jwt_issuer: str = "acsrp"
    jwt_audience: str = "acsrp-api"
    jwt_signing_key: SecretStr | None = None
    jwt_signing_key_id: str | None = None
    # The previous public key stays in JWKS during rotation (90 days, LLD §16.1).
    jwt_previous_public_key: str | None = None
    jwt_previous_key_id: str | None = None
    access_token_ttl_s: int = Field(default=900, gt=0, le=3600)
    refresh_token_ttl_s: int = Field(default=7 * 24 * 3600, gt=0)

    # Rate limits per minute (LLD §17.2). API keys carry their own (api_keys.rate_limit_per_min).
    # Client IPs come from the server: set FORWARDED_ALLOW_IPS to the load balancer's range.
    rate_limit_staff_per_min: int = Field(default=600, gt=0)
    rate_limit_auth_ip_per_min: int = Field(default=10, gt=0)  # per auth endpoint
    rate_limit_auth_fail_ip_per_min: int = Field(default=30, gt=0)  # failed authentications
    rate_limit_widget_ip_per_min: int = Field(default=30, gt=0)  # widget messages per IP
    rate_limit_widget_ip_per_day: int = Field(default=300, gt=0)
    rate_limit_widget_session_per_min: int = Field(default=20, gt=0)  # messages per session
    rate_limit_widget_session_create_ip_per_min: int = Field(default=10, gt=0)
    # Per site: caps what one widget can open however many IPs a flood comes from.
    rate_limit_widget_site_sessions_per_min: int = Field(default=600, gt=0)
    rate_limit_widget_ws_ip_per_min: int = Field(default=30, gt=0)  # WebSocket connects

    # Customer chat widget (LLD §16.2, §19).
    widget_session_ttl_s: int = Field(default=7200, gt=0)  # sliding: renewed on use
    ws_heartbeat_s: float = Field(default=25.0, gt=0)
    ws_auth_timeout_s: float = Field(default=5.0, gt=0)  # first message must authenticate
    ws_max_per_session: int = Field(default=3, gt=0)  # open sockets (tabs) per session
    # Each WebSocket holds a pub/sub connection: bound the pool so a flood cannot exhaust Redis.
    redis_max_connections: int = Field(default=500, gt=0)

    # Email channel (FR-INT-02, LLD §17.3). The inbound webhook is signed by the platform's
    # provider adapter; the previous secret is accepted too while a rotation rolls out.
    email_webhook_secret: SecretStr | None = None
    email_webhook_previous_secret: SecretStr | None = None
    email_webhook_tolerance_s: int = Field(default=300, gt=0)  # ±5 min against replays
    email_webhook_max_bytes: int = Field(default=2_000_000, gt=0)
    # Outbound: "log" records metadata only (dev); "smtp" sends (SES, Azure, SendGrid SMTP).
    email_backend: Literal["log", "smtp"] = "log"
    email_message_id_domain: str = "mail.acsrp.invalid"  # right side of our Message-IDs
    smtp_host: str | None = None
    smtp_port: int = Field(default=587, gt=0)
    smtp_username: str | None = None
    smtp_password: SecretStr | None = None
    smtp_starttls: bool = True
    smtp_timeout_s: float = Field(default=10.0, gt=0)

    # Workers (LLD §18). They use DATABASE_URL (a login in graph_role) and REDIS_URL (also
    # the Celery broker). The outbox relay has its own login in outbox_relay, the only role
    # that reads every tenant's outbox rows.
    outbox_relay_database_url: SecretStr | None = None
    outbox_relay_batch: int = Field(default=100, gt=0, le=1000)
    outbox_relay_poll_s: float = Field(default=1.0, gt=0)  # LISTEN/NOTIFY wakes it sooner
    dlq_max_entries: int = Field(default=10_000, gt=0)
    email_sent_ttl_s: int = Field(default=7 * 86_400, gt=0)  # dedup of at-least-once sends

    # Paths to the RFC 7807 problem types.
    error_type_base: str = "https://acsrp.dev/errors/"

    @field_validator("app_env", "log_level", mode="before")
    @classmethod
    def _lowercase(cls, value: object) -> object:
        return value.lower() if isinstance(value, str) else value  # LOG_LEVEL=INFO is common

    @field_validator("email_webhook_secret", "email_webhook_previous_secret", mode="before")
    @classmethod
    def _webhook_secret(cls, value: object) -> object:
        raw = value.get_secret_value() if isinstance(value, SecretStr) else value
        if isinstance(raw, str):
            if not raw.strip():
                return None  # EMAIL_WEBHOOK_SECRET= in a template means "not configured"
            if len(raw.strip()) < 16:
                raise ValueError("webhook secrets need at least 16 characters")
        return value

    @property
    def is_prod(self) -> bool:
        return self.app_env == "prod"


@lru_cache
def get_settings() -> Settings:
    return Settings()
