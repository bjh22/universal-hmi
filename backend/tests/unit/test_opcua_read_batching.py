"""OPC UA polling reads stay fast and survive bad addresses (issue #208)."""

import logging
import socket
from unittest.mock import AsyncMock, MagicMock

import pytest
from asyncua import Server, ua

from app.drivers.opcua_driver import OpcuaDriver

PREFIX = "ns=2;s=GVL."


def _driver(**config) -> OpcuaDriver:
    return OpcuaDriver("plc", {"endpoint": "opc.tcp://localhost:4840", **config})


def _mock_client(read_values):
    """A client whose get_node returns a node remembering its address."""
    client = MagicMock()

    def get_node(address):
        if not isinstance(address, str):
            return MagicMock()
        if not address.startswith("ns="):
            raise ValueError(f"Error parsing string {address}")
        node = MagicMock()
        node.address = address
        node.read_value = AsyncMock(return_value=f"value of {address}")
        return node

    client.get_node.side_effect = get_node
    client.read_values = AsyncMock(side_effect=read_values)
    return client


def _values(nodes):
    return [f"value of {n.address}" for n in nodes]


async def test_bad_address_is_skipped_and_others_still_read(caplog):
    driver = _driver()
    driver._client = _mock_client(_values)
    addrs = [f"{PREFIX}a", "not a node id", f"{PREFIX}b"]

    with caplog.at_level(logging.WARNING, logger="app.drivers.opcua_driver"):
        result = await driver.read_tags(addrs)
        await driver.read_tags(addrs)

    assert result == {
        f"{PREFIX}a": f"value of {PREFIX}a",
        "not a node id": None,
        f"{PREFIX}b": f"value of {PREFIX}b",
    }
    # Warned once, not on every poll
    assert sum("not a node id" in r.getMessage() for r in caplog.records) == 1
    assert driver._consecutive_failures == 0


async def test_batch_is_halved_when_server_refuses_it():
    sizes = []

    def capped(nodes):
        sizes.append(len(nodes))
        if len(nodes) > 30:
            raise ua.UaStatusCodeError(ua.StatusCodes.BadTooManyOperations)
        return _values(nodes)

    driver = _driver(read_batch_size=100)
    driver._client = _mock_client(capped)
    addrs = [f"{PREFIX}t{i}" for i in range(100)]

    result = await driver.read_tags(addrs)
    assert result == {a: f"value of {a}" for a in addrs}
    assert driver._read_batch_size == 25
    assert sizes == [100, 50, 25, 25, 25, 25]

    # The next poll uses the smaller size straight away
    sizes.clear()
    await driver.read_tags(addrs)
    assert sizes == [25, 25, 25, 25]


async def test_fallback_to_single_reads_warns_once_a_minute(caplog):
    def broken(nodes):
        raise ua.UaStatusCodeError(ua.StatusCodes.BadInternalError)

    driver = _driver()
    driver._client = _mock_client(broken)
    addrs = [f"{PREFIX}a", f"{PREFIX}b"]

    with caplog.at_level(logging.WARNING, logger="app.drivers.opcua_driver"):
        first = await driver.read_tags(addrs)
        second = await driver.read_tags(addrs)

    assert first == second == {a: f"value of {a}" for a in addrs}
    warnings = [r for r in caplog.records if "one at a time" in r.getMessage()]
    assert len(warnings) == 1
    assert driver._fallbacks_since_warning == 1


async def test_dead_session_still_marks_connection_lost():
    def broken(nodes):
        raise ConnectionError("gone")

    client = _mock_client(broken)
    driver = _driver(max_consecutive_failures=2)
    driver._client = client
    driver.connected = True
    # Single reads fail too
    original = client.get_node.side_effect

    def failing_node(address):
        node = original(address)
        node.read_value = AsyncMock(side_effect=ConnectionError("gone"))
        return node

    client.get_node.side_effect = failing_node

    await driver.read_tags([f"{PREFIX}a"])
    assert driver.connected is True
    await driver.read_tags([f"{PREFIX}a"])
    assert driver.connected is False


@pytest.mark.parametrize("server_limit, expected", [(40, 40), (0, 100), (500, 100), (None, 100)])
async def test_batch_size_follows_server_max_nodes_per_read(server_limit, expected):
    driver = _driver(read_batch_size=100)
    limit_node = MagicMock()
    if server_limit is None:
        limit_node.read_value = AsyncMock(side_effect=ua.UaStatusCodeError(ua.StatusCodes.BadNodeIdUnknown))
    else:
        limit_node.read_value = AsyncMock(return_value=server_limit)
    driver._client = MagicMock()
    driver._client.get_node.return_value = limit_node

    await driver._apply_server_read_limit()
    assert driver._read_batch_size == expected


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def test_real_server_limit_and_refusal():
    """End to end against a local asyncua server that caps reads at 30 nodes."""
    endpoint = f"opc.tcp://127.0.0.1:{_free_port()}/test"
    server = Server()
    await server.init()
    server.set_endpoint(endpoint)
    idx = await server.register_namespace("urn:test")
    for i in range(70):
        await server.nodes.objects.add_variable(ua.NodeId(f"GVL.t{i}", idx), f"t{i}", float(i))
    limit_node = server.get_node(ua.ObjectIds.Server_ServerCapabilities_OperationLimits_MaxNodesPerRead)
    await limit_node.write_value(ua.Variant(30, ua.VariantType.UInt32))

    addrs = [f"ns={idx};s=GVL.t{i}" for i in range(70)]
    async with server:
        original = server.iserver.attribute_service.read
        sizes = []

        def capped(params, **kw):
            sizes.append(len(params.NodesToRead))
            if len(params.NodesToRead) > 30:
                raise ua.UaStatusCodeError(ua.StatusCodes.BadTooManyOperations)
            return original(params, **kw)

        server.iserver.attribute_service.read = capped
        driver = OpcuaDriver("plc", {"endpoint": endpoint})
        await driver.connect()
        try:
            assert driver._read_batch_size == 30
            sizes.clear()
            result = await driver.read_tags(addrs)
            assert result == {a: float(i) for i, a in enumerate(addrs)}
            assert sizes == [30, 30, 10]

            # A server that refuses without advertising its limit is handled too
            driver._read_batch_size = 100
            sizes.clear()
            result = await driver.read_tags(addrs)
            assert all(v is not None for v in result.values())
            assert sizes[:2] == [70, 35]
            assert driver._read_batch_size == 17
        finally:
            await driver.disconnect()
