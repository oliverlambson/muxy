# muxy

`muxy` is a lightweight router for building HTTP services conforming to
Granian's Rust Server Gateway Interface (RSGI). It intentionally avoids magic,
prioritising explicit and composable code.

```
uv add muxy
```

## Features

- **first-class router composition** - modularise your code by nesting routers with no overhead
- **correct, efficient routing** - explicit route heirarchy so behaviour is always predictable
- **lightweight** - the core router is little more than a simple datastructure and has no dependencies
- **control** - control the full HTTP request/response cycle without digging through framework layers
- **middleware** - apply common logic to path groups simply and clearly

## HTTP and WebSocket routing

HTTP and WebSocket routes can share a path. Once Muxy matches the path, it
tries registrations in this order.

| Request | First choice | Fallbacks in order | No match |
| --- | --- | --- | --- |
| HTTP | The specific method, e.g. `get()` | `method(None, ...)`, then `handle()` | HTTP 404 or 405 handler |
| WebSocket | `websocket()` | `handle()` | Reject the upgrade with 403 |

Use `method(None, path, handler)` for an HTTP-only handler that accepts any
method. A handler registered with `handle()` must accept both HTTP and WebSocket
requests.

`path_params.get()` returns a read-only `Mapping[str, str]` of the values
captured from the URL. Use `path_params.get()["id"]` to read a parameter.
To modify a local copy or pass the captures to an API that requires a
dictionary, such as `json.dumps`, use `dict(path_params.get())`. Use a
separate `ContextVar` to share request state between middleware and handlers.

Route middleware takes and returns a handler for that route's protocol.
`use()` also wraps routes on mounted routers, so its middleware must preserve
both protocols. The same applies to middleware passed to `handle()`.

If your middleware is annotated `RSGIHandler -> RSGIHandler`, use the specific
handler type for a single protocol. For router-wide middleware, link the input
and return types with a type parameter so the type checker can verify both.

```python
from muxy.rsgi import RSGIHTTPHandler, RSGIWebsocketHandler


def middleware[H: (RSGIHTTPHandler, RSGIWebsocketHandler)](handler: H) -> H: ...
```

## Middleware lifetime

Granian calls `router.finalize()` at startup. Call it yourself before dispatching
requests directly in tests. Repeated calls are harmless. Once finalised, the
router rejects new routes, middleware, error handlers and mounts. You can still
mount it into a parent that is being built.

Previously, Muxy called `middleware(handler)` on each request. Now each router
builds its own middleware chain per route during finalisation. If setup fails,
the error surfaces at startup and retrying rebuilds the chains.

The returned handler still runs on each request. For `GET /users/{id}`,
requests to `/users/1` and `/users/2` share a wrapper. A standalone child
and each of its mounts get separate wrappers. If multiple worker threads share
a router, the wrapper can also run on different event loops.

```python
from time import monotonic


def timing(handler):
    # Anything created here is shared by concurrent requests to this route.
    async def wrapped(scope, proto):
        started = monotonic()  # Each request gets its own timer.
        try:
            await handler(scope, proto)
        finally:
            print(scope.path, monotonic() - started)

    return wrapped
```

## Inspiration

Go's `net/http` and `go-chi/chi` are inspirations for `muxy`. I wanted their simplicity
without having to switch language. You can think of the `RSGI` interface as the muxy
equivalent of the net/http `HandlerFunc` interface, and `muxy.Router` as an equivalent of
chi's `Mux`.

## Examples

**Getting started**

```python
import asyncio

import uvloop
from granian.server.embed import Server
from muxy import Router
from muxy.rsgi import HTTPProtocol, HTTPScope


async def home(s: HTTPScope, p: HTTPProtocol) -> None:
    p.response_str(200, [], "Hello world!")


async def main() -> None:
    router = Router()
    router.get("/", home)

    server = Server(router)
    try:
        await server.serve()
    except asyncio.CancelledError:
        await server.shutdown()


if __name__ == "__main__":
    uvloop.run(main())
```

**Bigger app**

See [examples/server.py](https://github.com/oliverlambson/muxy/blob/main/examples/server.py) for a runnable script.

```python
import asyncio
import json
import sqlite3
from json.decoder import JSONDecodeError

import uvloop
from granian.server.embed import Server

from muxy import Router, path_params
from muxy.rsgi import HTTPProtocol, HTTPScope, RSGIHTTPHandler


async def main() -> None:
    db = sqlite3.connect(":memory:")

    router = Router()
    router.not_found(not_found)
    router.method_not_allowed(method_not_allowed)
    router.get("/", home)
    router.mount("/user", user_router(db))

    server = Server(router)
    try:
        await server.serve()
    except asyncio.CancelledError:
        await server.shutdown()


async def not_found(_scope: HTTPScope, proto: HTTPProtocol) -> None:
    proto.response_str(404, [("Content-Type", "text/plain")], "Not found")


async def method_not_allowed(_scope: HTTPScope, proto: HTTPProtocol) -> None:
    proto.response_str(405, [("Content-Type", "text/plain")], "Method not allowed")


async def home(s: HTTPScope, p: HTTPProtocol) -> None:
    p.response_str(200, [("Content-Type", "text/plain")], "Welcome home")


def user_router(db: sqlite3.Connection) -> Router:
    router = Router()
    router.get("/", get_users(db))
    router.get("/{id}", get_user(db))
    router.post("/", create_user(db))
    router.patch("/{id}", update_user(db))
    return router


def get_users(db: sqlite3.Connection) -> RSGIHTTPHandler:
    # closure over handler function to make db available within the handler
    async def handler(s: HTTPScope, p: HTTPProtocol) -> None:
        cur = db.cursor()
        cur.execute("SELECT * FROM user")
        result = cur.fetchall()
        serialized = json.dumps([{"id": row[0], "name": row[1]} for row in result])
        p.response_str(200, [], serialized)

    return handler


def get_user(db: sqlite3.Connection) -> RSGIHTTPHandler:
    async def handler(s: Scope, p: HTTPProtocol) -> None:
        cur = db.cursor()
        user_id = path_params.get()["id"]
        try:
            user_id = int(user_id)
        except ValueError:
            p.response_str(404, [("Content-Type", "text/plain")], "Not found")
            return
        cur.execute("SELECT * FROM user WHERE id = ?", (user_id,))
        result = cur.fetchone()
        if result is None:
            p.response_str(404, [("Content-Type", "text/plain")], "Not found")
            return
        serialized = json.dumps({"id": result[0], "name": result[1]})
        p.response_str(200, [("Content-Type", "application/json")], serialized)

    return handler


def create_user(db: sqlite3.Connection) -> RSGIHTTPHandler:
    async def handler(s: HTTPScope, p: HTTPProtocol) -> None:
        cur = db.cursor()
        body = await p()
        try:
            payload = json.loads(body)
        except JSONDecodeError:
            p.response_str(422, [("Content-Type", "text/plain")], "Invalid json")
            return
        try:
            name = payload["name"]
        except KeyError:
            p.response_str(422, [("Content-Type", "text/plain")], "No name key")
            return
        cur.execute("INSERT INTO user (name) VALUES (?) RETURNING *", (name,))
        result = cur.fetchone()
        serialized = json.dumps({"id": result[0], "name": result[1]})
        p.response_str(201, [("Content-Type", "application/json")], serialized)

    return handler


def update_user(db: sqlite3.Connection) -> RSGIHTTPHandler: ...


if __name__ == "__main__":
    uvloop.run(main())
```
