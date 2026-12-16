"""The HTTP endpoint factory: one stateless POST handler per realm.

A realm supplies a credential resolver, a registry and its allowed browser origins; this module
owns everything the realms must not each re-implement: the body cap, the Origin check, JSON-RPC
dispatch, scope-filtered listing, error mapping and ``Cache-Control: no-store``.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db import get_session
from app.mcp.protocol import (
    INTERNAL_ERROR,
    INVALID_PARAMS,
    MAX_BODY_BYTES,
    METHOD_NOT_FOUND,
    SERVER_VERSION,
    BodyTooLarge,
    JsonRpcError,
    JsonRpcRequest,
    error_response,
    negotiate_version,
    parse_request,
    result_response,
)
from app.mcp.registry import (
    Registry,
    ResolvedCredential,
    ToolContext,
    ToolRefused,
    ToolResult,
)
from app.mcp.shape import tool_payload

logger = logging.getLogger(__name__)

NO_STORE = {"Cache-Control": "no-store"}

Resolver = Callable[[Request, AsyncSession], Awaitable[ResolvedCredential]]
# Commits the request's transaction and drains what it staged (a realm passes its route seam,
# e.g. ``app.tasks.commit_and_run_followups``). Only a realm whose tools defer post-commit
# work supplies one; the core imports no follow-up machinery of its own.
Committer = Callable[[AsyncSession], Awaitable[None]]

_DEFAULT_PORTS = {"http": 80, "https": 443}


def normalize_origin(value: str) -> str | None:
    """``scheme://host[:port]`` lowercased with a default port elided, or None if unusable."""
    try:
        parts = urlsplit(value.strip())
        scheme = parts.scheme.lower()
        host = (parts.hostname or "").lower()
        port = parts.port
    except ValueError:
        return None
    if scheme not in _DEFAULT_PORTS or not host:
        return None
    netloc = f"[{host}]" if ":" in host else host
    if port is not None and port != _DEFAULT_PORTS[scheme]:
        netloc = f"{netloc}:{port}"
    return f"{scheme}://{netloc}"


def app_origins() -> set[str]:
    """The configured web-app origin (``web_base_url``, else ``public_base_url``), if any."""
    settings = get_settings()
    configured = settings.web_base_url.strip() or settings.public_base_url.strip()
    origin = normalize_origin(configured) if configured else None
    return {origin} if origin else set()


def _json(status: int, doc: dict[str, Any]) -> JSONResponse:
    return JSONResponse(doc, status_code=status, headers=NO_STORE)


def origin_refusal(request: Request, allowed_origins: Callable[[], set[str]]) -> Response | None:
    """The 403 for a browser ``Origin`` outside ``allowed_origins`` (DNS-rebinding defence), or
    None. No ``Origin`` (a server-side client) passes. A realm that authenticates before calling
    the endpoint runs this first, so a refused origin costs no credential lookup."""
    origin = request.headers.get("origin")
    if origin is not None and normalize_origin(origin) not in allowed_origins():
        return _json(403, {"error": "origin_not_allowed"})
    return None


def _plain(status: int, headers: dict[str, str] | None = None) -> Response:
    return Response(status_code=status, headers={**NO_STORE, **(headers or {})})


async def _read_body(request: Request) -> bytes:
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        raise BodyTooLarge()
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > MAX_BODY_BYTES:
            raise BodyTooLarge()
        chunks.append(chunk)
    return b"".join(chunks)


def _tool_not_found() -> JsonRpcError:
    # The same error for a missing tool and a tool the credential's scope hides.
    return JsonRpcError(METHOD_NOT_FOUND, "Unknown tool")


def _str_param(params: dict[str, Any], key: str) -> str:
    value = params.get(key)
    if not isinstance(value, str) or not value:
        raise JsonRpcError(INVALID_PARAMS, f"Invalid params: {key} is required")
    return value


