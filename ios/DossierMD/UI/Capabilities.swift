import Foundation

// Port of android ui/Capabilities.kt.

/// Seat-derived unit capabilities — "is this effectively a one-person unit?".
///
/// Drives the solo declutter: a unit whose plan allows only 1 tracked person / 1 login
/// (and which actually holds no more — downgrade never deletes, so a family that shrank
/// its plan keeps every surface while extra people/logins exist) hides the surfaces that
/// only make sense with more: the People list/tree ("My profile" instead), add-person
/// CTAs, and login-invite affordances. Data-aware on purpose: gate on capability AND
/// current contents, never hide existing people. Usage rides the session
/// (`Session.usage`, loaded resiliently in loadSession) — when it failed to load
/// (offline, viewer) both predicates return false, so an error never hides a surface.
///
/// Cross-platform twin: web/src/lib/capabilities.ts ↔ Android ui/Capabilities.kt — keep
/// the predicates identical.

/// Only 1 tracked person allowed AND present — People management is meaningless.
func soloMembers(_ u: UsageOut?) -> Bool {
    guard let u else { return false }
    return u.member_seats == 1 && u.members_used <= 1
}

/// Only 1 login allowed AND present — invite/give-login-access affordances are dead ends.
func soloUsers(_ u: UsageOut?) -> Bool {
    guard let u else { return false }
    return u.user_seats == 1 && u.users_used <= 1
}
