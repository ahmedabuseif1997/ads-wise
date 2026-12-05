# Adswise Meta analytics scheduler

This private Cloudflare Worker checks the existing Adswise scheduled refresh endpoint every five minutes. The endpoint enforces the configured review workspace and ad account, the three-hour cooldown, one batch at a time, and seven read-only calls per completed batch.

## Deploy

1. From this directory, run `npx wrangler secret put META_REFRESH_SCHEDULE_SECRET`. Enter the dedicated scheduler secret already configured in Adswise production. The Worker sends it only to the Adswise endpoint.
2. Run `npx wrangler deploy`.
3. In the Worker logs, verify an HTTP 204 while a refresh is cooling down and an HTTP 200 when a refresh is due. Confirm the completed batch in the Adswise request log. GitHub Actions can stay enabled during verification because both triggers use the same server-side lock. Disable the old GitHub schedule after verifying the Worker.

The Worker makes one request per trigger and does not retry. A failed or partial refresh follows the existing Adswise guards. Roll back by disabling the Worker trigger and enabling the GitHub workflow.
