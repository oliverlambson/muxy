import asyncio
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from typing import Protocol

import pytest
from conftest import (
    MockHTTPProtocol,
    MockWebsocketProtocol,
    MockWebsocketScope,
    mock_scope,
)

from muxy.middleware.compress import compress
from muxy.middleware.otel import otel
from muxy.middleware.proxy_headers import proxy_headers
from muxy.router import Router, http_route, path_params
from muxy.rsgi import (
    HTTPProtocol,
    HTTPScope,
    RouterMiddleware,
    RSGIHTTPHandler,
    RSGIWebsocketHandler,
    Scope,
    WebsocketProtocol,
    WebsocketScope,
)
from muxy.tree import format_routes

mock_proto = MockHTTPProtocol()


class Handler[S, P](Protocol):
    async def __call__(self, scope: S, proto: P, /) -> None: ...


# --- HTTP method tests --------------------------------------------------------
@pytest.mark.parametrize(
    "method_name,http_method",
    [
        ("get", "GET"),
        ("post", "POST"),
        ("put", "PUT"),
        ("patch", "PATCH"),
        ("delete", "DELETE"),
        ("head", "HEAD"),
        ("options", "OPTIONS"),
        ("connect", "CONNECT"),
        ("trace", "TRACE"),
    ],
)
@pytest.mark.asyncio
async def test_router_http_methods(method_name: str, http_method: str) -> None:
    """Test each HTTP method convenience method registers and matches correctly."""
    called: list[str] = []

    async def handler(s: HTTPScope, p: HTTPProtocol) -> None:
        called.append(http_method)

    async def not_found(s: HTTPScope, p: HTTPProtocol) -> None:
        called.append("404")

    async def method_not_allowed(s: HTTPScope, p: HTTPProtocol) -> None:
        called.append("405")

    router = Router()
    getattr(router, method_name)("/test", handler)
    router.not_found(not_found)  # required for router init
    router.method_not_allowed(method_not_allowed)  # required for router init
    router.finalize()

    await router.__rsgi__(mock_scope("/test", http_method), mock_proto)
    assert called == [http_method]


@pytest.mark.asyncio
async def test_router_method_generic() -> None:
    """Test the generic method() registration."""
    called: list[str] = []

    async def handler(s: HTTPScope, p: HTTPProtocol) -> None:
        called.append("handler")

    async def not_found(s: HTTPScope, p: HTTPProtocol) -> None:
        called.append("404")

    async def method_not_allowed(s: HTTPScope, p: HTTPProtocol) -> None:
        called.append("405")

    router = Router()
    router.method("PUT", "/test", handler)
    router.not_found(not_found)
    router.method_not_allowed(method_not_allowed)
    router.finalize()

    await router.__rsgi__(mock_scope("/test", "PUT"), mock_proto)
    assert called == ["handler"]


# --- Path params tests --------------------------------------------------------
@pytest.mark.parametrize(
    ("path", "method", "expected"),
    [
        ("/users/42", "GET", {"id": "42"}),
        ("/users/42", "POST", {"id": "42"}),  # 405
        ("/health", "GET", {}),
        ("/missing", "GET", {}),  # 404
    ],
)
@pytest.mark.asyncio
async def test_cached_path_params_are_read_only(
    path: str, method: str, expected: dict[str, str]
) -> None:
    seen: list[Mapping[str, str]] = []

    async def handler(scope: HTTPScope, proto: HTTPProtocol) -> None:
        params = path_params.get()
        with pytest.raises(TypeError):
            params["extra"] = "request-specific"  # ty: ignore[invalid-assignment]
        assert dict(params).pop("id", None) == expected.get("id")
        seen.append(params)

    router = Router(not_found_handler=handler, method_not_allowed_handler=handler)
    router.get("/users/{id}", handler)
    router.get("/health", handler)
    router.finalize()

    for _ in range(2):
        await router.__rsgi__(mock_scope(path, method), mock_proto)
    assert seen == [expected, expected]


