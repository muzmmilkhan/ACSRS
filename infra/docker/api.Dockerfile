# API image (LLD §25.1). Build from the repo root:
#   docker build -f infra/docker/api.Dockerfile -t acsrp-api:dev .
FROM python:3.13-slim AS build
WORKDIR /app
RUN pip install --no-cache-dir uv
COPY apps/api/pyproject.toml apps/api/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY apps/api/alembic.ini ./
COPY apps/api/app ./app

FROM python:3.13-slim
RUN useradd -u 10001 -m appuser
WORKDIR /app
COPY --from=build /app /app
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1 APP_ENV=prod WEB_CONCURRENCY=4
USER 10001
EXPOSE 8000
HEALTHCHECK --start-period=10s CMD python -c "import urllib.request;urllib.request.urlopen('http://localhost:8000/healthz')"
CMD ["gunicorn","app.main:app","-k","uvicorn_worker.UvicornWorker","-b","0.0.0.0:8000"]
