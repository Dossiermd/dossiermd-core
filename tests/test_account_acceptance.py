"""New-account policy gates run before any account, invite, or graduation writes."""

from __future__ import annotations

import copy
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select

import app.db as db
from app.api import units as units_api
from app.models.audit import AuditLog
from app.models.family import Family, FamilyMember, Invitation, InvitationStatus, Membership
from app.models.user import User
from tests.invitation_helpers import complete_invite_accept, complete_invite_signup

PASSWORD = "correct horse battery staple"
UNDERAGE_INVITE = (
    "This person's recorded date or year of birth shows they're under 18. "
    "They can have their own login once they turn 18."
)
PATHS = ("/auth/register", "/auth/register-and-accept", "/auth/register-and-graduate")


def _acceptance():
    # Deliberate literals, independent of the production policy and shared signup fixtures.
    return {
        "age_confirmed": True,
        "terms_accepted": True,
        "health_data_consent": True,
        "terms_version": "2026-10-03",
        "privacy_version": "2026-10-19",
        "health_consent_version": "2026-10-03",
    }


def _signup(email="new@example.com"):
    return {
        "email": email,
        "password": PASSWORD,
        "display_name": "New account",
        "family_name": "New family",
        "country": "GB",
        "acceptance": _acceptance(),
    }


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


async def _request_context(client, path, **demographics):
    email = "new@example.com"
    if path == "/auth/register":
        return _signup(email), email, None, None, None
    owner = await client.post("/auth/register", json=_signup("owner@example.com"))
    assert owner.status_code == 201, owner.text
    headers = _auth(owner.json()["access_token"])
    family_id = (await client.get("/me", headers=headers)).json()["units"][0]["id"]
    person = await client.post(
        f"/families/{family_id}/members",
        headers=headers,
        json={"display_name": "Managed person", "relationship_label": "Child", **demographics},
    )
    assert person.status_code == 201, person.text
    member_id = person.json()["id"]
    if path == "/auth/register-and-graduate":
        invite = await client.post(
            f"/families/{family_id}/members/{member_id}/graduation-invite",
            headers=headers,
            json={"email": email},
        )
    else:
        invite = await client.post(
            f"/units/{family_id}/invitations",
            headers=headers,
            json={"email": email, "role": "member", "member_id": member_id},
        )
    assert invite.status_code == 201, invite.text
    return (
        {
            "token": invite.json()["token"],
            "password": PASSWORD,
            "country": "GB",
            "acceptance": _acceptance(),
        },
        email,
        family_id,
        member_id,
        invite.json()["id"],
    )


async def _assert_no_signup_writes(email, family_id, member_id, invite_id):
    async with db.SessionLocal() as session:
        assert (
            await session.execute(select(User).where(User.email == email))
        ).scalar_one_or_none() is None
        expected_families = 0 if family_id is None else 1
        assert await session.scalar(select(func.count()).select_from(Family)) == expected_families
        assert (
            await session.scalar(select(func.count()).select_from(Membership)) == expected_families
        )
        if invite_id is not None:
            invitation = await session.get(Invitation, uuid.UUID(invite_id))
            assert invitation.status == InvitationStatus.pending
            member = await session.get(FamilyMember, uuid.UUID(member_id))
            assert member.family_id == uuid.UUID(family_id)
            assert member.user_id is None
            assert member.is_self is False


@pytest.mark.asyncio
async def test_public_account_policy_can_be_read_before_signup(client):
    response = await client.get("/auth/account-policy")
    assert response.status_code == 200, response.text
    policy = response.json()
    assert policy == {
        "minimum_age": 18,
        "terms_version": "2026-10-03",
        "privacy_version": "2026-10-19",
        "health_consent_version": "2026-10-03",
        "age_statement": "I confirm that I am 18 or older.",
        "terms_statement": "I agree to the Terms of Service and acknowledge the Privacy Policy.",
        "health_consent_statement": "I explicitly consent to the operator of this server storing and processing my health data to provide the record-keeping features I choose to use.",
        "terms_url": None,
        "privacy_url": None,
        "signup_closed_message": None,
    }


