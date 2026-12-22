"""Sequential ASGI feedback only. Lock/race assertions live in the explicit PG suite."""

import pytest

from tests import test_browser_contexts_pg as cases
from tests.test_sessions_core import LocalHarness


@pytest.mark.parametrize("realm", ["user", "admin"])
@pytest.mark.parametrize(
    "case",
    [
        cases.test_stale_logout_cannot_clear_new_context_cookie,
        cases.test_begin_and_logout_retries_are_idempotent,
        cases.test_read_refresh_deadlines_and_rotation_recovery,
        cases.test_unknown_and_opposite_realm_context_do_not_disclose_or_delete,
    ],
)
async def test_sequential_browser_state(db_session, realm, case):
    await case(LocalHarness(db_session.bind), realm)


async def test_late_completion_is_nonterminal(db_session):
    await cases.test_reserved_completion_fails_after_context_logout(LocalHarness(db_session.bind))


@pytest.mark.parametrize("realm", ["user", "admin"])
@pytest.mark.parametrize(
    "case",
    [
        cases.test_missing_or_expired_context_is_created_once,
        cases.test_a_browser_from_before_a_database_reset_can_sign_in_again,
        cases.test_old_context_logout_preserves_newer_install_chain,
    ],
)
async def test_context_creation_and_scope(db_session, realm, case):
    await case(LocalHarness(db_session.bind), realm)
