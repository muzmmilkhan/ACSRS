---
doc_id: integrations
title: Integrations
product: nimbus-home
visibility: public
updated_at: 2026-08-21
---

# Integrations

## Voice assistants

Nimbus works with Google Home and Amazon Alexa on all plans, including Free. Link your account in the assistant's app under **Add service → Nimbus**. Apple Home is not supported yet.

## Webhooks

Pro and higher plans can send webhooks for device events. Webhooks are retried up to **5 times over 24 hours** if your endpoint doesn't return a 2xx status. Each request is signed with an `X-Nimbus-Signature` HMAC-SHA256 header that you should verify.

## Zapier

The Nimbus Zapier app supports triggers for device events and actions to run automations. It requires a Pro plan or higher.

## Unlinking an integration

Remove an integration in **Settings → Integrations**. Unlinking stops new data from being shared; data already sent to the third party is governed by that party's policy.
