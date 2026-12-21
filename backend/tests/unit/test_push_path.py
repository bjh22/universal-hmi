"""The tag engine's push path (plan step 3).

Live values enter through ingest(), whether a driver pushes them (MQTT now, OPC UA
subscriptions next) or the polling loop reads them. Changes go to browsers through
one send loop that batches everything within ws_send_window_ms into one message,
and to change listeners (the alarm service) at once, in order.
"""

import asyncio
import time

import pytest

from app.core.config import settings
from app.drivers.base import ProtocolDriver
from app.drivers.ethernet_ip_driver import EthernetIpDriver
from app.drivers.modbus_driver import ModbusDriver
from app.drivers.mqtt_driver import MqttDriver
from app.drivers.opcua_driver import OpcuaDriver
from app.models.tag import Tag, TagDataType
from app.services.tag_engine import CLOSE_SLOW_CLIENT, TagEngine

DS = 3


class PushDriver(ProtocolDriver):
    """A driver that pushes values, like MQTT or OPC UA subscriptions."""

    def __init__(self):
        super().__init__("push", {})
        self.connected = True

    @property
    def pushes_values(self) -> bool:
        return True

    async def connect(self):
        self.connected = True

    async def disconnect(self):
        self.connected = False

    async def read_tag(self, address):
        raise AssertionError("a pushing driver is never polled")

    async def read_tags(self, addresses):
        raise AssertionError("a pushing driver is never polled")

    async def browse(self, path=None):
        return []

    async def write_tag(self, address, value):
        return True

    def push(self, *updates):
        self._emit_values(list(updates))


class PolledDriver(ProtocolDriver):
    """A driver the polling loop reads, like Modbus."""

    def __init__(self):
        super().__init__("polled", {})
        self.connected = True
        self.values = {}

    async def connect(self):
        self.connected = True

    async def disconnect(self):
        self.connected = False

    async def read_tag(self, address):
        return self.values.get(address)

    async def read_tags(self, addresses):
        return {a: self.values.get(a) for a in addresses}

    async def browse(self, path=None):
        return []

    async def write_tag(self, address, value):
        return True


class Manager:
    def __init__(self, drivers):
        self.drivers = drivers
        self._listeners = []

    def add_driver_listener(self, listener):
        self._listeners.append(listener)

    def get_driver(self, ds_id):
        return self.drivers.get(ds_id)

    def trigger_reconnect(self, ds_id):
        pass


def _tag(name, tag_id, address, *, data_type=TagDataType.FLOAT, deadband=None,
         alarm=False, ds=DS):
    return Tag(
        id=tag_id, name=name, data_type=data_type, data_source_id=ds, address=address,
        simulation_enabled=False, is_system=False, deadband=deadband,
        alarm_enabled=alarm,
    )


def _engine(driver, tags):
    te = TagEngine()
    for t in tags:
        te.register_tag(t)
    te.set_driver_manager(Manager({DS: driver}))
    return te


async def _next_update(q, timeout=2.0):
    while True:
        msg = await asyncio.wait_for(q.get(), timeout)
        if msg.get("type") == "tag_update":
            return msg["data"]


