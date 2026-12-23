# Architecture: hosted-only features (billing, support, the signup market gate)

Billing and growth, the support desk with its guest contact form, and the signup market policy
are hosted-only: they live in the hosted extension, and the core alone has none of their routes,
tables or flags (see "Architecture: extension points"). The core reaches them only through
extension points:

- **`entitlements()`** (an `EntitlementProvider`: plan refresh, plan-disabled features, AI-queue
  priority, the `UsageOut` plan summary, quota re-stamping). With none loaded every feature is
  allowed, nothing is limited and `UsageOut.billing_enabled` is false. Clients gate every plan,
  referral and gift entry point on `UsageOut.billing_enabled`; with it false, every billing route
  answers 404 (absent in the core alone). Quota (`app/services/quota.py`, the seat and storage
  columns) stays in the core, and quota gates new creates only: a downgrade never deletes.
  `notify_authenticated` is the extension's sign-in hook.
- **`signup_country_refusal`** (`app/extensions.py`): sign-up and the public
  `GET /auth/country-availability?country=` ask it, and it answers None (open) or the sentence to
  show; with no extension every country may sign up. It answers "do we operate in this market at
  all", which is **not** the question a feature flag answers; they are kept apart on purpose, and
  per-feature country gating stays `FeatureFlag.rules.allow/deny.countries` (validated on write
  through the strict `FlagTargetsIn`/`FeatureFlagRulesIn`; **keep the read shapes lenient**, since
  `app/api/admin.py` rebuilds stored rules through `FeatureFlagRules.model_validate`). Country is
  REQUIRED on all three account-creation paths (`RegisterRequest`, `RegisterAndAcceptRequest`,
  `RegisterAndGraduateRequest`) but the gate refuses only `POST /auth/register`. **The refusal is
  451, deliberately not 403** (the mobile clients treat 401/403 as "the server ended this
  session"), and **the check runs BEFORE the duplicate-email lookup**, or a blocked country becomes
  an account-existence oracle. It is a signpost, not a fence: the country is self-declared and the
  product does no IP geolocation. Web pre-fills the picker via `web/src/lib/countryGuess.ts` (never
  `Intl.Locale.maximize()`, which defaults an unknown region to `US`); the one picker is
  `web/src/components/CountryField.tsx`. Core tests: `tests/test_country_availability.py`
  (through a stand-in hook).
