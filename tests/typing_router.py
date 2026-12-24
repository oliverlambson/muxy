"""Checked by ty. Unused ignores are errors, so rejected calls must stay rejected."""

from collections.abc import Mapping
from typing import assert_type

from muxy import Router, path_params
from muxy.middleware.compress import compress
from muxy.middleware.otel import otel
from muxy.middleware.proxy_headers import proxy_headers
from muxy.rsgi import (
    RSGIDualHandler,
    RSGIHandler,
    RSGIHTTPHandler,
    RSGIWebsocketHandler,
    WebsocketProtocol,
)
from muxy.tree import LeafKey


def check_path_params() -> None:
    assert_type(path_params.get(), Mapping[str, str])


def check_middleware(
    http: RSGIHTTPHandler, ws: RSGIWebsocketHandler, dual: RSGIDualHandler
) -> None:
    def http_only(handler: RSGIHTTPHandler) -> RSGIHTTPHandler:
        return handler

    def ws_only(handler: RSGIWebsocketHandler) -> RSGIWebsocketHandler:
        return handler

    def switch(handler: RSGIHandler) -> RSGIHandler:
        return ws

    router = Router()
    router.get("/both", http, middleware=(http_only,))
    router.websocket("/both", ws, middleware=(ws_only,))
    router.method("POST", "/both", http, middleware=(http_only,))
    router.method(None, "/any", http, middleware=(http_only,))
    router.method("WEBSOCKET", "/other", ws, middleware=(ws_only,))
    assert_type(router._handler(LeafKey.GET, "/both")[0], RSGIHTTPHandler)
    assert_type(router._handler(LeafKey.WEBSOCKET, "/both")[0], RSGIWebsocketHandler)

    router.get("/switched", http, middleware=(switch,))  # ty: ignore[invalid-argument-type]
    router.websocket("/ws", ws, middleware=(http_only,))  # ty: ignore[invalid-argument-type]
    router.method(None, "/any", http, middleware=(ws_only,))  # ty: ignore[no-matching-overload]
    router.method("WEBSOCKET", "/ws", ws, middleware=(switch,))  # ty: ignore[no-matching-overload]

    router.use(http_only)  # ty: ignore[invalid-argument-type]
    router.use(ws_only)  # ty: ignore[invalid-argument-type]
    router.use(switch)  # ty: ignore[invalid-argument-type]
    router.handle("/app", http)  # ty: ignore[invalid-argument-type]
    router.handle("/app", ws)  # ty: ignore[invalid-argument-type]
    router.handle("/app", dual, middleware=(switch,))  # ty: ignore[invalid-argument-type]

    for middleware in (
        compress(),
        otel(),
        proxy_headers(trusted_proxies=frozenset({"*"})),
    ):
        router.use(middleware)
        router.get("/both", http, middleware=(middleware,))
        router.websocket("/both", ws, middleware=(middleware,))
        router.handle("/app", dual, middleware=(middleware,))
        router.handle("/wrapped", middleware(dual))
        assert_type(middleware(dual), RSGIDualHandler)
        assert_type(middleware(http), RSGIHTTPHandler)
        assert_type(middleware(ws), RSGIWebsocketHandler)


def check_websocket_close(proto: WebsocketProtocol) -> None:
    assert_type(proto.close(), None)
    assert_type(proto.close(403), None)
