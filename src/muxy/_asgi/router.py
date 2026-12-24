"""HTTP+Websocket router/multiplexer implementation.

Inspired by go-chi/mux's Mux
"""

from typing import Literal, overload

from muxy.tree import (
    Dispatch,
    HTTPLeafKey,
    HTTPMethod,
    LeafKey,
    Middleware,
    Node,
    WebsocketMethod,
    add_route,
    build_dispatch,
    http_leaf_key,
    http_route,
    mount_tree,
    path_params,
    route_leaf_key,
)

from .types import (
    ASGIHandler,
    ASGIHTTPHandler,
    ASGIWebsocketHandler,
    HTTPReceive,
    HTTPScope,
    HTTPSend,
    LifespanReceive,
    LifespanScope,
    LifespanSend,
    LifespanShutdownCompleteEvent,
    LifespanStartupCompleteEvent,
    LifespanStartupFailedEvent,
    WebsocketCloseEvent,
    WebsocketReceive,
    WebsocketScope,
    WebsocketSend,
)


async def _reject_websocket(
    scope: WebsocketScope, receive: WebsocketReceive, send: WebsocketSend
) -> None:
    await send(WebsocketCloseEvent(type="websocket.close"))


class Router:
    __slots__ = ("_dispatch", "_tree")
    _tree: Node[ASGIHandler]
    _dispatch: Dispatch[ASGIHandler] | None

    def __init__(
        self,
        *,
        not_found_handler: ASGIHTTPHandler | None = None,
        method_not_allowed_handler: ASGIHTTPHandler | None = None,
    ) -> None:
        self._tree = Node(
            not_found_handler=not_found_handler,
            method_not_allowed_handler=method_not_allowed_handler,
        )
        self._dispatch = None

    @overload
    async def __call__(
        self, scope: HTTPScope, receive: HTTPReceive, send: HTTPSend
    ) -> None: ...
    @overload
    async def __call__(
        self, scope: WebsocketScope, receive: WebsocketReceive, send: WebsocketSend
    ) -> None: ...
    @overload
    async def __call__(
        self, scope: LifespanScope, receive: LifespanReceive, send: LifespanSend
    ) -> None: ...
    async def __call__(
        self,
        scope: HTTPScope | WebsocketScope | LifespanScope,
        receive: HTTPReceive | WebsocketReceive | LifespanReceive,
        send: HTTPSend | WebsocketSend | LifespanSend,
    ) -> None:
        if scope["type"] == "lifespan":
            await self._handle_lifespan(receive, send)  # ty: ignore[invalid-argument-type]
        else:
            path = scope.get("path", "")
            handler, params, route = (
                self._handler(http_leaf_key(scope["method"]), path)
                if scope["type"] == "http"
                else self._handler(LeafKey.WEBSOCKET, path)
            )
            with path_params.set(params), http_route.set(route):
                await handler(scope, receive, send)  # ty: ignore[invalid-argument-type]  - is correct just want to avoid casting

    async def _handle_lifespan(
        self, receive: LifespanReceive, send: LifespanSend
    ) -> None:
        """Handle ASGI lifespan events."""
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                try:
                    self.finalize()
                    await send(
                        LifespanStartupCompleteEvent(type="lifespan.startup.complete")
                    )
                except Exception as e:  # noqa: BLE001  - ASGI requires reporting any failure
                    await send(
                        LifespanStartupFailedEvent(
                            type="lifespan.startup.failed", message=str(e)
                        )
                    )
                    return
            elif message["type"] == "lifespan.shutdown":
                await send(
                    LifespanShutdownCompleteEvent(type="lifespan.shutdown.complete")
                )
                return

    def _check_mutable(self) -> None:
        if self._dispatch is not None:
            msg = "Router is already finalised"
            raise RuntimeError(msg)

    def finalize(self) -> None:
        """Freeze registrations and compose middleware once per route.

        Called automatically at ASGI lifespan startup. Repeated calls are harmless.
        A finalised router can still be mounted into another router.
        """
        if self._dispatch is None:
            self._dispatch = build_dispatch(self._tree, _reject_websocket)

    @overload
    def _handler(
        self, method: HTTPLeafKey, path: str
    ) -> tuple[ASGIHTTPHandler, dict[str, str], str]: ...
    @overload
    def _handler(
        self, method: Literal[LeafKey.WEBSOCKET], path: str
    ) -> tuple[ASGIWebsocketHandler, dict[str, str], str]: ...
    def _handler(
        self, method: LeafKey, path: str
    ) -> tuple[ASGIHandler, dict[str, str], str]:
        """Returns the handler to use for the request."""
        # path is unescaped by the rsgi server, so we don't need to use urllib.parse.(un)quote
        if self._dispatch is None:
            msg = "Call finalize() before dispatch"
            raise RuntimeError(msg)
        return self._dispatch(path, method)

    def handle(
        self,
        path: str,
        handler: ASGIHandler,
        middleware: tuple[Middleware[ASGIHandler], ...] = (),
    ) -> None:
        """Register a fallback for both HTTP and WebSocket requests at path.

        More specific registrations take precedence. Use method(None, ...) for
        a fallback that only handles HTTP.
        """
        self._check_mutable()
        self._tree = add_route(self._tree, LeafKey.ANY, path, handler, middleware)

    @overload
    def method(
        self,
        method: HTTPMethod | None,
        path: str,
        handler: ASGIHTTPHandler,
        middleware: tuple[Middleware[ASGIHandler], ...] = (),
    ) -> None: ...
    @overload
    def method(
        self,
        method: WebsocketMethod,
        path: str,
        handler: ASGIWebsocketHandler,
        middleware: tuple[Middleware[ASGIHandler], ...] = (),
    ) -> None: ...
    def method(
        self,
        method: HTTPMethod | WebsocketMethod | None,
        path: str,
        handler: ASGIHandler,
        middleware: tuple[Middleware[ASGIHandler], ...] = (),
    ) -> None:
        """Registers handler in tree at path for method, with optional middleware."""
        self._check_mutable()
        self._tree = add_route(
            self._tree,
            route_leaf_key(method),
            path,
            handler,
            middleware,
        )

    def connect(
        self,
        path: str,
        handler: ASGIHTTPHandler,
        middleware: tuple[Middleware[ASGIHandler], ...] = (),
    ) -> None:
        """Registers http handler in tree at path for CONNECT, with optional middleware."""
        self.method("CONNECT", path, handler, middleware)

    def delete(
        self,
        path: str,
        handler: ASGIHTTPHandler,
        middleware: tuple[Middleware[ASGIHandler], ...] = (),
    ) -> None:
        """Registers http handler in tree at path for DELETE, with optional middleware."""
        self.method("DELETE", path, handler, middleware)

    def get(
        self,
        path: str,
        handler: ASGIHTTPHandler,
        middleware: tuple[Middleware[ASGIHandler], ...] = (),
    ) -> None:
        """Registers http handler in tree at path for GET, with optional middleware."""
        self.method("GET", path, handler, middleware)

    def head(
        self,
        path: str,
        handler: ASGIHTTPHandler,
        middleware: tuple[Middleware[ASGIHandler], ...] = (),
    ) -> None:
        """Registers http handler in tree at path for HEAD, with optional middleware."""
        self.method("HEAD", path, handler, middleware)

    def options(
        self,
        path: str,
        handler: ASGIHTTPHandler,
        middleware: tuple[Middleware[ASGIHandler], ...] = (),
    ) -> None:
        """Registers http handler in tree at path for OPTIONS, with optional middleware."""
        self.method("OPTIONS", path, handler, middleware)

    def patch(
        self,
        path: str,
        handler: ASGIHTTPHandler,
        middleware: tuple[Middleware[ASGIHandler], ...] = (),
    ) -> None:
        """Registers http handler in tree at path for PATCH, with optional middleware."""
        self.method("PATCH", path, handler, middleware)

    def post(
        self,
        path: str,
        handler: ASGIHTTPHandler,
        middleware: tuple[Middleware[ASGIHandler], ...] = (),
    ) -> None:
        """Registers http handler in tree at path for POST, with optional middleware."""
        self.method("POST", path, handler, middleware)

    def put(
        self,
        path: str,
        handler: ASGIHTTPHandler,
        middleware: tuple[Middleware[ASGIHandler], ...] = (),
    ) -> None:
        """Registers http handler in tree at path for PUT, with optional middleware."""
        self.method("PUT", path, handler, middleware)

    def trace(
        self,
        path: str,
        handler: ASGIHTTPHandler,
        middleware: tuple[Middleware[ASGIHandler], ...] = (),
    ) -> None:
        """Registers http handler in tree at path for TRACE, with optional middleware."""
        self.method("TRACE", path, handler, middleware)

    def websocket(
        self,
        path: str,
        handler: ASGIWebsocketHandler,
        middleware: tuple[Middleware[ASGIHandler], ...] = (),
    ) -> None:
        """Registers websocket handler in tree at path, with optional middleware."""
        self.method("WEBSOCKET", path, handler, middleware)

    def not_found(self, handler: ASGIHTTPHandler) -> None:
        """Registers http handler for paths that can't be found."""
        self._check_mutable()
        if self._tree.not_found_handler is not None:
            msg = "not found handler is already set"
            raise ValueError(msg)
        self._tree = self._tree.update(not_found_handler=handler)

    def method_not_allowed(self, handler: ASGIHTTPHandler) -> None:
        """Registers http handler for paths where the method is unresolved."""
        self._check_mutable()
        if self._tree.method_not_allowed_handler is not None:
            msg = "method not allowed handler is already set"
            raise ValueError(msg)
        self._tree = self._tree.update(method_not_allowed_handler=handler)

    def use(self, *middleware: Middleware[ASGIHandler]) -> None:
        """Adds middleware to tree."""
        self._check_mutable()
        self._tree = self._tree.update(middleware=self._tree.middleware + middleware)

    def mount(self, path: str, router: Router) -> None:
        """Merges in another router at path."""
        self._check_mutable()
        if path.endswith("/") and path != "/":
            msg = "mount path cannot end in /"
            raise ValueError(msg)
        self._tree = mount_tree(path, self._tree, router._tree)
