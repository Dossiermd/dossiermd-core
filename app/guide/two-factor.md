# Architecture: two-factor proofs and factor changes

- **One factor proof** — `app/services/factors.py`: `check_factor` (read-only, before locks) returns a
  redacted `FactorProof` (one TOTP timestep, or one recovery hash); `consume_factor` spends it once under
  the caller's fresh account lock. In enforce every matched step is a `totp_used_steps` row shared by all
  purposes (sign-in completion, PAT, passkey enrolment/delete, step-up, factor changes, claim grant,
  closure): a reuse is 400 `{"code":"totp_used"}`. Prepare spends no step. `VerifiedReauth.factor_proof`
  carries it; `recheck_reauth(session, user, proof)` is async and spends it at every caller. Passkey begin
  stores the proven step in its ceremony, never the code; completion spends that exact step.
- **Pending setup** — `/auth/2fa/setup` writes only `totp_pending_secret`/`totp_pending_created_at`
  (ten minutes, same KMS wrap and AAD); the enabled factor is never touched. Enforce requires the current
  password. `/auth/2fa/enable` on a disabled account promotes the pending secret (proven by its own code;
  the TTL is rechecked under the lock); on an enabled account it is the explicit "Get new recovery codes"
  reissue (password + current factor/recovery code; codes and generation replaced, secret kept).
  `User.totp_enabled_at` records when it went on, so a rescue removes an authenticator added since the change it undoes; `clear_factor` is the
  one way to turn it off. Setup, disable and the reissue are subject to the new-device hold.
- **Replacement transaction** — in enforce, enable/reissue/disable run `_enforced_factor_replacement`:
  context → account lock, recheck the caller's session, spend the proof, apply, `revoke_user_sessions_locked`
  (one `tv` bump), durable `twofa_enable|twofa_disable|twofa_recovery_reissue` notice + audit, then the
  caller's replacement session in the response (`TwoFAEnableResponse.session`, `TwoFADisableResponse`).
  PATs and passkeys survive. Clients publish that session through the credential-change fence (web
  `browserSession.credentialChange(send, extract)`, Android/iOS `DossierMDRepository.twofaEnable/Disable`)
  before showing codes; the recovery step (`twoFactorRecovery` twins) acknowledges exactly the shown
  generation. Passkey user verification is required in enforce only (it may become both modes).
