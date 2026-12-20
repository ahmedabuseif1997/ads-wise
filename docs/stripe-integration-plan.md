# Stripe integration plan — Lia97 / Adwise

Status: **Adwise SaaS billing implemented** (`app/billing.py`, `tests/test_billing.py`, Billing panel in
Controls & Team). Invoicing, Payment Links and live Tax setup are Dashboard work, not code (sections 3–4).

Source: Stripe plugin `stripe@anthropic-plugin-directory` v0.17.4, skill `stripe-best-practices`
(the `stripe_implementation_planner` MCP tool was not loadable; the CLI route `stripe tools plan` was tried
with the sandbox key and the endpoint answered "Unrecognized request URL" — not enabled for this account).

Pinned versions (from the skill): API `2026-12-16.endive`, `stripe` Python SDK `17.2.0`.

## 1. Business → Stripe product mapping

| Lia97 line of business | Charging pattern | Stripe surface |
| --- | --- | --- |
| Adwise SaaS (this repo), per workspace | Flat monthly/annual plan | **Billing** subscriptions via **Checkout Sessions** (`mode=subscription`) + **Customer Portal** |
| Hosting / data infrastructure | Recurring | **Billing** subscriptions |
| Web design, HR consultancy, social media retainers | Quote → deposit → milestones; monthly retainer | **Invoicing** (one-off invoices, `collection_method=send_invoice`); retainers as subscriptions with `send_invoice` |
| E-commerce / trading one-off sales | One-time | **Checkout Sessions** (`mode=payment`) or **Payment Links** (no code) |
| AI usage (credits, tokens) — only if introduced | Usage-based | **Metronome** (not Billing Meters) |
| All of the above | VAT | **Stripe Tax** (`automatic_tax`) |

Catalog rules: one Product per plan/tier (Starter, Pro, …); multiple Prices on a Product only for
billing variants (monthly vs annual, currency). No deprecated `plan` objects.

## 2. Adwise SaaS billing — architecture (FastAPI, `app/main.py`)

Billing owner = **tenant (workspace)**. One Stripe Customer per tenant.

### Tables (both SQLite and Postgres paths)
- `billing_customers(tenant_id PK, stripe_customer_id UNIQUE, livemode, created_at)`
- `billing_subscriptions(stripe_subscription_id PK, tenant_id, stripe_customer_id, status, price_id, lookup_key,
  product_id, product_name, current_period_end, cancel_at_period_end, livemode, updated_at)`
- `stripe_webhook_events(event_id PK, type, livemode, status, attempts, error, received_at, processed_at)` —
  idempotency; `failed` rows are reprocessed on Stripe's retry.

### Endpoints
| Method / path | Auth | Purpose |
| --- | --- | --- |
| `POST /api/workspaces/{tenant_id}/billing/checkout` | owner of tenant | Create/reuse Customer, create subscription Checkout Session, return `url` |
| `POST /api/workspaces/{tenant_id}/billing/portal` | owner of tenant | Customer Portal session, return `url` |
| `GET /api/workspaces/{tenant_id}/billing` | member | Current plan/status from local DB |
| `GET /api/billing/plans` | signed in | Catalog: active recurring Prices whose `lookup_key` starts with `STRIPE_PLAN_PREFIX` (5-min cache) |
| `POST /api/stripe/webhook` | Stripe signature | Event handler (raw body, `construct_event`) |

### Checkout Session parameters
- `mode="subscription"`, `line_items=[{price, quantity: 1}]`, `customer=<tenant's customer>`.
- `automatic_tax={"enabled": True}`, `customer_update={"address": "auto", "name": "auto"}`,
  `tax_id_collection={"enabled": True}` (B2B TRN capture).
- `integration_identifier="adwise-saas-<8 random letters>"` (API ≥ 2026-03-25).
- `success_url=<PUBLIC_ORIGIN>/app?billing=success&session_id={CHECKOUT_SESSION_ID}`, `cancel_url=<PUBLIC_ORIGIN>/app?billing=cancel`.
- **Never** pass `payment_method_types` — dynamic payment methods, configured in Dashboard.
- Success page only shows status; it grants nothing.

### Webhook events (subscribe only to these)
Fulfilment / lifecycle:
`checkout.session.completed`, `checkout.session.async_payment_succeeded`,
`checkout.session.async_payment_failed`, `customer.subscription.created`,
`customer.subscription.updated`, `customer.subscription.deleted`, `customer.subscription.paused`,
`customer.subscription.resumed`, `invoice.paid`, `invoice.payment_failed`.
(`customer.updated` not subscribed: no Customer fields are stored locally.)
Risk: `charge.dispute.created`, `charge.refunded`, `radar.early_fraud_warning.created`.

Rules: verify signature first; dedupe on `event.id`; fulfil only when `payment_status != "unpaid"`;
resolve tenant via Stripe object graph (session/invoice → subscription → customer →
`billing_customers`), metadata only as fallback; re-fetch the Subscription from the API before
writing state (events can arrive out of order); return 2xx fast.

Entitlement: paid when subscription `status in {"active", "trialing"}`. With `BILLING_ENFORCEMENT=true`,
owner/manager writes return `402` otherwise (reads and billing endpoints stay open). Default off so existing
workspaces are not locked out before plans exist. Risk events write `billing.<event>` audit rows.

### SDK usage
```python
client = stripe.StripeClient(STRIPE_SECRET_KEY, stripe_version="2026-12-16.endive")
client.v1.checkout.sessions.create(params={...})
```
No module-level `stripe.api_key`.

