# Environment variables

The app reads configuration only from environment variables. It does **not** load `.env` automatically. Locally, run `set -a; source .env; set +a` before starting it; on Vercel, set them under **Project → Settings → Environment Variables**.

Never commit real values. `.env` and `.env.*` are ignored by Git and by Vercel uploads; only `.env.example` (placeholders) is tracked.

"On Vercel" shows whether the variable was present in the `spa-ads-agent` **Production** environment on 22 Oct 2026 (names only, values were not read).

## Core

| Variable | Required | Purpose | On Vercel |
|---|---|---|---|
| `DATABASE_URL` | Production | PostgreSQL connection string. If set, PostgreSQL is used instead of SQLite | Yes |
| `DB_PATH` | Local | SQLite file path when `DATABASE_URL` is empty (default `data/adsagent.db`) | No |
| `ADMIN_EMAIL` | First boot | Creates the first administrator | Yes |
| `ADMIN_PASSWORD` | First boot | Password for that administrator (14+ characters) | No |
| `INITIAL_SPA_NAME` | First boot | Name of the first workspace | Yes |
| `SUPER_ADMIN_EMAILS` | Optional | Comma-separated super-admin emails; defaults to `ADMIN_EMAIL` | No |
| `COOKIE_SECURE` | Yes | `true` in production (HTTPS), `false` for local HTTP | Yes |
| `PUBLIC_ORIGIN` | Yes | Public base URL, used for OAuth redirects and links | Yes |
| `ALLOWED_ORIGINS` | Yes | Comma-separated origins allowed to call the API | Yes |
| `ADS_DOMAIN` | Self-hosted | Domain Caddy serves (Docker deployment) | Yes |

## Email (Resend)

| Variable | Purpose | On Vercel |
|---|---|---|
| `RESEND_API_KEY` | Sends registration and password-reset emails | Yes |
| `TRANSACTIONAL_FROM_EMAIL` | From address, e.g. `Adwise <noreply@ads-wise.com>` | Yes |
| `REGISTRATION_INBOX` | Where new registration requests are emailed (default `info@ads-wise.com`) | No (default used) |

## AI models

| Variable | Purpose | On Vercel |
|---|---|---|
| `MINIMAX_API_KEY`, `MINIMAX_BASE_URL`, `MINIMAX_MODEL` | Preferred AI provider | Yes |
| `OPENAI_API_KEY`, `OPENAI_MODEL`, `OPENAI_BASE_URL` | Fallback AI provider | Key and model: yes; base URL: no |
| `AI_BASE_URL`, `AI_API_KEY`, `AI_MODEL` | Generic OpenAI-compatible provider (e.g. BytePlus ModelArk) | No |

If no provider is configured, the UI labels results "Template only (AI not configured)".

## Google Ads

| Variable | Purpose | On Vercel |
|---|---|---|
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | OAuth client for Google Ads | Yes |
| `GOOGLE_TOKEN_ENCRYPTION_KEY` | Fernet key that encrypts all stored OAuth tokens. **Changing it makes existing connections unreadable** | Yes |
| `GOOGLE_ADS_DEVELOPER_TOKEN` | Google Ads API developer token, sent as the `developer-token` header | **No** |

> `GOOGLE_ADS_CUSTOMER_ID` and `GOOGLE_ADS_LOGIN_CUSTOMER_ID` exist on Vercel but are not read anywhere in the current code.
>
> **Needs confirmation:** Google Ads API calls normally require a developer token. Check whether live Google Ads features work in production without `GOOGLE_ADS_DEVELOPER_TOKEN`.

## Google Growth (Business Profile, Search Console, GA4)

| Variable | Purpose | On Vercel |
|---|---|---|
| `GOOGLE_GROWTH_CLIENT_ID`, `GOOGLE_GROWTH_CLIENT_SECRET` | OAuth client from the Google Cloud project approved for these APIs | Yes |

## Meta

| Variable | Purpose | On Vercel |
|---|---|---|
| `META_APP_ID`, `META_APP_SECRET` | Meta app credentials | Yes |
| `META_LOGIN_CONFIG_ID` | Facebook Login for Business configuration | Yes |
| `META_GRAPH_VERSION` | Graph API version, e.g. `v26.0` (latest; released 29 Jul 2026) | Yes |

## Seed (BytePlus ModelArk)

| Variable | Purpose | On Vercel |
|---|---|---|
| `ARK_API_KEY` | Seed API key. Server-side only, never in code or the browser. Powers the Seed performance analyst and the obligatory Seed AI review of live Meta changes | Must be set |
| `ARK_BASE_URL` | `https://ark.ap-southeast.bytepluses.com/api/v3` for a BytePlus ModelArk key | Must be set |
| `ARK_MODEL` | `seed-2-0-pro-260328` (verified callable with the BytePlus key) | Must be set |

## TikTok

| Variable | Purpose | On Vercel |
|---|---|---|
| `TIKTOK_APP_ID`, `TIKTOK_APP_SECRET` | TikTok for Business app credentials | No |
| `TIKTOK_AUTHORIZATION_URL` | Authorization URL copied from the TikTok app portal | No |
| `TIKTOK_API_VERSION` | OAuth token API version; `v2.0` | No |
| `TIKTOK_MARKETING_API_VERSION` | Campaign/read API version; `v1.3` | No |

TikTok is not configured in production yet.

## Stripe billing

See [`stripe-integration-plan.md`](stripe-integration-plan.md). Billing is off until `STRIPE_SECRET_KEY` is set.

| Variable | Purpose | On Vercel |
|---|---|---|
| `STRIPE_SECRET_KEY` | **Restricted** key (`rk_live_…` / `rk_test_…`). Permissions: Customers write, Checkout Sessions write, Customer portal write, Prices + Products read, Subscriptions read, Invoices read, Invoice payments read | Sensitive variable |
| `STRIPE_WEBHOOK_SECRET` | Signing secret (`whsec_…`) of the endpoint `https://ads-wise.com/api/stripe/webhook` | Sensitive variable |
| `STRIPE_PLAN_PREFIX` | Only active recurring Prices whose `lookup_key` starts with this are offered; default `adwise_` | Optional |
| `STRIPE_AUTOMATIC_TAX` | `true` (default) enables Stripe Tax on Checkout. Collects nothing until Tax head office + registration exist | Optional |
| `STRIPE_TRIAL_DAYS` | Free-trial days on new subscriptions; `0` = none | Optional |
| `STRIPE_PORTAL_CONFIGURATION_ID` | Customer Portal configuration (`bpc_…`); blank = account default | Optional |
| `BILLING_ENFORCEMENT` | `true` = owner/manager writes return `402` unless the workspace subscription is `active`/`trialing`. Reads and billing stay open. Default `false` | Optional |