async def _dispatch(
    req: JsonRpcRequest,
    registry: Registry,
    ctx: ToolContext,
    commit: Committer | None = None,
) -> dict[str, Any]:
    method, params = req.method, req.params
    if method == "initialize":
        return {
            "protocolVersion": negotiate_version(params.get("protocolVersion")),
            "capabilities": {
                "tools": {"listChanged": False},
                "prompts": {"listChanged": False},
                "resources": {"listChanged": False, "subscribe": False},
            },
            "serverInfo": {"name": registry.server_name, "version": SERVER_VERSION},
            "instructions": registry.instructions,
        }
    if method == "ping":
        return {}
    if method == "tools/list":
        tools = []
        for tool in registry.visible_tools(ctx.scopes):
            entry: dict[str, Any] = {
                "name": tool.name,
                "title": tool.title,
                "description": tool.description,
                "inputSchema": tool.input_schema,
                "annotations": {"title": tool.title, "readOnlyHint": tool.read_only},
            }
            if tool.output_schema is not None:
                entry["outputSchema"] = tool.output_schema
            tools.append(entry)
        return {"tools": tools}
    if method == "tools/call":
        return await _call_tool(params, registry, ctx, commit)
    if method == "prompts/list":
        return {
            "prompts": [
                {
                    "name": p.name,
                    "title": p.title,
                    "description": p.description,
                    "arguments": [
                        {"name": a.name, "description": a.description, "required": a.required}
                        for a in p.arguments
                    ],
                }
                for p in registry.visible_prompts(ctx.scopes)
            ]
        }
    if method == "prompts/get":
        return await _get_prompt(params, registry, ctx)
    if method == "resources/list":
        return {"resources": []}
    raise JsonRpcError(METHOD_NOT_FOUND, "Method not found")


async def _call_tool(
    params: dict[str, Any],
    registry: Registry,
    ctx: ToolContext,
    commit: Committer | None = None,
) -> dict[str, Any]:
    name = _str_param(params, "name")
    arguments = params.get("arguments", {})
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        raise JsonRpcError(INVALID_PARAMS, "Invalid params: arguments must be an object")
    tool = next((t for t in registry.visible_tools(ctx.scopes) if t.name == name), None)
    if tool is None:
        if registry.on_hidden is not None:
            await registry.on_hidden(ctx, name)
        raise _tool_not_found()
    if registry.on_call is not None:
        await registry.on_call(ctx, tool.name)
    # The handler runs in a savepoint: ``get_session`` commits whenever the request returns, and
    # a refusal or failure is returned as a normal 200 here, so without this a half-done write
    # (a flushed row before the error) would be committed.
    nested = await ctx.session.begin_nested()
    try:
        try:
            result = await tool.handler(ctx, arguments)
        except ToolRefused as exc:
            result = _refusal(exc.code, exc.data)
        except HTTPException as exc:
            # A stray HTTP error inside a tool never leaves JSON-RPC and never leaks its text.
            detail = exc.detail
            code = detail.get("code") if isinstance(detail, dict) else None
            result = _refusal(code if isinstance(code, str) and code else "refused", None)
        payload = tool_payload(result)  # inside the guard: unserialisable data is a tool failure
    except Exception as exc:
        await nested.rollback()
        # Never echo the exception: it can carry record text. The class name is enough to triage.
        logger.error("mcp tool %s failed: %s", tool.name, type(exc).__name__)
        await _outcome(registry, ctx, tool.name, "error")
        raise JsonRpcError(INTERNAL_ERROR, "Internal error") from None
    except BaseException:
        await nested.rollback()
        raise
    if result.is_error:
        await nested.rollback()
        await _outcome(registry, ctx, tool.name, "refused")
        return payload
    if result.after_commit and commit is None:
        # A realm that supplies no committer cannot defer work past a commit it never makes.
        await nested.rollback()
        logger.error("mcp tool %s deferred work without a committer", tool.name)
        await _outcome(registry, ctx, tool.name, "error")
        raise JsonRpcError(INTERNAL_ERROR, "Internal error")
    await nested.commit()
    # Before the realm's commit below, so the row and the write land together.
    await _outcome(registry, ctx, tool.name, "ok")
    if result.after_commit and commit is not None:
        # The realm's route seam: commit, then drain any follow-up the write staged
        # (get_session refuses a request that leaves one behind).
        try:
            await commit(ctx.session)
        except Exception as exc:
            await ctx.session.rollback()
            logger.error("mcp tool %s commit failed: %s", tool.name, type(exc).__name__)
            raise JsonRpcError(INTERNAL_ERROR, "Internal error") from None
        # Committed: a failing step is logged and the write still stands.
        for step in result.after_commit:
            try:
                await step()
            except Exception as exc:
                logger.warning(
                    "mcp tool %s post-commit step failed: %s", tool.name, type(exc).__name__
                )
    return payload


def _refusal(code: str, data: dict[str, Any] | None) -> ToolResult:
    return ToolResult({**(data or {}), "code": code}, is_error=True)


async def _outcome(registry: Registry, ctx: ToolContext, name: str, outcome: str) -> None:
    if registry.on_outcome is not None:
        await registry.on_outcome(ctx, name, outcome)


