"""Server limits, refused tags and one-press reads (plan step 5).

The asyncua test server has no monitored-item limits of its own, so
LocalOpcuaServer.limit_monitored_items() makes it answer as a limited server would.
"""

import asyncio
import logging
import time

import pytest

from app.drivers.opcua_driver import OpcuaDriver
from tests.opcua_test_server import free_port, local_opcua_server

NAMES = [f"t{i}" for i in range(8)]


async def _wait_for(predicate, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition not met in time")
        await asyncio.sleep(0.02)


class Recorder:
    def __init__(self, driver):
        self.latest: dict = {}
        driver.set_change_callback(self._take)

    def _take(self, updates):
        for addr, value, quality in updates:
            self.latest[addr] = (value, quality)


def _server():
    return local_opcua_server({name: float(i) for i, name in enumerate(NAMES)})


async def _connect(srv, names=NAMES, **config):
    driver = OpcuaDriver("plc", {"endpoint": srv.endpoint, **config})
    rec = Recorder(driver)
    driver.set_addresses({srv.address(n): {"deadband": None, "alarm": False} for n in names})
    await driver.connect()
    return driver, rec


def _good(rec, srv, names=NAMES):
    return all(rec.latest.get(srv.address(n), (None, ""))[1] == "good" for n in names)


class TestCallSize:
    async def test_items_are_created_in_calls_of_the_server_limit(self):
        async with _server() as srv:
            await srv.set_limit("MaxMonitoredItemsPerCall", 3)
            srv.limit_monitored_items(per_call=3)
            calls = []
            service = srv.server.iserver.subscription_service
            limited = service.create_monitored_items

            async def counting(params, read_denial=None):
                calls.append(len(params.ItemsToCreate))
                return await limited(params, read_denial)

            service.create_monitored_items = counting
            driver, rec = await _connect(srv)
            try:
                assert driver._items_per_call == 3
                await _wait_for(lambda: _good(rec, srv))
                assert calls == [3, 3, 2]
                assert driver.refused == {}
            finally:
                await driver.disconnect()

    async def test_call_size_is_halved_when_the_server_refuses_a_call(self, caplog):
        caplog.set_level(logging.WARNING, logger="app.drivers.opcua_driver")
        async with _server() as srv:
            # The server reports no per-call limit but refuses more than 3 at once
            srv.limit_monitored_items(per_call=3)
            driver, rec = await _connect(srv)
            try:
                await _wait_for(lambda: _good(rec, srv))
                assert driver._items_per_call <= 3
                assert driver.subscription_status["subscribed"] == 8
                assert any("in one call" in r.getMessage() for r in caplog.records)
            finally:
                await driver.disconnect()


class TestSplitting:
    async def test_full_subscription_overflows_into_a_new_one(self):
        async with _server() as srv:
            srv.limit_monitored_items(per_subscription=3)
            driver, rec = await _connect(srv)
            try:
                await _wait_for(lambda: _good(rec, srv))
                assert sorted(srv.monitored_item_counts()) == [2, 3, 3]
                assert driver.subscription_status["subscriptions"] == 3
                assert driver.refused == {}
                # Values on every subscription keep coming
                await srv.write("t7", 70.0)
                await _wait_for(lambda: rec.latest[srv.address("t7")] == (70.0, "good"), 2)
            finally:
                await driver.disconnect()

    async def test_configured_cap_splits_without_refusals(self):
        async with _server() as srv:
            driver, rec = await _connect(srv, max_items_per_subscription=4)
            try:
                await _wait_for(lambda: _good(rec, srv))
                assert srv.monitored_item_counts() == [4, 4]
            finally:
                await driver.disconnect()


class TestRefused:
    async def test_items_past_the_server_limit_show_bad_and_are_retried(self, caplog):
        caplog.set_level(logging.WARNING, logger="app.drivers.opcua_driver")
        async with _server() as srv:
            srv.limit_monitored_items(total=5)
            driver, rec = await _connect(srv)
            try:
                await _wait_for(lambda: len(rec.latest) == 8)
                status = driver.subscription_status
                assert (status["subscribed"], status["refused"]) == (5, 3)
                assert status["subscriptions"] == 1  # the empty extra one is deleted
                assert list(status["refused_reasons"]) == [
                    "server monitored-item limit (BadTooManyMonitoredItems)"
                ]
                refused = [a for a, (v, q) in rec.latest.items() if q == "bad"]
                assert len(refused) == 3
                assert status["refused_addresses"] == sorted(refused)
                warning = [r.getMessage() for r in caplog.records if "refused" in r.getMessage()]
                assert len(warning) == 1
                assert "subscribed 5 tags, 3 refused" in warning[0]
                assert "BadTooManyMonitoredItems" in warning[0]
                # Subscribed tags keep updating; nothing polls the refused ones
                await srv.write("t0", 10.0)
                await _wait_for(lambda: rec.latest[srv.address("t0")] == (10.0, "good"), 2)

                # The PLC configuration is fixed; after a reconnect they subscribe
                srv.limit_monitored_items(total=None)
                srv.server.bserver.clients[0].transport.close()
                await _wait_for(lambda: _good(rec, srv), 15)
                assert driver.refused == {}
                assert driver.subscription_status["subscribed"] == 8
            finally:
                await driver.disconnect()

    async def test_refused_tags_are_retried_when_the_tag_list_changes(self):
        async with _server() as srv:
            srv.limit_monitored_items(total=5)
            driver, rec = await _connect(srv, names=NAMES[:7])
            try:
                await _wait_for(lambda: len(driver.refused) == 2)
                srv.limit_monitored_items(total=None)
                driver.set_addresses(
                    {srv.address(n): {"deadband": None, "alarm": False} for n in NAMES})
                await _wait_for(lambda: _good(rec, srv))
                assert driver.refused == {}
            finally:
                await driver.disconnect()

    async def test_subscriptions_refused_entirely(self):
        async with _server() as srv:
            srv.limit_subscriptions(0)
            driver, rec = await _connect(srv, names=NAMES[:2])
            try:
                assert driver.connected
                assert driver.subscription_error.startswith("Server refused subscriptions:")
                assert "BadTooManySubscriptions" in driver.subscription_error
                assert all(q == "bad" for v, q in rec.latest.values())
                assert len(rec.latest) == 2
                # Allowed again: picked up on the next tag-list change
                srv.limit_subscriptions(10)
                driver.set_addresses(
                    {srv.address(n): {"deadband": None, "alarm": False} for n in NAMES[:3]})
                await _wait_for(lambda: _good(rec, srv, NAMES[:3]))
                assert driver.subscription_error is None
            finally:
                await driver.disconnect()


class TestNoPolling:
    async def test_no_reads_between_presses_and_one_read_per_press(self):
        async with _server() as srv:
            driver, rec = await _connect(srv)
            try:
                await _wait_for(lambda: _good(rec, srv))
                srv.count_reads()
                # The plan's PLC check watches 10 s; 3 s here keeps the suite quick
                await asyncio.sleep(3)
                assert srv.tag_reads() == []
                # asyncua checks the connection by reading only the server status
                assert {n for r in srv.reads for n in r} <= {"i=2256", "i=2259"}
                t1, t2 = srv.address("t1"), srv.address("t2")
                values = await driver.read_tags_direct([t1, t2])
                assert values == {t1: 1.0, t2: 2.0}
                assert srv.tag_reads() == [[t1, t2]]
            finally:
                await driver.disconnect()


@pytest.mark.parametrize("raw, expected", [
    (None, 100.0), ("", 100.0), ("250", 250.0), (50, 50.0), (0, 100.0), (-5, 100.0), ("fast", 100.0),
])
def test_interval_settings_fall_back_to_default(raw, expected):
    config = {"endpoint": "opc.tcp://localhost:4840"}
    if raw is not None:
        config["publishing_interval_ms"] = raw
        config["sampling_interval_ms"] = raw
    driver = OpcuaDriver("PLC", config)
    assert driver.publishing_interval_ms == expected
    assert driver.sampling_interval_ms == expected



class TestBusyPlc:
    """A CODESYS PLC with 4,674 tags dropped the connection during the first
    1,000-item call and then failed every reconnect (December 21, 2026)."""

    async def test_calls_are_small_and_the_connection_check_is_patient(self):
        async with _server() as srv:
            await srv.set_limit("MaxMonitoredItemsPerCall", 1000)
            driver, rec = await _connect(srv)
            try:
                await _wait_for(lambda: _good(rec, srv))
                assert driver._max_items_per_call == 250
                assert driver._items_per_call <= 250
                assert driver._client._watchdog_intervall == 10.0
                assert driver._client.uaclient._timeout == 10.0
                assert driver._client.session_timeout <= 120_000
            finally:
                await driver.disconnect()

    async def test_server_limit_below_the_setting_wins(self):
        async with _server() as srv:
            await srv.set_limit("MaxMonitoredItemsPerCall", 100)
            driver, rec = await _connect(srv, items_per_call=500)
            try:
                assert driver._max_items_per_call == 100
            finally:
                await driver.disconnect()

    async def test_slow_calls_are_split(self, caplog):
        async with _server() as srv:
            service = srv.server.iserver.subscription_service
            original = service.create_monitored_items

            async def slow_when_big(params, read_denial=None):
                if len(params.ItemsToCreate) > 2:
                    await asyncio.sleep(1.0)
                    raise RuntimeError("too slow")  # never reached: the client gave up
                return await original(params, read_denial)

            service.create_monitored_items = slow_when_big
            with caplog.at_level(logging.WARNING, logger="app.drivers.opcua_driver"):
                driver, rec = await _connect(srv, request_timeout=0.5)
            try:
                await _wait_for(lambda: _good(rec, srv), 15)
                assert driver.subscription_status["subscribed"] == 8
                assert driver._items_per_call <= 2
                assert any("no answer from the server in time" in r.getMessage() for r in caplog.records)
            finally:
                await driver.disconnect()

    async def test_restart_recreates_more_items_than_fit_in_one_call(self):
        port = free_port()
        async with local_opcua_server({n: float(i) for i, n in enumerate(NAMES)}, port=port) as srv:
            await srv.set_limit("MaxMonitoredItemsPerCall", 3)
            srv.limit_monitored_items(per_call=3)
            driver, rec = await _connect(srv)
            await _wait_for(lambda: _good(rec, srv))
        try:
            await _wait_for(lambda: not driver.connected, 5)
            # A new server process: the session and subscription are gone, so asyncua
            # re-creates the subscription; the items must come back in calls of 3.
            async with local_opcua_server({n: 100.0 + i for i, n in enumerate(NAMES)}, port=port) as srv2:
                await srv2.set_limit("MaxMonitoredItemsPerCall", 3)
                srv2.limit_monitored_items(per_call=3)
                await _wait_for(
                    lambda: all(rec.latest.get(srv2.address(n)) == (100.0 + i, "good")
                                for i, n in enumerate(NAMES)), 25)
                status = driver.subscription_status
                assert (status["subscribed"], status["refused"]) == (8, 0)
                assert sum(srv2.monitored_item_counts()) == 8
        finally:
            await driver.disconnect()


def test_transient_refusals_have_readable_reasons():
    from app.drivers.opcua_driver import _refusal_reason

    assert _refusal_reason(TimeoutError()) == "no answer from the server in time"
    assert _refusal_reason(ConnectionError("Connection is closed")) == "connection lost while subscribing"


async def test_plc_without_transfer_subscriptions_gets_its_items_back():
    """CODESYS answers TransferSubscriptions with BadServiceUnsupported after a drop."""
    from asyncua import ua
    from asyncua.common import utils as server_utils

    async with _server() as srv:
        await srv.set_limit("MaxMonitoredItemsPerCall", 3)
        srv.limit_monitored_items(per_call=3)
        service = srv.server.iserver.subscription_service

        async def unsupported(*args, **kwargs):
            raise server_utils.ServiceError(ua.StatusCodes.BadServiceUnsupported)

        service.transfer_subscriptions = unsupported
        driver, rec = await _connect(srv)
        try:
            await _wait_for(lambda: _good(rec, srv))
            old_id = driver._subs[0].subscription_id
            srv.server.bserver.clients[0].transport.close()
            # asyncua re-creates the subscription; the driver adds the items in threes
            await _wait_for(lambda: driver.connected and driver._subs[0].subscription_id != old_id, 15)
            await _wait_for(lambda: driver.subscription_status["subscribed"] == 8, 10)
            await _wait_for(lambda: sum(srv.monitored_item_counts()) == 8, 10)
            await srv.write("t5", 55.0)
            await _wait_for(lambda: rec.latest.get(srv.address("t5")) == (55.0, "good"), 5)
        finally:
            await driver.disconnect()


class TestRecreateWhileAdding:
    """On Ben's PLC asyncua found the subscription quiet while items were still being
    added, re-created it, and the remaining calls went to a subscription id that was
    gone or None (December 21, 2026)."""

    async def test_not_stale_while_items_are_added(self):
        async with _server() as srv:
            driver, rec = await _connect(srv)
            try:
                await _wait_for(lambda: _good(rec, srv))
                sub = driver._subs[0]
                sub.last_publish_at = time.monotonic() - 60
                async with driver._sync_lock:
                    assert sub.is_stale(1.5) is False
                # Not after the add either: asyncua never re-creates it (see is_stale)
                assert sub.is_stale(1.5) is False
            finally:
                await driver.disconnect()

    async def test_recreate_waits_for_the_add_and_brings_every_item_back(self):
        async with _server() as srv:
            await srv.set_limit("MaxMonitoredItemsPerCall", 3)
            srv.limit_monitored_items(per_call=3)
            driver, rec = await _connect(srv)
            try:
                await _wait_for(lambda: _good(rec, srv))
                sub = driver._subs[0]
                old_id = sub.subscription_id
                await driver._sync_lock.acquire()
                task = asyncio.create_task(sub.recreate())
                await asyncio.sleep(0.3)
                assert not task.done() and sub.subscription_id == old_id
                driver._sync_lock.release()
                await asyncio.wait_for(task, 5)
                assert sub.subscription_id not in (None, old_id)
                await _wait_for(lambda: driver.subscription_status["subscribed"] == 8, 10)
                await _wait_for(lambda: sum(srv.monitored_item_counts()) == 8, 10)
                await srv.write("t2", 22.0)
                await _wait_for(lambda: rec.latest.get(srv.address("t2")) == (22.0, "good"), 5)
            finally:
                await driver.disconnect()

    def test_replaced_subscription_counts_as_a_passing_refusal(self):
        from asyncua import ua
        from app.drivers.opcua_driver import _TRANSIENT_REFUSALS, _refusal_reason

        reason = _refusal_reason(ua.StatusCode(ua.StatusCodes.BadSubscriptionIdInvalid))
        assert reason in _TRANSIENT_REFUSALS


async def test_array_member_addresses_subscribe():
    """Ben's refused list showed array members such as hourlyOEE[15].runningTimeInHours;
    their node ids encode fine, and they subscribe like any other tag."""
    names = ["hourlyOEE[15].runningTimeInHours", "hourlyOEE[0].idleTimeInHours"]
    async with local_opcua_server({n: 1.5 for n in names}) as srv:
        driver, rec = await _connect(srv, names=names)
        try:
            await _wait_for(lambda: _good(rec, srv, names))
            assert driver.subscription_status["refused"] == 0
        finally:
            await driver.disconnect()


class TestCallSizeFollowsTheServer:
    async def test_quick_calls_grow(self, monkeypatch):
        import app.drivers.opcua_driver as mod

        monkeypatch.setattr(mod, "_FIRST_ITEMS_PER_CALL", 2)
        async with _server() as srv:
            calls = []
            service = srv.server.iserver.subscription_service
            original = service.create_monitored_items

            async def counting(params, read_denial=None):
                calls.append(len(params.ItemsToCreate))
                return await original(params, read_denial)

            service.create_monitored_items = counting
            driver, rec = await _connect(srv)
            try:
                await _wait_for(lambda: _good(rec, srv))
                assert calls == [2, 4, 2]
            finally:
                await driver.disconnect()

    async def test_slow_calls_shrink(self, caplog, monkeypatch):
        import app.drivers.opcua_driver as mod

        monkeypatch.setattr(mod, "_SLOW_CALL_S", 0.3)
        async with _server() as srv:
            service = srv.server.iserver.subscription_service
            original = service.create_monitored_items

            async def slow(params, read_denial=None):
                await asyncio.sleep(0.1 * len(params.ItemsToCreate))
                return await original(params, read_denial)

            service.create_monitored_items = slow
            with caplog.at_level(logging.WARNING, logger="app.drivers.opcua_driver"):
                driver, rec = await _connect(srv)
            try:
                await _wait_for(lambda: _good(rec, srv), 10)
                assert driver._items_per_call == 4
                assert any("took" in r.getMessage() and "8 monitored items" in r.getMessage()
                           for r in caplog.records)
            finally:
                await driver.disconnect()


async def test_failed_recreate_makes_a_new_subscription():
    async with _server() as srv:
        driver, rec = await _connect(srv)
        try:
            await _wait_for(lambda: _good(rec, srv))
            sub = driver._subs[0]
            service = srv.server.iserver.subscription_service
            original = service.create_subscription

            async def refuse_once(*args, **kwargs):
                service.create_subscription = original
                raise TimeoutError()

            service.create_subscription = refuse_once
            with pytest.raises(Exception):
                await sub.recreate()
            assert sub not in driver._subs and sub not in driver._client._subscriptions
            await _wait_for(lambda: len(driver._subs) == 1 and driver._subs[0] is not sub, 5)
            await _wait_for(lambda: driver.subscription_status["subscribed"] == 8, 5)
            await srv.write("t3", 33.0)
            await _wait_for(lambda: rec.latest.get(srv.address("t3")) == (33.0, "good"), 5)
        finally:
            await driver.disconnect()


async def test_connection_loss_reason_is_logged(caplog):
    driver = OpcuaDriver("plc", {"endpoint": "opc.tcp://localhost:4840"})
    with caplog.at_level(logging.WARNING, logger="app.drivers.opcua_driver"):
        await driver._on_connection_lost(TimeoutError())
        await driver._on_connection_lost(ConnectionError("transport lost"))
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "did not answer the connection check within 10 s" in text
    assert "closed by the server or the network" in text


async def test_publish_rate_and_granted_sampling_are_tracked():
    async with _server() as srv:
        driver, rec = await _connect(srv, sampling_interval_ms=50)
        try:
            await _wait_for(lambda: _good(rec, srv))
            await srv.write("t1", 11.0)
            await _wait_for(lambda: rec.latest.get(srv.address("t1")) == (11.0, "good"))
            assert driver._stats.publishes >= 1 and driver._stats.values >= 1
            assert "publish responses" in driver._stats.line(time.monotonic())
            assert driver.subscription_status["revised_sampling_interval_ms"] is not None
        finally:
            await driver.disconnect()


class TestPublishPipeline:
    """With one Publish request at a time, a server that is slow to turn requests
    around sends changes only once per round trip (Ben's PLC: every 1.3 s)."""

    async def _updates_with(self, publish_requests: int) -> int:
        async with _server() as srv:
            driver, rec = await _connect(srv, ["t1"], publish_requests=publish_requests)
            try:
                await _wait_for(lambda: _good(rec, srv, ["t1"]))
                session = driver._client.uaclient.session
                original = session.publish

                async def slow_turnaround(acks):
                    response = await original(acks)
                    await asyncio.sleep(0.4)  # the answer takes a while to come back
                    return response

                session.publish = slow_turnaround
                await asyncio.sleep(1.0)  # let every waiting request pick up the delay
                seen = []
                driver.set_change_callback(lambda ups: seen.extend(v for _, v, _ in ups))
                for k in range(25):
                    await srv.write("t1", float(100 + k))
                    await asyncio.sleep(0.1)
                await asyncio.sleep(1.0)
                assert seen[-1] == 124.0  # the last value always arrives
                return len(set(seen))
            finally:
                await driver.disconnect()

    async def test_several_waiting_requests_bring_changes_more_often(self):
        one = await self._updates_with(1)
        three = await self._updates_with(3)
        assert three >= 2 * one, (one, three)

    async def test_pipeline_stops_on_disconnect(self):
        async with _server() as srv:
            driver, rec = await _connect(srv)
            await _wait_for(lambda: _good(rec, srv))
            tasks = list(driver._publish_tasks)
            assert len(tasks) == 2 and not any(t.done() for t in tasks)
            await driver.disconnect()
            await asyncio.sleep(0.1)
            assert all(t.done() for t in tasks)


def test_publish_stats_report_value_age_and_more_waiting():
    from datetime import datetime, timedelta, timezone

    from asyncua import ua
    from app.drivers.opcua_driver import _PublishStats

    stats = _PublishStats()
    old = datetime.now(timezone.utc) - timedelta(seconds=3)
    item = ua.MonitoredItemNotification()
    item.Value = ua.DataValue(ua.Variant(1.0), SourceTimestamp=old)
    data = ua.DataChangeNotification()
    data.MonitoredItems = [item]
    result = ua.PublishResult()
    result.MoreNotifications = True
    result.NotificationMessage = ua.NotificationMessage()
    result.NotificationMessage.NotificationData = [data]
    stats.note(result)
    line = stats.line(time.monotonic())
    assert "1 said the server had more changes waiting" in line
    assert "up to 0.0 s staler than the freshest one" in line


async def test_long_quiet_subscription_is_made_again(monkeypatch):
    import app.drivers.opcua_driver as mod

    monkeypatch.setattr(mod, "_HEALTH_CHECK_INTERVAL_S", 0.05)
    monkeypatch.setattr(mod, "_RECREATE_AFTER_S", 0.5)
    async with _server() as srv:
        driver, rec = await _connect(srv)
        try:
            await _wait_for(lambda: _good(rec, srv))
            sub = driver._subs[0]
            old_id = sub.subscription_id
            driver._last_publish[id(sub)] = time.monotonic() - 120
            await _wait_for(lambda: sub.subscription_id not in (None, old_id), 10)
            await _wait_for(lambda: driver.subscription_status["subscribed"] == 8, 10)
            await srv.write("t4", 44.0)
            await _wait_for(lambda: rec.latest.get(srv.address("t4")) == (44.0, "good"), 5)
        finally:
            await driver.disconnect()


async def test_health_line_says_why_values_may_not_arrive(monkeypatch, caplog):
    """The 30 s line keeps coming while subscriptions are being updated, and says so,
    and a check that fails does not end the checks."""
    import app.drivers.opcua_driver as mod

    monkeypatch.setattr(mod, "_HEALTH_CHECK_INTERVAL_S", 0.05)
    monkeypatch.setattr(mod, "_STATS_INTERVAL_S", 0.2)
    monkeypatch.setattr(mod, "_LONG_SYNC_S", 0.3)
    caplog.set_level(logging.INFO, logger="app.drivers.opcua_driver")
    async with _server() as srv:
        driver, rec = await _connect(srv)
        try:
            await _wait_for(lambda: _good(rec, srv))
            async with driver._sync_lock:
                driver._sync_started = time.monotonic()
                driver._sync_doing = "adding 8 tags"
                await asyncio.sleep(0.6)
                driver._sync_started = None
            messages = [r.getMessage() for r in caplog.records]
            assert any("updating subscriptions for" in m and "adding 8 tags" in m
                       for m in messages)
            assert any("has run for" in m for m in messages)

            calls = 0
            real = driver._stats.line

            def broken(now):
                nonlocal calls
                calls += 1
                if calls == 1:
                    raise RuntimeError("boom")
                return real(now)

            driver._stats.line = broken
            await _wait_for(lambda: calls >= 2, 5)
            assert any("health check failed" in r.getMessage() for r in caplog.records)
        finally:
            await driver.disconnect()
