"""HTTP+Websocket router/multiplexer implementation.

Inspired by go-chi/mux's Mux
"""

from asyncio import AbstractEventLoop
from functools import reduce
from typing import Literal, cast, overload

from .rsgi import (
    HTTPProtocol,
    HTTPScope,
    RouterMiddleware,
    RSGIDualHandler,
    RSGIHandler,
    RSGIHTTPHandler,
    RSGIWebsocketHandler,
    Scope,
    WebsocketProtocol,
    WebsocketScope,
)
from .tree import (
    HTTPLeafKey,
    HTTPMethod,
    LeafKey,
    Middleware,
    Node,
    WebsocketMethod,
    add_route,
    finalize_tree,
    find_handler,
    http_leaf_key,
    http_route,
    mount_tree,
    path_params,
)

# --- IMPLEMENTATION -----------------------------------------------------------
type HTTPMiddleware = Middleware[RSGIHTTPHandler]
type WebsocketMiddleware = Middleware[RSGIWebsocketHandler]


def _tree_middleware(
    middleware: tuple[HTTPMiddleware | WebsocketMiddleware, ...],
) -> tuple[Middleware[RSGIHandler], ...]:
    # The generic tree stores both protocols together. Registration checks the
    # middleware against its leaf, and lookup always returns the pair together.
    return cast(tuple[Middleware[RSGIHandler], ...], middleware)


async def _reject_websocket(scope: WebsocketScope, proto: WebsocketProtocol) -> None:
    proto.close(403)


