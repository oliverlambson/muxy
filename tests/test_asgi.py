"""Exercise the private ASGI adapter's side of the shared route lookup."""

from unittest.mock import AsyncMock

import pytest


@pytest.mark.filterwarnings(
    "ignore:The implementation of muxy-asgi is incomplete:UserWarning"
)
@pytest.mark.asyncio
async def test_websocket_dispatch() -> None:
    from muxy._asgi import Router
    from muxy._asgi.types import WebsocketScope

    http = AsyncMock()
    dual = AsyncMock()
    router = Router(not_found_handler=http, method_not_allowed_handler=http)
    router.method(None, "/any", http)
    router.get("/get", http)
    router.handle("/both", dual)
    router.finalize()

    async def upgrade(path: str) -> AsyncMock:
        scope = WebsocketScope(
            type="websocket",
            version="3.0",
            http_version="1.1",
            scheme="ws",
            path=path,
            query_string=b"",
            headers=[],
        )
        send = AsyncMock()
        await router(scope, AsyncMock(), send)
        return send

    for path in ("/any", "/get", "/missing"):
        send = await upgrade(path)
        send.assert_awaited_once_with({"type": "websocket.close"})
    http.assert_not_awaited()
    dual.assert_not_awaited()

    await upgrade("/both")
    dual.assert_awaited_once()
