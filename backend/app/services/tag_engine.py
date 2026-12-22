"""
Tag Engine: In-memory runtime tag value store and simulation engine.

Maintains current values for all tags and runs simulation behaviors
for tags in simulation mode. Pushes updates via WebSocket.

In industrial automation, a "tag" is a named data point representing a sensor
reading, machine state, or setpoint — similar to a variable in a PLC (Programmable
Logic Controller). Examples: "Pump1_Running" (bool), "Tank_Level" (float),
"Motor_Speed_SP" (int setpoint).

The TagEngine holds ALL tag values in memory for fast access (no database round-trip
on every read). It also runs simulation behaviors (sine waves, ramps, random values,
etc.) so the HMI can be developed and tested without real hardware connected.
"""

import asyncio
import json
import logging
import math
import random
import time
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.tag import SimulationBehavior, Tag, TagAccessMode, TagDataType
from app.utils import iso_z

logger = logging.getLogger(__name__)

# Seconds between the log lines that say how fast changes reach the browsers
_SEND_STATS_INTERVAL_S = 30.0


@dataclass(frozen=True)
class WriteResult:
    """Outcome of TagEngine.write_value().

    Truthy only when the value really got where it was going: to the PLC for a
    tag read from a data source, or into the in-memory store for an internal or
    simulated tag. When it is falsy, `error` says why and the in-memory value is
    left as it was, so the screen keeps showing what the machine actually has.
    """
    ok: bool
    error: str | None = None
    not_found: bool = False

    def __bool__(self) -> bool:
        return self.ok

# System tag definitions — seeded into the database so they appear in TagPicker
# autocomplete. Values are computed dynamically by _get_system_tag().
SYSTEM_TAG_DEFS = [
    {"name": "$CURRENT_TIME", "display_name": "Current Time", "description": "Current time of day (HH:MM:SS)", "data_type": "string"},
    {"name": "$CURRENT_DATE", "display_name": "Current Date", "description": "Current date (YYYY-MM-DD)", "data_type": "string"},
    {"name": "$CURRENT_DATETIME", "display_name": "Current Date/Time", "description": "Current date and time in ISO 8601 format", "data_type": "string"},
    {"name": "$CURRENT_TIMESTAMP", "display_name": "Unix Timestamp", "description": "Current time as Unix timestamp (seconds since epoch)", "data_type": "int"},
    {"name": "$APP_VERSION", "display_name": "App Version", "description": "Current application version", "data_type": "string"},
    {"name": "$APP_UPTIME", "display_name": "App Uptime", "description": "Seconds since the application started", "data_type": "int"},
    {"name": "$ACTIVE_ALARM_COUNT", "display_name": "Active Alarms", "description": "Number of currently active alarms", "data_type": "int"},
    {"name": "$CRITICAL_ALARM_COUNT", "display_name": "Critical Alarms", "description": "Number of currently active critical alarms", "data_type": "int"},
    {"name": "$UNACKED_ALARM_COUNT", "display_name": "Unacked Alarms", "description": "Number of unacknowledged alarms", "data_type": "int"},
    {"name": "$ACTIVE_JOB", "display_name": "Active Job", "description": "Name of the currently loaded job", "data_type": "string"},
]


class TagValue:
    # __slots__ is a Python optimization: instead of each instance having a flexible
    # __dict__ for attributes, Python pre-allocates fixed memory slots for only these
    # named attributes. This saves significant memory when thousands of TagValue
    # instances exist (one per tag in the system).
    __slots__ = ("tag_id", "name", "value", "quality", "timestamp", "data_type", "description", "display_name", "engineering_units", "display_format")

    def __init__(self, tag_id: int, name: str, value, data_type: str, description: str | None = None, display_name: str | None = None, engineering_units: str | None = None, display_format: str | None = None):
        self.tag_id = tag_id
        self.name = name
        self.value = value
        self.quality = "good"
        self.timestamp = datetime.now(timezone.utc)
        self.data_type = data_type
        self.description = description
        self.display_name = display_name
        self.engineering_units = engineering_units
        self.display_format = display_format

    def to_dict(self) -> dict:
        d = {
            "tag_id": self.tag_id,
            "name": self.name,
            "value": self.value,
            "quality": self.quality,
            "timestamp": iso_z(self.timestamp),
        }
        if self.description:
            d["description"] = self.description
        if self.display_name:
            d["display_name"] = self.display_name
        if self.engineering_units:
            d["engineering_units"] = self.engineering_units
        if self.display_format:
            d["display_format"] = self.display_format
        return d


# Quick lookup: system tag name → data_type string
_SYSTEM_TAG_TYPES = {d["name"]: d["data_type"] for d in SYSTEM_TAG_DEFS}


# Messages a browser connection may have waiting before it is treated as too slow.
# At 20 tag_update messages a second (50 ms send window) this is 10 s of slack.
_CLIENT_QUEUE_SIZE = 200

# Put on a too-slow client's queue so its WebSocket closes; the browser then
# reconnects and gets a fresh snapshot instead of silently missing updates.
CLOSE_SLOW_CLIENT = {"type": "_close_slow_client"}

