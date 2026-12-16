"""Live PG availability at both real assistant adapters' external seams."""

import pytest

from tests.crypto_chat_preparation import (
    CHAT_EMBEDDING_CASES,
    CHAT_MODEL_CASES,
    ChatHarness,
    run_parked_chat_embedding,
    run_parked_chat_model,
)
from tests.test_lifecycle_crypto_preparation_pg import lifecycle_client as lifecycle_client

pytestmark = [pytest.mark.pg, pytest.mark.pg_race]


@pytest.mark.parametrize("endpoint,existing_thread,change", CHAT_EMBEDDING_CASES)
async def test_chat_embedding_precedes_locked_context_read(
    pg_race, lifecycle_client, monkeypatch, endpoint, existing_thread, change
):
    result = await run_parked_chat_embedding(
        ChatHarness(pg_race, lifecycle_client, monkeypatch),
        endpoint=endpoint,
        existing_thread=existing_thread,
        change=change,
    )
    assert result.crypto_lock_available and result.target_row_available
    assert result.context_unwraps_while_embedder_parked == 0
    assert result.thread_writes_while_parked == 0
    assert result.message_writes_while_parked == 0
    assert result.rotation_committed_while_parked
    assert result.query_embed_calls == 1
    assert result.private_or_deleted_citations == 0
    assert result.stale_authority_writes == 0
    assert result.committed_messages_use_current_key


@pytest.mark.parametrize("endpoint,existing_thread,change", CHAT_MODEL_CASES)
async def test_chat_model_releases_read_transaction_and_rechecks_final_apply(
    pg_race, lifecycle_client, monkeypatch, endpoint, existing_thread, change
):
    result = await run_parked_chat_model(
        ChatHarness(pg_race, lifecycle_client, monkeypatch),
        endpoint=endpoint,
        existing_thread=existing_thread,
        change=change,
    )
    assert result.crypto_lock_available and result.target_row_available
    assert result.rotation_committed_while_parked
    assert result.thread_writes_while_parked == int(not existing_thread)
    assert result.message_writes_while_parked == 0
    assert result.stale_authority_writes == 0
    assert result.committed_messages_use_current_key