class Router:
    __slots__ = ("_finalized", "_tree")
    _tree: Node[RSGIHandler]
    _finalized: bool

    def __init__(
        self,
        *,
        not_found_handler: RSGIHTTPHandler | None = None,
        method_not_allowed_handler: RSGIHTTPHandler | None = None,
    ) -> None:
        self._tree = Node(
            not_found_handler=not_found_handler,
            method_not_allowed_handler=method_not_allowed_handler,
        )
        self._finalized = False

    @overload
    async def __rsgi__(self, scope: HTTPScope, proto: HTTPProtocol) -> None: ...
    @overload
    async def __rsgi__(
        self, scope: WebsocketScope, proto: WebsocketProtocol
    ) -> None: ...
    async def __rsgi__(
        self, scope: Scope, proto: HTTPProtocol | WebsocketProtocol
    ) -> None:
        handler, params, route = (
            self._handler(http_leaf_key(scope.method), scope.path)
            if scope.proto == "http"
            else self._handler(LeafKey.WEBSOCKET, scope.path)
        )
        with path_params.set(params), http_route.set(route):
            await handler(scope, proto)  # ty: ignore[invalid-argument-type]  -- handler matches scope.proto

    @overload
    def _handler(
        self, method: HTTPLeafKey, path: str
    ) -> tuple[RSGIHTTPHandler, dict[str, str], str]: ...
    @overload
    def _handler(
        self, method: Literal[LeafKey.WEBSOCKET], path: str
    ) -> tuple[RSGIWebsocketHandler, dict[str, str], str]: ...
    def _handler(
        self, method: LeafKey, path: str
    ) -> tuple[RSGIHandler, dict[str, str], str]:
        """Returns the handler to use for the request."""
        # path is unescaped by the rsgi server, so we don't need to use urllib.parse.(un)quote
        handler, middleware, params, route = find_handler(path, method, self._tree)
        if handler is None:
            return _reject_websocket, {}, ""
        wrapped_handler = reduce(lambda h, m: m(h), reversed(middleware), handler)
        return wrapped_handler, params, route

    def handle(
        self,
        path: str,
        handler: RSGIDualHandler,
        middleware: tuple[RouterMiddleware, ...] = (),
    ) -> None:
        """Register a fallback for both HTTP and WebSocket requests at path.

        More specific registrations take precedence. Use method(None, ...) for
        a fallback that only handles HTTP.
        """
        self._tree = add_route(
            self._tree, LeafKey.ANY, path, handler, _tree_middleware(middleware)
        )

    @overload
    def method(
        self,
        method: HTTPMethod | None,
        path: str,
        handler: RSGIHTTPHandler,
        middleware: tuple[HTTPMiddleware, ...] = (),
    ) -> None: ...
    @overload
    def method(
        self,
        method: WebsocketMethod,
        path: str,
        handler: RSGIWebsocketHandler,
        middleware: tuple[WebsocketMiddleware, ...] = (),
    ) -> None: ...
    def method(
        self,
        method: HTTPMethod | WebsocketMethod | None,
        path: str,
        handler: RSGIHandler,
        middleware: tuple[HTTPMiddleware, ...] | tuple[WebsocketMiddleware, ...] = (),
    ) -> None:
        """Register a handler for one method. None matches any HTTP method."""
        self._tree = add_route(
            self._tree,
            LeafKey(method) if method is not None else LeafKey.ANY_HTTP,
            path,
            handler,
            _tree_middleware(middleware),
        )

    def connect(
        self,
        path: str,
        handler: RSGIHTTPHandler,
        middleware: tuple[HTTPMiddleware, ...] = (),
    ) -> None:
        """Registers http handler in tree at path for CONNECT, with optional middleware."""
        self.method("CONNECT", path, handler, middleware)

    def delete(
        self,
        path: str,
        handler: RSGIHTTPHandler,
        middleware: tuple[HTTPMiddleware, ...] = (),
    ) -> None:
        """Registers http handler in tree at path for DELETE, with optional middleware."""
        self.method("DELETE", path, handler, middleware)

    def get(
        self,
        path: str,
        handler: RSGIHTTPHandler,
        middleware: tuple[HTTPMiddleware, ...] = (),
    ) -> None:
        """Registers http handler in tree at path for GET, with optional middleware."""
        self.method("GET", path, handler, middleware)

    def head(
        self,
        path: str,
        handler: RSGIHTTPHandler,
        middleware: tuple[HTTPMiddleware, ...] = (),
    ) -> None:
        """Registers http handler in tree at path for HEAD, with optional middleware."""
        self.method("HEAD", path, handler, middleware)

    def options(
        self,
        path: str,
        handler: RSGIHTTPHandler,
        middleware: tuple[HTTPMiddleware, ...] = (),
    ) -> None:
        """Registers http handler in tree at path for OPTIONS, with optional middleware."""
        self.method("OPTIONS", path, handler, middleware)

    def patch(
        self,
        path: str,
        handler: RSGIHTTPHandler,
        middleware: tuple[HTTPMiddleware, ...] = (),
    ) -> None:
        """Registers http handler in tree at path for PATCH, with optional middleware."""
        self.method("PATCH", path, handler, middleware)

    def post(
        self,
        path: str,
        handler: RSGIHTTPHandler,
        middleware: tuple[HTTPMiddleware, ...] = (),
    ) -> None:
        """Registers http handler in tree at path for POST, with optional middleware."""
        self.method("POST", path, handler, middleware)

    def put(
        self,
        path: str,
        handler: RSGIHTTPHandler,
        middleware: tuple[HTTPMiddleware, ...] = (),
    ) -> None:
        """Registers http handler in tree at path for PUT, with optional middleware."""
        self.method("PUT", path, handler, middleware)

    def trace(
        self,
        path: str,
        handler: RSGIHTTPHandler,
        middleware: tuple[HTTPMiddleware, ...] = (),
    ) -> None:
        """Registers http handler in tree at path for TRACE, with optional middleware."""
        self.method("TRACE", path, handler, middleware)

    def websocket(
        self,
        path: str,
        handler: RSGIWebsocketHandler,
        middleware: tuple[WebsocketMiddleware, ...] = (),
    ) -> None:
        """Registers websocket handler in tree at path, with optional middleware."""
        self.method("WEBSOCKET", path, handler, middleware)

    def not_found(self, handler: RSGIHTTPHandler) -> None:
        """Registers http handler for paths that can't be found."""
        if self._tree.not_found_handler is not None:
            msg = "not found handler is already set"
            raise ValueError(msg)
        self._tree = self._tree.update(not_found_handler=handler)

    def method_not_allowed(self, handler: RSGIHTTPHandler) -> None:
        """Registers http handler for paths where the method is unresolved."""
        if self._tree.method_not_allowed_handler is not None:
            msg = "method not allowed handler is already set"
            raise ValueError(msg)
        self._tree = self._tree.update(method_not_allowed_handler=handler)

    def use(self, *middleware: RouterMiddleware) -> None:
        """Wrap all routes, including mounted routes, preserving each protocol."""
        self._tree = self._tree.update(
            middleware=self._tree.middleware + _tree_middleware(middleware)
        )

    def mount(self, path: str, router: Router) -> None:
        """Merges in another router at path."""
        if path.endswith("/") and path != "/":
            msg = "mount path cannot end in /"
            raise ValueError(msg)
        self._tree = mount_tree(path, self._tree, router._tree)

    def finalize(self) -> None:
        """Finalize the router tree.

        Cascades not_found_handler, method_not_allowed_handler, and middleware
        down through the routing tree. Idempotent - safe to call multiple times.

        This is called automatically by __rsgi_init__ at server startup, but can
        be called manually before forking workers to avoid re-finalization overhead.
        """
        if self._finalized:
            return
        if self._tree.not_found_handler is None:
            msg = "Router does not have not_found_handler"
            raise ValueError(msg)
        if self._tree.method_not_allowed_handler is None:
            msg = "Router does not have method_not_allowed_handler"
            raise ValueError(msg)
        self._tree = finalize_tree(
            self._tree,
            self._tree.not_found_handler,
            self._tree.method_not_allowed_handler,
            (),
        )
        self._finalized = True

    def __rsgi_init__(self, loop: AbstractEventLoop) -> None:
        """Called by RSGI server at startup. Finalizes the router tree."""
        self.finalize()
