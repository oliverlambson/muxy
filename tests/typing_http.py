"""Checked by ty."""

from typing import assert_type

from muxy.rsgi import HTTPProtocol


async def check_request_body(proto: HTTPProtocol) -> None:
    async for chunk in proto:
        assert_type(chunk, bytes)
