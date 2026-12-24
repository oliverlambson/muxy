"""Exercise the private ASGI adapter's side of the shared route lookup."""

from unittest.mock import AsyncMock, Mock

import pytest


@pytest.mark.filterwarnings(
    "ignore:The implementation of muxy-asgi is incomplete:UserWarning"
)
@pytest.mark.asyncio
async def test_cached_path_params_are_read_only() -> None:
    from muxy._asgi import Router, path_params
    from muxy._asgi.types import HTTPReceive, HTTPScope, HTTPSend

    seen: list[str | None] = []

    async def handler(scope: HTTPScope, receive: HTTPReceive, send: HTTPSend) -> None:
        params = path_params.get()
        with pytest.raises(TypeError):
            params["path"] = "other"  # ty: ignore[invalid-assignment]
        seen.append(params.get("path"))

    router = Router(not_found_handler=handler, method_not_allowed_handler=handler)
    router.get("/files/{path...}", handler)
    router.finalize()
    for _ in range(2):
        scope = HTTPScope(
            type="http",
            version="3.0",
            http_version="1.1",
            method="GET",
            scheme="http",
            path="/files/a/b",
            query_string=b"",
            headers=[],
        )
        await router(scope, AsyncMock(), AsyncMock())
    assert seen == ["a/b", "a/b"]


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


@pytest.mark.filterwarnings(
    "ignore:The implementation of muxy-asgi is incomplete:UserWarning"
)
@pytest.mark.asyncio
async def test_lifespan_composes_mounted_middleware_once() -> None:
    from muxy._asgi import Router
    from muxy._asgi.types import ASGIHandler, HTTPScope

    handler = AsyncMock()
    built: list[ASGIHandler] = []

    def middleware(inner: ASGIHandler) -> ASGIHandler:
        built.append(inner)
        return inner

    child = Router(not_found_handler=handler, method_not_allowed_handler=handler)
    child.use(middleware)
    child.get("/room", handler)
    child.finalize()
    parent = Router(not_found_handler=handler, method_not_allowed_handler=handler)
    parent.mount("/api", child)
    scope = HTTPScope(
        type="http",
        version="3.0",
        http_version="1.1",
        method="GET",
        scheme="http",
        path="/api/room",
        query_string=b"",
        headers=[],
    )
    with pytest.raises(RuntimeError, match="finalize"):
        await parent(scope, AsyncMock(), AsyncMock())
    receive = AsyncMock(
        side_effect=[{"type": "lifespan.startup"}, {"type": "lifespan.shutdown"}]
    )
    await parent({"type": "lifespan", "version": "3.0"}, receive, AsyncMock())
    assert built == [handler, handler]

    parent.finalize()
    with pytest.raises(RuntimeError, match="finalised"):
        parent.get("/new", handler)
    for _ in range(2):
        await parent(scope, AsyncMock(), AsyncMock())
    assert handler.await_count == 2
    assert built == [handler, handler]


@pytest.mark.filterwarnings(
    "ignore:The implementation of muxy-asgi is incomplete:UserWarning"
)
@pytest.mark.asyncio
async def test_failed_middleware_setup_reports_lifespan_failure() -> None:
    from muxy._asgi import Router

    handler, send = AsyncMock(), AsyncMock()
    router = Router(not_found_handler=handler, method_not_allowed_handler=handler)
    router.get("/", handler, middleware=(Mock(return_value=None),))
    receive = AsyncMock(return_value={"type": "lifespan.startup"})
    await router({"type": "lifespan", "version": "3.0"}, receive, send)
    send.assert_awaited_once_with(
        {
            "type": "lifespan.startup.failed",
            "message": "Middleware must return a handler",
        }
    )
    handler.assert_not_awaited()
