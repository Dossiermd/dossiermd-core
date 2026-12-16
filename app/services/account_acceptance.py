"""One signup policy and an attributable, exact record of each new user's acceptance.

The three patient registration paths record acceptance. The age rule also guards every
point where a login becomes a person (claim invites, claim-self, graduation) and the
invites that lead there. Existing accounts, demo sessions and operator logins do not
acquire a new gate.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from http import HTTPStatus

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.config import get_settings
from app.models.audit import ActorType, AuditAction
from app.models.family import FamilyMember
from app.models.user import User
from app.schemas import MINIMUM_ACCOUNT_AGE, AccountAcceptanceRequest, AccountPolicyOut
from app.services.dose_schedule import local_today

#: Shown on the sign-up form, and in the refusal, while the server takes invitations only.
SIGNUP_CLOSED_MESSAGE = (
    "This server creates accounts by invitation only. Ask someone who uses it to invite you."
)
#: The refusal of a new account while sign-up is closed. A terminal 400, like
#: ``signup_unavailable``: it never reads as the end of a session, and every client shows it.
SIGNUP_CLOSED = {"code": "signup_closed", "message": SIGNUP_CLOSED_MESSAGE}
#: Shown to the person whose own signup is refused.
UNDERAGE_SIGNUP_MESSAGE = f"You must be {MINIMUM_ACCOUNT_AGE} or older to create an account."
#: Shown to an existing login refused a claim (claim invite, claim-self): no account is made.
UNDERAGE_CLAIM_MESSAGE = (
    f"You must be {MINIMUM_ACCOUNT_AGE} or older to link this person's record to your login."
)
#: Shown to the caregiver minting an invite: the refusal is about someone else's record.
#: "date or year": either stored field can establish it (see ``is_underage``).
UNDERAGE_INVITE_MESSAGE = (
    f"This person's recorded date or year of birth shows they're under {MINIMUM_ACCOUNT_AGE}. "
    f"They can have their own login once they turn {MINIMUM_ACCOUNT_AGE}."
)


def current_account_policy() -> AccountPolicyOut:
    """The policy every new-account form shows, from the instance's settings."""
    settings = get_settings()
    return AccountPolicyOut(
        minimum_age=MINIMUM_ACCOUNT_AGE,
        terms_version=settings.account_terms_version,
        privacy_version=settings.account_privacy_version,
        health_consent_version=settings.account_health_consent_version,
        age_statement=f"I confirm that I am {MINIMUM_ACCOUNT_AGE} or older.",
        terms_statement="I agree to the Terms of Service and acknowledge the Privacy Policy.",
        health_consent_statement=(
            f"I explicitly consent to {settings.account_policy_controller} storing and "
            "processing my health data to provide the record-keeping features I choose to use."
        ),
        # An unset link is null, never a default that names another operator's documents.
        terms_url=settings.account_terms_url.strip() or None,
        privacy_url=settings.account_privacy_url.strip() or None,
        signup_closed_message=None if settings.signup_mode == "open" else SIGNUP_CLOSED_MESSAGE,
    )


def require_open_signup() -> None:
    """Refuse a new account with its own family while sign-up is by invitation only. Called
    where a self-service sign-up starts AND where it completes, so a code mailed before the
    operator closed sign-up cannot finish one. Invitation paths never call it."""
    if get_settings().signup_mode != "open":
        raise HTTPException(HTTPStatus.BAD_REQUEST, SIGNUP_CLOSED)


def validate_account_acceptance(acceptance: AccountAcceptanceRequest) -> None:
    """Reject an outdated policy before the endpoint performs any signup mutation."""
    policy = current_account_policy()
    if (
        acceptance.terms_version != policy.terms_version
        or acceptance.privacy_version != policy.privacy_version
        or acceptance.health_consent_version != policy.health_consent_version
    ):
        raise HTTPException(
            HTTPStatus.UNPROCESSABLE_ENTITY,
            {
                "code": "account_policy_changed",
                "message": "The account policy has changed. Review it and confirm again.",
            },
        )


def _now() -> datetime:
    """The clock the age rule reads (a seam for tests)."""
    return datetime.now(UTC)


def is_underage(member: FamilyMember, today: date) -> bool:
    """True when a stored birth date or year establishes the person is under the minimum.

    A Feb 29 birthday reaches the threshold on Mar 1 in a non-leap year. A year alone
    can only refuse someone who cannot yet be old enough; otherwise their attestation
    applies. Member edits allow the two fields to disagree, so neither can override
    underage evidence in the other (a year-only correction can leave a stale full date).
    """
    underage = (
        member.birth_year is not None and today.year - member.birth_year < MINIMUM_ACCOUNT_AGE
    )
    if member.birth_date is not None:
        born = member.birth_date
        age = today.year - born.year - ((today.month, today.day) < (born.month, born.day))
        underage = underage or age < MINIMUM_ACCOUNT_AGE
    return underage


def require_adult_account(
    member: FamilyMember, *, tz: str | None, message: str = UNDERAGE_SIGNUP_MESSAGE
) -> None:
    """An attestation cannot override a stored date that establishes an underage person.

    Judged on the calendar day in ``tz`` — the zone of whoever is acting (UTC when absent
    or unknown), so a birthday counts from local midnight, not UTC's. The detail is a plain
    sentence, like the other refusals on the claim and invite endpoints, because the mobile
    claim-self and invite dialogs show a string detail as-is.
    """
    if is_underage(member, local_today(tz, _now())):
        raise HTTPException(HTTPStatus.UNPROCESSABLE_ENTITY, message)


async def record_account_acceptance(
    session: AsyncSession,
    user: User,
    acceptance: AccountAcceptanceRequest,
    *,
    accepted_at: datetime | None = None,
) -> None:
    """Save server time and exact policy wording in the account's signup transaction.

    ``accepted_at`` is when the boxes were ticked, when that predates the account: a
    verify-first signup is created only once the mailed code is confirmed. Absent, now.

    The audit row is account-level (no family), like login and account closure: it is the
    account holder's own consent evidence, not an event in whichever family they joined.
    """
    policy = current_account_policy()
    now = accepted_at or datetime.now(UTC)
    user.age_confirmed_at = now
    user.age_confirmed_minimum_age = policy.minimum_age
    user.age_statement = policy.age_statement
    user.terms_accepted_at = now
    user.terms_version = acceptance.terms_version
    user.privacy_version = acceptance.privacy_version
    user.terms_statement = policy.terms_statement
    user.health_data_consent_at = now
    user.health_consent_version = acceptance.health_consent_version
    user.health_consent_statement = policy.health_consent_statement
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(user.id),
        action=AuditAction.account_acceptance,
        resource=f"user:{user.id}",
        reason=(
            f"Minimum age {policy.minimum_age} confirmed; "
            f"terms={acceptance.terms_version}; privacy={acceptance.privacy_version}; "
            f"health={acceptance.health_consent_version}"
        ),
    )