@pytest.mark.asyncio
async def test_websocket_middleware_gets_read_only_path_params() -> None:
    seen: dict[str, str] = {}

    def middleware(handler: RSGIWebsocketHandler) -> RSGIWebsocketHandler:
        async def wrapped(scope: WebsocketScope, proto: WebsocketProtocol) -> None:
            with pytest.raises(TypeError):
                path_params.get()["room"] = "other"  # ty: ignore[invalid-assignment]
            await asyncio.sleep(0)
            await handler(scope, proto)

        return wrapped

    async def ws(scope: WebsocketScope, proto: WebsocketProtocol) -> None:
        seen[scope.query_string] = path_params.get()["room"]

    async def http(scope: HTTPScope, proto: HTTPProtocol) -> None:
        pytest.fail("Unexpected HTTP dispatch")

    router = Router(not_found_handler=http, method_not_allowed_handler=http)
    router.websocket("/{room}", ws, middleware=(middleware,))
    router.finalize()

    async def connect(room: str, client: str) -> None:
        scope = MockWebsocketScope(path=f"/{room}", query_string=client)
        await router.__rsgi__(scope, MockWebsocketProtocol())

    await asyncio.gather(
        connect("a", "first"), connect("a", "second"), connect("b", "third")
    )
    assert seen == {"first": "a", "second": "a", "third": "b"}


@pytest.mark.asyncio
async def test_path_params_wildcard() -> None:
    """Test wildcard path parameter extraction."""
    captured_params: list[Mapping[str, str]] = []

    async def handler(s: HTTPScope, p: HTTPProtocol) -> None:
        captured_params.append(path_params.get())

    async def not_found(s: HTTPScope, p: HTTPProtocol) -> None:
        pass

    async def method_not_allowed(s: HTTPScope, p: HTTPProtocol) -> None:
        pass

    router = Router()
    router.get("/user/{id}", handler)
    router.not_found(not_found)
    router.method_not_allowed(method_not_allowed)
    router.finalize()

    await router.__rsgi__(mock_scope("/user/42", "GET"), mock_proto)
    assert captured_params == [{"id": "42"}]


@pytest.mark.asyncio
async def test_path_params_multiple() -> None:
    """Test multiple wildcard parameters."""
    captured_params: list[Mapping[str, str]] = []

    async def handler(s: HTTPScope, p: HTTPProtocol) -> None:
        captured_params.append(path_params.get())

    async def not_found(s: HTTPScope, p: HTTPProtocol) -> None:
        pass

    async def method_not_allowed(s: HTTPScope, p: HTTPProtocol) -> None:
        pass

    router = Router()
    router.get("/user/{id}/transaction/{tx}", handler)
    router.not_found(not_found)
    router.method_not_allowed(method_not_allowed)
    router.finalize()

    await router.__rsgi__(mock_scope("/user/1/transaction/2", "GET"), mock_proto)
    assert captured_params == [{"id": "1", "tx": "2"}]


@pytest.mark.asyncio
async def test_path_params_catchall() -> None:
    """Test catch-all path parameter extraction."""
    captured_params: list[Mapping[str, str]] = []

    async def handler(s: HTTPScope, p: HTTPProtocol) -> None:
        captured_params.append(path_params.get())

    async def not_found(s: HTTPScope, p: HTTPProtocol) -> None:
        pass

    async def method_not_allowed(s: HTTPScope, p: HTTPProtocol) -> None:
        pass

    router = Router()
    router.get("/static/{path...}", handler)
    router.not_found(not_found)
    router.method_not_allowed(method_not_allowed)
    router.finalize()

    await router.__rsgi__(mock_scope("/static/lib/datastar.min.js", "GET"), mock_proto)
    assert captured_params == [{"path": "lib/datastar.min.js"}]


# --- Error handler tests ------------------------------------------------------
@pytest.mark.asyncio
async def test_not_found_handler() -> None:
    """Test 404 handler is called for non-existent routes."""
    called: list[str] = []

    async def handler(s: HTTPScope, p: HTTPProtocol) -> None:
        called.append("handler")

    async def not_found(s: HTTPScope, p: HTTPProtocol) -> None:
        called.append("404")

    async def method_not_allowed(s: HTTPScope, p: HTTPProtocol) -> None:
        called.append("405")

    router = Router()
    router.get("/exists", handler)
    router.not_found(not_found)
    router.method_not_allowed(method_not_allowed)
    router.finalize()

    await router.__rsgi__(mock_scope("/does-not-exist", "GET"), mock_proto)
    assert called == ["404"]


@pytest.mark.asyncio
async def test_method_not_allowed_handler() -> None:
    """Test 405 handler is called for wrong HTTP method."""
    called: list[str] = []

    async def handler(s: HTTPScope, p: HTTPProtocol) -> None:
        called.append("handler")

    async def not_found(s: HTTPScope, p: HTTPProtocol) -> None:
        called.append("404")

    async def method_not_allowed(s: HTTPScope, p: HTTPProtocol) -> None:
        called.append("405")

    router = Router()
    router.get("/test", handler)
    router.not_found(not_found)
    router.method_not_allowed(method_not_allowed)
    router.finalize()

    await router.__rsgi__(mock_scope("/test", "POST"), mock_proto)
    assert called == ["405"]


