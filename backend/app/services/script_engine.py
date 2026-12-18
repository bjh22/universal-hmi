"""
Script Engine: Sandboxed Python script execution for button actions.
Restricted to safe builtins and a limited set of modules.

Runs user-written Python scripts triggered by button clicks in the HMI. For example,
an operator might click "Start Sequence" which runs a script that writes to multiple
tags in a specific order. Scripts are sandboxed to prevent dangerous operations —
no file I/O, no network access, no arbitrary imports. This is critical because
scripts are authored by HMI designers and executed on the server.
"""

import asyncio
import concurrent.futures
import datetime
import json
import math
import re
import sys
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from app.core.config import settings
from app.services.tag_engine import TagEngine

# Only these modules are available to scripts. Notably absent: os, sys, subprocess,
# socket, shutil — anything that could access the filesystem, network, or run processes.
ALLOWED_MODULES = {
    "math": math,
    "datetime": datetime,
    "json": json,
    "re": re,
    "collections": {"OrderedDict": OrderedDict},
}

# Whitelist of Python built-in functions available to scripts. By replacing
# __builtins__ in the script's globals, we prevent access to dangerous functions
# like open() (file access), eval() (code injection), __import__() (loading
# arbitrary modules), and exec(). Only safe, data-manipulation builtins are allowed.
SAFE_BUILTINS = {
    "abs": abs,
    "bool": bool,
    "dict": dict,
    "enumerate": enumerate,
    "float": float,
    "int": int,
    "len": len,
    "list": list,
    "max": max,
    "min": min,
    "range": range,
    "round": round,
    "sorted": sorted,
    "str": str,
    "sum": sum,
    "tuple": tuple,
    "zip": zip,
    "True": True,
    "False": False,
    "None": None,
    "print": print,
}

# Largest range() a script may make. A range is looped over by built-in functions
# such as sum() in C code, where the time limit can't stop it, so a huge range
# could keep a script thread busy for hours.
MAX_RANGE_LENGTH = 1_000_000


def _limited_range(*args):
    r = range(*args)
    if len(r) > MAX_RANGE_LENGTH:
        raise ValueError(f"range() is limited to {MAX_RANGE_LENGTH:,} items in scripts")
    return r


SAFE_BUILTINS["range"] = _limited_range

# File name given to script code, so the time limit only watches script lines
_SCRIPT_FILENAME = "<script>"


class ScriptTimeout(BaseException):
    """Raised inside a script that ran past its time limit. A BaseException, so
    the script's own `except Exception:` can't catch it and keep running."""


# Roles allowed to write to a PLC from a script: the same roles the tag write
# endpoint (POST /api/tags/values/{name}/write) accepts.
DEVICE_WRITE_ROLES = {"operator", "supervisor", "engineer", "designer"}

# Longest a single write_tag() waits for the device when the script has no
# time limit of its own.
_WRITE_WAIT_SECONDS = 5.0


class ScriptContext:
    """Provides a safe API for scripts to interact with the system. Scripts can only
    read/write tag values and create audit log entries — they cannot access the
    database, filesystem, or network directly.

    write_tag() goes through TagEngine.write_value(), the same checked path as a
    screen write: a tag read from a PLC is written to the PLC and only counts once
    the driver confirms it. It returns False when the write didn't happen, and the
    reason is kept in write_errors so the caller can show it.
    """
    def __init__(
        self,
        tag_engine: TagEngine,
        user: str | None = None,
        role: str | None = None,
        loop: asyncio.AbstractEventLoop | None = None,
        deadline: float | None = None,
    ):
        self._tag_engine = tag_engine
        self.user = user
        self.role = role
        self.audit_entries: list[str] = []
        self.write_errors: list[str] = []
        # Scripts run in a worker thread; writes are handed to the app's event
        # loop, which owns the drivers, and the script waits for the answer.
        self._loop = loop
        self._deadline = deadline

    def read_tag(self, tag_name: str) -> Any:
        tv = self._tag_engine.get_value(tag_name)
        return tv.value if tv else None

    def _fail(self, tag_name: str, reason: str) -> bool:
        self.write_errors.append(f"{tag_name}: {reason}")
        return False

    def write_tag(self, tag_name: str, value: Any) -> bool:
        tag_name = str(tag_name)
        if tag_name.startswith("$"):
            # System tags live only in the HMI, as before.
            if self._tag_engine.set_value(tag_name, value):
                return True
            return self._fail(tag_name, "Tag not found")
        if self._tag_engine.writes_to_device(tag_name) and self.role not in DEVICE_WRITE_ROLES:
            return self._fail(tag_name, "sign in to write to the machine")

        coro = self._tag_engine.write_value(tag_name, value)
        if self._loop is None:
            # Used directly (not from execute_script): run the write here.
            result = asyncio.run(coro)
        else:
            if self._in_loop_thread():
                coro.close()
                return self._fail(tag_name, "write_tag can't wait on the event loop's own thread")
            wait = _WRITE_WAIT_SECONDS
            if self._deadline is not None:
                wait = max(0.1, self._deadline - time.monotonic())
            future = asyncio.run_coroutine_threadsafe(coro, self._loop)
            try:
                result = future.result(timeout=wait)
            except concurrent.futures.TimeoutError:
                future.cancel()
                return self._fail(tag_name, "no answer from the device in time")
            except Exception as e:
                return self._fail(tag_name, f"write failed: {e}")
        if not result:
            return self._fail(tag_name, result.error or "write failed")
        return True

    def _in_loop_thread(self) -> bool:
        try:
            return asyncio.get_running_loop() is self._loop
        except RuntimeError:
            return False

    def log(self, message: str):
        self.audit_entries.append(message)


