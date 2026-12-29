"""The text of every queued security email, by kind.

Fixed text: no person, no family name and no health data. ``RESCUE`` kinds carry a "this wasn't
me" link, which ``email_outbox`` makes at the moment of sending.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

Mail = tuple[str, str]

EXPORT_ORDERED = "export_ordered"


def _reset_dropped(why: str) -> Mail:
    return (
        "A waiting password reset on your DossierMD account was cancelled",
        "A password reset that was waiting on your DossierMD account has been "
        f"cancelled instead of applied: {why}. The reset changed nothing about your "
        "account, and your current password keeps working.\n\n"
        "If you still need to reset your password, request a new reset link. If you "
        "did not ask for a reset, review Settings → Security.",
    )


FIXED: dict[str, Mail] = {
    "twofa_failed": (
        "Two-factor sign-in attempts to DossierMD",
        "Someone entered your password or used a passkey, then entered wrong two-factor codes. "
        "That sign-in challenge has been blocked. If this was you, sign in again. "
        "If not, change your password and review your signed-in devices "
        "in Settings → Security.",
    ),
    "passkey_added": (
        "Passkey added to DossierMD",
        "A passkey was added to your account. If this was you, no action is needed. "
        "If not, change your password and review your passkeys in Settings → Security.",
    ),
    "passkey_removed": (
        "Passkey removed from DossierMD",
        "A passkey was removed from your account. If this was you, no action is needed. "
        "If not, change your password and review your passkeys in Settings → Security.",
    ),
    "api_token_created": (
        "API token added to DossierMD",
        "An API token was added to your account. If this was you, no action is needed. "
        "If not, revoke it in Settings → Advanced → Developer on web or "
        "Settings → Advanced → API keys on Android and iOS, change your password, "
        "and review your signed-in devices in Settings → Security.",
    ),
    "login_failures": (
        "Repeated sign-in attempts to DossierMD",
        "Someone tried to sign in to your account several times with the wrong password. "
        "If this was you, no action is needed. If not, change your password "
        "and review your signed-in devices in Settings → Security.",
    ),
    "sensitive_on_new_device": (
        "A security change was refused on DossierMD",
        "A security change to your account was tried from a new device and refused. "
        "If this was you, try again later. If not, change your password "
        "and review your signed-in devices in Settings → Security.",
    ),
    "session_reuse": (
        "A DossierMD session was signed out",
        "We signed out this session because its sign-in credential was used again. "
        "Sign in again and review Settings → Security if this wasn't you.",
    ),
    "twofa_enable": (
        "Two-factor authentication turned on",
        "Two-factor authentication was turned on for your DossierMD account. If this "
        "wasn't you, change your password and review your signed-in devices.",
    ),
    "twofa_disable": (
        "Two-factor authentication turned off",
        "Two-factor authentication was turned off for your DossierMD account. If this "
        "wasn't you, change your password and review your signed-in devices.",
    ),
    "twofa_recovery_reissue": (
        "New recovery codes created",
        "New recovery codes were created for your DossierMD account. All earlier recovery "
        "codes were replaced. If this wasn't you, change your password and review your "
        "signed-in devices.",
    ),
    EXPORT_ORDERED: (
        "A copy of your family's data was requested on DossierMD",
        "Someone signed in to a family you own on DossierMD asked for a full copy of its data. "
        "If this was you or someone you trust, no action is needed. If not, change your password "
        "and review your signed-in devices in Settings → Security.",
    ),
    "recovery_phrase_replace": (
        "Replace your DossierMD recovery phrase",
        "Your family's recovery phrase should be replaced — Settings → Security.",
    ),
    "family_owner_assigned": (
        "Your DossierMD family has a new owner",
        "A family you belong to on DossierMD had no owner, so nobody could manage it. "
        "The operator of the server has made one of its members the owner. The operator "
        "did not get access to your family's records.\n\n"
        "Sign in to DossierMD to see who the owner is now. If you did not expect this, "
        "contact the person who runs the server.",
    ),
    "email_now_used": (
        "Your DossierMD email address",
        "This address is now the sign-in email for your DossierMD account. "
        "Please sign in with it from now on.",
    ),
    "password_reset_by_phrase": (
        "Your DossierMD password was reset",
        "Your DossierMD password was just reset using your recovery phrase. Every "
        "device was signed out and your passkeys were removed.\n\nIf this wasn't you, "
        "someone has your recovery phrase: reset your password now, then issue a new "
        "phrase from Settings → Security.",
    ),
    "password_reset_by_recovery": (
        "Your DossierMD password was reset",
        "Your account recovery has finished and your new password is now in effect. "
        "Every device was signed out and your passkeys were removed. Sign in with "
        "your new password.\n\nIf this wasn't you, reset your password now and review "
        "Settings → Security.",
    ),
    "password_reset_released": (
        "Your DossierMD password was reset",
        "The password reset you asked for has now taken effect. Every device was signed "
        "out and your passkeys were removed. Sign in with your new password.\n\nIf this "
        "wasn't you, reset your password now and review Settings → Security.",
    ),
    "reset_dropped_sign_in_changed": _reset_dropped(
        "your sign-in settings changed after it was requested, or it could not be checked "
        "against them"
    ),
    "reset_dropped_family_key_changed": _reset_dropped(
        "a family's encryption key changed after it was requested"
    ),
}


def _new_device(url: str, *, device: str, ip_line: str, when: str) -> Mail:
    return (
        "New sign-in to DossierMD",
        f"Your DossierMD account was just signed in from a device we haven't seen "
        f"before.\n\nTime: {when}\nDevice: {device}\n{ip_line}\n\n"
        f"If this was you, no action is needed.\n\n"
        f"If this wasn't you, secure your account: {url}",
    )


def _email_changed(url: str) -> Mail:
    return (
        "Your DossierMD email was changed",
        "The sign-in email on your DossierMD account was just changed to a new address.\n\n"
        f"If you didn't do this, undo it within 72 hours: {url}",
    )


def hold_placed_mail(
    url: str, *, release_at: str, escrow: bool = False, replaced: bool = False
) -> Mail:
    """Subject and text of the mail that tells the owner a hold was placed. Each says what
    happens, when, and how to stop it: the link opens ``/secure-account``, whose
    ``POST /auth/rescue`` cancels the hold (and any recovery-service hold beside it).
    ``replaced`` (escrow): this request replaced an earlier waiting one, and says so plainly,
    so a second mail is never mistaken for a repeat of the first."""
    when = datetime.fromisoformat(release_at).strftime("%Y-%m-%d %H:%M UTC")
    cancel = f"If this wasn't you, cancel it before then: {url}"
    if escrow and replaced:
        return (
            (
                "A new 72-hour account recovery replaced an earlier request on your "
                "DossierMD account"
            ),
            (
                "A NEW 72-hour account recovery was just requested, from another device or "
                "with another reset link sent to this address. It REPLACES the earlier reset "
                "or recovery request that was waiting on your account; that earlier request "
                f"no longer applies. Unless this new one is cancelled, on {when} your family "
                "encryption keys will be released to the device that made it, and that "
                "device can then set a new password for your account. Until then nothing "
                "changes: your current password and any passkeys keep working.\n\n"
                "If you did not make this new request, cancel it now: "
                f"{url}"
            ),
        )
    if escrow:
        return (
            "A 72-hour account recovery was requested on your DossierMD account",
            (
                "Someone used the reset link sent to this address to start a 72-hour account "
                f"recovery. Unless it is cancelled, on {when} your family encryption keys "
                "will be released to the device that asked, and that device can then set a "
                "new password for your account. Until then nothing changes: your current "
                "password and any passkeys keep working.\n\n"
                f"{cancel}\n\n"
                "If this was you, finish the recovery on the same device after that time."
            ),
        )
    return (
        "A password reset is waiting on your DossierMD account",
        (
            "Someone used the reset link sent to this address. Unless it is cancelled, the "
            f"new password takes effect on {when}, every device is signed out and your "
            "passkeys are removed. Until then nothing changes: your current password and any "
            "passkeys keep working.\n\n"
            f"{cancel}\n\n"
            "If this was you, there is nothing else to do."
        ),
    )


RESCUE: dict[str, Callable[..., Mail]] = {
    "new_device": _new_device,
    "email_changed": _email_changed,
    "reset_hold": hold_placed_mail,
}