# --- Error case tests (ValueError) --------------------------------------------
def test_finalize_without_not_found_raises() -> None:
    """Test finalize without not_found_handler raises ValueError."""

    async def handler(s: HTTPScope, p: HTTPProtocol) -> None:
        pass

    async def method_not_allowed(s: HTTPScope, p: HTTPProtocol) -> None:
        pass

    router = Router()
    router.get("/test", handler)
    router.method_not_allowed(method_not_allowed)

    with pytest.raises(ValueError, match="Router does not have not_found_handler"):
        router.finalize()


def test_finalize_without_method_not_allowed_raises() -> None:
    """Test finalize without method_not_allowed_handler raises ValueError."""

    async def handler(s: HTTPScope, p: HTTPProtocol) -> None:
        pass

    async def not_found(s: HTTPScope, p: HTTPProtocol) -> None:
        pass

    router = Router()
    router.get("/test", handler)
    router.not_found(not_found)

    with pytest.raises(
        ValueError, match="Router does not have method_not_allowed_handler"
    ):
        router.finalize()


def test_finalized_router_rejects_changes() -> None:
    async def handler(scope: Scope, proto: HTTPProtocol | WebsocketProtocol) -> None:
        pass

    router = Router(not_found_handler=handler, method_not_allowed_handler=handler)
    router.finalize()

    with pytest.raises(RuntimeError, match="finalised"):
        router.get("/new", handler)
    with pytest.raises(RuntimeError, match="finalised"):
        router.websocket("/new", handler)
    with pytest.raises(RuntimeError, match="finalised"):
        router.method(None, "/new", handler)
    with pytest.raises(RuntimeError, match="finalised"):
        router.handle("/new", handler)
    with pytest.raises(RuntimeError, match="finalised"):
        router.use(compress())
    with pytest.raises(RuntimeError, match="finalised"):
        router.mount("/new", Router())
    with pytest.raises(RuntimeError, match="finalised"):
        router.not_found(handler)
    with pytest.raises(RuntimeError, match="finalised"):
        router.method_not_allowed(handler)


def test_concurrent_startup_builds_one_chain() -> None:
    started, second_worker, release = Event(), Event(), Event()
    built: list[RSGIHTTPHandler] = []

    async def handler(scope: HTTPScope, proto: HTTPProtocol) -> None:
        pass

    def middleware(f: RSGIHTTPHandler) -> RSGIHTTPHandler:
        built.append(f)
        started.set()
        assert release.wait(timeout=5)
        return f

    router = Router(not_found_handler=handler, method_not_allowed_handler=handler)
    router.get("/", handler, middleware=(middleware,))

    def start_second_worker() -> None:
        second_worker.set()
        router.finalize()

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(router.finalize)
        assert started.wait(timeout=5)
        second = pool.submit(start_second_worker)
        try:
            assert second_worker.wait(timeout=5)
            # Both workers must wait until the first factory returns.
            with pytest.raises(TimeoutError):
                second.result(timeout=0.05)
        finally:
            release.set()
        first.result(timeout=5)
        second.result(timeout=5)
    assert built == [handler]


def test_factories_cannot_change_or_refinalize_router() -> None:
    built: list[RSGIHTTPHandler] = []

    async def handler(scope: HTTPScope, proto: HTTPProtocol) -> None:
        pass

    def middleware(f: RSGIHTTPHandler) -> RSGIHTTPHandler:
        with pytest.raises(RuntimeError, match="finalised"):
            router.get("/late", handler)
        with pytest.raises(RuntimeError, match="in progress"):
            router.finalize()
        built.append(f)
        return f

    router = Router(not_found_handler=handler, method_not_allowed_handler=handler)
    router.get("/", handler, middleware=(middleware,))
    router.finalize()
    assert built == [handler]


