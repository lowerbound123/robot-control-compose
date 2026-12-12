"""MCP clients, local service lifetime and structured tool calls."""
from contextlib import asynccontextmanager

import pytest
from controller_helpers import ready


@asynccontextmanager
async def client(url):
    import httpx2
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    async with httpx2.AsyncClient(trust_env=False) as http:
        async with streamable_http_client(url, http_client=http) as streams:
            async with ClientSession(streams[0], streams[1]) as session:
                await session.initialize()
                yield session


@pytest.fixture
def local_service(setup_controller):
    from robot_control.mcp_server import MCPService
    controller, robot, _ = setup_controller
    ready(controller)
    service = MCPService(controller, {"port": 0}, allow_ephemeral=True)
    service.start()
    try:
        yield controller, robot, service
    finally:
        service.close()


def local_call(service, name, arguments=None):
    return service.submit_tool(name, arguments or {}).result(timeout=3)


def tool(service, name, *, expected='succeeded', **args):
    response = service.submit_tool(name, {'wait': True, **args}).result(15)
    payload = response.structured_content
    assert payload['status'] == expected, payload
    assert response.is_error == (expected in ('failed', 'cancelled')), payload
    return payload


def query(service, name, **args):
    response = service.submit_tool(name, args).result(5)
    assert not response.is_error, response
    return response.structured_content
