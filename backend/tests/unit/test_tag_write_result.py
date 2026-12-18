"""A tag write must only report success once the value really got where it
was going. For a tag read from a PLC that means the driver confirmed the write;
if the data source is down or the device refuses, the write fails and the
in-memory value is left alone, so the screen keeps showing the machine's value.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest

from app.drivers.modbus_driver import ModbusDriver
from app.models.tag import Tag, TagDataType
from app.services.tag_engine import TagEngine, WriteResult


class FakeDriver:
    def __init__(self, connected=True, result=True, error=None):
        self.connected = connected
        self._result = result
        self._error = error
        self.writes = []

    async def write_tag(self, address, value):
        self.writes.append((address, value))
        if self._error:
            raise self._error
        return self._result


class FakeDriverManager:
    def __init__(self, drivers):
        self.drivers = drivers

    def get_driver(self, ds_id):
        return self.drivers.get(ds_id)


def _tag(name, *, tag_id, data_source_id=None, address=None, simulation=False,
         data_type=TagDataType.FLOAT):
    return Tag(
        id=tag_id, name=name, data_type=data_type, data_source_id=data_source_id,
        address=address, simulation_enabled=simulation, is_system=False,
    )


def _engine(driver=None):
    te = TagEngine()
    te.set_driver_manager(FakeDriverManager({7: driver} if driver else {}))
    te.register_tag(_tag("Oven.SP", tag_id=1, data_source_id=7, address="ns=4;s=SP"))
    te.register_tag(_tag("Internal.Count", tag_id=2, data_type=TagDataType.INT))
    te.register_tag(_tag("Sim.Level", tag_id=3, data_source_id=7, address="ns=4;s=L", simulation=True))
    te.set_value("Oven.SP", 100.0)
    return te


class TestDeviceTags:
    async def test_confirmed_write_updates_value(self):
        driver = FakeDriver()
        te = _engine(driver)
        result = await te.write_value("Oven.SP", 150.5)
        assert result and result.ok and result.error is None
        assert driver.writes == [("ns=4;s=SP", 150.5)]
        assert te.get_value("Oven.SP").value == 150.5

    async def test_disconnected_source_fails_and_keeps_value(self):
        driver = FakeDriver(connected=False)
        te = _engine(driver)
        result = await te.write_value("Oven.SP", 150.5)
        assert not result
        assert "disconnected" in result.error
        assert not result.not_found
        assert driver.writes == []
        assert te.get_value("Oven.SP").value == 100.0

    async def test_source_not_running_fails(self):
        te = _engine(driver=None)
        result = await te.write_value("Oven.SP", 150.5)
        assert not result
        assert "not running" in result.error
        assert te.get_value("Oven.SP").value == 100.0

    async def test_driver_exception_fails_and_keeps_value(self):
        driver = FakeDriver(error=RuntimeError("BadTypeMismatch"))
        te = _engine(driver)
        result = await te.write_value("Oven.SP", 150.5)
        assert not result
        assert "BadTypeMismatch" in result.error
        assert te.get_value("Oven.SP").value == 100.0

    async def test_driver_refusal_fails_and_keeps_value(self):
        driver = FakeDriver(result=False)
        te = _engine(driver)
        result = await te.write_value("Oven.SP", 150.5)
        assert not result
        assert "rejected" in result.error
        assert te.get_value("Oven.SP").value == 100.0

    async def test_failed_write_is_not_broadcast(self):
        te = _engine(FakeDriver(connected=False))
        te._pending_broadcasts.clear()
        await te.write_value("Oven.SP", 150.5)
        assert "Oven.SP" not in te._pending_broadcasts


class TestOtherTags:
    async def test_unknown_tag(self):
        te = _engine(FakeDriver())
        result = await te.write_value("Nope", 1)
        assert not result and result.not_found

    async def test_internal_tag_needs_no_device(self):
        te = _engine(FakeDriver(connected=False))
        result = await te.write_value("Internal.Count", "5")
        assert result
        assert te.get_value("Internal.Count").value == 5

    async def test_simulated_tag_still_changes_when_device_is_down(self):
        driver = FakeDriver(connected=False)
        te = _engine(driver)
        result = await te.write_value("Sim.Level", 12.0)
        assert result
        assert te.get_value("Sim.Level").value == 12.0

    async def test_no_driver_manager_keeps_in_memory_behaviour(self):
        te = TagEngine()
        te.register_tag(_tag("Oven.SP", tag_id=1, data_source_id=7, address="ns=4;s=SP"))
        assert await te.write_value("Oven.SP", 3.0)
        assert te.get_value("Oven.SP").value == 3.0

    def test_write_result_is_truthy_only_when_ok(self):
        assert WriteResult(True)
        assert not WriteResult(False, "x")


class TestModbusWrites:
    def _driver(self, response):
        d = ModbusDriver("m", {})
        d._client = MagicMock()
        d._client.write_register = AsyncMock(return_value=response)
        d._client.write_coil = AsyncMock(return_value=response)
        return d

    @pytest.mark.parametrize("address", ["input:30001:1", "discrete:10001:1"])
    async def test_read_only_registers_refused(self, address):
        d = self._driver(MagicMock(isError=MagicMock(return_value=False)))
        assert await d.write_tag(address, 1) is False
        d._client.write_register.assert_not_called()
        d._client.write_coil.assert_not_called()

    async def test_exception_response_is_a_failure(self):
        d = self._driver(MagicMock(isError=MagicMock(return_value=True)))
        assert await d.write_tag("holding:40001:1", 5) is False

    async def test_good_response_is_success(self):
        d = self._driver(MagicMock(isError=MagicMock(return_value=False)))
        assert await d.write_tag("holding:40001:1", 5) is True
        d._client.write_register.assert_awaited_once_with(40001, 5)
        assert await d.write_tag("coil:0:1", 1) is True
        d._client.write_coil.assert_awaited_once_with(0, True)
