#!/bin/sh
# Runs once, on first start of an empty Postgres volume.
# The app database ($POSTGRES_DB) is created by the image; this adds the Langfuse database.
set -eu

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<-EOSQL
  SELECT 'CREATE DATABASE "${LANGFUSE_DB}"'
  WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = '${LANGFUSE_DB}')\gexec

  -- Extensions used by the app schema (LLD §4.2)
  CREATE EXTENSION IF NOT EXISTS pgcrypto;
  CREATE EXTENSION IF NOT EXISTS citext;
EOSQL