# ThreadPoolExecutor runs scripts in separate OS threads. This is critical because
# exec() is a blocking call — if it ran directly in the async event loop, it would
# freeze the ENTIRE server (no HTTP requests, no WebSocket updates) until the script
# finishes. By offloading to a thread, the event loop stays responsive.
#
# A thread can't be killed from outside, so the time limit is enforced inside the
# script's own thread (see _run_script). Without that, a script stuck in a loop
# would keep its thread busy forever, and two of them would block every script.
_executor = ThreadPoolExecutor(max_workers=2)

# Extra time the asyncio wait gives a script after its limit, so the script's
# thread normally stops itself first and frees its slot.
_TIMEOUT_GRACE_SECONDS = 1.0


def shutdown_executor():
    """Shut down the script executor. Called during app shutdown to release
    thread resources cleanly and avoid leaked-resource warnings."""
    _executor.shutdown(wait=False, cancel_futures=True)


async def execute_script(
    script: str,
    tag_engine: TagEngine,
    user: str | None = None,
    role: str | None = None,
    context_vars: dict | None = None,
) -> dict:
    timeout = settings.script_timeout_seconds
    loop = asyncio.get_running_loop()
    ctx = ScriptContext(
        tag_engine, user=user, role=role, loop=loop,
        deadline=time.monotonic() + timeout if timeout else None,
    )

    # Build the sandbox: replace Python's default __builtins__ with our safe whitelist,
    # inject the script API (read_tag, write_tag, log), and add allowed modules
    script_globals = {
        "__builtins__": SAFE_BUILTINS,
        "read_tag": ctx.read_tag,
        "write_tag": ctx.write_tag,
        "log": ctx.log,
        "user": user,
        "role": role,
    }
    for mod_name, mod in ALLOWED_MODULES.items():
        script_globals[mod_name] = mod
    if context_vars:
        script_globals.update(context_vars)

    try:
        # The script stops itself when it runs past the limit (see _run_script).
        # asyncio.wait_for is the backstop, so the caller never waits much longer
        # than the limit even if the script is stuck in a long built-in call.
        await asyncio.wait_for(
            loop.run_in_executor(_executor, _run_script, script, script_globals, timeout),
            timeout=timeout + _TIMEOUT_GRACE_SECONDS,
        )
        return {
            "success": True,
            "audit_entries": ctx.audit_entries,
            "write_errors": ctx.write_errors,
        }
    except (TimeoutError, ScriptTimeout):
        return {"success": False, "error": "Script execution timed out", "write_errors": ctx.write_errors}
    except Exception as e:
        return {"success": False, "error": str(e), "write_errors": ctx.write_errors}


def _run_script(script: str, globals_dict: dict, timeout: float | None = None):
    # exec() executes arbitrary Python code — normally very dangerous, but the
    # restricted globals_dict (with SAFE_BUILTINS replacing __builtins__) limits
    # what the script can do. It can only use whitelisted functions and modules.
    code = compile(script, _SCRIPT_FILENAME, "exec")
    if timeout is None:
        exec(code, globals_dict)  # noqa: S102
        return

    # Stop the script once it runs past its limit. A trace function runs before
    # each line of script code (only script code, not the app functions it calls)
    # and raises ScriptTimeout there, which ends the script and frees this thread.
    deadline = time.monotonic() + timeout

    def check_line(frame, event, arg):
        if event == "line" and time.monotonic() > deadline:
            raise ScriptTimeout()
        return check_line

    def on_call(frame, event, arg):
        if frame.f_code.co_filename == _SCRIPT_FILENAME:
            return check_line
        return None

    previous = sys.gettrace()
    sys.settrace(on_call)
    try:
        exec(code, globals_dict)  # noqa: S102
    finally:
        sys.settrace(previous)
