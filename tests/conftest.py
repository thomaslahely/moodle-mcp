import pytest


@pytest.fixture
def anyio_backend():
    # Les tests asynchrones (serveur MCP) tournent avec asyncio.
    return "asyncio"
