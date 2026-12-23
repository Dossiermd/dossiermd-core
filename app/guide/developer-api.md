# Architecture: public developer API

`app/api/developer.py` manages session-authenticated personal access tokens;
`app/services/api_key.py` is the sole mint service for the PAT-only `/api/v1` data plane.
Creation checks family access, locks the caller, and re-checks the current password
and, when two-factor is on, an authenticator or recovery code before mint/commit.
Recovery-code consumption and token creation share that commit. New re-check
refusals use 400 or the shared reauthentication throttle's 429. Tokens deliberately
survive Sign out everywhere; password change, password reset, account recovery, both
email-change paths and account closure revoke them. Web DeveloperPage and native ApiKeysScreen
offer the same bounded create flow, without an idempotency key, clearing credentials
when the request settles.
