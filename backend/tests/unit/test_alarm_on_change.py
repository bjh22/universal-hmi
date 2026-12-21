"""Alarms are checked when their tag changes, not once a second (plan step 3).

The alarm service listens to the tag engine. A change to an alarm tag wakes it; it
collects the changes of the next 100 ms, checks every value in the order it came,
and commits them in one transaction. A full sweep every 10 s catches anything a
change notice missed.
"""

import asyncio
import json

import pytest
from sqlalchemy import select

from app.models.alarm import Alarm, AlarmHistory, AlarmState
from app.models.tag import Tag, TagDataType
from app.services import alarm_service as alarm_module
from app.services.alarm_service import AlarmService
from app.services.tag_engine import TagEngine


async def _setup(session_factory, *, extra_tags=()):
    async with session_factory() as session:
        alarm_tag = Tag(
            name="Pump.Fault", data_type=TagDataType.BOOL, alarm_enabled=True,
            alarm_config=json.dumps({"trigger_on": True, "severity": "critical",
                                     "message": "Pump fault"}),
            is_system=False, simulation_enabled=False,
        )
        session.add(alarm_tag)
        for t in extra_tags:
            session.add(t)
        await session.commit()
        tags = (await session.execute(select(Tag))).scalars().all()
    te = TagEngine()
    for t in tags:
        te.register_tag(t)
    te.set_value("Pump.Fault", False)
    svc = AlarmService(te, session_factory)
    async with session_factory() as session:
        await svc.load_alarm_configs(session)
    return te, svc, alarm_tag.id


async def _alarms(session_factory):
    async with session_factory() as session:
        return (await session.execute(select(Alarm).order_by(Alarm.id))).scalars().all()


async def _history(session_factory):
    async with session_factory() as session:
        return (await session.execute(select(AlarmHistory))).scalars().all()


async def _wait_for(predicate, timeout=2.0):
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while loop.time() < end:
        if await predicate():
            return True
        await asyncio.sleep(0.02)
    return False


class TestAlarmOnChange:
    async def test_alarm_raises_quickly_after_the_change(self, session_factory):
        te, svc, tag_id = await _setup(session_factory)
        await svc.start()
        try:
            await asyncio.sleep(0.05)  # first sweep
            start = asyncio.get_running_loop().time()
            te.set_value("Pump.Fault", True)

            async def raised():
                return any(a.tag_id == tag_id for a in await _alarms(session_factory))

            assert await _wait_for(raised)
            elapsed = asyncio.get_running_loop().time() - start
            # 100 ms batch window plus the commit; the old loop took up to 1 s
            assert elapsed < 0.5, f"took {elapsed * 1000:.0f} ms"
            alarm = (await _alarms(session_factory))[0]
            assert alarm.state == AlarmState.ACTIVE_UNACKED
            assert alarm.message == "Pump fault"
        finally:
            await svc.stop()

    async def test_short_pulse_raises_and_clears_in_one_batch(self, session_factory):
        te, svc, tag_id = await _setup(session_factory)
        await svc.start()
        try:
            await asyncio.sleep(0.05)
            # In alarm and back out within the batch window: the old 1 s loop missed this
            te.set_value("Pump.Fault", True)
            te.set_value("Pump.Fault", False)

            async def recorded():
                alarms = await _alarms(session_factory)
                return bool(alarms) and alarms[0].state == AlarmState.INACTIVE_UNACKED

            assert await _wait_for(recorded)
            alarms = await _alarms(session_factory)
            assert len(alarms) == 1
            assert alarms[0].cleared_at is not None
        finally:
            await svc.stop()

    async def test_pulse_on_an_acked_alarm_clears_then_raises_again(self, session_factory):
        te, svc, tag_id = await _setup(session_factory)
        await svc.start()
        try:
            await asyncio.sleep(0.05)
            te.set_value("Pump.Fault", True)

            async def raised():
                return bool(await _alarms(session_factory))

            assert await _wait_for(raised)
            # Acknowledge through the service, once it has finished raising the alarm
            async def tracked():
                return tag_id in svc._active_alarms

            assert await _wait_for(tracked)
            alarm_id = (await _alarms(session_factory))[0].id
            async with session_factory() as session:
                await svc.acknowledge(alarm_id, "operator", session)
                await session.commit()
            assert svc._active_alarms[tag_id].state == AlarmState.ACTIVE_ACKED
            # Clear and fault again inside one batch
            te.set_value("Pump.Fault", False)
            te.set_value("Pump.Fault", True)

            # The old alarm is cleared into history and a new one raised, unacked
            async def settled():
                alarms = await _alarms(session_factory)
                history = await _history(session_factory)
                return (len(alarms) == 2 and alarms[1].state == AlarmState.ACTIVE_UNACKED
                        and len(history) == 1)

            assert await _wait_for(settled)
        finally:
            await svc.stop()

    async def test_other_tags_do_not_wake_the_service(self, session_factory):
        other = Tag(name="Line.Speed", data_type=TagDataType.FLOAT, is_system=False,
                    simulation_enabled=False)
        te, svc, _ = await _setup(session_factory, extra_tags=[other])
        await svc.start()
        try:
            await asyncio.sleep(0.05)
            calls = []
            original = svc._process

            async def counting(events):
                calls.append(events)
                await original(events)

            svc._process = counting
            for i in range(20):
                te.set_value("Line.Speed", float(i))
            await asyncio.sleep(0.3)
            assert calls == []
            assert svc._pending_changes == []
        finally:
            await svc.stop()

    async def test_sweep_catches_a_value_the_listener_missed(self, session_factory, monkeypatch):
        monkeypatch.setattr(alarm_module, "_SWEEP_INTERVAL_S", 0.2)
        te, svc, tag_id = await _setup(session_factory)
        await svc.start()
        try:
            await asyncio.sleep(0.05)
            # Change the value behind the listener's back
            te.get_value("Pump.Fault").value = True

            async def raised():
                return bool(await _alarms(session_factory))

            assert await _wait_for(raised, timeout=1.0)
        finally:
            await svc.stop()

    async def test_stop_removes_the_listener(self, session_factory):
        te, svc, _ = await _setup(session_factory)
        await svc.start()
        assert svc._on_tag_change in te._change_listeners
        await svc.stop()
        assert svc._on_tag_change not in te._change_listeners


class TestPlanChanges:
    """The ordered evaluation, without the database."""

    def _svc(self):
        return AlarmService(TagEngine(), None)

    def test_raise_then_clear_gives_both_operations(self):
        svc = self._svc()
        cfg = {"tag_id": 1, "tag_name": "A", "trigger_on": True}
        ops = svc._plan_changes([(cfg, True), (cfg, False)])
        assert [op[0] for op in ops] == ["new", "clear"]

    def test_repeated_values_give_one_operation(self):
        svc = self._svc()
        cfg = {"tag_id": 1, "tag_name": "A", "trigger_on": True}
        ops = svc._plan_changes([(cfg, True), (cfg, True), (cfg, True)])
        assert [op[0] for op in ops] == ["new"]

    def test_unacked_clear_then_fault_retriggers(self):
        svc = self._svc()
        cfg = {"tag_id": 1, "tag_name": "A", "trigger_on": True}
        ops = svc._plan_changes([(cfg, True), (cfg, False), (cfg, True)])
        assert [op[0] for op in ops] == ["new", "clear", "retrigger"]

    @pytest.mark.parametrize("value", [False, 0, "false"])
    def test_no_alarm_no_operation(self, value):
        svc = self._svc()
        cfg = {"tag_id": 1, "tag_name": "A", "trigger_on": True}
        assert svc._plan_changes([(cfg, value)]) == []
