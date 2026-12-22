"""Recovery through asyncua's auto-reconnect (plan step 2)."""

import asyncio
import time

import pytest

from app.drivers.driver_manager import DriverManager
from app.drivers.opcua_driver import OpcuaDriver
from tests.opcua_test_server import free_port, local_opcua_server


async def _wait_for(predicate, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition not met in time")
        await asyncio.sleep(0.05)


async def test_server_restart_reconnects_with_the_same_client():
    port = free_port()
    async with local_opcua_server({"speed": 1.0}, port=port) as srv:
        driver = OpcuaDriver("plc", {"endpoint": srv.endpoint})
        await driver.connect()
        client = driver._client
        assert driver.connected and driver.recovers_itself
    try:
        # Server gone: the driver reports disconnected so its tags show bad
        await _wait_for(lambda: not driver.connected, 5)
        assert driver._client is client
        async with local_opcua_server({"speed": 2.0}, port=port) as srv2:
            await _wait_for(lambda: driver.connected, 15)
            assert driver._client is client
            assert await driver.read_tag(srv2.address("speed")) == 2.0
            assert srv2.session_count() == 1
    finally:
        await driver.disconnect()


async def test_short_drop_recovers_with_one_session(opcua_server):
    driver = OpcuaDriver("plc", {"endpoint": opcua_server.endpoint})
    await driver.connect()
    seen: list[bool] = []
    original = driver._on_client_state

    def record(state):
        original(state)
        seen.append(driver.connected)

    driver._on_client_state = record
    try:
        # Drop the TCP connection only. (asyncua's test server closes the session
        # when the socket drops, so the client creates a new one; a PLC that keeps
        # the session lets asyncua re-activate it instead.)
        opcua_server.server.bserver.clients[0].transport.close()
        await _wait_for(lambda: False in seen and seen[-1] is True, 10)
        assert driver.connected
        assert opcua_server.session_count() == 1
        assert await driver.read_tag(opcua_server.address("count")) == 7
    finally:
        await driver.disconnect()


async def test_write_while_reconnecting_fails_fast():
    port = free_port()
    async with local_opcua_server({"speed": 1.0}, port=port) as srv:
        address = srv.address("speed")
        driver = OpcuaDriver("plc", {"endpoint": srv.endpoint, "reconnect_request_timeout": 2})
        await driver.connect()
    try:
        await _wait_for(lambda: not driver.connected, 5)
        started = time.monotonic()
        with pytest.raises(Exception):
            await driver.write_tag(address, 3.0)
        assert time.monotonic() - started < 6
    finally:
        await driver.disconnect()


async def test_manager_leaves_recovery_to_asyncua_after_first_connect(opcua_server):
    import json

    from app.models.datasource import DataSource, ProtocolType

    ds = DataSource(id=3, name="plc", protocol=ProtocolType.OPCUA, enabled=True,
                    config=json.dumps({"endpoint": opcua_server.endpoint, "address_prefix": "x"}))
    manager = DriverManager()
    try:
        await manager.connect_source(ds)
        driver = manager.get_driver(3)
        driver.connected = False  # as the tag engine would see during a drop
        manager.trigger_reconnect(3)
        assert 3 not in manager._reconnect_tasks
    finally:
        await manager.disconnect_all()


async def test_manager_retries_first_connect():
    port = free_port()
    import json

    from app.models.datasource import DataSource, ProtocolType

    ds = DataSource(id=4, name="plc", protocol=ProtocolType.OPCUA, enabled=True,
                    config=json.dumps({"endpoint": f"opc.tcp://127.0.0.1:{port}/test",
                                       "address_prefix": "x", "connect_timeout": 2}))
    manager = DriverManager()
    try:
        await manager.connect_source(ds)
        driver = manager.get_driver(4)
        assert not driver.connected and not driver.recovers_itself
        assert 4 in manager._reconnect_tasks
        async with local_opcua_server({"a": 1.0}, port=port):
            await _wait_for(lambda: driver.connected, 15)
    finally:
        await manager.disconnect_all()
