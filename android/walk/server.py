"""The server the walk uses: the real app under /api, as the web proxy serves it, with the document
parser running in this process instead of in its own sandboxed container."""

import httpx

from app.main import app as inner
from app.services import parser_client
from parser_runner.main import create_app
from tests.parser_runner_helpers import LocalContractRuntime

_t = "synthetic-parser-service-token-32-bytes"
_p = create_app(runtime=LocalContractRuntime(), token=_t)
_c = parser_client.ParserClient("http://parser-unit", _t, transport=httpx.ASGITransport(app=_p))
parser_client.get_parser_client = lambda: _c
_life = None


async def app(scope, receive, send):
    global _life
    if scope["type"] == "http" and _life is None:
        _life = _p.router.lifespan_context(_p)
        await _life.__aenter__()
    if scope["type"] in ("http", "websocket") and scope["path"].startswith("/api/"):
        scope = dict(scope, path=scope["path"][4:], raw_path=scope["raw_path"][4:])
    await inner(scope, receive, send)
