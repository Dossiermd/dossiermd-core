"""Tool and prompt registry. A registry is built per realm; scopes decide what is visible."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from sqlalchemy.ext.asyncio import AsyncSession


@dataclass(frozen=True)
class ResolvedCredential:
    """What a realm's resolver returns for an authenticated request."""

    credential_id: uuid.UUID
    scopes: frozenset[str]
    extra: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ToolContext:
    realm: Literal["operator", "patient"]
    credential_id: uuid.UUID
    scopes: frozenset[str]
    session: AsyncSession
    redis: Any
    now: datetime
    extra: Mapping[str, Any]


class ToolRefused(Exception):  # noqa: N818 - a refusal, not an error
    """A tool declining to act. Becomes an ``isError`` result ``{"code": code, **data}``.

    ``code`` and ``data`` reach the client: keep them closed vocabulary and figures, never
    free text taken from a request or a record.
    """

    def __init__(self, code: str, data: dict[str, Any] | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.data = data


PostCommit = Callable[[], Awaitable[None]]


@dataclass(frozen=True)
class ToolResult:
    """``after_commit``: work that must follow the tool's write, never precede it (a realtime
    publish). When a successful result carries any, the endpoint commits the request's
    transaction and then runs each step; a failing step is logged, never returned, because
    the write it follows has already committed. An error result discards both."""

    structured: dict[str, Any]
    is_error: bool = False
    after_commit: tuple[PostCommit, ...] = ()


@dataclass(frozen=True)
class Tool:
    name: str
    title: str
    description: str
    input_schema: dict[str, Any]
    output_schema: dict[str, Any] | None
    read_only: bool
    scope: str
    handler: Callable[[ToolContext, dict[str, Any]], Awaitable[ToolResult]]


@dataclass(frozen=True)
class PromptArgument:
    name: str
    description: str
    required: bool = False


@dataclass(frozen=True)
class PromptMessage:
    role: Literal["user", "assistant"]
    text: str


@dataclass(frozen=True)
class Prompt:
    name: str
    title: str
    description: str
    arguments: list[PromptArgument]
    scope: str
    render: Callable[[ToolContext, dict[str, str]], Awaitable[list[PromptMessage]]]


CallHook = Callable[[ToolContext, str], Awaitable[None]]
# ``(ctx, name, outcome)``; outcome is one of ``OUTCOMES``.
OutcomeHook = Callable[[ToolContext, str, str], Awaitable[None]]
#: What a visible tool or prompt call came to: it answered, it refused (an ``isError`` result or
#: a JSON-RPC refusal of its arguments or budget), or it failed ("Internal error").
OUTCOMES = ("ok", "refused", "error")


class Registry:
    def __init__(
        self,
        server_name: str,
        instructions: str,
        tools: Sequence[Tool],
        prompts: Sequence[Prompt],
        *,
        on_call: CallHook | None = None,
        on_hidden: CallHook | None = None,
        on_outcome: OutcomeHook | None = None,
    ) -> None:
        """``on_call`` runs for every ``tools/call`` and ``prompts/get`` of a visible tool or
        prompt, with its name, outside the tool's savepoint, so what it writes (an audit row)
        stays when the tool refuses or fails. ``on_outcome`` runs for the same calls once the
        call has ended, with its name and one of ``OUTCOMES``, also outside the savepoint (after
        a refusal or failure has rolled it back, before a write's commit). ``on_hidden`` runs for
        a ``tools/call`` of a name the credential's scope does not show (hidden or nonexistent
        alike) before the core answers "Unknown tool"; the realm records the probe, and the
        wire answer is unchanged."""
        self.server_name = server_name
        self.instructions = instructions
        self._tools = tuple(tools)
        self._prompts = tuple(prompts)
        self.on_call = on_call
        self.on_hidden = on_hidden
        self.on_outcome = on_outcome

    def visible_tools(self, scopes: frozenset[str]) -> list[Tool]:
        return [t for t in self._tools if t.scope in scopes]

    def visible_prompts(self, scopes: frozenset[str]) -> list[Prompt]:
        return [p for p in self._prompts if p.scope in scopes]
