"""Unit tests for ScriptEngine — sandboxed Python execution for button actions.

Verifies:
- Tag read/write wrappers round-trip through the TagEngine
- log() accumulates audit entries
- Restricted builtins block dangerous calls (open, eval, __import__)
- Runtime errors surface via the result dict (not raised)
- Timeout enforcement kills runaway scripts
"""

import pytest

from app.services.script_engine import (
    execute_script,
    SAFE_BUILTINS,
    ALLOWED_MODULES,
    ScriptContext,
)
from app.models.tag import Tag, TagDataType
from app.services.tag_engine import TagEngine


@pytest.fixture
def engine():
    te = TagEngine()
    te.register_tag(Tag(id=1, name="Tank.Level", data_type=TagDataType.FLOAT,
                        simulation_enabled=False, is_system=False))
    te.register_tag(Tag(id=2, name="Pump.Running", data_type=TagDataType.BOOL,
                        simulation_enabled=False, is_system=False))
    te.set_value("Tank.Level", 42.0)
    te.set_value("Pump.Running", False)
    return te


class TestScriptContext:
    def test_read_tag_returns_current_value(self, engine):
        ctx = ScriptContext(engine)
        assert ctx.read_tag("Tank.Level") == 42.0

    def test_read_missing_tag_returns_none(self, engine):
        ctx = ScriptContext(engine)
        assert ctx.read_tag("No.Such.Tag") is None

    def test_write_tag_updates_engine(self, engine):
        ctx = ScriptContext(engine)
        ctx.write_tag("Tank.Level", 99.5)
        assert engine.get_value("Tank.Level").value == 99.5

    def test_log_accumulates(self, engine):
        ctx = ScriptContext(engine)
        ctx.log("first")
        ctx.log("second")
        assert ctx.audit_entries == ["first", "second"]


class TestExecuteScriptBasics:
    async def test_simple_success(self, engine):
        result = await execute_script(
            "write_tag('Tank.Level', read_tag('Tank.Level') + 1)",
            engine,
        )
        assert result["success"] is True
        assert engine.get_value("Tank.Level").value == 43.0

    async def test_log_surfaces_in_result(self, engine):
        result = await execute_script(
            "log('hello'); log('world')",
            engine,
        )
        assert result["success"] is True
        assert result["audit_entries"] == ["hello", "world"]

    async def test_user_role_bound(self, engine):
        result = await execute_script(
            "log(f'as {user}/{role}')",
            engine,
            user="alice",
            role="engineer",
        )
        assert result["audit_entries"] == ["as alice/engineer"]

    async def test_context_vars_injected(self, engine):
        result = await execute_script(
            "log(str(value * 2))",
            engine,
            context_vars={"value": 5},
        )
        assert result["audit_entries"] == ["10"]

    async def test_allowed_modules_available(self, engine):
        result = await execute_script(
            "log(str(math.floor(3.7))); log(json.dumps({'a': 1}))",
            engine,
        )
        assert result["success"] is True
        assert result["audit_entries"] == ["3", '{"a": 1}']


class TestScriptSandbox:
    async def test_open_blocked(self, engine, tmp_path):
        path = tmp_path / "should_not_exist.txt"
        result = await execute_script(
            f"open({str(path)!r}, 'w').write('pwned')",
            engine,
        )
        assert result["success"] is False
        assert "open" in result["error"].lower() or "not defined" in result["error"].lower()
        assert not path.exists()

    async def test_eval_blocked(self, engine):
        result = await execute_script("eval('1+1')", engine)
        assert result["success"] is False

    async def test_exec_blocked(self, engine):
        result = await execute_script("exec('x=1')", engine)
        assert result["success"] is False

    async def test_import_blocked(self, engine):
        # import statement relies on __import__ in builtins — we don't provide it
        result = await execute_script("import os", engine)
        assert result["success"] is False

    async def test_getattr_not_smuggled_via_str(self, engine):
        """Ensures the sandbox's __builtins__ override is honored — calling
        things like dir()/getattr() should fail because they're not in SAFE_BUILTINS."""
        result = await execute_script("log(str(dir()))", engine)
        # dir() is not in SAFE_BUILTINS, so this should raise NameError
        assert result["success"] is False


class TestScriptErrors:
    async def test_syntax_error_reported(self, engine):
        result = await execute_script("write_tag(", engine)
        assert result["success"] is False
        assert "error" in result

    async def test_runtime_error_reported(self, engine):
        result = await execute_script("1 / 0", engine)
        assert result["success"] is False
        assert "division" in result["error"].lower() or "zero" in result["error"].lower()


class TestScriptTimeout:
    @pytest.fixture(autouse=True)
    def short_timeout(self, monkeypatch):
        # Shrink timeout so the tests are fast
        from app.core import config as config_mod
        monkeypatch.setattr(config_mod.settings, "script_timeout_seconds", 0.1)

    async def test_long_loop_times_out(self, engine):
        result = await execute_script(
            "x = 0\nwhile True:\n    x += 1",
            engine,
        )
        assert result["success"] is False
        assert "timed out" in result["error"].lower() or "timeout" in result["error"].lower()

    async def test_timed_out_scripts_stop_and_free_their_threads(self, engine):
        """A script past its limit must stop running, not just be reported as timed out.
        Before, two runaway scripts filled both script threads for good, and every
        later script then timed out too."""
        import time

        for _ in range(3):
            result = await execute_script("while True:\n    pass", engine)
            assert result["success"] is False

        started = time.monotonic()
        result = await execute_script("write_tag('Tank.Level', 7)", engine)
        assert result["success"] is True, result
        assert time.monotonic() - started < 1
        assert engine.get_value("Tank.Level").value == 7.0

    async def test_script_cannot_catch_the_timeout(self, engine):
        script = (
            "while True:\n"
            "    try:\n"
            "        while True:\n"
            "            pass\n"
            "    except Exception:\n"
            "        pass\n"
        )
        result = await execute_script(script, engine)
        assert result["success"] is False
        result = await execute_script("x = 1", engine)
        assert result["success"] is True

    async def test_loop_inside_a_script_function_times_out(self, engine):
        script = "def spin():\n    while True:\n        pass\nspin()\n"
        result = await execute_script(script, engine)
        assert result["success"] is False
        assert "timed out" in result["error"].lower()
        result = await execute_script("x = 1", engine)
        assert result["success"] is True