@pytest.mark.asyncio
async def test_failed_finalization_can_be_retried() -> None:
    calls: list[str] = []

    async def handler(scope: HTTPScope, proto: HTTPProtocol) -> None:
        calls.append(scope.path)

    def middleware(f: RSGIHTTPHandler) -> RSGIHTTPHandler:
        if not ready:
            msg = "middleware unavailable"
            raise ValueError(msg)
        return f

    router = Router(not_found_handler=handler, method_not_allowed_handler=handler)
    router.get("/", handler, middleware=(middleware,))
    ready = False
    with pytest.raises(ValueError, match="middleware unavailable"):
        router.finalize()
    with pytest.raises(RuntimeError, match="finalize"):
        await router.__rsgi__(mock_scope(), mock_proto)

    ready = True
    router.get("/new", handler)
    router.__rsgi_init__(asyncio.get_running_loop())
    await router.__rsgi__(mock_scope(), mock_proto)
    await router.__rsgi__(mock_scope("/new"), mock_proto)
    assert calls == ["/", "/new"]


def test_duplicate_not_found_raises() -> None:
    """Test setting not_found twice raises ValueError."""

    async def not_found1(s: HTTPScope, p: HTTPProtocol) -> None:
        pass

    async def not_found2(s: HTTPScope, p: HTTPProtocol) -> None:
        pass

    router = Router()
    router.not_found(not_found1)

    with pytest.raises(ValueError, match="not found handler is already set"):
        router.not_found(not_found2)


def test_duplicate_method_not_allowed_raises() -> None:
    """Test setting method_not_allowed twice raises ValueError."""

    async def method_not_allowed1(s: HTTPScope, p: HTTPProtocol) -> None:
        pass

    async def method_not_allowed2(s: HTTPScope, p: HTTPProtocol) -> None:
        pass

    router = Router()
    router.method_not_allowed(method_not_allowed1)

    with pytest.raises(ValueError, match="method not allowed handler is already set"):
        router.method_not_allowed(method_not_allowed2)


def test_mount_trailing_slash_raises() -> None:
    """Test mount with trailing slash raises ValueError."""
    router = Router()
    child = Router()

    with pytest.raises(ValueError, match="mount path cannot end in /"):
        router.mount("/api/", child)


# --- Middleware tests ---------------------------------------------------------
@pytest.mark.asyncio
async def test_middleware_use() -> None:
    """Test router.use() applies middleware to routes."""
    call_order: list[str] = []

    async def handler(s: HTTPScope, p: HTTPProtocol) -> None:
        call_order.append("handler")

    async def not_found(s: HTTPScope, p: HTTPProtocol) -> None:
        pass

    async def method_not_allowed(s: HTTPScope, p: HTTPProtocol) -> None:
        pass

    def middleware[T](f: T) -> T:
        call_order.append("middleware")
        return f

    router = Router()
    router.use(middleware)
    router.get("/test", handler)
    router.not_found(not_found)
    router.method_not_allowed(method_not_allowed)
    router.finalize()

    await router.__rsgi__(mock_scope("/test", "GET"), mock_proto)
    assert call_order == ["middleware", "handler"]


@pytest.mark.asyncio
async def test_middleware_use_order_independent() -> None:
    """Test router.use() works the same regardless of when called relative to routes."""

    async def handler(s: HTTPScope, p: HTTPProtocol) -> None:
        pass

    async def not_found(s: HTTPScope, p: HTTPProtocol) -> None:
        pass

    async def method_not_allowed(s: HTTPScope, p: HTTPProtocol) -> None:
        pass

    def make_middleware(call_order: list[str]) -> RouterMiddleware:
        def middleware[T](f: T) -> T:
            call_order.append("mw")
            return f

        return middleware

    # use() before routes
    call_order_before: list[str] = []
    router_before = Router()
    router_before.use(make_middleware(call_order_before))
    router_before.get("/test", handler)
    router_before.not_found(not_found)
    router_before.method_not_allowed(method_not_allowed)
    router_before.finalize()

    # use() after routes
    call_order_after: list[str] = []
    router_after = Router()
    router_after.get("/test", handler)
    router_after.use(make_middleware(call_order_after))
    router_after.not_found(not_found)
    router_after.method_not_allowed(method_not_allowed)
    router_after.finalize()

    await router_before.__rsgi__(mock_scope("/test", "GET"), mock_proto)
    await router_after.__rsgi__(mock_scope("/test", "GET"), mock_proto)

    assert call_order_before == call_order_after == ["mw"]


