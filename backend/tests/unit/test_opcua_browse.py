"""OPC UA browse must report data types by name, not number (issue #193)."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from asyncua import ua

from app.drivers.opcua_driver import OpcuaDriver, _variant_type_name


def test_variant_type_name_uses_the_name():
    assert _variant_type_name(ua.VariantType.Double) == "Double"
    assert _variant_type_name(ua.VariantType.Boolean) == "Boolean"
    assert _variant_type_name(ua.VariantType.Int16) == "Int16"


def _variable_node(node_id: str, name: str, variant_type):
    node = MagicMock()
    node.nodeid.to_string.return_value = node_id
    node.read_display_name = AsyncMock(return_value=ua.LocalizedText(name))
    node.read_data_type_as_variant_type = AsyncMock(return_value=variant_type)
    return node


@pytest.mark.parametrize("variant_type, expected", [
    (ua.VariantType.Boolean, "Boolean"),
    (ua.VariantType.Int32, "Int32"),
    (ua.VariantType.Float, "Float"),
    (ua.VariantType.String, "String"),
])
async def test_browse_reports_data_type_name(variant_type, expected):
    driver = OpcuaDriver("plc", {"endpoint": "opc.tcp://localhost:4840"})
    nodes = [_variable_node("ns=4;s=Speed", "Speed", variant_type)]
    infos = await driver._read_variable_attrs_parallel(nodes)
    assert infos == [{"node_id": "ns=4;s=Speed", "name": "Speed", "data_type": expected}]
