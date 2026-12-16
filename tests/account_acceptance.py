"""Explicit acceptance supplied by synthetic adult accounts in domain tests.

Signup validation tests construct their own bodies so this helper cannot hide a
missing or invalid confirmation on a real account-creation path. The versions are
read from the live policy, so a policy bump (which app/CLAUDE.md requires whenever
the wording changes) doesn't break every domain test that merely needs an account.
"""

from app.services.account_acceptance import current_account_policy


def valid_acceptance() -> dict[str, bool | str]:
    policy = current_account_policy()
    return {
        "age_confirmed": True,
        "terms_accepted": True,
        "health_data_consent": True,
        "terms_version": policy.terms_version,
        "privacy_version": policy.privacy_version,
        "health_consent_version": policy.health_consent_version,
    }