class TestIngest:
    def test_driver_is_told_the_addresses_with_options(self):
        driver = PushDriver()
        _engine(driver, [
            _tag("A", 1, "ns=4;s=A", deadband=0.5),
            _tag("A2", 2, "ns=4;s=A", deadband=0.2),
            _tag("B", 3, "ns=4;s=B", alarm=True, data_type=TagDataType.BOOL),
            _tag("C", 4, "ns=4;s=C"),
        ])
        assert driver._addresses == {
            "ns=4;s=A": {"deadband": 0.2, "alarm": False},
            "ns=4;s=B": {"deadband": None, "alarm": True},
            "ns=4;s=C": {"deadband": None, "alarm": False},
        }

    def test_address_list_follows_tag_changes(self):
        driver = PushDriver()
        te = _engine(driver, [_tag("A", 1, "ns=4;s=A")])
        te.register_tag(_tag("B", 2, "ns=4;s=B"))
        assert set(driver._addresses) == {"ns=4;s=A", "ns=4;s=B"}
        te.unregister_tag("A")
        assert set(driver._addresses) == {"ns=4;s=B"}

    def test_pushed_value_reaches_every_tag_on_that_address(self):
        driver = PushDriver()
        te = _engine(driver, [_tag("A", 1, "ns=4;s=A"), _tag("A2", 2, "ns=4;s=A")])
        driver.push(("ns=4;s=A", 12.5, "good"))
        assert te.get_value("A").value == 12.5
        assert te.get_value("A2").value == 12.5
        assert te.get_value("A").quality == "good"

    def test_deadband_holds_small_changes_but_not_quality_changes(self):
        driver = PushDriver()
        te = _engine(driver, [_tag("A", 1, "ns=4;s=A", deadband=1.0)])
        driver.push(("ns=4;s=A", 10.0, "good"))
        driver.push(("ns=4;s=A", 10.5, "good"))
        assert te.get_value("A").value == 10.0
        driver.push(("ns=4;s=A", 11.2, "good"))
        assert te.get_value("A").value == 11.2
        # Back from bad with a value inside the deadband: still stored
        driver.push(("ns=4;s=A", None, "bad"))
        assert te.get_value("A").quality == "bad"
        driver.push(("ns=4;s=A", 11.4, "good"))
        assert te.get_value("A").value == 11.4
        assert te.get_value("A").quality == "good"

    def test_unchanged_values_are_not_recorded(self):
        driver = PushDriver()
        te = _engine(driver, [_tag("A", 1, "ns=4;s=A")])
        seen = []
        te.add_change_listener(lambda n, v, q: seen.append((n, v, q)))
        driver.push(("ns=4;s=A", 1.0, "good"))
        driver.push(("ns=4;s=A", 1.0, "good"))
        driver.push(("ns=4;s=A", 2.0, "good"))
        assert seen == [("A", 1.0, "good"), ("A", 2.0, "good")]

    def test_listeners_see_every_change_in_order(self):
        driver = PushDriver()
        te = _engine(driver, [_tag("P", 1, "ns=4;s=P", data_type=TagDataType.BOOL)])
        seen = []
        te.add_change_listener(lambda n, v, q: seen.append(v))
        # A pulse inside one push: the listener sees both edges
        driver.push(("ns=4;s=P", True, "good"), ("ns=4;s=P", False, "good"))
        assert seen == [True, False]

    def test_bad_status_marks_tag_bad_and_keeps_value(self):
        driver = PushDriver()
        te = _engine(driver, [_tag("A", 1, "ns=4;s=A")])
        driver.push(("ns=4;s=A", 5.0, "good"))
        driver.push(("ns=4;s=A", None, "bad"))
        tv = te.get_value("A")
        assert (tv.value, tv.quality) == (5.0, "bad")

    def test_connection_loss_marks_tags_bad_at_once(self):
        driver = PushDriver()
        te = _engine(driver, [_tag("A", 1, "ns=4;s=A"), _tag("B", 2, "ns=4;s=B")])
        driver.push(("ns=4;s=A", 5.0, "good"), ("ns=4;s=B", 6.0, "good"))
        driver.connected = False
        driver._emit_status()
        assert te.get_value("A").quality == "bad"
        assert te.get_value("B").quality == "bad"

    def test_other_data_sources_are_untouched(self):
        driver = PushDriver()
        te = _engine(driver, [_tag("A", 1, "ns=4;s=A"), _tag("X", 2, "ns=4;s=A", ds=9)])
        driver.push(("ns=4;s=A", 5.0, "good"))
        assert te.get_value("A").value == 5.0
        assert te.get_value("X").value != 5.0

    def test_mqtt_messages_are_pushed(self):
        driver = MqttDriver("broker", {})
        te = _engine(driver, [
            _tag("Temp", 1, "sensors/oven:temp"),
            _tag("Raw", 2, "sensors/raw"),
        ])
        driver._handle_message("sensors/oven", {"temp": 181.5, "rh": 20})
        driver._handle_message("sensors/raw", 7.0)
        driver._handle_message("sensors/other", 1.0)
        assert te.get_value("Temp").value == 181.5
        assert te.get_value("Raw").value == 7.0

    def test_mqtt_values_already_received_reach_a_new_tag(self):
        driver = MqttDriver("broker", {})
        te = _engine(driver, [])
        driver._handle_message("sensors/oven", {"temp": 99.0})
        te.register_tag(_tag("Temp", 1, "sensors/oven:temp"))
        assert te.get_value("Temp").value == 99.0


class TestPolledDrivers:
    async def test_polled_values_go_through_ingest(self, monkeypatch):
        monkeypatch.setattr(settings, "ws_update_interval_ms", 20)
        driver = PolledDriver()
        driver.values = {"40001": 3.0}
        te = _engine(driver, [_tag("M", 1, "40001", deadband=0.5)])
        await te.start_simulation()
        try:
            await asyncio.sleep(0.1)
            assert te.get_value("M").value == 3.0
            driver.values["40001"] = 3.2  # inside the deadband
            await asyncio.sleep(0.1)
            assert te.get_value("M").value == 3.0
            driver.values["40001"] = 4.0
            await asyncio.sleep(0.1)
            assert te.get_value("M").value == 4.0
        finally:
            await te.stop_simulation()

    async def test_pushing_driver_is_not_polled(self, monkeypatch):
        monkeypatch.setattr(settings, "ws_update_interval_ms", 20)
        driver = PushDriver()  # read_tag raises if called
        te = _engine(driver, [_tag("A", 1, "ns=4;s=A")])
        await te.start_simulation()
        try:
            await asyncio.sleep(0.1)
        finally:
            await te.stop_simulation()