@pytest.mark.asyncio
async def test_middleware_order() -> None:
    """Test middleware is applied in correct order (first added = outermost)."""
    call_order: list[str] = []

    async def handler(s: HTTPScope, p: HTTPProtocol) -> None:
        call_order.append("handler")

    async def not_found(s: HTTPScope, p: HTTPProtocol) -> None:
        pass

    async def method_not_allowed(s: HTTPScope, p: HTTPProtocol) -> None:
        pass

    def middleware1[T](f: T) -> T:
        call_order.append("middleware1")
        return f

    def middleware2[T](f: T) -> T:
        call_order.append("middleware2")
        return f

    router = Router()
    router.get("/test", handler)
    router.use(middleware1, middleware2)
    router.not_found(not_found)
    router.method_not_allowed(method_not_allowed)
    router.finalize()
    # The innermost middleware is constructed first.
    assert call_order == ["middleware2", "middleware1"]
    for _ in range(2):
        await router.__rsgi__(mock_scope("/test", "GET"), mock_proto)
    assert call_order == ["middleware2", "middleware1", "handler", "handler"]


@pytest.mark.asyncio
async def test_middleware_per_route() -> None:
    """Test middleware passed directly to route method."""
    call_order: list[str] = []

    async def handler(s: HTTPScope, p: HTTPProtocol) -> None:
        call_order.append("handler")

    async def not_found(s: HTTPScope, p: HTTPProtocol) -> None:
        pass

    async def method_not_allowed(s: HTTPScope, p: HTTPProtocol) -> None:
        pass

    def route_middleware(f: RSGIHTTPHandler) -> RSGIHTTPHandler:
        call_order.append("route_middleware")
        return f

    router = Router()
    router.get("/test", handler, middleware=(route_middleware,))
    router.not_found(not_found)
    router.method_not_allowed(method_not_allowed)
    router.finalize()

    await router.__rsgi__(mock_scope("/test", "GET"), mock_proto)
    assert call_order == ["route_middleware", "handler"]


# --- Router composition tests -------------------------------------------------
@pytest.mark.asyncio
async def test_mount_router() -> None:
    """Test mounting a child router at a path."""
    called: list[str] = []

    async def child_handler(s: HTTPScope, p: HTTPProtocol) -> None:
        called.append("child")

    async def not_found(s: HTTPScope, p: HTTPProtocol) -> None:
        called.append("404")

    async def method_not_allowed(s: HTTPScope, p: HTTPProtocol) -> None:
        called.append("405")

    child = Router()
    child.get("/users", child_handler)

    parent = Router()
    parent.mount("/api", child)
    parent.not_found(not_found)
    parent.method_not_allowed(method_not_allowed)
    parent.finalize()

    await parent.__rsgi__(mock_scope("/api/users", "GET"), mock_proto)
    assert called == ["child"]


@pytest.mark.asyncio
async def test_mount_preserves_handlers() -> None:
    """Test both parent and child handlers work after mount."""
    called: list[str] = []

    async def parent_handler(s: HTTPScope, p: HTTPProtocol) -> None:
        called.append("parent")

    async def child_handler(s: HTTPScope, p: HTTPProtocol) -> None:
        called.append("child")

    async def not_found(s: HTTPScope, p: HTTPProtocol) -> None:
        called.append("404")

    async def method_not_allowed(s: HTTPScope, p: HTTPProtocol) -> None:
        called.append("405")

    async def users_not_found(s: HTTPScope, p: HTTPProtocol) -> None:
        called.append("users 404")

    child = Router(
        not_found_handler=not_found, method_not_allowed_handler=method_not_allowed
    )
    child.get("/users", child_handler)
    child.finalize()

    parent = Router()
    parent.get("/", parent_handler)
    parent.mount("/api", child)
    # An inherited default on /users must not conflict with an explicit override.
    parent.mount("/api/users", Router(not_found_handler=users_not_found))
    parent.not_found(not_found)
    parent.method_not_allowed(method_not_allowed)
    parent.finalize()

    await parent.__rsgi__(mock_scope("/", "GET"), mock_proto)
    assert called == ["parent"]

    called.clear()
    await parent.__rsgi__(mock_scope("/api/users", "GET"), mock_proto)
    assert called == ["child"]

    called.clear()
    await parent.__rsgi__(mock_scope("/api/missing"), mock_proto)
    await parent.__rsgi__(mock_scope("/api/users/missing"), mock_proto)
    await parent.__rsgi__(mock_scope("/api/users", "POST"), mock_proto)
    assert called == ["404", "users 404", "405"]


