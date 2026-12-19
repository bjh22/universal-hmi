"""Connect, reconnect and server-limit logging for the OPC UA driver (plan step 1)."""

import logging

from app.drivers.opcua_driver import OpcuaDriver
from tests.opcua_test_server import local_opcua_server


async def test_reconnect_closes_the_old_session(opcua_server):
    driver = OpcuaDriver("plc", {"endpoint": opcua_server.endpoint})
    try:
        await driver.connect()
        assert opcua_server.session_count() == 1
        # The app used to build a second client here and leave the first one open
        await driver.connect()
        await driver.connect()
        assert opcua_server.session_count() == 1
        assert await driver.read_tag(opcua_server.address("speed")) == 1.5
    finally:
        await driver.disconnect()
    assert opcua_server.session_count() == 0


async def test_failed_connect_leaves_no_client():
    driver = OpcuaDriver("plc", {"endpoint": "opc.tcp://127.0.0.1:1/none", "connect_timeout": 2})
    try:
        await driver.connect()
    except Exception:
        pass
    assert driver.connected is False
    assert driver._client is None


async def test_server_limits_are_read_and_logged(caplog):
    async with local_opcua_server({"a": 1.0}) as srv:
        await srv.set_limit("MaxMonitoredItemsPerCall", 1000)
        await srv.set_limit("MaxNodesPerRead", 1000)
        driver = OpcuaDriver("plc", {"endpoint": srv.endpoint})
        with caplog.at_level(logging.INFO, logger="app.drivers.opcua_driver"):
            await driver.connect()
        try:
            assert driver.server_limits["MaxMonitoredItemsPerCall"] == 1000
            assert driver.server_limits["MaxNodesPerRead"] == 1000
            assert set(driver.server_limits) >= {
                "MaxSubscriptions",
                "MaxMonitoredItemsPerSubscription",
                "MaxMonitoredItems",
                "MaxSessions",
            }
            assert "server limits: MaxNodesPerRead=1000" in caplog.text
        finally:
            await driver.disconnect()


async def test_connect_button_replaces_driver_without_leaking(opcua_server):
    import json

    from app.drivers.driver_manager import DriverManager
    from app.models.datasource import DataSource, ProtocolType

    ds = DataSource(id=1, name="plc", protocol=ProtocolType.OPCUA, enabled=True,
                    config=json.dumps({"endpoint": opcua_server.endpoint, "address_prefix": "x"}))
    manager = DriverManager()
    try:
        await manager.connect_source(ds)
        first = manager.get_driver(1)
        await manager.connect_source(ds)
        second = manager.get_driver(1)
        assert first is not second
        assert first.connected is False
        assert second.connected is True
        assert opcua_server.session_count() == 1
    finally:
        await manager.disconnect_all()
    assert opcua_server.session_count() == 0


import pytest

from app.drivers.opcua_driver import _endpoint_url


@pytest.mark.parametrize("raw, expected", [
    ("opc.tcp://192.168.10.10", "opc.tcp://192.168.10.10:4840"),
    ("opc.tcp://192.168.10.10/", "opc.tcp://192.168.10.10:4840/"),
    ("opc.tcp://plc.local/freeopcua/server", "opc.tcp://plc.local:4840/freeopcua/server"),
    ("opc.tcp://192.168.10.10:4841", "opc.tcp://192.168.10.10:4841"),
    ("  opc.tcp://192.168.10.10:4840 ", "opc.tcp://192.168.10.10:4840"),
    ("192.168.10.10", "opc.tcp://192.168.10.10:4840"),
    ("opc.tcp://[fe80::1]", "opc.tcp://[fe80::1]:4840"),
    ("", "opc.tcp://localhost:4840"),
    (None, "opc.tcp://localhost:4840"),
])
def test_endpoint_without_a_port_uses_4840(raw, expected):
    assert _endpoint_url(raw) == expected


@pytest.mark.parametrize("raw, port, expected", [
    ("192.168.10.10", 4841, "opc.tcp://192.168.10.10:4841"),
    ("192.168.10.10", "4841", "opc.tcp://192.168.10.10:4841"),
    ("192.168.10.10", "", "opc.tcp://192.168.10.10:4840"),
    ("192.168.10.10", None, "opc.tcp://192.168.10.10:4840"),
    # The Port setting wins over a port written in the address
    ("opc.tcp://192.168.10.10:4840", 4842, "opc.tcp://192.168.10.10:4842"),
    ("plc.local/freeopcua/server", 4841, "opc.tcp://plc.local:4841/freeopcua/server"),
])
def test_port_setting(raw, port, expected):
    assert _endpoint_url(raw, port) == expected


@pytest.mark.parametrize("port", ["abc", 0, 70000])
def test_bad_port_setting_is_refused(port):
    with pytest.raises(ValueError):
        _endpoint_url("192.168.10.10", port)


async def test_host_and_port_settings_connect_there(monkeypatch):
    import asyncua

    tried = []

    async def fake_connect(self, *args, **kwargs):
        tried.append((self.server_url.scheme, self.server_url.hostname, self.server_url.port))
        raise OSError("refused")

    monkeypatch.setattr(asyncua.Client, "connect", fake_connect)
    driver = OpcuaDriver("plc", {"endpoint": "192.168.10.10", "port": 4841, "connect_timeout": 2})
    with pytest.raises(ConnectionError, match="192.168.10.10 port 4841"):
        await driver.connect()
    assert tried == [("opc.tcp", "192.168.10.10", 4841)]


async def test_endpoint_without_a_port_connects_to_4840(monkeypatch):
    """asyncua used to get port None from such a URL, which Windows rejects (WinError 10049)."""
    import asyncua

    tried = []

    async def fake_connect(self, *args, **kwargs):
        tried.append((self.server_url.hostname, self.server_url.port))
        raise OSError("refused")

    monkeypatch.setattr(asyncua.Client, "connect", fake_connect)
    driver = OpcuaDriver("plc", {"endpoint": "opc.tcp://192.168.10.10", "connect_timeout": 2})
    with pytest.raises(ConnectionError) as info:
        await driver.connect()
    assert tried == [("192.168.10.10", 4840)]
    assert str(info.value) == "could not connect to 192.168.10.10 port 4840: refused"


async def test_failed_connect_names_host_and_port():
    driver = OpcuaDriver("plc", {"endpoint": "opc.tcp://127.0.0.1:1/none", "connect_timeout": 2})
    with pytest.raises(ConnectionError, match=r"could not connect to 127\.0\.0\.1 port 1: "):
        await driver.connect()


async def test_bad_port_is_named():
    driver = OpcuaDriver("plc", {"endpoint": "opc.tcp://plc:notaport", "connect_timeout": 2})
    with pytest.raises(ConnectionError, match="invalid port"):
        await driver.connect()