async def _get_prompt(
    params: dict[str, Any], registry: Registry, ctx: ToolContext
) -> dict[str, Any]:
    name = _str_param(params, "name")
    arguments = params.get("arguments", {})
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in arguments.items()
    ):
        raise JsonRpcError(INVALID_PARAMS, "Invalid params: arguments must map names to strings")
    prompt = next((p for p in registry.visible_prompts(ctx.scopes) if p.name == name), None)
    if prompt is None:
        raise JsonRpcError(INVALID_PARAMS, "Unknown prompt")
    if any(a.required and a.name not in arguments for a in prompt.arguments):
        raise JsonRpcError(INVALID_PARAMS, "Missing required prompt argument")
    if registry.on_call is not None:
        await registry.on_call(ctx, prompt.name)
    # A render only reads, but it runs in a savepoint as a tool does, so a failure part-way
    # leaves the transaction usable for the outcome row.
    nested = await ctx.session.begin_nested()
    try:
        messages = await prompt.render(ctx, arguments)
    except JsonRpcError:
        # A renderer refusing an argument value or its budget; its message is its own.
        await nested.rollback()
        await _outcome(registry, ctx, prompt.name, "refused")
        raise
    except Exception as exc:
        await nested.rollback()
        logger.error("mcp prompt %s failed: %s", prompt.name, type(exc).__name__)
        await _outcome(registry, ctx, prompt.name, "error")
        raise JsonRpcError(INTERNAL_ERROR, "Internal error") from None
    except BaseException:
        await nested.rollback()
        raise
    await nested.commit()
    await _outcome(registry, ctx, prompt.name, "ok")
    return {
        "description": prompt.description,
        "messages": [
            {"role": m.role, "content": {"type": "text", "text": m.text}} for m in messages
        ],
    }


def _app_state_redis(request: Request) -> Any:
    return getattr(request.app.state, "redis", None)


def mcp_endpoint(
    resolve: Resolver,
    registry: Registry,
    *,
    realm: Literal["operator", "patient"],
    allowed_origins: Callable[[], set[str]],
    get_redis: Callable[[Request], Any] = _app_state_redis,
    commit: Committer | None = None,
) -> Callable[..., Awaitable[Response]]:
    """Build the FastAPI POST handler for one realm.

    ``resolve`` authenticates the request and raises ``HTTPException`` to refuse; that exception
    propagates unchanged so the realm controls the status and headers (e.g. WWW-Authenticate).
    ``allowed_origins`` returns the normalised browser origins that may call this endpoint; a
    request with no ``Origin`` header (a server-side client) always passes the origin check.
    ``get_redis`` returns the realm's Redis client for a request (the default reads
    ``request.app.state.redis``; a realm mounted in a sub-app supplies its own).
    ``commit`` is the realm's commit-and-drain seam, required when a tool returns
    ``after_commit`` steps: the core commits through it, then runs the steps.

    A tool's own refusal (``ToolRefused``, including a stray ``HTTPException``) never leaves
    JSON-RPC; only the resolver's ``HTTPException`` does.
    """

    async def endpoint(
        request: Request,
        session: AsyncSession = Depends(get_session),
    ) -> Response:
        refused = origin_refusal(request, allowed_origins)
        if refused is not None:
            return refused

        credential = await resolve(request, session)

        if not request.headers.get("content-type", "").lower().startswith("application/json"):
            return _json(415, {"error": "unsupported_media_type"})
        try:
            body = await _read_body(request)
            rpc = parse_request(body)
        except JsonRpcError as err:
            return _json(413 if isinstance(err, BodyTooLarge) else 400, error_response(None, err))

        if rpc.is_notification:
            return _plain(202)

        ctx = ToolContext(
            realm=realm,
            credential_id=credential.credential_id,
            scopes=credential.scopes,
            session=session,
            redis=get_redis(request),
            now=datetime.now(UTC),
            extra=credential.extra,
        )
        try:
            result = await _dispatch(rpc, registry, ctx, commit)
        except JsonRpcError as err:
            return _json(200, error_response(rpc.id, err))
        return _json(200, result_response(rpc.id, result))

    return endpoint


async def _method_not_allowed() -> Response:
    return _plain(405, {"Allow": "POST"})


def add_mcp_routes(
    router: APIRouter | FastAPI,
    path: str,
    handler: Callable[..., Awaitable[Response]],
    **kwargs: Any,
) -> None:
    """Mount ``handler`` for POST at ``path``; GET and DELETE answer 405 with ``Allow: POST``."""
    router.add_api_route(path, handler, methods=["POST"], response_model=None, **kwargs)
    router.add_api_route(
        path,
        _method_not_allowed,
        methods=["GET", "DELETE"],
        response_model=None,
        include_in_schema=False,
    )
