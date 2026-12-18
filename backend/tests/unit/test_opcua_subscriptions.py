"""OPC UA subscriptions replace polling (plan step 4).

The driver makes one subscription per data source with a monitored item for every
address the tag engine needs, and pushes each change through the change callback.
"""

import asyncio
import logging
import time
from types import SimpleNamespace

import pytest
from asyncua import ua

import app.drivers.opcua_driver as opcua_module
from app.drivers.opcua_driver import OpcuaDriver, _quality
from app.models.tag import Tag, TagDataType
from app.services.tag_engine import TagEngine
from tests.opcua_test_server import free_port, local_opcua_server

DS = 5


async def _wait_for(predicate, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition not met in time")
        await asyncio.sleep(0.02)


class Recorder:
    """Collects what the driver pushes."""

    def __init__(self, driver: OpcuaDriver):
        self.updates: list[tuple] = []
        driver.set_change_callback(self.updates.extend)

    def latest(self, address: str):
        for addr, value, quality in reversed(self.updates):
            if addr == address:
                return value, quality
        return None

    def values(self, address: str) -> list:
        return [v for a, v, q in self.updates if a == address and q != "bad"]

    def clear(self) -> None:
        self.updates.clear()


def _opts(deadband=None, alarm=False) -> dict:
    return {"deadband": deadband, "alarm": alarm}


async def _connected(srv, addresses: dict[str, dict], **config) -> tuple[OpcuaDriver, Recorder]:
    driver = OpcuaDriver("plc", {"endpoint": srv.endpoint, **config})
    rec = Recorder(driver)
    driver.set_addresses(addresses)
    await driver.connect()
    return driver, rec


class TestSubscribing:
    async def test_initial_values_are_pushed_without_reads(self, opcua_server):
        speed, count = opcua_server.address("speed"), opcua_server.address("count")
        driver, rec = await _connected(opcua_server, {speed: _opts(), count: _opts()})
        try:
            assert driver.pushes_values
            await _wait_for(lambda: rec.latest(speed) and rec.latest(count))
            assert rec.latest(speed) == (1.5, "good")
            assert rec.latest(count) == (7, "good")
            assert opcua_server.subscription_count() == 1
            # The tag engine's batch read is answered from what was pushed
            reads = []
            original = driver._client.uaclient.read

            async def counting_read(params):
                reads.append(params)
                return await original(params)

            driver._client.uaclient.read = counting_read
            assert await driver.read_tags([speed, count]) == {speed: 1.5, count: 7}
            assert reads == []
            assert driver.subscription_status["subscribed"] == 2
        finally:
            await driver.disconnect()

    async def test_change_arrives_within_about_one_publishing_interval(self, opcua_server):
        speed = opcua_server.address("speed")
        driver, rec = await _connected(opcua_server, {speed: _opts()})
        try:
            await _wait_for(lambda: rec.latest(speed))
            await asyncio.sleep(0.3)
            rec.clear()
            start = time.monotonic()
            await opcua_server.write("speed", 9.25)
            await _wait_for(lambda: rec.latest(speed) == (9.25, "good"), 2)
            elapsed = time.monotonic() - start
            # Sampling 100 ms + publishing 100 ms; allow a slow CI machine
            assert elapsed < 0.5, f"took {elapsed * 1000:.0f} ms"
        finally:
            await driver.disconnect()

    async def test_deadband_holds_small_changes(self, opcua_server):
        speed = opcua_server.address("speed")
        driver, rec = await _connected(opcua_server, {speed: _opts(deadband=0.5)})
        try:
            await _wait_for(lambda: rec.latest(speed))
            assert driver._items[speed].filtered
            rec.clear()
            await opcua_server.write("speed", 1.7)  # inside the band
            await asyncio.sleep(0.5)
            assert rec.values(speed) == []
            await opcua_server.write("speed", 3.0)  # outside it
            await _wait_for(lambda: rec.latest(speed) == (3.0, "good"), 2)
        finally:
            await driver.disconnect()

    async def test_alarm_tags_get_a_deeper_queue_and_keep_short_pulses(self, opcua_server):
        running, speed = opcua_server.address("running"), opcua_server.address("speed")
        driver, rec = await _connected(
            opcua_server, {running: _opts(alarm=True), speed: _opts()}
        )
        try:
            await _wait_for(lambda: rec.latest(running))
            assert driver._items[running].queue_size == 10
            assert driver._items[speed].queue_size == 1
            item = driver._items[running]
            data = item.sub._monitored_items[item.client_handle]
            assert data.queuesize == 10
            rec.clear()
            # A pulse shorter than the publishing interval still shows both edges
            await opcua_server.write("running", True)
            await asyncio.sleep(0.12)
            await opcua_server.write("running", False)
            await _wait_for(lambda: rec.values(running)[-1:] == [False], 2)
            assert True in rec.values(running)
        finally:
            await driver.disconnect()


class TestTagListChanges:
    async def test_added_removed_and_edited_tags_update_the_monitored_items(self, opcua_server):
        speed, count = opcua_server.address("speed"), opcua_server.address("count")
        driver, rec = await _connected(opcua_server, {speed: _opts(deadband=5.0)})
        try:
            await _wait_for(lambda: rec.latest(speed))
            sub = driver._subs[0]
            handle = driver._items[speed].server_handle

            # Add a tag
            driver.set_addresses({speed: _opts(deadband=5.0), count: _opts()})
            await _wait_for(lambda: rec.latest(count) == (7, "good"))
            assert set(driver._items) == {speed, count}

            # Edit the deadband: the item is changed in place, not re-made
            driver.set_addresses({speed: _opts(deadband=None), count: _opts()})
            await _wait_for(lambda: driver._items[speed].deadband is None)
            assert driver._items[speed].server_handle == handle
            assert not driver._items[speed].filtered
            rec.clear()
            await opcua_server.write("speed", 2.0)  # would have been inside 5.0
            await _wait_for(lambda: rec.latest(speed) == (2.0, "good"), 2)

            # Remove a tag
            driver.set_addresses({speed: _opts()})
            await _wait_for(lambda: count not in driver._items and len(sub._monitored_items) == 1)
            rec.clear()
            await opcua_server.write("count", 8)
            await asyncio.sleep(0.4)
            assert rec.latest(count) is None
            assert driver._subs == [sub]  # same subscription throughout
            assert opcua_server.subscription_count() == 1
        finally:
            await driver.disconnect()

    async def test_unknown_node_shows_only_that_tag_bad(self, opcua_server, caplog):
        speed = opcua_server.address("speed")
        missing = opcua_server.address("nope")
        caplog.set_level(logging.WARNING, logger="app.drivers.opcua_driver")
        driver, rec = await _connected(opcua_server, {speed: _opts(), missing: _opts()})
        try:
            await _wait_for(lambda: rec.latest(speed) and rec.latest(missing))
            assert rec.latest(speed) == (1.5, "good")
            assert rec.latest(missing) == (None, "bad")
            assert "BadNodeIdUnknown" in driver.refused[missing]
            status = driver.subscription_status
            assert (status["subscribed"], status["refused"]) == (1, 1)
            # Warned once, even when the tag list is sent again
            driver.set_addresses({speed: _opts(), missing: _opts()})
            await asyncio.sleep(0.4)
            warnings = [r for r in caplog.records if "1 refused" in r.getMessage()]
            assert len(warnings) == 1
            # Removing the tag clears it
            driver.set_addresses({speed: _opts()})
            await _wait_for(lambda: not driver.refused)
        finally:
            await driver.disconnect()

    async def test_invalid_address_is_refused_not_fatal(self, opcua_server):
        speed = opcua_server.address("speed")
        driver, rec = await _connected(opcua_server, {speed: _opts(), "not a node id!": _opts()})
        try:
            await _wait_for(lambda: rec.latest(speed))
            assert rec.latest("not a node id!") == (None, "bad")
            assert "not a valid OPC UA node id" in driver.refused["not a node id!"]
        finally:
            await driver.disconnect()


class FakeSub:
    """Stands in for asyncua's Subscription to script what the server answers."""

    def __init__(self, answers):
        self.answers = list(answers)
        self.requests = []
        self._monitored_items = {}

    async def create_monitored_items(self, requests):
        self.requests.append(requests)
        answer = self.answers.pop(0)
        return [answer(r) for r in requests]


class TestFilterRefused:
    async def test_item_is_made_again_without_the_filter(self):
        driver = OpcuaDriver("plc", {"endpoint": "opc.tcp://x"})
        rec = Recorder(driver)

        def refuse_filters(req):
            if req.RequestedParameters.Filter is not None:
                return ua.StatusCode(ua.StatusCodes.BadFilterNotAllowed)
            return 100 + req.RequestedParameters.ClientHandle

        driver._subs = [FakeSub([refuse_filters, refuse_filters])]
        await driver._create_items([("ns=2;s=A", 0.5, 1), ("ns=2;s=B", None, 1)])
        assert set(driver._items) == {"ns=2;s=A", "ns=2;s=B"}
        assert not driver._items["ns=2;s=A"].filtered
        assert driver._items["ns=2;s=A"].deadband == 0.5  # HMI still applies it
        assert driver.refused == {}
        assert len(driver._subs[0].requests) == 2
        assert [r.RequestedParameters.Filter for r in driver._subs[0].requests[1]] == [None]
        assert rec.updates == []

    async def test_other_refusals_show_the_tag_bad(self):
        driver = OpcuaDriver("plc", {"endpoint": "opc.tcp://x"})
        rec = Recorder(driver)
        driver._subs = [FakeSub([lambda r: ua.StatusCode(ua.StatusCodes.BadNotReadable)])]
        await driver._create_items([("ns=2;s=A", None, 1)])
        assert driver._items == {}
        assert "BadNotReadable" in driver.refused["ns=2;s=A"]
        assert rec.updates == [("ns=2;s=A", None, "bad")]


class TestQuality:
    @pytest.mark.parametrize(
        "code, expected",
        [
            (ua.StatusCodes.Good, "good"),
            (ua.StatusCodes.GoodClamped, "good"),
            (ua.StatusCodes.UncertainLastUsableValue, "uncertain"),
            (ua.StatusCodes.UncertainSensorNotAccurate, "uncertain"),
            (ua.StatusCodes.BadSensorFailure, "bad"),
            (ua.StatusCodes.BadOutOfService, "bad"),
        ],
    )
    def test_status_codes_map_to_quality(self, code, expected):
        assert _quality(ua.StatusCode(code)) == expected

    def _notify(self, driver, handle, value, code):
        data = SimpleNamespace(
            subscription_data=SimpleNamespace(client_handle=handle),
            monitored_item=SimpleNamespace(Value=SimpleNamespace(StatusCode=ua.StatusCode(code))),
        )
        driver.datachange_notification(None, value, data)

    def test_notification_quality_reaches_the_tag_engine(self):
        driver = OpcuaDriver("plc", {"endpoint": "opc.tcp://x"})
        rec = Recorder(driver)
        item = opcua_module._Item("ns=2;s=A", 1, None, 1, None)
        driver._items[item.address] = item
        driver._by_handle[1] = item
        self._notify(driver, 1, 4.0, ua.StatusCodes.Good)
        self._notify(driver, 1, 4.5, ua.StatusCodes.UncertainLastUsableValue)
        self._notify(driver, 1, 0.0, ua.StatusCodes.BadSensorFailure)
        assert rec.updates == [
            ("ns=2;s=A", 4.0, "good"),
            ("ns=2;s=A", 4.5, "uncertain"),
            ("ns=2;s=A", None, "bad"),
        ]
        # The last good value is kept, marked bad
        assert driver._latest["ns=2;s=A"] == (4.5, "bad")
        # Unknown handles (an item just deleted) are ignored
        self._notify(driver, 99, 1.0, ua.StatusCodes.Good)
        assert len(rec.updates) == 3


class TestDeadSubscription:
    async def test_silent_subscription_shows_tags_bad_until_it_sends_again(
        self, opcua_server, monkeypatch
    ):
        monkeypatch.setattr(opcua_module, "_HEALTH_CHECK_INTERVAL_S", 0.05)
        speed = opcua_server.address("speed")
        driver, rec = await _connected(opcua_server, {speed: _opts()})
        try:
            await _wait_for(lambda: rec.latest(speed))
            assert driver._dead_after() == pytest.approx(2.0)  # 100 ms x 10 x 2
            # Pretend nothing has come for a long time
            sub = driver._subs[0]
            driver._last_publish[id(sub)] = time.monotonic() - 60
            await _wait_for(lambda: rec.latest(speed) == (None, "bad"), 2)
            assert id(sub) in driver._dead
            # The next keep-alive (every second) brings the value back, unchanged
            await _wait_for(lambda: rec.latest(speed) == (1.5, "good"), 3)
            assert id(sub) not in driver._dead
        finally:
            await driver.disconnect()

    async def test_bad_subscription_status_shows_tags_bad(self, opcua_server):
        speed = opcua_server.address("speed")
        driver, rec = await _connected(opcua_server, {speed: _opts()})
        try:
            await _wait_for(lambda: rec.latest(speed))
            driver.status_change_notification(
                SimpleNamespace(Status=ua.StatusCode(ua.StatusCodes.BadTimeout))
            )
            assert rec.latest(speed) == (None, "bad")
            driver.status_change_notification(
                SimpleNamespace(Status=ua.StatusCode(ua.StatusCodes.Good))
            )
            assert rec.latest(speed) == (None, "bad")  # only real publishes revive it
        finally:
            await driver.disconnect()


class TestRecovery:
    async def test_server_restart_brings_values_back_on_one_subscription(self):
        port = free_port()
        async with local_opcua_server({"speed": 1.0}, port=port) as srv:
            speed = srv.address("speed")
            driver, rec = await _connected(srv, {speed: _opts()})
            statuses = []
            driver.set_status_callback(statuses.append)
            await _wait_for(lambda: rec.latest(speed) == (1.0, "good"))
        try:
            await _wait_for(lambda: not driver.connected, 5)
            assert False in statuses
            async with local_opcua_server({"speed": 2.0}, port=port) as srv2:
                await _wait_for(lambda: rec.latest(speed) == (2.0, "good"), 20)
                assert driver.connected and statuses[-1] is True
                assert srv2.session_count() == 1
                assert srv2.subscription_count() == 1
                rec.clear()
                await srv2.write("speed", 3.0)
                await _wait_for(lambda: rec.latest(speed) == (3.0, "good"), 2)
        finally:
            await driver.disconnect()

    async def test_disconnect_deletes_the_subscription(self, opcua_server):
        speed = opcua_server.address("speed")
        driver, rec = await _connected(opcua_server, {speed: _opts()})
        await _wait_for(lambda: rec.latest(speed))
        await driver.disconnect()
        await _wait_for(lambda: opcua_server.subscription_count() == 0)
        assert driver._subs == [] and driver._items == {}


class Manager:
    def __init__(self, drivers):
        self.drivers = drivers

    def add_driver_listener(self, listener):
        pass

    def get_driver(self, ds_id):
        return self.drivers.get(ds_id)

    def trigger_reconnect(self, ds_id):
        pass


def _tag(name, tag_id, address, **kw):
    return Tag(
        id=tag_id, name=name, data_type=kw.get("data_type", TagDataType.FLOAT),
        data_source_id=DS, address=address, simulation_enabled=False, is_system=False,
        deadband=kw.get("deadband"), alarm_enabled=kw.get("alarm", False),
    )


class TestWithTagEngine:
    async def test_plc_change_reaches_browsers_without_polling(self, opcua_server, monkeypatch):
        from app.core.config import settings

        monkeypatch.setattr(settings, "ws_update_interval_ms", 20)
        speed = opcua_server.address("speed")
        driver = OpcuaDriver("plc", {"endpoint": opcua_server.endpoint})
        te = TagEngine()
        te.register_tag(_tag("Speed", 1, speed))
        te.register_tag(_tag("Alarmed", 2, opcua_server.address("count"),
                             data_type=TagDataType.INT, alarm=True))
        te.set_driver_manager(Manager({DS: driver}))
        te.attach_driver(DS, driver)
        await driver.connect()
        assert driver._addresses[opcua_server.address("count")]["alarm"] is True

        def never_polled(*args, **kwargs):
            raise AssertionError("the tag engine must not poll an OPC UA source")

        driver.read_tags = never_polled
        reads = []
        original = driver._client.uaclient.read

        async def counting_read(params):
            reads.append(params)
            return await original(params)

        driver._client.uaclient.read = counting_read
        q = te.subscribe()
        await te.start_simulation()
        try:
            await _wait_for(lambda: getattr(te.get_value("Speed"), "value", None) == 1.5, 3)
            await asyncio.sleep(0.3)
            while not q.empty():
                q.get_nowait()
            start = time.monotonic()
            await opcua_server.write("speed", 6.5)
            while True:
                msg = await asyncio.wait_for(q.get(), 2)
                if msg.get("type") == "tag_update" and "Speed" in msg["data"]:
                    break
            elapsed = time.monotonic() - start
            assert msg["data"]["Speed"]["value"] == 6.5
            # Plan target: under 300 ms from PLC to screen; allow a slow CI machine
            assert elapsed < 0.6, f"took {elapsed * 1000:.0f} ms"
            assert reads == []
        finally:
            await te.stop_simulation()
            await driver.disconnect()
