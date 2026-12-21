"""OPC UA browse must report data types by name, not number (issue #193)."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from asyncua import ua

from app.drivers.opcua_driver import OpcuaDriver, _variant_type_name


def test_variant_type_name_uses_the_name():
    assert _variant_type_name(ua.VariantType.Double) == "Double"
    assert _variant_type_name(ua.VariantType.Boolean) == "Boolean"
    assert _variant_type_name(ua.VariantType.Int16) == "Int16"


async def _server_with_folder():
    from tests.opcua_test_server import local_opcua_server
    return local_opcua_server({"speed": 1.5, "running": True, "count": 7})


async def test_browse_level_lists_folders_and_variables_with_type_names():
    async with await _server_with_folder() as srv:
        folder = await srv.server.nodes.objects.add_folder(ua.NodeId("GVL.Motor", srv.idx), "Motor")
        await folder.add_variable(ua.NodeId("GVL.Motor.Amps", srv.idx), "Amps", 2.5, varianttype=ua.VariantType.Float)
        await srv.server.nodes.objects.add_folder(ua.NodeId("GVL.Empty", srv.idx), "Empty")
        driver = OpcuaDriver("plc", {"endpoint": srv.endpoint})
        await driver.connect()
        try:
            root = await driver.browse_level(None)
            by_name = {n["name"]: n for n in root}
            assert by_name["speed"]["data_type"] == "Double"
            assert by_name["running"]["data_type"] == "Boolean"
            assert by_name["speed"]["node_class"] == "variable"
            assert by_name["Motor"] == {
                "node_id": f"ns={srv.idx};s=GVL.Motor", "name": "Motor",
                "node_class": "object", "has_children": True,
            }
            assert by_name["Empty"]["has_children"] is False
            motor = await driver.browse_level(f"ns={srv.idx};s=GVL.Motor")
            assert [(n["name"], n["data_type"]) for n in motor] == [("Amps", "Float")]
        finally:
            await driver.disconnect()


async def test_full_browse_finds_nested_variables_in_few_requests():
    async with await _server_with_folder() as srv:
        folder = await srv.server.nodes.objects.add_folder(ua.NodeId("GVL.Motor", srv.idx), "Motor")
        for i in range(150):
            await folder.add_variable(ua.NodeId(f"GVL.Motor.V{i}", srv.idx), f"V{i}", float(i))
        driver = OpcuaDriver("plc", {"endpoint": srv.endpoint})
        await driver.connect()
        try:
            sent = []
            original = driver._client.uaclient.protocol.send_request

            async def counting(request, *args, **kwargs):
                sent.append(type(request).__name__)
                return await original(request, *args, **kwargs)

            driver._client.uaclient.protocol.send_request = counting
            tags = await driver.browse()
            names = {t["node_id"] for t in tags}
            assert f"ns={srv.idx};s=GVL.Motor.V149" in names
            assert f"ns={srv.idx};s=GVL.speed" in names
            # Batched: a request per level and per 100 nodes, not several per node
            # (the walk also covers the server's own Server object tree)
            browse_or_read = [r for r in sent if r in ("BrowseRequest", "BrowseNextRequest", "ReadRequest")]
            assert len(browse_or_read) < len(tags) / 3, (len(browse_or_read), len(tags))
        finally:
            await driver.disconnect()
