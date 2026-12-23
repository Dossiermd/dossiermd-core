from app.main import app as inner
async def app(scope, receive, send):
    if scope["type"] in ("http", "websocket") and scope["path"].startswith("/api/"):
        scope = dict(scope, path=scope["path"][4:], raw_path=scope["raw_path"][4:])
    await inner(scope, receive, send)
