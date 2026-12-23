# round 8
ui() { python3 .github/smoke/ui.py "$@"; }
H() { echo "=== $1"; }
go() { adb shell am start -W -n com.dossiermd/.MainActivity --es nav_route "$1" >/dev/null; sleep 4; }
cat > .github/smoke/wrap_api.py <<'PY'
from app.main import app as inner
import httpx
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
PY
. .github/smoke/be.env; export DM_EXPORT_DIR=/tmp/exports
P=$(pgrep -f 'uvicorn wrap_api:app'); kill $P; sleep 4; pgrep -f 'uvicorn wrap_api:app' && kill -9 $P
PYTHONPATH=.github/smoke:. nohup .venv/bin/uvicorn wrap_api:app --host 0.0.0.0 --port 7443 --ssl-keyfile /tmp/tls/s.key --ssl-certfile /tmp/tls/s.pem --no-access-log >/tmp/out/server.log 2>&1 </dev/null &
sleep 25; tail -2 /tmp/out/server.log | cut -c1-200
ui "tap=Retry" sleep=8; H up; ui show | grep -v "TextView \[185"; ui "tap=Upload" sleep=6; H uploaded; ui show shot=/tmp/r/3.png
grep -v '"route_template"' /tmp/out/server.log | tail -20 | cut -c1-300