@pytest.mark.asyncio
async def test_a_server_with_no_policy_settings_links_to_no_hosted_page(client, monkeypatch):
    """The core's defaults name no operator's documents; sign-up shows no link."""
    from app.config import Settings, get_settings

    settings = get_settings()
    for field in ("account_terms_url", "account_privacy_url"):
        assert Settings.model_fields[field].default == ""
        monkeypatch.setattr(settings, field, Settings.model_fields[field].default)
    policy = (await client.get("/auth/account-policy")).json()
    assert (policy["terms_url"], policy["privacy_url"]) == (None, None)
    assert "dossiermd.com" not in str(policy)
    # Whitespace alone is no document either.
    monkeypatch.setattr(settings, "account_terms_url", "  ")
    assert (await client.get("/auth/account-policy")).json()["terms_url"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("path", PATHS)
async def test_every_signup_requires_each_explicit_true_confirmation(client, path, *, mail):
    body, email, family_id, member_id, invite_id = await _request_context(client, path)
    invalid_bodies = []
    missing_all = copy.deepcopy(body)
    del missing_all["acceptance"]
    invalid_bodies.append(missing_all)
    for field in _acceptance():
        missing = copy.deepcopy(body)
        del missing["acceptance"][field]
        invalid_bodies.append(missing)
    for field in ("age_confirmed", "terms_accepted", "health_data_consent"):
        for value in (False, "true", "false", 1, 0, None):
            invalid = copy.deepcopy(body)
            invalid["acceptance"][field] = value
            invalid_bodies.append(invalid)
    # The offer is opened ONCE, as the accept page does, and every refused start
    # reuses that handle (opening is metered per network; a refusal consumes nothing).
    headers = {}
    if path != "/auth/register":
        opened = await client.post(
            "/capabilities/open", json={"purpose": "invite", "token": body["token"]}
        )
        assert opened.status_code == 200, opened.text
        headers = {"X-Capability-Handle": opened.json()["handle"]}
    for invalid in invalid_bodies:
        if path == "/auth/register":
            response = await complete_invite_signup(client, mail, path=path, body=invalid)
        else:
            sent = {k: v for k, v in invalid.items() if k != "token"}
            response = await client.post(path, json=sent, headers=headers)
        assert response.status_code == 422, (invalid, response.text)
        await _assert_no_signup_writes(email, family_id, member_id, invite_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("field", ("terms_version", "privacy_version", "health_consent_version"))
async def test_stale_policy_rejects_before_creating_or_consuming_anything(
    client, path, field, *, mail
):
    body, email, family_id, member_id, invite_id = await _request_context(client, path)
    body["acceptance"][field] = "2026-01-01"
    response = await complete_invite_signup(client, mail, path=path, body=body)
    assert response.status_code == 422, response.text
    assert response.json()["detail"] == {
        "code": "account_policy_changed",
        "message": "The account policy has changed. Review it and confirm again.",
    }
    await _assert_no_signup_writes(email, family_id, member_id, invite_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("path", PATHS)
async def test_successful_signup_records_the_policy_and_server_timestamp(client, path, *, mail):
    body, email, _family_id, _member_id, invite_id = await _request_context(client, path)
    # Client-supplied wording/timestamps cannot replace the policy that the server records.
    body["acceptance"]["health_consent_statement"] = "different wording"
    body["acceptance"]["age_confirmed_at"] = "1900-01-01T00:00:00Z"
    policy = (await client.get("/auth/account-policy")).json()
    before = datetime.now(UTC)
    response = await complete_invite_signup(client, mail, path=path, body=body)
    after = datetime.now(UTC)
    assert response.status_code == 201, response.text
    async with db.SessionLocal() as session:
        user = (await session.execute(select(User).where(User.email == email))).scalar_one()
        assert (user.date_style, user.time_style) == ("auto", "auto")
        assert user.age_confirmed_minimum_age == 18
        assert user.terms_version == user.health_consent_version == "2026-10-03"
        assert user.privacy_version == "2026-10-19"
        assert user.age_statement == policy["age_statement"]
        assert user.terms_statement == policy["terms_statement"]
        assert user.health_consent_statement == policy["health_consent_statement"]
        timestamps = (user.age_confirmed_at, user.terms_accepted_at, user.health_data_consent_at)
        assert timestamps[0] == timestamps[1] == timestamps[2]
        assert before <= timestamps[0].replace(tzinfo=UTC) <= after
        rows = list(
            (
                await session.execute(
                    select(AuditLog).where(
                        AuditLog.action == "account_acceptance", AuditLog.actor_id == str(user.id)
                    )
                )
            ).scalars()
        )
        assert len(rows) == 1
        assert rows[0].resource == str(user.id)
        assert rows[0].evidence_ids == [str(user.id)]
        # Account-level consent evidence: no family's activity feed, and kept with the
        # security class so routine retention can't prune it.
        assert rows[0].family_id is None
        assert rows[0].retention_class == "security"
        assert rows[0].reason == "Action recorded."
        if invite_id is not None:
            invitation = await session.get(Invitation, uuid.UUID(invite_id))
            assert invitation.status == InvitationStatus.accepted


def _freeze(monkeypatch, instant: str) -> None:
    """Pin the clock the age rule reads to an ISO instant (UTC)."""
    import app.services.account_acceptance as acceptance

    monkeypatch.setattr(acceptance, "_now", lambda: datetime.fromisoformat(instant))


async def _set_demographics(client, family_id, member_id, **demographics):
    owner = await client.post(
        "/auth/login", json={"email": "owner@example.com", "password": PASSWORD}
    )
    response = await client.patch(
        f"/families/{family_id}/members/{member_id}",
        headers=_auth(owner.json()["access_token"]),
        json=demographics,
    )
    assert response.status_code == 200, response.text


@pytest.mark.asyncio
@pytest.mark.parametrize("path", PATHS[1:])
@pytest.mark.parametrize(
    "today,demographics,allowed",
    (
        ("2026-10-03", {"birth_date": "2008-10-04"}, False),
        ("2026-10-03", {"birth_date": "2008-10-03"}, True),
        ("2026-02-28", {"birth_date": "2008-02-29"}, False),
        ("2026-03-01", {"birth_date": "2008-02-29"}, True),
        ("2026-10-03", {"birth_year": 2009}, False),
        ("2026-10-03", {"birth_year": 2008}, True),
        ("2026-10-03", {"birth_date": "2000-01-01", "birth_year": 2009}, False),
    ),
)
async def test_named_signup_respects_stored_age_before_claim_or_graduation(
    client, monkeypatch, path, today, demographics, allowed, *, mail
):
    # The birth date is recorded AFTER the invite went out (the mint-time check below
    # cannot have caught it), so the accept is the last line of defence.
    body, email, family_id, member_id, invite_id = await _request_context(client, path)
    await _set_demographics(client, family_id, member_id, **demographics)
    _freeze(monkeypatch, f"{today}T12:00:00+00:00")
    response = await complete_invite_signup(client, mail, path=path, body=body)
    assert response.status_code == (201 if allowed else 422), response.text
    if not allowed:
        assert response.json()["detail"] == "You must be 18 or older to create an account."
        await _assert_no_signup_writes(email, family_id, member_id, invite_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("path", PATHS[1:])
@pytest.mark.parametrize(
    "instant,timezone,allowed",
    (
        # 08:00 on the 18th birthday in Auckland is still the day before in UTC.
        ("2026-10-03T19:00:00+00:00", "Pacific/Auckland", True),
        ("2026-10-03T19:00:00+00:00", None, False),
        # 18:00 the evening before the birthday in Los Angeles is already the 4th in UTC.
        ("2026-10-04T01:00:00+00:00", "America/Los_Angeles", False),
        ("2026-10-04T01:00:00+00:00", None, True),
        # An unknown zone falls back to UTC rather than failing the signup.
        ("2026-10-04T01:00:00+00:00", "Not/AZone", True),
    ),
)
async def test_stored_age_is_judged_on_the_signers_own_calendar_day(
    client, monkeypatch, path, instant, timezone, allowed, *, mail
):
    body, email, family_id, member_id, invite_id = await _request_context(client, path)
    await _set_demographics(client, family_id, member_id, birth_date="2008-10-04")
    body["acceptance"]["timezone"] = timezone
    _freeze(monkeypatch, instant)
    response = await complete_invite_signup(client, mail, path=path, body=body)
    assert response.status_code == (201 if allowed else 422), response.text
    if not allowed:
        await _assert_no_signup_writes(email, family_id, member_id, invite_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("path", PATHS[1:])
async def test_inviter_is_told_when_the_named_person_is_underage(client, path):
    """Minting is refused where the caregiver holding the birth date sees it, instead of
    emailing the teen a link whose signup must fail."""
    owner = await client.post("/auth/register", json=_signup("owner@example.com"))
    headers = _auth(owner.json()["access_token"])
    family_id = (await client.get("/me", headers=headers)).json()["units"][0]["id"]
    today = datetime.now(UTC).date()
    person = await client.post(
        f"/families/{family_id}/members",
        headers=headers,
        json={"display_name": "Teen", "birth_year": today.year - 16},
    )
    member_id = person.json()["id"]
    if path == "/auth/register-and-graduate":
        url, body = f"/families/{family_id}/members/{member_id}/graduation-invite", {}
    else:
        url, body = f"/units/{family_id}/invitations", {"role": "member", "member_id": member_id}
    response = await client.post(url, headers=headers, json={"email": "teen@example.com", **body})
    assert response.status_code == 422, response.text
    assert response.json()["detail"] == UNDERAGE_INVITE

    async with db.SessionLocal() as session:
        assert await session.scalar(select(func.count()).select_from(Invitation)) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("path", PATHS[1:])
async def test_resending_an_invite_for_an_underage_person_is_refused(client, path, *, mail):
    """Resend mints a fresh link — the same offer, held to the same rule as minting it."""
    body, email, family_id, member_id, invite_id = await _request_context(client, path)
    today = datetime.now(UTC).date()
    await _set_demographics(client, family_id, member_id, birth_year=today.year - 16)
    owner = await client.post(
        "/auth/login", json={"email": "owner@example.com", "password": PASSWORD}
    )
    response = await client.post(
        f"/units/{family_id}/invitations/{invite_id}/resend",
        headers=_auth(owner.json()["access_token"]),
    )
    assert response.status_code == 422, response.text
    assert response.json()["detail"] == UNDERAGE_INVITE
    # The link the teen already holds is untouched (no fresh token minted).
    assert (await complete_invite_signup(client, mail, path=path, body=body)).status_code == 422
    await _assert_no_signup_writes(email, family_id, member_id, invite_id)


async def _co_member_with_named_invite(client, birth_date, *, mail):
    """A family co-member (already holding a login there) and a claim invite naming a
    person whose birth date is recorded only after the invite was minted."""
    owner = await client.post("/auth/register", json=_signup("owner@example.com"))
    owner_headers = _auth(owner.json()["access_token"])
    family_id = (await client.get("/me", headers=owner_headers)).json()["units"][0]["id"]
    join = await client.post(
        f"/units/{family_id}/invitations",
        headers=owner_headers,
        json={"email": "teen@example.com", "role": "member"},
    )
    teen = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-accept",
        body={
            "token": join.json()["token"],
            "password": PASSWORD,
            "display_name": "Teen",
            "country": "GB",
            "acceptance": _acceptance(),
        },
    )
    assert teen.status_code == 201, teen.text
    person = await client.post(
        f"/families/{family_id}/members",
        headers=owner_headers,
        json={"display_name": "Managed teen"},
    )
    member_id = person.json()["id"]

    async def _no_advisory_mail(**_kwargs):
        return None

    # The join invite, its signup proof, this claim invite and its accept proof would be four
    # mails to one address inside an hour; the recipient budget (3/hour) then suppresses the
    # accept proof. Skip only this advisory invite mail; both inbox proofs stay real.
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(units_api, "_send_invite_email", _no_advisory_mail)
        claim = await client.post(
            f"/units/{family_id}/invitations",
            headers=owner_headers,
            json={"email": "teen@example.com", "role": "member", "member_id": member_id},
        )
    assert claim.status_code == 201, claim.text
    await _set_demographics(client, family_id, member_id, birth_date=birth_date)
    return (
        _auth(teen.json()["access_token"]),
        family_id,
        member_id,
        claim.json()["token"],
        owner.json()["access_token"],
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("claim", ("invitation", "claim-self"))
@pytest.mark.parametrize("birth_date,allowed", (("2010-01-01", False), ("2000-01-01", True)))
async def test_existing_login_cannot_claim_an_underage_record(
    client, claim, birth_date, allowed, monkeypatch, *, mail
):
    """The age rule binds where a login becomes a person, not only at signup: a minor
    who signed up through a plain join invite can't then claim their own record."""
    headers, family_id, member_id, token, owner = await _co_member_with_named_invite(
        client, birth_date, mail=mail
    )
    if claim == "invitation":
        from tests.claim_helpers import advance_mail_budget_window

        advance_mail_budget_window(monkeypatch)
        response = await complete_invite_accept(
            client, mail, headers=headers, body={"token": token}
        )
    else:
        from tests.claim_helpers import verify_current_login

        await verify_current_login(client, mail, owner)
        uid = (await client.get("/me", headers=headers)).json()["id"]
        response = await client.post(
            f"/families/{family_id}/members/{member_id}/claim-grants",
            headers=_auth(owner),
            json={"claimant_user_id": uid, "current_password": PASSWORD},
        )
        if allowed:
            assert response.status_code == 201, response.text
            response = await client.post(
                f"/families/{family_id}/members/{member_id}/claim-self",
                headers=headers,
                json={"grant_token": response.json()["token"]},
            )
        else:
            assert (
                response.status_code == 409
                and response.json()["detail"]["code"] == "claim_unavailable"
            )
    assert response.status_code == (200 if allowed else (422 if claim == "invitation" else 409)), (
        response.text
    )
    if not allowed and claim == "invitation":
        # An existing login: nothing about "creating an account".
        assert response.json()["detail"] == (
            "You must be 18 or older to link this person's record to your login."
        )
    async with db.SessionLocal() as session:
        member = await session.get(FamilyMember, uuid.UUID(member_id))
        assert (member.user_id is not None) is allowed


@pytest.mark.asyncio
async def test_signup_is_not_refused_on_the_age_of_a_person_it_will_not_claim(client, *, mail):
    """The named person was claimed by someone else after the invite went out: the
    invitee gets the existing 'already claimed' answer, not an age refusal based on a
    birth date that isn't theirs."""
    owner = await client.post("/auth/register", json=_signup("owner@example.com"))
    headers = _auth(owner.json()["access_token"])
    family_id = (await client.get("/me", headers=headers)).json()["units"][0]["id"]
    member_id = (
        await client.post(
            f"/families/{family_id}/members", headers=headers, json={"display_name": "Robin"}
        )
    ).json()["id"]
    tokens = []
    for email in ("first@example.com", "second@example.com"):
        invite = await client.post(
            f"/units/{family_id}/invitations",
            headers=headers,
            json={"email": email, "role": "member", "member_id": member_id},
        )
        tokens.append(invite.json()["token"])
    body = {"password": PASSWORD, "country": "GB", "acceptance": _acceptance()}
    first = await complete_invite_signup(
        client, mail, path="/auth/register-and-accept", body={"token": tokens[0], **body}
    )
    assert first.status_code == 201, first.text
    today = datetime.now(UTC).date()
    await _set_demographics(client, family_id, member_id, birth_year=today.year - 16)
    second = await complete_invite_signup(
        client, mail, path="/auth/register-and-accept", body={"token": tokens[1], **body}
    )
    assert second.status_code == 400, second.text
    assert second.json()["detail"]["code"] in {"code_invalid", "invitation_unavailable"}
    async with db.SessionLocal() as session:
        assert (
            await session.execute(select(User).where(User.email == "second@example.com"))
        ).scalar_one_or_none() is None


@pytest.mark.asyncio
async def test_a_self_hosted_instance_names_its_own_policy(client, monkeypatch):
    """An operator is the controller of their own instance and points signup at their own
    documents."""
    from app.config import get_settings

    settings = get_settings()
    for field, value in (
        ("account_policy_controller", "The Smith family server"),
        ("account_terms_url", "https://health.smith.example/terms"),
        ("account_privacy_url", "https://health.smith.example/privacy"),
        ("account_terms_version", "smith-1"),
        ("account_privacy_version", "smith-2"),
        ("account_health_consent_version", "smith-3"),
    ):
        monkeypatch.setattr(settings, field, value)
    policy = (await client.get("/auth/account-policy")).json()
    assert policy["terms_url"] == "https://health.smith.example/terms"
    assert policy["privacy_url"] == "https://health.smith.example/privacy"
    assert policy["health_consent_statement"].startswith(
        "I explicitly consent to The Smith family server storing"
    )
    stale = await client.post("/auth/register", json=_signup())
    assert stale.json()["detail"]["code"] == "account_policy_changed"
    body = _signup()
    body["acceptance"].update(
        terms_version="smith-1", privacy_version="smith-2", health_consent_version="smith-3"
    )
    response = await client.post("/auth/register", json=body)
    assert response.status_code == 201, response.text
    async with db.SessionLocal() as session:
        user = (await session.execute(select(User).where(User.email == body["email"]))).scalar_one()
        assert user.health_consent_statement == policy["health_consent_statement"]
        assert (user.terms_version, user.privacy_version) == ("smith-1", "smith-2")


@pytest.mark.asyncio
@pytest.mark.parametrize("historical_privacy_version", [None, "2026-10-06"])
async def test_existing_account_can_login_without_account_acceptance(
    client, historical_privacy_version
):
    response = await client.post("/auth/register", json=_signup("existing@example.com"))
    assert response.status_code == 201, response.text
    async with db.SessionLocal() as session:
        user = (
            await session.execute(select(User).where(User.email == "existing@example.com"))
        ).scalar_one()
        # Migration preserves this historical, genuinely unknown consent state.
        for field in (
            "age_confirmed_at",
            "age_confirmed_minimum_age",
            "age_statement",
            "terms_accepted_at",
            "terms_version",
            "privacy_version",
            "terms_statement",
            "health_data_consent_at",
            "health_consent_version",
            "health_consent_statement",
        ):
            setattr(user, field, None)
        user.privacy_version = historical_privacy_version
        await session.commit()
    login = await client.post(
        "/auth/login", json={"email": "existing@example.com", "password": PASSWORD}
    )
    assert login.status_code == 200, login.text
    me = await client.get("/me", headers=_auth(login.json()["access_token"]))
    assert me.status_code == 200, me.text
    async with db.SessionLocal() as session:
        user = (
            await session.execute(select(User).where(User.email == "existing@example.com"))
        ).scalar_one()
        assert user.age_confirmed_at is None
        assert user.terms_accepted_at is None
        assert user.health_data_consent_at is None
        assert user.privacy_version == historical_privacy_version
