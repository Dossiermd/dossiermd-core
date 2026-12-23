# round 15
ui() { python3 .github/smoke/ui.py "$@"; }
H() { echo "=== $1"; }
go() { adb shell am start -W -n com.dossiermd/.MainActivity --es nav_route "$1" >/dev/null; sleep 4; }
cat > /tmp/of.patch <<'PP'
diff --git a/app/api/documents.py b/app/api/documents.py
index 49e827ab..2758c248 100644
--- a/app/api/documents.py
+++ b/app/api/documents.py
@@ -1182,6 +1182,8 @@ async def download_document(
     from app.services.file_safety import file_response_headers
     from app.services.file_snapshot import capture_servable_file, decrypt_file_snapshot
 
+    # Reading a sealed file name added its audit row; the capture takes no pending state.
+    await session.flush()
     snapshot = await capture_servable_file(
         session, family_id=document.family_id, file_id=document.id, kind="document"
     )
diff --git a/app/api/members.py b/app/api/members.py
index 16d07b00..70546f9a 100644
--- a/app/api/members.py
+++ b/app/api/members.py
@@ -984,6 +984,8 @@ async def get_member_photo(
 
     await acquire_family_crypto_lock(session, family_id, blocking=True)
     await _get_member(session, family_id, member_id)
+    # Reading a sealed name added its audit row; the capture takes no pending state.
+    await session.flush()
     snapshot = await capture_servable_file(
         session, family_id=family_id, file_id=member_id, kind="member_photo"
     )
PP
git apply /tmp/of.patch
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
ui "tap=Retry preview" sleep=9; H pdf; ui show shot=/tmp/r/1.png; ui key=4 sleep=2 "tap=Retry preview" sleep=8; H pdf2; ui show shot=/tmp/r/2.png | head -14; ui "tap=Open" sleep=6; H open; ui show shot=/tmp/r/3.png | head -14
grep "request failed" /tmp/out/server.log | cut -c1-120