## 3. Invoicing (agency/consulting services)
- Create Customer → Invoice (`collection_method="send_invoice"`, `days_until_due`) → Invoice Items
  → finalize → send. Hosted invoice page handles payment.
- `automatic_tax={"enabled": True}`; customer must have a saved address (and TRN for B2B).
- Deposits: separate invoice for the deposit amount; balance invoice at delivery.
- Webhooks: `invoice.paid`, `invoice.payment_failed`, `invoice.overdue` (if used for chasing).
- Can be run from the Dashboard on day one with zero code; API automation later.

## 4. Stripe Tax (UAE VAT)
Order of operations (Dashboard → Tax):
1. **Head office address** (Ajman Free Zone address) → Tax Settings `status` becomes `active`.
2. **Registration**: add a UAE VAT registration with the TRN **only if** Lia97 is registered with the
   FTA. Adding it in Stripe records an existing registration; it does not register with the FTA.
   Without an active registration, `automatic_tax` silently collects **0**.
3. **Product tax codes**: pick from the Tax Codes API / tax code guide (SaaS, web hosting,
   consulting each differ). Do not guess `txcd_` values.
4. **Tax behavior** on every Price: `inclusive` or `exclusive` — business decision (open item).
5. Enable `automatic_tax` on Checkout, Subscriptions, Invoices, Payment Links.
6. Verify in a sandbox with a Tax Calculation for an AE address; `taxability_reason` must not be
   `not_collecting`.
7. Threshold monitoring (Dashboard → Tax → Locations → Needs attention) for foreign obligations
   (e.g. EU/GCC customers); decide registrations with a tax advisor.

Requires confirmation: UAE coverage in Stripe Tax's supported-countries list, and whether Free Zone
status changes VAT treatment for any Lia97 service — confirm with the tax advisor.

## 5. Keys and security
- Use a **restricted key** (`rk_…`), not `sk_…`. Write permissions: Customers, Checkout Sessions,
  Customer Portal, Invoices, Invoice Items, Subscriptions (read+write), Prices/Products (read),
  Tax Calculations (sandbox verification only).
- Separate keys per environment: local sandbox, CI sandbox, production live.
- Storage: Vercel **sensitive** environment variables (write-only). Never in Git, `.env` committed
  files, logs or error messages.
- Env vars: see `docs/environment.md` → Stripe billing. Catalog uses Price `lookup_key`s (e.g.
  `adwise_starter_monthly`), so plans change in the Dashboard without a deploy.
- Pre-commit / CI secret scan for `[sr]k_(live|test)_`.
- If Stripe.js is ever loaded: CSP `script-src`, `frame-src`, `connect-src` include `https://*.stripe.com`.
  Hosted Checkout (redirect) does not need Stripe.js.
- Dashboard: passkeys / authenticator 2FA, not SMS.

## 6. Testing
- Develop in a dedicated **Stripe sandbox** (not shared test mode).
- `stripe listen --forward-to localhost:8000/api/stripe/webhook` for local events;
  `stripe trigger checkout.session.completed` etc.
- Pytest: signature-rejection test, idempotent replay test, tenant authorization tests on
  checkout/portal endpoints, entitlement transitions per subscription status (Stripe calls mocked).

## 7. Go-live checklist
- Live restricted key + live webhook endpoint `https://ads-wise.com/api/stripe/webhook` with its own secret.
- Live Tax Settings + live registrations (sandbox ones do not carry over).
- Customer Portal configured in live mode (allowed plan switches, cancellation policy).
- Payment methods enabled in Dashboard; statement descriptor; branding; receipts.
- Terms/refund policy pages linked from Checkout.
- Run Stripe's go-live checklist: https://docs.stripe.com/get-started/checklist/go-live.md

## 8. Sandbox verification (2026-12-20)
- Real sandbox: Checkout Session (`automatic_tax` on and off, `integration_identifier`, tax ID collection) and
  Customer Portal session created successfully through the app endpoints; test objects archived/deleted after.
- Sandbox Tax Settings `status` = `pending` (no head office), no registrations → **tax collected = 0** until
  section 4 steps 1–2 are done.

## 9. Activation steps (Dashboard)
1. Products → one Product per plan; Prices monthly/annual with lookup keys `adwise_<plan>_<interval>`,
   `tax_behavior` set, product tax code chosen from the Tax Codes list.
2. Tax → Settings: head office; Locations: UAE registration (TRN) if FTA-registered.
3. Settings → Billing → Customer portal: allow plan switch between `adwise_` prices, cancellation policy.
4. Developers → Webhooks: endpoint `https://ads-wise.com/api/stripe/webhook`, events from section 2.
5. Vercel sensitive env vars: `STRIPE_SECRET_KEY` (restricted), `STRIPE_WEBHOOK_SECRET`. Redeploy.
6. Repeat 1–5 in live mode with live keys; consider `BILLING_ENFORCEMENT=true` once all workspaces are on a plan.

## 10. Open decisions
1. lia97.com (separate codebase) — not in scope of this repo.
2. Adwise plans: names, monthly/annual amounts, currency (AED/USD), free trial length.
3. Tax behavior: prices shown inclusive or exclusive of VAT.
4. FTA VAT registration status (TRN) of the Lia97 entity.
5. Stripe account status: activated live account for the UAE entity, or sandbox only so far.