class TestSendWindow:
    async def test_change_reaches_browser_within_the_window(self, monkeypatch):
        monkeypatch.setattr(settings, "ws_send_window_ms", 50)
        driver = PushDriver()
        te = _engine(driver, [_tag("A", 1, "ns=4;s=A")])
        q = te.subscribe()
        await te.start_simulation()
        try:
            while not q.empty():
                q.get_nowait()
            await asyncio.sleep(0.2)  # let the first system-tag send go out
            while not q.empty():
                q.get_nowait()
            start = time.monotonic()
            driver.push(("ns=4;s=A", 42.0, "good"))
            while True:
                data = await _next_update(q)
                if "A" in data:
                    break
            elapsed = time.monotonic() - start
            assert data["A"]["value"] == 42.0
            # The plan's budget is about 50 ms here; allow a slow CI machine
            assert elapsed < 0.15, f"took {elapsed * 1000:.0f} ms"
        finally:
            await te.stop_simulation()

    async def test_message_rate_is_capped_and_last_values_arrive(self, monkeypatch):
        monkeypatch.setattr(settings, "ws_send_window_ms", 50)
        driver = PushDriver()
        tags = [_tag(f"T{i}", i + 1, f"ns=4;s=T{i}") for i in range(50)]
        te = _engine(driver, tags)
        q = te.subscribe()
        await te.start_simulation()
        try:
            await asyncio.sleep(0.2)
            while not q.empty():
                q.get_nowait()
            # 500 changes spread over 1 s (10 per tag)
            for step in range(10):
                driver.push(*[(f"ns=4;s=T{i}", float(step * 100 + i), "good") for i in range(50)])
                await asyncio.sleep(0.1)
            await asyncio.sleep(0.15)
            messages = []
            while not q.empty():
                msg = q.get_nowait()
                if msg.get("type") == "tag_update":
                    messages.append(msg["data"])
            # At 50 ms, no more than about 20 messages a second
            assert len(messages) <= 24
            final = {}
            for data in messages:
                for name, tv in data.items():
                    final[name] = tv["value"]
            for i in range(50):
                assert final[f"T{i}"] == float(900 + i)
        finally:
            await te.stop_simulation()

    async def test_slow_client_is_closed_not_blocking(self):
        driver = PushDriver()
        te = _engine(driver, [_tag("A", 1, "ns=4;s=A")])
        slow = te.subscribe()
        fast = te.subscribe()
        for i in range(200 + 10):
            te._broadcast({"type": "tag_update", "data": {"A": {"value": i}}})
            while not fast.empty():
                fast.get_nowait()
        # The slow client got nothing but the request to close, and was dropped
        assert slow.qsize() == 1
        assert slow.get_nowait() is CLOSE_SLOW_CLIENT
        assert slow not in te._subscribers
        assert fast in te._subscribers

    async def test_slow_client_websocket_closes_with_try_again_code(self, monkeypatch):
        from app.api import websocket as ws_api

        class FakeSocket:
            def __init__(self):
                self.closed_with = None
                self.sent = []

            async def accept(self):
                pass

            async def send_json(self, msg):
                self.sent.append(msg)

            async def close(self, code=1000):
                self.closed_with = code

        te = TagEngine()
        q = asyncio.Queue()
        q.put_nowait(CLOSE_SLOW_CLIENT)
        monkeypatch.setattr(te, "subscribe", lambda: q)
        monkeypatch.setattr(ws_api, "tag_engine", te)
        sock = FakeSocket()
        await asyncio.wait_for(ws_api.websocket_endpoint(sock), 5)
        assert sock.closed_with == 1013
        # Only the snapshot went out; the browser reconnects for a fresh one
        assert [m["type"] for m in sock.sent] == ["snapshot"]


class TestDriverInterface:
    @pytest.mark.parametrize("cls,config", [
        (ModbusDriver, {"host": "127.0.0.1"}),
        (EthernetIpDriver, {"host": "127.0.0.1"}),
        (MqttDriver, {}),
        (OpcuaDriver, {"endpoint_url": "opc.tcp://127.0.0.1:4840"}),
    ])
    def test_every_driver_supports_the_push_hooks(self, cls, config):
        driver = cls("d", config)
        assert isinstance(driver.pushes_values, bool)
        got = []
        driver.set_change_callback(got.extend)
        driver.set_status_callback(lambda c: None)
        driver.set_addresses({"x": {"deadband": None, "alarm": False}})
        driver._emit_values([("x", 1, "good")])
        assert got == [("x", 1, "good")]


def test_send_timing_is_logged(monkeypatch, caplog):
    """The server logs how long changes waited before going to the browsers."""
    import logging

    import app.services.tag_engine as tag_engine_module
    from app.services.tag_engine import TagEngine

    monkeypatch.setattr(tag_engine_module, "_SEND_STATS_INTERVAL_S", 0.0)
    te = TagEngine()
    with caplog.at_level(logging.INFO, logger="app.services.tag_engine"):
        te._note_send(3, time.monotonic() - 0.12)
    line = next(r.getMessage() for r in caplog.records if "Browser updates" in r.getMessage())
    assert "1 tag_update messages (3 values)" in line
    assert "longest wait from a value arriving to its send 12" in line