_NUMERIC = (int, float)

# A change listener gets (tag_name, value, quality) for every value change, in order
ChangeListener = Callable[[str, Any, str], None]


class TagEngine:
    _PERSIST_FLUSH_INTERVAL_S = 5  # Flush dirty persisted values every 5 seconds

    def __init__(self):
        self._values: dict[str, TagValue] = {}
        self._tags: dict[str, Tag] = {}  # tag name -> Tag model
        self._sim_configs: dict[str, dict] = {}  # cached parsed simulation configs
        self._running = False
        self._sim_task: asyncio.Task | None = None
        self._poll_task: asyncio.Task | None = None
        self._persist_task: asyncio.Task | None = None
        self._driver_manager = None
        self._session_factory: async_sessionmaker[AsyncSession] | None = None
        self._subscribers: list[asyncio.Queue] = []
        self._start_time = time.time()
        self._system_values: dict[str, object] = {}  # mutable system tag values
        self._last_system_broadcast: dict[str, object] = {}  # last broadcast values for change detection
        # Caches the serialized dict of all tag values. Invalidated on any value change.
        # Without this, we'd re-serialize all tags every 500ms for EACH WebSocket client,
        # which is wasteful when many clients are connected.
        self._snapshot_cache: dict[str, dict] | None = None
        self._poll_tags: dict[int, list[tuple[str, str]]] | None = None  # cached ds_id -> [(name, addr)]
        # Tracks last-broadcast datasource connection states for change detection
        self._last_ds_status: dict[int, bool] = {}
        # Cache datasource metadata (id -> {name, protocol}) for WS broadcasts
        self._ds_meta: dict[int, dict[str, str]] = {}
        # Buffered persistence: collect dirty internal tag values and flush periodically
        # to reduce SD card write pressure on low-end hardware (e.g. Raspberry Pi)
        self._persist_dirty: dict[int, object] = {}  # tag_id -> value
        # Coalesced broadcasts: individual set_value calls accumulate here and are
        # drained into the next simulation/polling cycle broadcast, reducing the
        # number of WebSocket messages on constrained hardware.
        self._pending_broadcasts: dict[str, dict] = {}
        # When the oldest change waiting for the next send arrived (monotonic), and
        # counts for the periodic "how fast do changes reach the browsers" log line
        self._pending_since: float | None = None
        self._send_stats = {"since": time.monotonic(), "messages": 0, "values": 0,
                            "longest_ms": 0.0}
        # Wakes _send_loop when the first change of a send window arrives
        self._send_event: asyncio.Event | None = None
        self._send_task: asyncio.Task | None = None
        # Told about every value change, in order (e.g. the alarm service)
        self._change_listeners: list[ChangeListener] = []
        # ds_id -> address -> tag names, built with _poll_tags
        self._address_index: dict[int, dict[str, list[str]]] = {}

    @property
    def values(self) -> dict[str, TagValue]:
        return self._values

    async def ensure_system_tags(self, session: AsyncSession):
        """Create or update system tags in the database.

        System tags exist in the DB so they appear in TagPicker autocomplete.
        Their runtime values are computed dynamically by _get_system_tag().
        """
        type_map = {"string": TagDataType.STRING, "int": TagDataType.INT, "float": TagDataType.FLOAT, "bool": TagDataType.BOOL}

        for sdef in SYSTEM_TAG_DEFS:
            result = await session.execute(select(Tag).where(Tag.name == sdef["name"]))
            existing = result.scalar_one_or_none()
            if existing:
                existing.is_system = True
                existing.display_name = sdef["display_name"]
                existing.description = sdef["description"]
                existing.data_type = type_map[sdef["data_type"]]
                existing.access_mode = TagAccessMode.READ
                existing.group_name = "System"
            else:
                tag = Tag(
                    name=sdef["name"],
                    display_name=sdef["display_name"],
                    description=sdef["description"],
                    data_type=type_map[sdef["data_type"]],
                    access_mode=TagAccessMode.READ,
                    group_name="System",
                    is_system=True,
                )
                session.add(tag)
        await session.flush()

    async def load_tags(self, session: AsyncSession):
        result = await session.execute(select(Tag))
        tags = result.scalars().all()
        for tag in tags:
            self._tags[tag.name] = tag
            # System tags compute values dynamically — don't add to _values
            if tag.is_system:
                continue
            # Cache parsed simulation config to avoid JSON parsing every cycle
            if tag.simulation_enabled and tag.simulation_config:
                self._sim_configs[tag.name] = json.loads(tag.simulation_config)
            initial_value = self._get_initial_value(tag)
            # Restore persisted value for internal (nonvolatile) tags
            if self._is_internal_tag(tag) and tag.persisted_value is not None:
                try:
                    initial_value = self._deserialize_value(
                        tag.persisted_value, tag.data_type.value
                    )
                except (ValueError, TypeError, json.JSONDecodeError):
                    pass  # Fall back to default on corrupt data
            self._values[tag.name] = TagValue(
                tag_id=tag.id, name=tag.name, value=initial_value,
                data_type=tag.data_type.value, description=tag.description,
                display_name=tag.display_name,
                engineering_units=tag.engineering_units,
                display_format=tag.display_format,
            )

    def _get_initial_value(self, tag: Tag):
        if tag.simulation_enabled and tag.simulation_config:
            config = json.loads(tag.simulation_config)
            if "initial" in config:
                return config["initial"]
        match tag.data_type.value:
            case "bool":
                return False
            case "int":
                return 0
            case "float":
                return 0.0
            case "string":
                return ""
            case _:
                return 0

    def set_driver_manager(self, dm):
        self._driver_manager = dm
        if dm is None:
            return
        add_listener = getattr(dm, "add_driver_listener", None)
        if add_listener is not None:
            add_listener(self.attach_driver)
        for ds_id, driver in getattr(dm, "drivers", {}).items():
            self.attach_driver(ds_id, driver)

    def attach_driver(self, ds_id: int, driver) -> None:
        """Connect a driver's push path to this engine: its value changes go through
        ingest(), its connection changes mark tags bad at once, and it is told which
        addresses the tags on its data source use."""
        if not hasattr(driver, "set_change_callback"):
            return  # not a DataSourceDriver (test fakes)
        driver.set_change_callback(lambda updates: self.ingest(ds_id, updates))
        driver.set_status_callback(lambda connected: self._on_driver_status(ds_id, connected))
        driver.set_addresses(self._driver_addresses(ds_id))

    def _driver_addresses(self, ds_id: int) -> dict[str, dict]:
        """address -> {"deadband", "alarm"} for the tags on one data source.

        When several tags share an address, the address gets the smallest deadband
        (none if any of them has none) and counts as an alarm address if any is."""
        self._build_poll_tags()
        result: dict[str, dict] = {}
        for address, names in self._address_index.get(ds_id, {}).items():
            deadband: float | None = None
            alarm = False
            for i, name in enumerate(names):
                tag = self._tags.get(name)
                if tag is None:
                    continue
                alarm = alarm or bool(tag.alarm_enabled)
                band = None
                if tag.deadband and tag.data_type.value in ("int", "float"):
                    band = float(tag.deadband)
                if i == 0:
                    deadband = band
                elif deadband is not None:
                    deadband = None if band is None else min(deadband, band)
            result[address] = {"deadband": deadband if deadband and deadband > 0 else None,
                               "alarm": alarm}
        return result

    def _tags_changed(self) -> None:
        """Rebuild the per-data-source lists and give every driver its new addresses."""
        self._poll_tags = None
        if not self._driver_manager:
            return
        for ds_id, driver in getattr(self._driver_manager, "drivers", {}).items():
            if not hasattr(driver, "set_addresses"):
                continue  # not a DataSourceDriver (test fakes)
            try:
                driver.set_addresses(self._driver_addresses(ds_id))
            except Exception:
                logger.exception("Updating the address list of data source %s failed", ds_id)

    async def load_datasource_meta(self, session):
        """Cache datasource metadata (name, protocol) for WebSocket status broadcasts."""
        from app.models.datasource import DataSource
        result = await session.execute(select(DataSource))
        for ds in result.scalars().all():
            self._ds_meta[ds.id] = {"name": ds.name, "protocol": ds.protocol.value}

    def get_datasource_statuses(self) -> list[dict]:
        """Return current connection status of all datasources with drivers."""
        if not self._driver_manager:
            return []
        statuses = []
        for ds_id, driver in self._driver_manager.drivers.items():
            meta = self._ds_meta.get(ds_id, {})
            statuses.append({
                "id": ds_id,
                "name": meta.get("name", driver.name),
                "protocol": meta.get("protocol", "unknown"),
                "connected": driver.connected,
            })
        return statuses

    def set_session_factory(self, sf: async_sessionmaker[AsyncSession]):
        self._session_factory = sf

    @staticmethod
    def _is_internal_tag(tag: Tag) -> bool:
        """An internal tag has no data source, no simulation, and is not a system tag."""
        return tag.data_source_id is None and not tag.simulation_enabled and not tag.is_system

    @staticmethod
    def _serialize_value(value) -> str:
        return json.dumps(value)

    @staticmethod
    def _deserialize_value(raw: str, data_type: str):
        parsed = json.loads(raw)
        match data_type:
            case "bool":
                return bool(parsed)
            case "int":
                return int(parsed)
            case "float":
                return float(parsed)
            case "string":
                return str(parsed)
            case _:
                return parsed

    def _mark_persist_dirty(self, tag_id: int, value):
        """Mark an internal tag value as needing persistence.

        Values are buffered and flushed to the database periodically (every 5s)
        in a single transaction, reducing I/O pressure on slow storage like SD cards.
        """
        self._persist_dirty[tag_id] = value

    async def _persist_flush_loop(self):
        """Periodically flush dirty persisted tag values to the database."""
        while self._running:
            await asyncio.sleep(self._PERSIST_FLUSH_INTERVAL_S)
            await self._flush_persisted_values()

    async def _flush_persisted_values(self):
        """Flush all buffered tag persistence writes in a single transaction."""
        if not self._persist_dirty or not self._session_factory:
            return
        batch = dict(self._persist_dirty)
        self._persist_dirty.clear()
        try:
            async with self._session_factory() as session:
                for tag_id, value in batch.items():
                    serialized = self._serialize_value(value)
                    await session.execute(
                        text("UPDATE tags SET persisted_value = :val WHERE id = :id"),
                        {"val": serialized, "id": tag_id},
                    )
                await session.commit()
        except Exception as e:
            logger.warning(f"Failed to flush persisted tag values: {e}")

    def get_tag(self, tag_name: str) -> Tag | None:
        return self._tags.get(tag_name)

    def register_tag(self, tag: Tag):
        """Register or update a tag at runtime (e.g. after creation/edit via API).

        Preserves the current runtime value when updating an existing tag so that
        metadata-only edits (description, units, etc.) don't wipe live values.
        """
        self._tags[tag.name] = tag
        # Cache parsed simulation config
        if tag.simulation_enabled and tag.simulation_config:
            self._sim_configs[tag.name] = json.loads(tag.simulation_config)
        else:
            self._sim_configs.pop(tag.name, None)

        existing = self._values.get(tag.name)
        if existing and existing.tag_id == tag.id:
            # Update metadata on existing TagValue, keep current value
            existing.data_type = tag.data_type.value
            existing.description = tag.description
            existing.display_name = tag.display_name
            existing.engineering_units = tag.engineering_units
            existing.display_format = tag.display_format
            self._invalidate_snapshot()
        else:
            # Brand-new tag — set initial value
            initial_value = self._get_initial_value(tag)
            self._values[tag.name] = TagValue(
                tag_id=tag.id, name=tag.name, value=initial_value,
                data_type=tag.data_type.value, description=tag.description,
                display_name=tag.display_name,
                engineering_units=tag.engineering_units,
                display_format=tag.display_format,
            )
        self._tags_changed()

    def _build_poll_tags(self) -> dict[int, list[tuple[str, str]]]:
        """Build and cache the poll tag list grouped by data_source_id."""
        if self._poll_tags is not None:
            return self._poll_tags
        ds_tags: dict[int, list[tuple[str, str]]] = defaultdict(list)
        index: dict[int, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
        for name, tag in self._tags.items():
            if tag.data_source_id and tag.address and not tag.simulation_enabled:
                ds_tags[tag.data_source_id].append((name, tag.address))
                index[tag.data_source_id][tag.address].append(name)
        self._poll_tags = dict(ds_tags)
        self._address_index = {ds: dict(addrs) for ds, addrs in index.items()}
        return self._poll_tags

    def get_value(self, tag_name: str) -> TagValue | None:
        # Handle system tags
        if tag_name.startswith("$"):
            return self._get_system_tag(tag_name)
        return self._values.get(tag_name)

    async def read_now(self, tag_names: Iterable[str]) -> dict[str, TagValue]:
        """Values for a button press that acts on them (job download guards, upload
        from machine). Tags on a data source that can read directly (OPC UA's
        read_tags_direct) are read from the device at this moment, in one batched read
        per data source; other tags come from the live table. A tag that could not be
        read comes back with value None and quality bad; unknown tags are left out.

        Nothing is stored: the live table keeps following the subscription, and these
        are one read per press, not polling."""
        result: dict[str, TagValue] = {}
        direct: dict[int, dict[str, list[str]]] = {}
        for name in tag_names:
            tv = self.get_value(name)
            if tv is None:
                continue
            result[name] = tv
            tag = self._tags.get(name)
            if (not tag or not tag.data_source_id or not tag.address
                    or tag.simulation_enabled or not self._driver_manager):
                continue
            driver = self._driver_manager.get_driver(tag.data_source_id)
            if driver is not None and hasattr(driver, "read_tags_direct"):
                direct.setdefault(tag.data_source_id, {}).setdefault(tag.address, []).append(name)
        for ds_id, by_address in direct.items():
            driver = self._driver_manager.get_driver(ds_id)
            try:
                if not driver.connected:
                    raise ConnectionError("not connected")
                values = await driver.read_tags_direct(list(by_address))
            except Exception as e:
                logger.warning("Reading %d tag(s) from data source %s failed: %s",
                               len(by_address), ds_id, e)
                values = {}
            for address, names in by_address.items():
                value = values.get(address)
                for name in names:
                    live = result[name]
                    now = TagValue(live.tag_id, name, value, live.data_type, live.description,
                                   live.display_name, live.engineering_units, live.display_format)
                    now.quality = "good" if value is not None else "bad"
                    result[name] = now
        return result

    def get_all_values(self) -> dict[str, dict]:
        # Build cached snapshot of regular tags
        if self._snapshot_cache is not None:
            result = dict(self._snapshot_cache)
        else:
            cache = {}
            for name, tv in self._values.items():
                cache[name] = tv.to_dict()
            self._snapshot_cache = cache
            result = dict(cache)
        # Merge system tag values (computed fresh — they change every cycle)
        for sdef in SYSTEM_TAG_DEFS:
            tv = self._get_system_tag(sdef["name"])
            result[tv.name] = tv.to_dict()
        return result

    def _invalidate_snapshot(self):
        self._snapshot_cache = None

    def set_value(self, tag_name: str, value) -> bool:
        if tag_name.startswith("$"):
            self._system_values[tag_name] = value
            # Broadcast immediately so subscribers see the change
            tv = self._get_system_tag(tag_name)
            self._last_system_broadcast[tag_name] = tv.value
            self._broadcast({"type": "tag_update", "data": {tag_name: tv.to_dict()}})
            return True
        tv = self._values.get(tag_name)
        if tv is None:
            return False
        tv.value = value
        tv.timestamp = datetime.now(timezone.utc)
        tv.quality = "good"
        self._record_change(tag_name, tv)
        return True

    # ── Live values from drivers ──

    def ingest(self, ds_id: int, updates: Iterable[tuple[str, Any, str]]) -> None:
        """The one way live device values enter the engine, polled or pushed.

        Each update is (address, value, quality). For every tag on that data source
        with that address: apply the tag's deadband (numeric values, same quality),
        skip unchanged values, store value, quality and the HMI's own timestamp, and
        queue the change for the next WebSocket send and the change listeners. A None
        value with quality "bad" or "uncertain" only changes the tag's quality.
        """
        if self._poll_tags is None:
            self._build_poll_tags()
        index = self._address_index.get(ds_id)
        if not index:
            return
        now = None
        for address, value, quality in updates:
            names = index.get(address)
            if not names:
                continue
            for name in names:
                tv = self._values.get(name)
                if tv is None:
                    continue
                changed = False
                if value is not None:
                    if not self._within_deadband(name, tv, value, quality) and value != tv.value:
                        tv.value = value
                        changed = True
                elif quality == "good":
                    continue
                if quality != tv.quality:
                    tv.quality = quality
                    changed = True
                if changed:
                    if now is None:
                        now = datetime.now(timezone.utc)
                    tv.timestamp = now
                    self._record_change(name, tv)

    def _within_deadband(self, name: str, tv: TagValue, value, quality: str) -> bool:
        """True when a numeric change is smaller than the tag's deadband. A change of
        quality always gets through, so a value that returns after a drop is stored."""
        if quality != tv.quality:
            return False
        tag = self._tags.get(name)
        if not tag or not tag.deadband:
            return False
        if (isinstance(value, bool) or isinstance(tv.value, bool)
                or not isinstance(value, _NUMERIC) or not isinstance(tv.value, _NUMERIC)):
            return False
        return abs(value - tv.value) < tag.deadband

    def _mark_source_quality(self, ds_id: int, quality: str) -> None:
        """Set the quality of every tag on a data source (e.g. bad on disconnect)."""
        self.ingest(ds_id, [(addr, None, quality) for addr in self._address_index.get(ds_id, {})])

    def _on_driver_status(self, ds_id: int, connected: bool) -> None:
        """A driver says its connection was lost or restored. Tags go bad at once on a
        loss; on a restore they go good as the driver delivers values again."""
        if self._poll_tags is None:
            self._build_poll_tags()
        if not connected:
            self._mark_source_quality(ds_id, "bad")
        self._check_datasource_status_changes()

    # ── Change listeners ──

    def add_change_listener(self, listener: ChangeListener) -> None:
        if listener not in self._change_listeners:
            self._change_listeners.append(listener)

    def remove_change_listener(self, listener: ChangeListener) -> None:
        if listener in self._change_listeners:
            self._change_listeners.remove(listener)

    @staticmethod
    def _coerce_value(value, data_type: str):
        """Coerce a value to match the tag's data type."""
        match data_type:
            case "float":
                return float(value)
            case "int":
                return int(value)
            case "bool":
                if isinstance(value, str):
                    return value.lower() in ("true", "1", "yes")
                return bool(value)
            case "string":
                return str(value)
            case _:
                return value

    def writes_to_device(self, tag_name: str) -> bool:
        """True when write_value() for this tag goes to a PLC or other device
        (the tag is read from a data source and isn't simulated)."""
        tag = self._tags.get(tag_name)
        return bool(
            tag is not None and tag.data_source_id and tag.address
            and not tag.simulation_enabled and self._driver_manager
        )

    async def write_value(self, tag_name: str, value) -> WriteResult:
        """Write a tag value. If the tag is read from real hardware (it has a
        data_source_id and address and isn't in simulation), the write is routed
        through the protocol driver (OPC-UA, Modbus, etc.) and only counts as
        done once the driver confirms it. If the data source isn't running, is
        disconnected, or the driver reports a failure, nothing is changed and the
        result says why. Internal and simulated tags just update the in-memory store.
        """
        tag = self._tags.get(tag_name)
        if tag is None:
            return WriteResult(False, "Tag not found", not_found=True)
        if tag.data_source_id and tag.address and self._driver_manager:
            # Write the raw value through the driver: it reads the node's actual
            # type (e.g. OPC-UA VariantType) and handles conversion itself.
            # Coercing to the HMI tag's data_type first would truncate
            # (e.g. float->int loses decimals).
            driver = self._driver_manager.get_driver(tag.data_source_id)
            error = None
            if driver is None:
                error = "data source is not running"
            elif not driver.connected:
                error = "data source is disconnected"
            else:
                try:
                    if not await driver.write_tag(tag.address, value):
                        error = "the device rejected the write"
                except Exception as e:
                    error = f"write failed: {e}"
            if error:
                if tag.simulation_enabled:
                    # A simulated tag isn't read from the device, so the device
                    # write is best effort and the simulated value still changes.
                    logger.debug("Device write skipped for simulated tag %s: %s", tag_name, error)
                else:
                    logger.warning("Write to %s not done: %s", tag_name, error)
                    return WriteResult(False, error)
        # Coerce for in-memory store only
        try:
            value = self._coerce_value(value, tag.data_type.value)
        except (ValueError, TypeError):
            pass
        if not self.set_value(tag_name, value):
            return WriteResult(False, "Tag not found", not_found=True)
        # Buffer persistence for internal (nonvolatile) tags — the periodic
        # flush loop writes all dirty values in a single transaction every 5s.
        if self._is_internal_tag(tag):
            self._mark_persist_dirty(tag.id, value)
        return WriteResult(True)

    @staticmethod
    def _log_task_exception(task: asyncio.Task):
        """Callback for fire-and-forget tasks to log unhandled exceptions."""
        if not task.cancelled() and task.exception():
            logger.error("Background task failed: %s", task.exception())

    def _record_change(self, tag_name: str, tv: TagValue):
        """Queue a changed tag for the next WebSocket send and tell the listeners.

        Changes are not sent one message each: _send_loop collects everything that
        changes within ws_send_window_ms of the first change and sends it as one
        tag_update, which keeps browsers (and Raspberry Pi hosts) at no more than
        20 messages a second at the default 50 ms.
        """
        self._invalidate_snapshot()
        if self._pending_since is None:
            self._pending_since = time.monotonic()
        self._pending_broadcasts[tag_name] = tv.to_dict()
        for listener in self._change_listeners:
            try:
                listener(tag_name, tv.value, tv.quality)
            except Exception:
                logger.exception("Tag change listener failed")
        if self._send_event is not None:
            self._send_event.set()

    async def _send_loop(self):
        """Send queued tag changes to every browser, one tag_update per send window.

        Waits for the first change, then ws_send_window_ms more to collect the changes
        that follow it, then sends them all in one message.
        """
        from app.core.config import settings
        window = max(0, settings.ws_send_window_ms) / 1000.0
        event = self._send_event
        while self._running:
            await event.wait()
            if window:
                await asyncio.sleep(window)
            event.clear()
            changed, self._pending_broadcasts = self._pending_broadcasts, {}
            since, self._pending_since = self._pending_since, None
            if changed:
                self._broadcast({"type": "tag_update", "data": changed})
                self._note_send(len(changed), since)

    def _note_send(self, values: int, since: float | None) -> None:
        """Count a tag_update, and every 30 s log how long changes waited for it, so a
        slow screen can be traced to the PLC, this server or the browser."""
        now = time.monotonic()
        stats = self._send_stats
        stats["messages"] += 1
        stats["values"] += values
        if since is not None:
            stats["longest_ms"] = max(stats["longest_ms"], (now - since) * 1000.0)
        span = now - stats["since"]
        if span >= _SEND_STATS_INTERVAL_S:
            logger.info(
                f"Browser updates, last {span:.0f} s: {stats['messages']} tag_update messages "
                f"({stats['values']} values) to {len(self._subscribers)} browser(s); longest "
                f"wait from a value arriving to its send {stats['longest_ms']:.0f} ms")
            self._send_stats = {"since": now, "messages": 0, "values": 0, "longest_ms": 0.0}

    def _broadcast(self, msg: dict):
        """Send a message to all subscribed WebSocket clients.

        QueueFull handling is critical: if a slow or disconnected client can't
        keep up, we drop its messages rather than blocking the entire engine.
        After 10 consecutive dropped messages, we close the client entirely
        to prevent a dead client from consuming resources indefinitely.
        """
        dead_queues: list[asyncio.Queue] = []
        for q in self._subscribers:
            try:
                q.put_nowait(msg)
            except asyncio.QueueFull:
                # Track consecutive drops per queue. We attach _drop_count directly
                # to the Queue object (a monkey-patch pattern) instead of a separate
                # dict to avoid managing a parallel lookup structure. The type: ignore
                # comments suppress mypy warnings about adding attributes to Queue.
                if not hasattr(q, '_drop_count'):
                    q._drop_count = 0  # type: ignore[attr-defined]
                q._drop_count += 1  # type: ignore[attr-defined]
                if q._drop_count >= 10:  # type: ignore[attr-defined]
                    dead_queues.append(q)
                    logger.warning(
                        "Closing a WebSocket client that is too slow to keep up "
                        "(10 messages dropped); the browser will reconnect"
                    )
            else:
                q._drop_count = 0  # type: ignore[attr-defined]
        for q in dead_queues:
            self._subscribers.remove(q)
            # Empty its queue and leave only the close request, so the connection
            # closes and the browser reconnects to a fresh snapshot.
            while not q.empty():
                q.get_nowait()
            q.put_nowait(CLOSE_SLOW_CLIENT)

    def subscribe(self) -> asyncio.Queue:
        """Publish-subscribe (pub/sub) pattern: each WebSocket client subscribes by
        getting an asyncio.Queue. The engine pushes tag updates into all queues,
        and each client reads from its own queue. This is more efficient than
        polling — clients get updates instantly without repeatedly asking "anything new?"
        """
        q: asyncio.Queue = asyncio.Queue(maxsize=_CLIENT_QUEUE_SIZE)
        self._subscribers.append(q)
        return q

    def unsubscribe(self, q: asyncio.Queue):
        """Remove a client's queue when they disconnect, so we stop pushing to it."""
        if q in self._subscribers:
            self._subscribers.remove(q)

    def _get_system_tag(self, name: str) -> TagValue:
        now = datetime.now(timezone.utc)
        value: object
        data_type = _SYSTEM_TAG_TYPES.get(name, "string")
        match name:
            case "$CURRENT_TIME":
                value = now.strftime("%H:%M:%S")
            case "$CURRENT_DATE":
                value = now.strftime("%Y-%m-%d")
            case "$CURRENT_DATETIME":
                value = now.isoformat()
            case "$CURRENT_TIMESTAMP":
                value = int(now.timestamp())
            case "$APP_VERSION":
                from app.core.config import settings
                value = settings.app_version
            case "$APP_UPTIME":
                value = int(time.time() - self._start_time)
            case "$ACTIVE_ALARM_COUNT":
                value = self._system_values.get(name, 0)
            case "$CRITICAL_ALARM_COUNT":
                value = self._system_values.get(name, 0)
            case "$UNACKED_ALARM_COUNT":
                value = self._system_values.get(name, 0)
            case "$ACTIVE_JOB":
                value = self._system_values.get(name, "None")
            case _:
                value = self._system_values.get(name)
        return TagValue(tag_id=0, name=name, value=value, data_type=data_type)

    async def reload(self, session: AsyncSession):
        """Reload all tags from the database (e.g. after a project load/switch), and
        restart the data source drivers so the old project's connections close and
        the new project's data sources connect."""
        dm = self._driver_manager
        if dm is not None and hasattr(dm, "disconnect_all"):
            await dm.disconnect_all()
        await self.stop_simulation()
        self._tags.clear()
        self._values.clear()
        self._sim_configs.clear()
        self._snapshot_cache = None
        self._pending_broadcasts = {}
        await self.load_tags(session)
        self._tags_changed()
        if dm is not None and hasattr(dm, "load_and_connect"):
            await dm.load_and_connect(session)
            await self.load_datasource_meta(session)
        await self.start_simulation()
        # Push full snapshot to all WebSocket subscribers
        snapshot = self.get_all_values()
        self._broadcast({"type": "snapshot", "data": snapshot})

    async def start_simulation(self):
        if self._running:
            return
        self._running = True
        self._send_event = asyncio.Event()
        if self._pending_broadcasts:
            self._send_event.set()
        self._send_task = asyncio.create_task(self._send_loop())
        self._sim_task = asyncio.create_task(self._simulation_loop())
        if self._driver_manager:
            self._poll_task = asyncio.create_task(self._polling_loop())
        if self._session_factory:
            self._persist_task = asyncio.create_task(self._persist_flush_loop())

    async def stop_simulation(self):
        self._running = False
        for task in [self._send_task, self._sim_task, self._poll_task, self._persist_task]:
            if task:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    # Expected when cancelling a task during shutdown
                    pass
                except Exception:
                    logger.debug("Error during shutdown task cleanup", exc_info=True)
        self._send_event = None
        # Flush any remaining dirty persisted values on shutdown
        await self._flush_persisted_values()

    async def _simulation_loop(self):
        """Runs every ws_update_interval_ms, computing new values for simulated tags
        (sine waves, ramps, random values, toggles, etc.). This lets the HMI show
        realistic behavior during development without connecting to real PLCs/sensors.

        Only tags whose values actually changed are broadcast — this minimizes
        network traffic to WebSocket clients.
        """
        from app.core.config import settings
        interval = settings.ws_update_interval_ms / 1000.0
        while self._running:
            changed = {}
            now = datetime.now(timezone.utc)
            elapsed = time.time() - self._start_time
            for name, tag in self._tags.items():
                if not tag.simulation_enabled or not tag.simulation_behavior:
                    continue
                tv = self._values.get(name)
                if tv is None:
                    continue
                config = self._sim_configs.get(name, {})
                new_val = self._compute_sim_value(tag.simulation_behavior, config, elapsed, tv)
                if new_val is not None and new_val != tv.value:
                    tv.value = new_val
                    tv.timestamp = now
                    self._record_change(name, tv)

            # Compute system tag values and include any changes
            for sdef in SYSTEM_TAG_DEFS:
                sname = sdef["name"]
                tv = self._get_system_tag(sname)
                cur_value = tv.value
                if self._last_system_broadcast.get(sname) != cur_value:
                    changed[sname] = tv.to_dict()
                    self._last_system_broadcast[sname] = cur_value

            # System tags go out with the next send, like every other change
            if changed:
                self._pending_broadcasts.update(changed)
                if self._send_event is not None:
                    self._send_event.set()

            # asyncio.sleep yields control back to the event loop, allowing other
            # async tasks (WebSocket handlers, HTTP requests) to run between cycles
            await asyncio.sleep(interval)

    async def _polling_loop(self):
        """Poll the data sources whose drivers don't push values (Modbus, EtherNet/IP)
        every ws_update_interval_ms, and watch every data source's connection.

        Polled values go through ingest(), the same path pushed values take, so
        deadband and quality rules live in one place and changes reach the browser
        through the send window instead of waiting for a cycle.
        """
        from app.core.config import settings
        interval = settings.ws_update_interval_ms / 1000.0
        while self._running:
            ds_tags = self._build_poll_tags()

            for ds_id, tag_list in ds_tags.items():
                driver = self._driver_manager.get_driver(ds_id)
                if not driver:
                    continue
                if not driver.connected:
                    # Lost connection: retry (drivers that recover on their own are
                    # left alone by the manager) and show the tags as bad
                    self._driver_manager.trigger_reconnect(ds_id)
                    self._mark_source_quality(ds_id, "bad")
                    continue
                if driver.pushes_values:
                    continue
                addresses = list(self._address_index.get(ds_id, {}))
                try:
                    values = await driver.read_tags(addresses)
                except Exception as e:
                    logger.warning(f"Failed to poll data source {ds_id}: {e}")
                    # Mark driver disconnected so next cycle triggers reconnect
                    driver.connected = False
                    continue
                # If the driver marked itself disconnected during read_tags
                # (e.g. consecutive failures), trigger reconnect on next cycle
                if not driver.connected:
                    continue
                self.ingest(ds_id, [
                    (addr, value, "good") for addr, value in values.items() if value is not None
                ])

            # Broadcast datasource status changes
            self._check_datasource_status_changes()

            await asyncio.sleep(interval)

    def _check_datasource_status_changes(self):
        """Detect and broadcast datasource connection state changes."""
        if not self._driver_manager:
            return
        changed_statuses = []
        for ds_id, driver in self._driver_manager.drivers.items():
            last = self._last_ds_status.get(ds_id)
            if last is None or last != driver.connected:
                self._last_ds_status[ds_id] = driver.connected
                meta = self._ds_meta.get(ds_id, {})
                changed_statuses.append({
                    "id": ds_id,
                    "name": meta.get("name", driver.name),
                    "protocol": meta.get("protocol", "unknown"),
                    "connected": driver.connected,
                })
        if changed_statuses:
            self._broadcast({"type": "datasource_status", "data": changed_statuses})

    def unregister_tag(self, tag_name: str):
        """Remove a tag from the in-memory store (e.g. after deletion via API)."""
        self._tags.pop(tag_name, None)
        self._values.pop(tag_name, None)
        self._sim_configs.pop(tag_name, None)
        self._tags_changed()
        self._invalidate_snapshot()

    def _compute_sim_value(
        self, behavior: SimulationBehavior, config: dict, elapsed: float, current: TagValue
    ):
        match behavior:
            case SimulationBehavior.STATIC:
                return config.get("value", current.value)
            case SimulationBehavior.RAMP:
                min_v = config.get("min", 0)
                max_v = config.get("max", 100)
                period = config.get("period", 60)
                if not period:
                    return min_v
                pos = (elapsed % period) / period
                return min_v + (max_v - min_v) * pos
            case SimulationBehavior.SINE:
                min_v = config.get("min", 0)
                max_v = config.get("max", 100)
                period = config.get("period", 60)
                if not period:
                    return (min_v + max_v) / 2
                mid = (min_v + max_v) / 2
                amp = (max_v - min_v) / 2
                return mid + amp * math.sin(2 * math.pi * elapsed / period)
            case SimulationBehavior.RANDOM:
                min_v = config.get("min", 0)
                max_v = config.get("max", 100)
                return random.uniform(min_v, max_v)
            case SimulationBehavior.TOGGLE:
                period = config.get("period", 10)
                if not period:
                    return current.value
                return (int(elapsed / period) % 2) == 0
            case SimulationBehavior.ENUM_CYCLE:
                values = config.get("values", [0, 1, 2])
                if not values:
                    return current.value
                period = config.get("period", 10)
                if not period:
                    return values[0]
                idx = int(elapsed / period) % len(values)
                return values[idx]
            case SimulationBehavior.ACCUMULATOR:
                rate_per_second = config.get("rate", 1.0)
                return (current.value or 0) + rate_per_second * 0.5
            case _:
                return None


# Singleton pattern: this module-level instance is created once when the module is
# first imported. Every part of the app (API routes, WebSocket handlers, alarm service)
# imports and shares this same instance, ensuring a single source of truth for tag values.
tag_engine = TagEngine()