@pytest.mark.asyncio
async def test_mount_at_root() -> None:
    """Test mounting a child router at root path '/'."""
    called: list[str] = []

    async def child_handler(s: HTTPScope, p: HTTPProtocol) -> None:
        called.append("child")

    async def not_found(s: HTTPScope, p: HTTPProtocol) -> None:
        called.append("404")

    async def method_not_allowed(s: HTTPScope, p: HTTPProtocol) -> None:
        called.append("405")

    child = Router()
    child.get("/users", child_handler)

    parent = Router()
    parent.mount("/", child)
    parent.not_found(not_found)
    parent.method_not_allowed(method_not_allowed)
    parent.finalize()

    await parent.__rsgi__(mock_scope("/users", "GET"), mock_proto)
    assert called == ["child"]


@pytest.mark.asyncio
async def test_mount_at_root_multiple_with_middleware() -> None:
    """Test mounting multiple child routers at root with different middleware."""
    called: list[str] = []

    async def handler_a(s: HTTPScope, p: HTTPProtocol) -> None:
        called.append("handler_a")

    async def handler_b(s: HTTPScope, p: HTTPProtocol) -> None:
        called.append("handler_b")

    async def not_found(s: HTTPScope, p: HTTPProtocol) -> None:
        called.append("404")

    async def method_not_allowed(s: HTTPScope, p: HTTPProtocol) -> None:
        called.append("405")

    built: list[str] = []

    def make_middleware(name: str) -> RouterMiddleware:
        def middleware[S, P](f: Handler[S, P]) -> Handler[S, P]:
            built.append(name)

            async def wrapped(scope: S, proto: P) -> None:
                called.append(f"mw_{name}")
                await f(scope, proto)

            return wrapped

        return middleware

    child1 = Router()
    child1.use(make_middleware("a"))
    child1.get("/a", handler_a)

    child2 = Router()
    child2.use(make_middleware("b"))
    child2.get("/b", handler_b)

    parent = Router()
    parent.mount("/", child1)
    parent.mount("/", child2)
    parent.not_found(not_found)
    parent.method_not_allowed(method_not_allowed)
    parent.finalize()

    parent.finalize()
    assert sorted(built) == ["a", "b"]
    assert called == []

    # /a should only have child1's middleware
    await parent.__rsgi__(mock_scope("/a", "GET"), mock_proto)
    assert called == ["mw_a", "handler_a"]

    # /b should only have child2's middleware
    called.clear()
    await parent.__rsgi__(mock_scope("/b", "GET"), mock_proto)
    assert called == ["mw_b", "handler_b"]
    assert sorted(built) == ["a", "b"]


@pytest.mark.parametrize("finalize_child", [False, True])
@pytest.mark.parametrize("mount", ["/", "/api"])
@pytest.mark.asyncio
async def test_mounted_middleware_order(mount: str, *, finalize_child: bool) -> None:
    """Mounting must preserve each explicit registration exactly once."""
    called: list[str] = []

    async def handler(s: HTTPScope, p: HTTPProtocol) -> None:
        called.append("handler")

    async def not_found(s: HTTPScope, p: HTTPProtocol) -> None:
        called.append("404")

    async def method_not_allowed(s: HTTPScope, p: HTTPProtocol) -> None:
        called.append("405")

    def make_middleware(name: str) -> RouterMiddleware:
        def middleware[S, P](f: Handler[S, P]) -> Handler[S, P]:
            async def wrapped(scope: S, proto: P) -> None:
                called.append(f"mw_{name}")
                await f(scope, proto)

            return wrapped

        return middleware

    child = Router()
    child.use(make_middleware("child"))
    route = make_middleware("route")
    child.get("/users", handler, middleware=(route, route))
    if finalize_child:
        child.not_found(not_found)
        child.method_not_allowed(method_not_allowed)
        child.finalize()

    parent = Router()
    parent.use(make_middleware("parent"))
    parent.not_found(not_found)
    parent.method_not_allowed(method_not_allowed)
    parent.mount(mount, child)
    parent.finalize()

    await parent.__rsgi__(mock_scope(mount.rstrip("/") + "/users"), mock_proto)
    assert called == ["mw_parent", "mw_child", "mw_route", "mw_route", "handler"]


