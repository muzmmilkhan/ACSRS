---
doc_id: api-errors
title: Nimbus API Errors and Limits
product: nimbus-api
visibility: public
updated_at: 2026-11-10
---

# Nimbus API Errors and Limits

## Authentication errors

- **401 Unauthorized:** the API key is missing, invalid or revoked. Send it in the `Authorization: Bearer <key>` header.
- **403 Forbidden:** the key is valid but lacks the scope for this endpoint, or your plan doesn't include API access (the Free plan has none).

## Rate limits

Limits are per API key: **100 requests/minute** on Pro and **1,000 requests/minute** on Business. Exceeding the limit returns **429 Too Many Requests** with a `Retry-After` header (seconds). Use exponential backoff; repeated violations for over an hour can suspend the key for 15 minutes.

## Upload size limits

Single requests are limited to **10 MB**. Larger files return **413 Payload Too Large**. Use the multipart upload endpoint (`/v2/uploads/multipart`) for files up to 5 GB, in parts of 5–100 MB.

## Server errors

- **500 Internal Server Error:** retry once; if it persists, contact support with the `X-Request-Id` response header.
- **503 Service Unavailable:** temporary overload or maintenance. Retry with backoff and check the status page.

## API versions

The current version is **v2**. API v1 is deprecated and will stop working on **2027-06-30**. Migration notes are in the v2 changelog.