class TestRangeLimit:
    async def test_normal_range_works(self, engine):
        result = await execute_script("write_tag('Tank.Level', sum(range(1000)))", engine)
        assert result["success"] is True
        assert engine.get_value("Tank.Level").value == 499500

    async def test_huge_range_is_refused(self, engine):
        result = await execute_script("x = sum(range(10**12))", engine)
        assert result["success"] is False
        assert "range" in result["error"].lower()


class TestSafeBuiltinsSurface:
    def test_safe_builtins_exclude_dangerous(self):
        # Sanity check — keep this explicit to catch accidental additions
        for forbidden in ("open", "eval", "exec", "__import__", "compile", "getattr", "setattr"):
            assert forbidden not in SAFE_BUILTINS

    def test_allowed_modules_have_expected_keys(self):
        assert "math" in ALLOWED_MODULES
        assert "json" in ALLOWED_MODULES
        assert "re" in ALLOWED_MODULES
        assert "datetime" in ALLOWED_MODULES


class _Driver:
    def __init__(self, connected=True, result=True, delay=0.0):
        self.connected = connected
        self._result = result
        self._delay = delay
        self.writes = []

    async def write_tag(self, address, value):
        import asyncio
        if self._delay:
            await asyncio.sleep(self._delay)
        self.writes.append((address, value))
        return self._result


class _Manager:
    def __init__(self, driver):
        self._driver = driver

    def get_driver(self, ds_id):
        return self._driver if ds_id == 7 else None


def _device_engine(driver):
    te = TagEngine()
    te.set_driver_manager(_Manager(driver))
    te.register_tag(Tag(id=10, name="Oven.SP", data_type=TagDataType.FLOAT, data_source_id=7,
                        address="ns=4;s=SP", simulation_enabled=False, is_system=False))
    te.register_tag(Tag(id=11, name="Counter", data_type=TagDataType.INT,
                        simulation_enabled=False, is_system=False))
    te.set_value("Oven.SP", 100.0)
    return te


class TestScriptDeviceWrites:
    """write_tag() in a script goes to the PLC like a screen write does."""

    async def test_write_reaches_the_device(self):
        driver = _Driver()
        te = _device_engine(driver)
        result = await execute_script("ok = write_tag('Oven.SP', 150)\nlog(str(ok))", te, role="operator")
        assert result["success"] is True
        assert result["audit_entries"] == ["True"]
        assert result["write_errors"] == []
        assert driver.writes == [("ns=4;s=SP", 150)]
        assert te.get_value("Oven.SP").value == 150.0

    async def test_failed_write_returns_false_and_is_reported(self):
        driver = _Driver(connected=False)
        te = _device_engine(driver)
        result = await execute_script("ok = write_tag('Oven.SP', 150)\nlog(str(ok))", te, role="operator")
        assert result["success"] is True
        assert result["audit_entries"] == ["False"]
        assert result["write_errors"] == ["Oven.SP: data source is disconnected"]
        assert te.get_value("Oven.SP").value == 100.0

    async def test_script_can_react_to_a_failed_write(self):
        te = _device_engine(_Driver(result=False))
        script = "if not write_tag('Oven.SP', 150):\n    write_tag('Counter', 1)"
        result = await execute_script(script, te, role="operator")
        assert result["write_errors"] == ["Oven.SP: the device rejected the write"]
        assert te.get_value("Counter").value == 1

    async def test_signed_out_script_cannot_write_to_the_device(self):
        driver = _Driver()
        te = _device_engine(driver)
        result = await execute_script(
            "write_tag('Oven.SP', 150)\nwrite_tag('Counter', 3)", te, role="unauthenticated",
        )
        assert driver.writes == []
        assert result["write_errors"] == ["Oven.SP: sign in to write to the machine"]
        # Internal tags behave as before for signed-out users.
        assert te.get_value("Counter").value == 3

    async def test_slow_device_is_bounded_by_script_time_limit(self, monkeypatch):
        from app.core import config as config_mod
        monkeypatch.setattr(config_mod.settings, "script_timeout_seconds", 0.2)
        te = _device_engine(_Driver(delay=2.0))
        result = await execute_script("write_tag('Oven.SP', 150)", te, role="operator")
        assert result["write_errors"] == ["Oven.SP: no answer from the device in time"]
        assert te.get_value("Oven.SP").value == 100.0

    async def test_unknown_tag_reported(self, engine):
        result = await execute_script("write_tag('Nope', 1)", engine, role="operator")
        assert result["write_errors"] == ["Nope: Tag not found"]

    async def test_system_tag_still_settable(self, engine):
        result = await execute_script("write_tag('$ACTIVE_JOB', 'A')", engine)
        assert result["write_errors"] == []
        assert engine.get_value("$ACTIVE_JOB").value == "A"