@pytest.mark.asyncio
async def test_middleware_state_belongs_to_each_mounted_route() -> None:
    seen: list[tuple[str, int]] = []

    def count[S, P](handler: Handler[S, P]) -> Handler[S, P]:
        calls = 0

        async def wrapped(scope: S, proto: P) -> None:
            nonlocal calls
            calls += 1
            seen.append((path_params.get()["id"], calls))
            await handler(scope, proto)

        return wrapped

    async def handler(scope: HTTPScope, proto: HTTPProtocol) -> None:
        await asyncio.sleep(0)
        assert scope.path.endswith("/" + path_params.get()["id"])

    child = Router(not_found_handler=handler, method_not_allowed_handler=handler)
    child.use(count)
    child.get("/room/{id}", handler)
    child.finalize()
    listing = format_routes(child._tree, verbose=True)
    assert f"{handler.__qualname__}   [{count.__qualname__}]" in listing
    assert "None" not in listing

    def make_parent() -> Router:
        parent = Router(not_found_handler=handler, method_not_allowed_handler=handler)
        parent.mount("/a", child)
        parent.mount("/b", child)
        parent.finalize()
        return parent

    parent = make_parent()
    await asyncio.gather(
        parent.__rsgi__(mock_scope("/a/room/1"), mock_proto),
        parent.__rsgi__(mock_scope("/a/room/2"), mock_proto),
    )
    parent.finalize()
    await parent.__rsgi__(mock_scope("/a/room/1"), mock_proto)
    await parent.__rsgi__(mock_scope("/b/room/1"), mock_proto)
    await child.__rsgi__(mock_scope("/room/1"), mock_proto)
    await make_parent().__rsgi__(mock_scope("/a/room/1"), mock_proto)
    assert seen == [("1", 1), ("2", 2), ("1", 3), ("1", 1), ("1", 1), ("1", 1)]


# --- Protocol dispatch --------------------------------------------------------
def test_method_cannot_register_a_dual_fallback() -> None:
    async def http(scope: HTTPScope, proto: HTTPProtocol) -> None:
        proto.response_empty(200, [])

    with pytest.raises(ValueError, match="ANY"):
        Router().method("ANY", "/app", http)  # ty: ignore[no-matching-overload]


@pytest.mark.asyncio
async def test_mixed_routes_with_mounted_websocket() -> None:
    calls: list[str] = []

    def http_only(handler: RSGIHTTPHandler) -> RSGIHTTPHandler:
        async def wrapped(scope: HTTPScope, proto: HTTPProtocol) -> None:
            calls.append("http middleware")
            await handler(scope, proto)

        return wrapped

    def ws_only(handler: RSGIWebsocketHandler) -> RSGIWebsocketHandler:
        async def wrapped(scope: WebsocketScope, proto: WebsocketProtocol) -> None:
            calls.append("ws middleware")
            await handler(scope, proto)

        return wrapped

    async def http(scope: HTTPScope, proto: HTTPProtocol) -> None:
        calls.append(scope.scheme)
        proto.response_empty(200, [])

    async def ws(scope: WebsocketScope, proto: WebsocketProtocol) -> None:
        calls.append(scope.scheme)
        assert path_params.get() == {"id": "42"}
        assert http_route.get() == "/rooms/{id}"
        proto.close(401)

    child = Router(not_found_handler=http, method_not_allowed_handler=http)
    child.websocket("/{id}", ws, middleware=(ws_only,))
    child.finalize()
    router = Router(not_found_handler=http, method_not_allowed_handler=http)
    router.use(proxy_headers(trusted_proxies=frozenset({"*"})), otel(), compress())
    router.get("/rooms/{id}", http, middleware=(http_only,))
    router.mount("/rooms", child)
    router.finalize()

    headers = {"x-forwarded-proto": "https"}
    http_proto = MockHTTPProtocol()
    await router.__rsgi__(mock_scope("/rooms/42", headers=headers), http_proto)
    assert http_proto.response_status == 200
    assert calls == ["http middleware", "https"]

    calls.clear()
    ws_proto = MockWebsocketProtocol()
    await router.__rsgi__(
        MockWebsocketScope(path="/rooms/42", headers=headers), ws_proto
    )
    assert ws_proto.close_status == 401
    assert calls == ["ws middleware", "wss"]


@pytest.mark.parametrize(
    ("path", "http_status"),
    [("/any", 200), ("/get", 405), ("/missing", 404), ("/prefix", 404)],
)
@pytest.mark.asyncio
async def test_websocket_misses_skip_http_fallbacks(
    path: str, http_status: int
) -> None:
    async def http(scope: HTTPScope, proto: HTTPProtocol) -> None:
        proto.response_empty(200, [])

    async def not_found(scope: HTTPScope, proto: HTTPProtocol) -> None:
        proto.response_empty(404, [])

    async def method_not_allowed(scope: HTTPScope, proto: HTTPProtocol) -> None:
        proto.response_empty(405, [])

    router = Router(
        not_found_handler=not_found, method_not_allowed_handler=method_not_allowed
    )
    router.method(None, "/any", http)
    router.get("/get", http)
    router.get("/prefix/child", http)
    router.finalize()

    ws_proto = MockWebsocketProtocol()
    await router.__rsgi__(MockWebsocketScope(path=path), ws_proto)
    assert ws_proto.close_status == 403

    for method in ("POST", "PROPFIND"):
        http_proto = MockHTTPProtocol()
        await router.__rsgi__(mock_scope(path, method), http_proto)
        assert http_proto.response_status == http_status


