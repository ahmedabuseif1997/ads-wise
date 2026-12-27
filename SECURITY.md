# Security and honest capability boundary

## MVP implemented controls

- Passwords stored as salted `scrypt` hashes. No default password or secrets shipped.
- Session token is random, stored as a SHA-256 hash, 7-day lifetime, HttpOnly SameSite=Lax; HTTPS deployment uses Secure cookies.
- CSRF header is required for all authenticated mutations; configured Origin checking; restrictive CSP/anti-frame headers.
- Login attempts throttled to 8 failures per IP in a rolling 15-minute window. The counter is held in app memory, so it is not shared between server instances and resets on restart.
- Password reset uses a single-use emailed link that expires after 30 minutes, is stored only as a hash, and signs the user out of every session.
- Each workspace read/write checks membership. Managers can create and submit drafts and Meta change requests; approvals, publishing, integrations and settings require the owner role. Workspace queries are scoped by workspace ID in application code. Super Admins have owner access to every workspace.
- Provider resources are exclusively bound at database level: one Google/Meta/TikTok ad account, GA4 property, Search Console site, or Business Profile account cannot be attached to two workspaces. Reauthorization clears stale snapshots without releasing the existing binding until replacement or explicit disconnect.
- All monetary values stored as integer fils, accepted to two AED decimal places. The workspace budget cap is checked when a campaign is approved. **Known gap:** the check is atomic on SQLite only. On PostgreSQL (production) the transaction takes no lock, so two approvals at the same moment could together exceed the cap.
- AI model credentials only read from server environment. AI responses never trigger ad publishing.
- Google Search campaigns are published only from an owner-approved draft and are created paused. The owner can then enable a Google campaign from Adswise, which can spend real money; that step has no Seed validation and no second budget-cap check.
- Meta launches and live Meta changes can spend real money only after Seed validation passes 100% (rule checks plus the Seed AI review) **and** the workspace owner approves the request; every step is audited.
- The emergency stop blocks planning, approvals, Google publishing and enabling, live Meta changes and organic social actions, and pauses every Meta campaign Adswise launched for that workspace. It does not pause running Google campaigns or Meta campaigns created outside Adswise.
- Meta tokens are encrypted at rest, verified with `debug_token`, sent with `appsecret_proof`, and never returned to the browser. Meta assets (ad account, Page, Instagram account, Pixel) are verified live and bound to one workspace only. Meta rate limits trigger a shared, database-backed cool-down with no automatic retries.
- Google, Meta and TikTok OAuth use a random, expiring, single-use `state` value stored as a hash.
- Organic social actions (Facebook, Instagram, WhatsApp) run only in workspaces listed in `META_SOCIAL_TEST_WORKSPACES`. Owners can switch on lead import and one exact-match comment reply there; those then run without approval of each action. Imported lead details are encrypted at rest; message and comment text is not encrypted by the app.

## BEFORE a public, multi-customer launch

1. Add 2FA, signed-in password changes, session management and secure administrator onboarding. (Emailed password reset, invitations, owner/manager roles and member removal already exist.)
2. Move rate limiting to the reverse proxy or a dedicated distributed limiter; add security events and brute-force monitoring.
3. Add PKCE to provider OAuth and maintain a provider capability/version matrix. Do not confuse organic Page access with paid Ads permissions.
4. Lock the workspace row during campaign approval on PostgreSQL to close the budget-cap gap above, and extend validation and budget-cap checks to enabling Google campaigns.
5. Add database-level row-level security (RLS). Production already uses PostgreSQL, but workspace isolation is enforced only in application code. SQLite is for local development and small self-hosted trials.
6. Define data retention, consent and regulatory review for the message, comment and lead data already stored. Heatmap events older than 90 days are deleted when new events arrive; messages, comments and leads have no age-based deletion. In the website tag, Meta and TikTok pixels load unless the site sets `adwiseTrackingConsent` to `false`; heatmaps require opt-in.
7. Add security logging, intrusion detection, SLO monitoring, backup verification, restore drill, dependency alerts, vulnerability scans, pen-test, and incident procedures.
8. Do not describe internally approved drafts as live provider campaigns. Publishing requires Google/Meta API credentials, a connected ad account and the provider's permission reviews.

## Explicitly out of scope in this build

- Publishing to TikTok: accounts can be connected and reported on, but campaigns stay as drafts.
- Autonomous ad spend: the AI plans, drafts and reviews, but a workspace owner must approve or enable anything that spends.
- CRM booking and sales conversion sync.
- Video and image generation.
