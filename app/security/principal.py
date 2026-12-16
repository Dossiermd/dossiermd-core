"""Principals — the *who* behind a crypto-boundary access.

Every unwrap of a family key is attributed to a principal. User principals come
from an authenticated session; worker principals are the background services
(RAG indexer, cron) that operate under explicit, audited grants rather than an
ambient "the app can read anything" capability.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.models.audit import ActorType


@dataclass(frozen=True)
class Principal:
    actor_type: ActorType
    actor_id: str

    @classmethod
    def user(cls, user_id: str) -> Principal:
        return cls(ActorType.user, user_id)

    @classmethod
    def worker(cls, name: str) -> Principal:
        return cls(ActorType.worker, name)