@pytest.mark.asyncio
async def test_more_specific_routes_override_handle() -> None:
    calls: list[str] = []

    async def dual(scope: Scope, proto: HTTPProtocol | WebsocketProtocol) -> None:
        calls.append("dual")

    async def http(scope: HTTPScope, proto: HTTPProtocol) -> None:
        calls.append("http")

    async def ws(scope: WebsocketScope, proto: WebsocketProtocol) -> None:
        calls.append("ws")

    router = Router(not_found_handler=dual, method_not_allowed_handler=dual)
    router.handle("/app", dual)
    router.method("WEBSOCKET", "/app", ws)
    router.method(None, "/app", http)
    router.finalize()

    await router.__rsgi__(mock_scope("/app"), MockHTTPProtocol())
    await router.__rsgi__(MockWebsocketScope(path="/app"), MockWebsocketProtocol())
    # An HTTP method token alone cannot turn the request into an upgrade.
    await router.__rsgi__(mock_scope("/app", "WEBSOCKET"), MockHTTPProtocol())
    assert calls == ["http", "ws", "http"]


@pytest.mark.asyncio
async def test_handle_any_method() -> None:
    """Test router.handle() matches HTTP methods and WebSocket upgrades."""
    called: list[str] = []

    async def handler(s: Scope, p: HTTPProtocol | WebsocketProtocol) -> None:
        called.append(s.method if s.proto == "http" else "ws")

    async def not_found(s: HTTPScope, p: HTTPProtocol) -> None:
        called.append("404")

    async def method_not_allowed(s: HTTPScope, p: HTTPProtocol) -> None:
        called.append("405")

    router = Router()
    router.handle("/any", compress()(handler))
    router.not_found(not_found)
    router.method_not_allowed(method_not_allowed)
    router.finalize()

    for method in ["GET", "POST", "PUT", "DELETE", "PATCH", "PROPFIND"]:
        called.clear()
        await router.__rsgi__(mock_scope("/any", method), mock_proto)
        assert called == [method]

    called.clear()
    await router.__rsgi__(MockWebsocketScope(path="/any"), MockWebsocketProtocol())
    assert called == ["ws"]


# --- Edge case tests ----------------------------------------------------------
@pytest.mark.asyncio
async def test_trailing_slash_404() -> None:
    """Test /admin/ is different from /admin (trailing slash = 404)."""
    called: list[str] = []

    async def handler(s: HTTPScope, p: HTTPProtocol) -> None:
        called.append("handler")

    async def not_found(s: HTTPScope, p: HTTPProtocol) -> None:
        called.append("404")

    async def method_not_allowed(s: HTTPScope, p: HTTPProtocol) -> None:
        called.append("405")

    router = Router()
    router.get("/admin", handler)
    router.not_found(not_found)
    router.method_not_allowed(method_not_allowed)
    router.finalize()

    # Without trailing slash - should match
    await router.__rsgi__(mock_scope("/admin", "GET"), mock_proto)
    assert called == ["handler"]

    # With trailing slash - should 404
    called.clear()
    await router.__rsgi__(mock_scope("/admin/", "GET"), mock_proto)
    assert called == ["404"]


@pytest.mark.asyncio
async def test_root_path() -> None:
    """Test / route works correctly."""
    called: list[str] = []

    async def handler(s: HTTPScope, p: HTTPProtocol) -> None:
        called.append("root")

    async def not_found(s: HTTPScope, p: HTTPProtocol) -> None:
        called.append("404")

    async def method_not_allowed(s: HTTPScope, p: HTTPProtocol) -> None:
        called.append("405")

    router = Router()
    router.get("/", handler)
    router.not_found(not_found)
    router.method_not_allowed(method_not_allowed)
    router.finalize()

    await router.__rsgi__(mock_scope("/", "GET"), mock_proto)
    assert called == ["root"]
