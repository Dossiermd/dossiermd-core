---
title: "Authentication, sessions and account recovery"
sidebar_label: "Authentication and sessions"
sidebar_position: 6
description: "How DossierMD creates accounts, checks passwords and second factors, issues and revokes sessions, asks for step-up proof, and lets people recover an account."
---

# Authentication, sessions and account recovery

This page describes how a patient proves who they are to a DossierMD server: account creation,
passwords, second factors, sessions, the extra proof asked for before sensitive actions, and the
two ways back into a locked account. It is written for people reviewing the design. Operators of
the console use a separate system, described in [What an operator can see and do](operator-access.md).

There are two kinds of account, and how much the password matters differs between them
([the encryption model](encryption-model.md)):

- An **OPAQUE account** never sends its password to the server. The password is what unlocks the
  person's copy of their family's keys, so the server cannot screen it or reset it on its own,
  and a reset has to carry the family keys from somewhere else. Every current client signs in
  this way, and under `DM_TNO_MODE=enforce` it is the only kind of account the server creates.
  See [OPAQUE sign-in](#opaque-sign-in).
- A **password-hash account** (the legacy design) sends its password to the server, which keeps an
  Argon2id hash. The password is not part of the key hierarchy: the server decrypts on the
  patient's behalf with keys it holds, a forgotten password can be reset without losing data, and
  the legacy sections below protect access rather than confidentiality at rest. Under
  `DM_TNO_MODE=enforce` the server refuses these routes; `compat` is kept for tests and older data.

## Two session modes

The server runs in one of two session modes, set by `DM_SESSION_MODE`. The mode changes how
sessions work, so the rest of this page says which mode a rule belongs to.

| | `prepare` (the default) | `enforce` |
| --- | --- | --- |
| Access token | Signed JWT, 15 minutes | Signed JWT bound to a server-side session row, 15 minutes |
| Refresh credential | Signed JWT, 30 days | Opaque, rotating, single use; idle 30 days, absolute 90 days |
| Checked on each request | Signature, account version (`tv`), the token's device row and its sign-out epoch | Signature, account version and the live session row |
| Reuse of an old refresh credential | Not detected | Revokes the whole session chain and notifies the person |
| Web browser transport | Not available | Refresh credential in an `HttpOnly` cookie |
| Passkey user verification | Preferred | Required |
| A spent TOTP code | Can be used again inside its window | Refused (`totp_used`) |
| Operator console sign-in | Closed | Open |

`enforce` is the target design ([ADR-0046](/adr/0046-server-side-sessions)). It is a one-way
change: once any opaque session exists, the server refuses to start in `prepare` again. The
settings are in [the configuration reference](../../reference/configuration.md), and the code is
[`app/services/sessions.py`](gh:app/services/sessions.py) (the start-up check is
[`validate_session_startup`](gh:app/services/sessions.py#validate_session_startup)) and
[`app/security/browser_transport.py`](gh:app/security/browser_transport.py).

:::warning
The web client always uses the browser cookie transport (it sends
`X-Session-Transport: browser` on every sign-in and refresh call) and has no fallback. The server
offers that transport only in `enforce` mode. In `prepare` mode it answers with
`503 session_not_enabled`, so nobody can sign in to the web app. `.env.example` and
`docker-compose.yml` both default to `prepare`; an installation that serves the web app must
set `DM_SESSION_MODE=enforce`. The phone apps use the native transport and work in either mode.
:::

## OPAQUE sign-in

Under `DM_TNO_MODE=enforce` the password routes of the legacy design answer `409 opaque_required`:
`/auth/register`, `/auth/login`, password change, password reset and `/auth/recover-account`. Their
replacements are in [`app/api/opaque_auth.py`](gh:app/api/opaque_auth.py): registration (after the
same email code), sign-in, re-authentication, password change, reset and invitation acceptance,
each as a `start` and `finish` pair under `/auth/opaque/`.

- **The protocol.** OPAQUE over P-256 with SHA-256, following RFC 9807, with Argon2id (time cost 2,
  19 MiB, parallelism 1) stretching the OPRF output on the person's device
  ([`app/security/opaque.py`](gh:app/security/opaque.py)). One label in the OPRF finalisation
  departs from the RFC, so the implementation does not interoperate with other OPAQUE libraries.
  The server's OPRF key is derived from the master key inside the key service.
- **What the password unlocks.** The key derived on the device unwraps the login's private key,
  which opens that login's copy of the family keys. The server stores only the OPAQUE record and
  the wrapped keys.
- **Second factors still apply.** An authenticator app or passkey is asked for after the OPAQUE
  step, as for a legacy sign-in.
- **An email change rebuilds the credential.** The OPAQUE record is bound to the email, so the
  device sends a new record for the new address, with the user keys rewrapped and the same key
  pair, alongside the re-authentication proof. It applies only when the change does (after the
  emailed code when verification is on), and any credential change in between voids it.
- **The password rule is length only, checked in the app.** The server never sees the password,
  so the common-password list and the breach check below do not apply.
- **An optional Secret Key.** An account can add a 120-bit Client Secret Key
  (`DM3-…`), mixed into the OPRF input, which the person must enter on a new device. It makes
  guessing the password useless without it.
- **Mobile.** The Android and iOS apps sign in to such an account but cannot create one, change
  its password or email address, manage its second factors or complete the forms that ask for the
  password again; they send the person to the web app. The iOS code for this mode has not been
  compiled.

## Creating an account

Email is verified before an account exists ([ADR-0038](/adr/0038-verify-email-before-signup)).
The rules below describe `POST /auth/register`; an OPAQUE account finishes with the emailed code
at `/auth/opaque/register/finish` instead, and its password never reaches the server.
`POST /auth/register` answers the same `202` whether or not the address already has an account,
so the form cannot be used to find out who is registered. The server then mails a six-digit code
and a link; an address that already has an account is mailed a notice instead. The account is created only when one of them comes back, together with the signup
password, which is checked against the hash stored with the pending signup.

- The code lasts 30 minutes and allows five wrong attempts, counting wrong codes and wrong signup
  passwords together. It is stored as an HMAC keyed from
  `DM_JWT_SECRET`; the link token is stored as a SHA-256 digest
  ([`app/services/email_verification.py`](gh:app/services/email_verification.py)).
- Changing the sign-in address follows the same verify-first rule. The new address takes effect
  only after the new inbox answers. A completed change revokes personal access tokens and ends
  sessions.
- Accepting an invitation as a new account needs its own code or link, mailed to the invited
  address, before the account exists. The invitation link alone does not prove the inbox,
  because the person who sent it held that link too.
- Verification is on by default (`DM_EMAIL_VERIFICATION=true`). A production server refuses to
  start with it on and no mail transport, because nobody could ever receive a code. A self-hoster
  without mail can turn it off, but only with invite-only sign-up (`DM_SIGNUP_MODE=invite`):
  otherwise anyone could claim any address unproven. Signup is then instant for invited people,
  and the "does this address exist" answer comes back with it. An address in
  `DM_SUPERUSER_EMAILS` is promoted only once a code has proved it, whatever this setting says.

When the account is created, the server returns a 24-word recovery phrase once (see
[Account recovery](#account-recovery) below).

## Passwords

This section describes password-hash accounts. OPAQUE accounts are described
[above](#opaque-sign-in).

Passwords are hashed with Argon2id through `argon2-cffi` at its default parameters (64 MiB of
memory, three passes, four lanes), off the event loop so a hash never stalls other requests
([`app/security/passwords.py`](gh:app/security/passwords.py)). Hashes made with older parameters
are upgraded at the next successful password sign-in.

Every new password, at signup, change, reset or recovery, goes through one screening path
([`app/services/password_screening.py`](gh:app/services/password_screening.py),
[ADR-0044](/adr/0044-breached-password-screening)):

- Length must be 12 to 256 characters.
- The password, normalised with NFKC and case folding, must not be in a packaged list of 97,746
  common passwords
  ([`validate_new_password`](gh:app/security/password_policy.py#validate_new_password)). The list is derived from the UK NCSC's published top 100,000, ships as sorted
  SHA-256 digests, and is checked against a manifest of hashes at load, so a damaged or swapped
  file stops the server rather than weakening the check
  ([`app/security/password_policy.py`](gh:app/security/password_policy.py)).
- A password made only of words from the person's own name or the local part of their email
  address (runs of four or more letters or digits), the words "dossier" or "dossiermd", digits,
  spaces and punctuation is refused.
- A self-hosted server can also ask Have I Been Pwned (`DM_PASSWORD_HIBP_ENABLED`, off by
  default). Only the first five hex characters of the password's SHA-1 leave the server, with
  response padding requested, a two-second deadline and a pinned connection
  ([`app/services/password_hibp.py`](gh:app/services/password_hibp.py)). If the service does not
  answer, the password is accepted on the local checks. Hosted deployments refuse this setting.

There is no expiry rule and no composition rule. Long passphrases are the advice shown to people.

## Second factors

A person can add an authenticator app, passkeys, or both.

**Authenticator app (TOTP).** RFC 6238, six digits, a 160-bit secret, one step of clock skew either
side ([`app/security/totp.py`](gh:app/security/totp.py)). The secret is wrapped by the key service
before it is stored, like a family key. Setup writes a pending secret that lasts ten minutes and
becomes active only when a code from it is confirmed. Enabling it returns ten one-time recovery
codes, stored as SHA-256 digests (each code holds 128 random bits). In `enforce` mode each accepted
time step is recorded once ([`consume_totp_step`](gh:app/services/sessions.py#consume_totp_step)), so the same
code cannot be used again for any purpose, and enabling, reissuing codes or disabling the factor
signs out every session and hands the caller a fresh one. In `prepare` mode only the first enable
does that: it signs out every other device, sends the same security notice and returns a fresh
token pair for the caller's own;
reissuing codes and disabling the factor leave sessions running.

**Passkeys (WebAuthn).** A passkey is bound to the relying-party ID in `DM_WEBAUTHN_RP_ID`, so
changing the domain later invalidates every registered passkey. A passkey sign-in replaces the
password; when the authenticator app is on, the server still asks for its code. Adding or removing
a passkey needs the current password, plus the TOTP code when that is on, or an assertion from an
existing passkey on an account whose only factor is a passkey. Both are audited and emailed
([`app/api/passkeys.py`](gh:app/api/passkeys.py), [`app/services/passkeys.py`](gh:app/services/passkeys.py)).

**A passkey as the second factor.** On an account that has a passkey and no authenticator app, a
correct password alone no longer yields a session. `/auth/login` answers with a passkey challenge
instead, and only a successful assertion against that account's own credentials completes the
sign-in. The challenge appears only after a correct password, so it reveals nothing about
accounts that do not exist.

The sequence below shows a password sign-in on such an account, in `enforce` mode with the web
client.

```mermaid
sequenceDiagram
    participant B as Browser
    participant A as API
    participant R as Redis
    participant D as Database
    B->>A: POST /auth/login (email, password)
    A->>R: Admit attempt (network, then account budget)
    A->>D: Load account, verify Argon2id hash
    A-->>B: passkey_required + signed challenge
    B->>A: POST /auth/passkey-factor/begin
    A-->>B: WebAuthn options (this account's credentials)
    B->>A: POST /auth/passkey-factor/complete (assertion)
    A->>D: Verify assertion, create session and refresh credential
    A-->>B: Access token in body, refresh in HttpOnly cookie
```

## Failed attempts and throttling

Authentication admission is one table of policies, [`AUTH_POLICIES`](gh:app/services/ratelimit.py#AUTH_POLICIES)
in [`app/services/ratelimit.py`](gh:app/services/ratelimit.py), backed by Redis.

- Wrong passwords, factor codes and re-authentication failures share one per-account ledger that
  starts at the first failure and lasts 15 minutes. After 5, 10 and 20 failures the next attempt
  must wait 2, 10 and 30 seconds ([`auth_delay_seconds`](gh:app/services/ratelimit.py#auth_delay_seconds)).
  There is no permanent lockout, so an attacker cannot lock the
  owner out by guessing.
- Per-network limits run before any account lookup. A network is an IPv4 /32 or IPv6 /64, turned
  into a keyed HMAC so no raw address is stored in Redis
  ([`network_bucket`](gh:app/services/ratelimit.py#network_bucket)).
- An exhausted budget answers `429` with `Retry-After`. If the security store is unavailable, the
  answer is `503` with `Retry-After: 5`. A missing Redis never becomes a way past the limits:
  a server with `DM_ENVIRONMENT` set to `production` or `staging` refuses to start without one.
- Missing, inactive and demo accounts spend the same Argon2id verification as a real one.

If someone is guessing at an account, its delays would slow the owner as well. The owner can ask
for a sign-in link or code by email (`POST /auth/signin-link/request`). It admits one password
attempt outside that account's failure ledger. It proves the inbox and nothing more: the password,
and any second factor, are still required.

## Sessions, refresh and revocation

An access token lives 15 minutes; a production server refuses to start with a longer configured
lifetime. Each token carries its auth realm (`user` or `admin`), the account's `token_version` as
the `tv` claim, and the device id as the `did` claim ([`create_token`](gh:app/security/tokens.py#create_token)).
Changing or resetting the password, recovering the account, changing the email address, signing
out everywhere, an account rescue and closing the account all bump `token_version`, which
invalidates every token minted before ([`get_current_user`](gh:app/deps.py#get_current_user)).

In `enforce` mode a session is a database row. Each request validates its access token against
that row, so revoking the row ends access at once, without waiting for the token to expire. The
refresh credential is opaque and single use: each refresh issues a successor and consumes the one
presented ([`_rotate_locked`](gh:app/services/sessions.py#_rotate_locked)).

```mermaid
sequenceDiagram
    participant C as Client
    participant A as API
    participant D as Database
    C->>A: POST /auth/refresh (credential N, request id)
    A->>D: Lock session chain and credential N
    alt N is current
        A->>D: Store N+1, mark N consumed (30 s grace)
        A-->>C: New access token + credential N+1
    else N consumed, N+1 unused, same request id or inside 30 s
        A-->>C: The same N+1 again (lost response recovered)
    else N consumed otherwise
        A->>D: Revoke the whole chain, queue a security notice
        A-->>C: 401 revoked
    end
```

The recovery path exists for phones on bad networks. If a refresh succeeds but its answer is
lost, the client retries with the same request id and receives the same successor instead of
being signed out. Concurrent refreshes that arrive within 30 seconds of the first also receive
that successor, up to 32 distinct retries; beyond that the answer is `429`. Any other use of a
consumed credential, such as a different request after the 30 seconds or after the successor has
itself been used, is treated as theft: the chain is revoked and the person is told. A retry with
the original request id after the successor has been used is refused with
`409 refresh_superseded` and revokes nothing.

A password change ends every session and answers with a replacement for the device that made it.
If that answer is lost, the device can fetch the replacement again for 24 hours. It presents the
refresh credential it still holds and the random change id it stored before sending the change;
either one alone is refused. If the change never reached the server, the same request rules it
out for good, so the app can say that the password was not changed. Using the replacement, or
anything that ends it, closes this path
([`_recover_change_locked`](gh:app/services/sessions.py), [ADR-0074](/adr/0074-recover-a-lost-password-change)).
Turning two-factor authentication on or off, getting new recovery codes and binding a new Secret
Key work the same way, but the server never sends recovery codes twice
([ADR-0079](/adr/0079-recover-every-lost-credential-change)).

The two clients carry the refresh credential differently.

- On the web, the refresh credential is an `HttpOnly`, `SameSite=Strict` cookie. In the default
  `DM_BROWSER_COOKIE_MODE=secure` it is named with the `__Host-` prefix and marked `Secure`; the
  `loopback` mode, allowed only in development on loopback origins, drops both
  ([`cookie_names`](gh:app/security/browser_transport.py#cookie_names)). Every request that
  uses it must come from an origin in `DM_BROWSER_USER_ORIGINS` and carry an
  `X-DossierMD-CSRF: 1` header ([`require_browser_origin`](gh:app/security/browser_transport.py#require_browser_origin)). The access token stays in page memory and is never written to
  Web Storage. More detail is in [Browser and HTTP hardening](web-hardening.md).
- On Android and iOS, tokens live in the app's private storage or the Keychain, and can be
  sealed behind a biometric or PIN lock. See [Devices and offline data on phones](devices-and-offline-data.md).

In `prepare` mode [`/auth/refresh`](gh:app/api/auth.py#refresh) checks the account, then
`token_version`, then the device, then expiry, in that order. Every sign-out raises the device's
sign-out epoch, which each token carries, so a token copied before a sign-out stays refused
(`device_revoked`) after the owner signs in again on the same install; access tokens are checked
the same way ([`get_signed_device`](gh:app/deps.py#get_signed_device)). In `enforce` mode it checks the
account, device, account version and session row, then reuse, and expiry comes last there too.
A credential from before a password change is therefore reported as `revoked` even if it
has also expired. That ordering matters on phones: `refresh_expired` means "otherwise valid",
and it is the only refusal on which the apps keep their offline copy for the same person's next
sign-in.

People can end sessions in three ways:

- sign out on one device, which revokes that device's row;
- sign out another device from Settings → Security;
- sign out everywhere, which also signs out the device that asked and bumps `token_version`.

None of these revokes personal access tokens or AI-assistant connections. Those end on a password
change or reset, account recovery, an email change, an account rescue, account closure, or an
explicit "revoke all" ([`revoke_all_for_user`](gh:app/services/api_key.py#revoke_all_for_user)).

## Devices and new-device alerts

Every client sends a device id it minted itself (`X-Device-Id`). The server keeps one
`user_devices` row per login and device, with a label, platform, and when it was last seen
([`app/models/device.py`](gh:app/models/device.py)). A sign-in from an unknown device, from a
device that was signed out, or with no device id at all, emails the account holder and adds a
security notification ([`_finalize_signin`](gh:app/api/auth.py#_finalize_signin)). Absence of the header is
treated as a new device, so dropping it does not avoid the alert. The device that registers the
account is recorded as known without an alert.

For the hour after a new device appears, or after a signed-out device signs in again, that device
cannot change the account's way back in
([`require_settled_device`](gh:app/services/device_hold.py#require_settled_device)). These requests answer
`403 security_hold` with the time left: changing the email address, setting up two-factor
authentication, reissuing its recovery codes or turning it off, adding or removing a passkey,
minting a personal access token, connecting an AI assistant, reissuing a recovery phrase,
changing strict mode or the Secret Key, and signing out another device (or every device), so a
stolen password can't sign the owner out before they answer the alert. Signing out the device
itself is never held. The
session keeps working for everything else. Changing the password is left out on purpose, so an
owner who sees the alert can always respond. A device first seen within an hour of the account's
creation is exempt, which covers the device that created it. A token without a device id (a
`prepare`-mode token minted before the device registry) is not held.

## Step-up for sensitive actions

Some actions ask for the password again even inside a live session. Leaving or erasing a family,
moving out, deleting a person, closing the account, and minting a personal access token all take
the current password, plus the TOTP code when the authenticator app is on, or a passkey assertion
on an account whose only factor is a passkey. Reissuing the recovery phrase takes the current
password, and the passkey assertion on a passkey-only account, but not the TOTP code.

Actions that hand data or authority outside the session need a short-lived receipt instead
([`app/services/recent_auth.py`](gh:app/services/recent_auth.py)). There are two purposes:

- `bulk_egress`: downloading an archive, backup or export;
- `sharing`: anything that hands authority outward: document, report and hub links, intake
  links, invitations, connection codes, connection requests and acceptances, sharing a record with
  a connected family, the automatic family-sharing policy, claim permissions, emergency-access
  grants, report schedules and AI-assistant connections. Revoking any of them needs no receipt.

```mermaid
sequenceDiagram
    participant C as Client
    participant A as API
    participant R as Redis
    C->>A: POST .../members/{id}/report-links
    A-->>C: 428 recent authentication required (purpose sharing)
    C->>A: POST /auth/step-up (password, or passkey assertion)
    A->>R: Store receipt hash (5 minutes, bound to purpose, family, session)
    A-->>C: Step-up token
    C->>A: Retry once with X-Step-Up-Token
    A->>R: Check receipt binding
    A-->>C: 201 link created
```

A receipt lasts five minutes and can be reused within that time, so several shares in a row prompt
once ([`require_recent_auth`](gh:app/services/recent_auth.py#require_recent_auth)). It is bound to its purpose,
family and session, so a download receipt cannot authorise a share. Step-up takes the password or
a passkey assertion, plus the TOTP code when the authenticator app is on
([`step_up`](gh:app/api/auth.py#step_up)). On an account with a passkey and no authenticator app,
the password branch of step-up is refused and the passkey is required. None of these routes exists under the public `/api/v1`, so a
personal access token cannot reach them.

Ordering a full copy of a family's data (an export, a backup or an archive) also tells every
owner of that family, with a notification and an email
([`notify_export_ordered`](gh:app/services/security_alerts.py)). The text is fixed and names
nobody. It lets an owner notice a download they did not expect; it does not stop it.

## Account recovery

There are two routes back into an account, and they prove different things. The two below are the
routes for a password-hash account; an OPAQUE account recovers as described in
[Recovery under OPAQUE](#recovery-under-opaque).

**Password reset by email** proves control of the inbox. The link lasts 30 minutes and is single
use. A successful reset issues no session. In one transaction it signs out every session,
revokes personal access tokens and AI-assistant connections, and removes passkeys. It leaves the
authenticator app in place. In `enforce` mode
the link is also bound to the address it was mailed to, so a link sent before an email change no
longer works after it ([`app/services/password_reset.py`](gh:app/services/password_reset.py)).

On an account protected by a passkey and no authenticator app, the inbox is weaker than the
factor it would replace. There, a reset is held for 72 hours
([`app/services/password_reset_hold.py`](gh:app/services/password_reset_hold.py)). The same hold
applies to an account without an authenticator app after a rescue removed a factor, until a new
password is set. The new
password's hash waits in a separate table and nothing else changes. The owner is emailed, sees a
banner, and can cancel with the current password, an older passkey or the mailed link. A
second reset during the hold restarts the 72 hours, so the password that finally applies always
had the full notice period. When the hold releases, the server rechecks that nothing material
changed before applying it: the password and address are the same, the authenticator app is still
off, and the account is active ([`_still_bound`](gh:app/services/password_reset_hold.py#_still_bound)).
If something did change, the reset is cancelled and the owner is emailed that it was, with what to
do next. The account keeps its current password.

**The recovery phrase** is the 24-word phrase shown when a family is created
([`app/security/recovery.py`](gh:app/security/recovery.py)). It exists first to restore backups
([ADR-0010](/adr/0010-recovery-phrase-for-backups)), and it can also authenticate
[`POST /auth/recover-account`](gh:app/api/auth.py#recover_account) for someone who has lost their password
and access to their inbox. The request carries the owner's email address, the phrase and a new
password, and needs nothing from the inbox. The phrase must unwrap a family's key, the login must
be the one recorded as holding that phrase, the login must still own that family, and the phrase
must never have been shown to someone who was not an owner. Recovery is immediate: there is no
hold like the one on an inbox reset. It sets the new password, signs out every session, revokes
personal access tokens and AI-assistant connections, removes passkeys, cancels a held reset and
leaves the authenticator app in place; a notice goes to the account's address afterwards. Wrong
guesses get uniform answers, spend key-derivation work and are rate limited. The holder is cleared
when an owner leaves, is removed, is demoted or closes the account. A phrase reissued by an owner
names that owner; one reissued by an admin names no one, which turns account recovery off until an
owner reissues. A former owner therefore cannot use an old phrase. Like a reset, recovery issues
no session: the person then signs in with the new password and any second factor.

### Recovery under OPAQUE

Forgetting the password loses the key derived from it, so an OPAQUE reset carries a whole new
credential: a new record, key pair and wrapped keys, and for each family the family keys wrapped to
the new key pair, with a proof that the device held them
([`opaque_reset_finish`](gh:app/api/opaque_auth.py#opaque_reset_finish)). The device can get those keys
from another of the person's signed-in devices, from the family's recovery phrase or from the
72-hour recovery escrow. The server cannot tell which.

- **A reset link** proves the inbox. The new credential is only staged: the current one keeps
  working for 72 hours, the owner is told at once and can cancel. If the login is the only holder
  of a family's key and the reset carries no proof for that family, nothing is staged
  (`409 recovery_key_required`), so an inbox alone never replaces the only copy of a family's key.
  A reset without that proof, by someone who shares the family, leaves them waiting until an owner
  or admin shares the key with them again. The person sharing sees the day of the reset, and is
  asked to check with them first. The phone apps have the same reset screen as the web. They take a
  link by themselves only over a verified `https` address of DossierMD's own servers, never a custom
  scheme that another app could claim; a link from a self-hosted server is pasted on the sign-in
  screen. The token stays in memory, and goes to the server only after its keys have been checked
  ([`resetLinkFromUrl`](gh:android/app/src/main/java/com/dossiermd/ui/ResetPasswordScreen.kt#resetLinkFromUrl)).
- **The recovery phrase** opens the family's standard and private keys, so a person holding it
  can supply them to a reset for that family. An owner who has lost both the password and the
  inbox can also reset with only the phrase (`recovery_phrase` in place of the link, web `/recover`).
  The server checks it once, by opening a recovery wrap of a family this login still owns and is
  the named phrase holder of, and does not keep it; the phrase does reach the server for that
  check. That reset is not held: it applies at once, ends every session and emails the owner.
  The phone apps open this page in the browser.
- **The 72-hour recovery escrow** is a separate service (`recovery-hsm`) that holds a copy of each
  family's standard keys, sealed so only it can open them, never `DK_Private`. A release starts a
  72-hour hold, inside the service, with a notice to the owner, and then re-seals the standard
  keys to the person's new device. Private items and sealed journal text are not recoverable
  this way. Whoever holds the service's seed and the stored escrow can open those keys without
  the wait. The server needs `DM_RECOVERY_HSM_URL`, a token and working email to use it
  ([configuration](../../reference/configuration.md#72-hour-recovery-service)). The web app starts
  it from a reset link (spending that link) and finishes it only on the browser that started it:
  that browser keeps the device key whose public half the hold was opened for, and everything the
  release returns, including a one-hour grant that authorises the reset, is sealed to it. The
  finished reset applies at once: every session ends and passkeys are removed. Until then the
  hold is cancelled by the owner's notice link, by a signed-in cancel in Settings → Security
  (`/me` reports `reset_hold_kind` as `recovery`, or `recovery_ready` once released), and by any
  change of password or sign-in email. Android and iOS do not offer it yet.
  Each escrow copy names the owner's sign-in email at the time it was sealed, and the service
  opens a hold only for that address. A change of sign-in email therefore marks the owner's copies
  out of date (`recovery_escrow_stale` on `/auth/vault-keys`), and a recovery started meanwhile is
  refused before the reset link is spent. The owner's next sign-in or vault unlock, on any client,
  seals each copy again under the new address; Settings → Security says when one is waiting.
- **Strict mode.** An owner can turn on strict mode (`/auth/strict-tno`), which deletes the
  family's escrow copy, cancels a pending escrow hold, switches off report schedules, revokes assistant
  connector grants and clears emergency-access key shares. Strict mode does not remove the
  recovery phrase's wrap.

## Account-takeover defences

A stolen password, a hijacked inbox and a hijacked session are different attacks. The defences
below work together ([ADR-0052](/adr/0052-account-takeover-defences)):

- The mails sent for a new device, an email change or a held reset carry a "this wasn't me"
  rescue link ([`app/services/account_rescue.py`](gh:app/services/account_rescue.py)). Its
  token is 32 random bytes in the URL fragment, so it never reaches a server log or a `Referer`
  header; only its SHA-256 is stored, and it lasts 72 hours. The page acts only when a button is
  pressed, so a mail scanner that opens the link changes nothing.
- A rescue ([`secure_account_locked`](gh:app/services/account_rescue.py#secure_account_locked)) revokes every
  session, personal access token and AI-assistant connection, replaces the password with a random
  one, removes passkeys, the authenticator app and recovery-phrase
  holds set up since the alert, cancels any held reset, restores the previous email address
  when it changed, and ends what the account shared since the alert (links, invitations,
  connection codes and requests, report schedules, claim permissions, emergency grants). People
  added and connections made since are counted for the owner to review, not undone. The server
  then mails a password-reset link to the
  restored address, and that reset keeps the hold rule above. A rescue link sent for a held
  reset only cancels the reset.
- The one-hour device hold and step-up receipts above stop a session on a new device from
  quietly adding its own factor or handing out access.
- The reset hold stops an inbox alone from replacing a passkey-protected account's password
  without notice.
- `GET /me/security-activity` shows the account's own
  sign-ins, factor changes and outward shares, with the network address and client, so an owner can
  see what a takeover touched.

## Limits

These are design limits, stated plainly.

- Whoever controls the inbox can reset the password on an account without a second factor.
  With a passkey and no authenticator app the reset waits 72 hours; with an authenticator app the
  password and code are still needed to sign in.
- A rescue link proves the inbox, not the person. Someone reading the mailbox can use it to
  sign the owner out.
- During a reset hold every registered passkey keeps working, including one an attacker added.
  Such a passkey cannot cancel the hold, and the reset removes all passkeys when it applies.
- Anyone who holds a family's recovery phrase and knows its holder's email address can reset that
  owner's password at once, with no hold; the owner learns of it from the notice mailed afterwards.
  With an authenticator app on, they still need its code to sign in. On an account protected by a
  passkey and no authenticator app, recovery removes the passkey, so the phrase and the address are
  enough to take the account. Keep the phrase as safe as the account itself.
- `prepare` mode is weaker than `enforce`. It has no refresh reuse detection, accepts a TOTP
  code twice inside its window, does not require user verification on passkeys, and does not hold
  tokens minted without a device id.
- The server can always act as the person. For a legacy family the operator holds the keys and
  could bypass any of these checks with shell access. For a zero-standing-key family the operator
  holds no key between requests, but controls the code that receives keys and the escrow service.
  The [threat model](threat-model.md) covers that boundary.
- An OPAQUE password is not screened against common or breached passwords, because the server
  never sees it.
