import pytest
from gateway.connectors.caldav import ReadOnlyDavClient, WriteRefused


@pytest.mark.parametrize("method", ["PUT", "DELETE", "POST", "PROPPATCH", "MKCOL", "MOVE",
                                    "COPY", "LOCK", "patch"])
async def test_dav_client_cannot_write(method):
    with pytest.raises(WriteRefused):
        await ReadOnlyDavClient({}).request(method, "https://dav.example.org/x")
