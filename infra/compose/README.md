# Local infrastructure stack

Docker Compose stack for local development (LLD §25.2, tracker P0-08).

| Service | Port (localhost) | Profile | Purpose |
|---|---|---|---|
| postgres | 5432 | core | App database `acsrp` + `langfuse` database |
| redis | 6379 | core | Cache, short-term memory, queues, rate limits (LLD §5) |
| qdrant | 6333 (HTTP), 6334 (gRPC) | core | Vector DB (LLD §6) |
| otel-collector | 4317 (gRPC), 4318 (HTTP) | core | OTLP traces/metrics/logs → debug output |
| langfuse-web | 3001 | observability | LLM tracing UI |
| langfuse-worker, clickhouse, minio (+ minio-init), langfuse-redis | 9090/9091 (MinIO) | observability | Langfuse v3 backends |

## Usage

```bash
cd infra/compose
cp .env.example .env              # then edit secrets (see below)

docker compose up -d                              # core stack
docker compose --profile observability up -d      # core + Langfuse
docker compose ps                                 # all services should be "healthy"/"running"
docker compose logs -f otel-collector             # see incoming telemetry
docker compose down                               # stop (keeps data)
docker compose down -v                            # stop and delete all data volumes
```

For Langfuse, generate real values in `.env` before the first start:

```bash
openssl rand -hex 32      # LANGFUSE_ENCRYPTION_KEY
openssl rand -base64 32   # LANGFUSE_NEXTAUTH_SECRET and LANGFUSE_SALT
```

Langfuse UI: http://localhost:3001. Log in with `LANGFUSE_ADMIN_EMAIL` / `LANGFUSE_ADMIN_PASSWORD`. The `acsrp` project and its API keys (`LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY`) are created on first start.

## Connection strings for the app

Use the host ports from your `.env`. If something on your machine already uses a port (for example a local Postgres on 5432), change it there (`POSTGRES_PORT=5433`) and use that port below.

```
DATABASE_URL=postgresql+asyncpg://acsrp:<POSTGRES_PASSWORD>@localhost:5432/acsrp
REDIS_URL=redis://:<REDIS_PASSWORD>@localhost:6379/0
QDRANT_URL=http://localhost:6333          # header: api-key: <QDRANT_API_KEY>
OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4317
LANGFUSE_HOST=http://localhost:3001
```

### App database login (row-level security)

The compose user (`POSTGRES_USER`) is a superuser and bypasses row-level security, so use it only for migrations. After `uv run alembic upgrade head` (from `apps/api`, with `DATABASE_URL` set to the compose user), create a login for the API in `app_role` once:

```bash
docker compose exec postgres psql -U acsrp -d acsrp \
  -c "CREATE ROLE acsrp_app LOGIN PASSWORD '<choose-one>' IN ROLE app_role"
```

Then run the API with:

```
MIGRATION_DATABASE_URL=postgresql+asyncpg://acsrp:<POSTGRES_PASSWORD>@localhost:5432/acsrp
DATABASE_URL=postgresql+asyncpg://acsrp_app:<password>@localhost:5432/acsrp
```

### First tenant and admin

Staff accounts are invite-only. After the migrations, create a tenant and invite its first admin (from `apps/api`, with `DATABASE_URL` set to the compose user):

```bash
uv run python -m app.cli bootstrap --tenant-name "Local Dev" --admin-email you@example.com
```

The first login with that (verified) email at the IdP binds the account. Running the command again reports the existing tenant.

## Notes

- Ports bind to `127.0.0.1` only. Credentials in `.env.example` are for local use only.
- The Postgres init script runs only on an empty volume. After changing `LANGFUSE_DB`, run `docker compose down -v` first.
- Image versions are pinned in `docker-compose.yml` and can be overridden in `.env`. Check for newer tags when you upgrade. `minio/minio` is no longer on Docker Hub, so MinIO uses `cgr.dev/chainguard/minio`, pinned by digest. That image has no shell, so the one-shot `minio-init` container creates the `langfuse` bucket and fixes volume ownership, and MinIO has no health check. To upgrade, `docker pull cgr.dev/chainguard/minio:latest` and update the digest.
- App services (api, worker, web, mcp-*) are added here as they are built (P1-01 onwards).
