"""Switching projects closes the old project's data source drivers and connects the
new project's (December 21, 2026: OPC UA kept running after opening the demo)."""

import asyncio

from app.drivers.opcua_driver import OpcuaDriver
from app.services.tag_engine import TagEngine
from tests.opcua_test_server import local_opcua_server


class _FakeManager:
    def __init__(self):
        self.calls: list[str] = []
        self.drivers: dict = {}

    def add_driver_listener(self, listener):
        pass

    async def disconnect_all(self):
        self.calls.append("disconnect_all")

    async def load_and_connect(self, session):
        self.calls.append("load_and_connect")


async def test_reload_restarts_the_drivers(db_session):
    engine = TagEngine()
    manager = _FakeManager()
    engine.set_driver_manager(manager)
    try:
        await engine.reload(db_session)
    finally:
        await engine.stop_simulation()
    assert manager.calls == ["disconnect_all", "load_and_connect"]


async def test_nothing_keeps_running_when_closing_the_session_is_cut_off(monkeypatch):
    """A slow PLC can take longer than the close timeout; the publish loop and the
    reconnect supervisor must still stop."""
    import app.drivers.opcua_driver as mod

    async with local_opcua_server({"t1": 1.0}) as srv:
        driver = OpcuaDriver(name="PLC", config={"endpoint": srv.endpoint})
        driver.set_change_callback(lambda updates: None)
        driver.set_addresses({srv.address("t1"): {}})
        await driver.connect()
        for _ in range(100):
            if driver.subscription_status["subscribed"] == 1:
                break
            await asyncio.sleep(0.05)
        client = driver._client
        sessions = list(client.uaclient._sessions.values())
        assert any(s._publish_task is not None for s in sessions)
        monkeypatch.setattr(mod, "_CLOSE_TIMEOUT", 0.0)
        await driver.disconnect()
        await asyncio.sleep(0.1)
        for session in sessions:
            assert session._publish_task is None or session._publish_task.done()
        assert client._supervisor_task is None or client._supervisor_task.done()
