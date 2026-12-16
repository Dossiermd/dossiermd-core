import Foundation

// The consent a new-account form collects. TWIN: web components/AccountAcceptanceFields.tsx
// (`useAccountAcceptance` + `AccountAcceptanceFields`) ↔ Android ui/AuthScreens.kt (Create account).
//
// The app never sends consent the person did not give: the statements and versions come from the
// live policy (`GET /auth/account-policy`), every box starts unticked, and the request carries the
// versions that were on screen when the boxes were ticked. There are no constants to fall back to.
// No screen collects it yet: Create account is refused up front (`MainViewModel.refuseSignup`), and
// these helpers stay for when the emailed-code sign-up step is built (tracked as an issue).

/// What the sign-up request sends as `acceptance`: nil until the live policy has loaded AND all
/// three statements are ticked. `timezone` is the DEVICE zone (the signer's own calendar day),
/// as on web (`deviceTimeZone()`).
func accountAcceptance(
    _ policy: AccountPolicyOut?,
    ageConfirmed: Bool,
    termsAccepted: Bool,
    healthDataConsent: Bool,
    timezone: String = TimeZone.current.identifier
) -> AccountAcceptanceRequest? {
    guard let policy, ageConfirmed, termsAccepted, healthDataConsent else { return nil }
    return AccountAcceptanceRequest(
        age_confirmed: true,
        health_consent_version: policy.health_consent_version,
        health_data_consent: true,
        privacy_version: policy.privacy_version,
        terms_accepted: true,
        terms_version: policy.terms_version,
        timezone: timezone
    )
}

/// DossierMD's refusal of an acceptance given against a policy that has since been replaced
/// (`detail.code == "account_policy_changed"`): the form reloads the policy and starts unticked.
func isAccountPolicyChanged(_ error: Error) -> Bool {
    (error as? ApiError)?.structuredDetail?["code"] as? String == "account_policy_changed"
}
