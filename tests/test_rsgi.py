from typing import get_protocol_members

from muxy.rsgi import RSGIWebsocketWithDel


def test_websocket_shutdown_protocol() -> None:
    assert get_protocol_members(RSGIWebsocketWithDel) == {"__rsgi__", "__rsgi_del__"}
