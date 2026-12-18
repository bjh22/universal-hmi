"""
OPC UA protocol driver using asyncua.

Supports automatic address prefix detection for CODESYS-style servers where
the node ID prefix (containing the runtime name) varies between machines but
the variable path remains the same.

Live values come from OPC UA subscriptions: the driver keeps one monitored item
per tag address and pushes every change to the tag engine as the server reports
it. Nothing is polled. read_tags_direct() reads the PLC once, for the few places
that need the value at that moment (job download guards, upload from machine).

Browsing supports both full-tree and lazy (one-level) modes with caching.
"""

import asyncio
import logging
import re
import time
from typing import Any

from app.drivers.base import ProtocolDriver

logger = logging.getLogger(__name__)

# Pattern: ns=<N>;s=|var|<runtime>.Application.
_CODESYS_APP_RE = re.compile(r"^(ns=\d+;s=\|var\|.+?\.Application\.)")

# Concurrency limit for parallel node attribute reads
_MAX_CONCURRENT_READS = 20

# Default nodes per OPC UA ReadRequest. On connect this is lowered to the server's
# MaxNodesPerRead, and it is halved whenever the server refuses a batch as too large.
_READ_BATCH_SIZE = 100

# Seconds between repeated "falling back to one-tag-at-a-time reads" warnings
_FALLBACK_WARNING_INTERVAL = 60.0

# Timeout (s) for reading the server's limits on connect
_SERVER_LIMIT_READ_TIMEOUT = 5.0

# Timeout (s) for closing an old client before a new one is made
_CLOSE_TIMEOUT = 5.0

# While asyncua is reconnecting, a read or write waits this long (s) for the
# connection before failing, so a write or job download fails quickly with an
# error instead of hanging for asyncua's default 60 s.
_RECONNECT_REQUEST_TIMEOUT = 5.0

# Longest wait (s) between asyncua's reconnect attempts
_RECONNECT_MAX_DELAY = 30.0

# Subscription defaults (per data source in its JSON config). The server sends
# what changed every publishing interval and checks each value every sampling
# interval; together with the tag engine's send window they set PLC-to-screen time.
_PUBLISHING_INTERVAL_MS = 100
_SAMPLING_INTERVAL_MS = 100
# Latest value only for ordinary tags; alarm tags keep a short queue so a pulse
# that comes and goes between two publishes still reaches the alarm service.
_QUEUE_SIZE = 1
_ALARM_QUEUE_SIZE = 10
# The server sends a keep-alive after this many empty publishing intervals
_KEEPALIVE_COUNT = 10
_LIFETIME_COUNT = 10000
_MAX_NOTIFICATIONS_PER_PUBLISH = 10000

# A subscription that sends nothing, not even a keep-alive, for this many
# keep-alive periods is treated as dead and its tags shown bad (never less than
# _MIN_DEAD_AFTER_S). asyncua's own watchdog re-creates it after 1.5 periods.
_DEAD_SUBSCRIPTION_MARGIN = 2.0
_MIN_DEAD_AFTER_S = 2.0
_HEALTH_CHECK_INTERVAL_S = 0.5

# Wait this long after a tag-list change before updating the monitored items,
# so a project load or bulk edit is one round of calls, not hundreds
_SYNC_DEBOUNCE_S = 0.2

# Server capability nodes read and logged on connect. Missing or 0 means the
# server reports no limit (OPC UA Part 5, ServerCapabilities and OperationLimits).
_SERVER_LIMIT_NODES = {
    "MaxNodesPerRead": "Server_ServerCapabilities_OperationLimits_MaxNodesPerRead",
    "MaxMonitoredItemsPerCall": "Server_ServerCapabilities_OperationLimits_MaxMonitoredItemsPerCall",
    "MaxSubscriptions": "Server_ServerCapabilities_MaxSubscriptions",
    "MaxSubscriptionsPerSession": "Server_ServerCapabilities_MaxSubscriptionsPerSession",
    "MaxMonitoredItemsPerSubscription": "Server_ServerCapabilities_MaxMonitoredItemsPerSubscription",
    "MaxMonitoredItems": "Server_ServerCapabilities_MaxMonitoredItems",
    "MaxSessions": "Server_ServerCapabilities_MaxSessions",
}


def _is_batch_too_large(exc: Exception) -> bool:
    """True when the server refused a read because the batch was too big."""
    from asyncua import ua

    return getattr(exc, "code", None) in (
        ua.StatusCodes.BadTooManyOperations,
        ua.StatusCodes.BadRequestTooLarge,
        ua.StatusCodes.BadResponseTooLarge,
        ua.StatusCodes.BadEncodingLimitsExceeded,
    )


def _filter_refused(code: Any) -> bool:
    """True when the server can't apply a deadband filter to this item."""
    from asyncua import ua

    value = getattr(code, "value", code)
    return value in (
        ua.StatusCodes.BadFilterNotAllowed,
        ua.StatusCodes.BadMonitoredItemFilterUnsupported,
        ua.StatusCodes.BadMonitoredItemFilterInvalid,
        ua.StatusCodes.BadDeadbandFilterInvalid,
    )


def _quality(status: Any) -> str:
    """Tag quality from an OPC UA status code: good, uncertain or bad."""
    if status is None:
        return "good"
    if status.is_good():
        return "good"
    if status.is_uncertain():
        return "uncertain"
    return "bad"


def _status_name(code: Any) -> str:
    name = getattr(code, "name", None)
    if isinstance(name, str):
        return name
    try:
        from asyncua.ua.status_codes import get_name_and_doc

        return get_name_and_doc(getattr(code, "value", code))[0]
    except Exception:
        return str(code)


class _Item:
    """One monitored item: the tag address it serves and the settings it has now."""

    __slots__ = ("address", "client_handle", "server_handle", "deadband", "queue_size",
                 "filtered", "sub")

    def __init__(self, address: str, client_handle: int, deadband: float | None,
                 queue_size: int, sub: Any):
        self.address = address
        self.client_handle = client_handle
        self.server_handle: int | None = None
        self.deadband = deadband
        self.queue_size = queue_size
        # False when the server refused the deadband filter and the item runs without
        self.filtered = deadband is not None
        self.sub = sub


def _variant_type_name(variant_type: Any) -> str:
    """Name of an OPC UA VariantType, e.g. "Double" or "Boolean".

    VariantType is an IntEnum, and on Python 3.11+ str() of an IntEnum gives
    its number ("11"), not its name, so browse showed numbers (issue #193).
    """
    name = getattr(variant_type, "name", None)
    return name if isinstance(name, str) else str(variant_type)


class OpcuaDriver(ProtocolDriver):
    def __init__(self, name: str, config: dict):
        super().__init__(name, config)
        self._client = None
        self._address_prefix: str | None = config.get("address_prefix")
        # Browse cache: maps node_id -> (timestamp, result_list)
        self._browse_cache: dict[str, tuple[float, list[dict]]] = {}
        self._browse_cache_ttl: float = config.get("browse_cache_ttl", 30.0)
        # Cache for variant types keyed by resolved address, avoids a round-trip on every write
        self._variant_type_cache: dict[str, Any] = {}
        # Max nodes per ReadRequest. The configured value is a ceiling: connect() lowers
        # it to the server's MaxNodesPerRead and read_tags_direct() halves it if the server
        # still refuses a batch (issue #208).
        self._configured_read_batch_size: int = max(
            1, int(config.get("read_batch_size", _READ_BATCH_SIZE))
        )
        self._read_batch_size: int = self._configured_read_batch_size
        # Addresses already warned about as unparseable, so the log isn't flooded every poll
        self._bad_addresses: set[str] = set()
        # Rate limit for the per-tag fallback warning
        self._last_fallback_warning: float = 0.0
        self._fallbacks_since_warning: int = 0
        # Reusable concurrency limiter for parallel OPC UA reads
        self._read_semaphore: asyncio.Semaphore = asyncio.Semaphore(_MAX_CONCURRENT_READS)
        # Watches the asyncua client's state to keep self.connected current
        self._state_task: asyncio.Task | None = None
        # Limits the server reported on the last connect (name -> value, None if not reported)
        self.server_limits: dict[str, int | None] = {}
        # ── Subscriptions ──
        self.publishing_interval_ms = float(
            config.get("publishing_interval_ms", _PUBLISHING_INTERVAL_MS))
        self.sampling_interval_ms = float(config.get("sampling_interval_ms", _SAMPLING_INTERVAL_MS))
        self._queue_size = max(1, int(config.get("queue_size", _QUEUE_SIZE)))
        self._alarm_queue_size = max(1, int(config.get("alarm_queue_size", _ALARM_QUEUE_SIZE)))
        # What the server granted (None until the first subscription is made)
        self.revised_publishing_interval_ms: float | None = None
        self.revised_keepalive_count: int | None = None
        self._sub: Any = None
        self._sub_dead = False
        self._last_publish: float = 0.0
        self._items: dict[str, _Item] = {}  # address -> monitored item
        self._by_handle: dict[int, _Item] = {}  # client handle -> monitored item
        self._next_handle = 1
        # Latest (value, quality) per address, from notifications
        self._latest: dict[str, tuple[Any, str]] = {}
        # Addresses the server would not monitor -> reason
        self.refused: dict[str, str] = {}
        self._warned_refused: set[str] = set()
        # Why the subscription itself could not be made, if it couldn't
        self.subscription_error: str | None = None
        self._sync_lock = asyncio.Lock()
        self._sync_event = asyncio.Event()
        self._sync_task: asyncio.Task | None = None
        self._health_task: asyncio.Task | None = None

    @property
    def address_prefix(self) -> str | None:
        return self._address_prefix

    @property
    def pushes_values(self) -> bool:
        # Every value comes from a subscription; the tag engine never polls OPC UA
        return True

    @property
    def recovers_itself(self) -> bool:
        # Once the first connect succeeds, asyncua's auto-reconnect owns recovery for
        # the life of this client: it resumes the same session where it can (so the
        # server keeps its subscriptions) and re-creates them where it can't.
        return self._client is not None

    async def _close_client(self) -> None:
        """Close the current client, if any, so its session doesn't linger on the server.

        Every connect() used to build a new Client without closing the old one, which
        left the old session (and later its subscriptions) open on the PLC.
        """
        for name in ("_state_task", "_sync_task", "_health_task"):
            task = getattr(self, name)
            setattr(self, name, None)
            if task is not None:
                task.cancel()
        self._forget_subscription()
        client, self._client = self._client, None
        if client is None:
            return
        try:
            await asyncio.wait_for(client.disconnect(), timeout=_CLOSE_TIMEOUT)
        except Exception as e:
            logger.debug(f"OPC UA driver {self.name}: closing old client failed ({e})")

    async def connect(self):
        await self._close_client()
        try:
            from asyncua import Client

            url = self.config.get("endpoint", "opc.tcp://localhost:4840")
            self._client = Client(url=url)
            # Request a 30-minute session timeout from the server (milliseconds).
            # The asyncua library sends periodic keepalive requests to renew the
            # session, but if polling stops or the network blips, a longer timeout
            # gives the session more time to survive.
            session_timeout = self.config.get("session_timeout", 30 * 60 * 1000)
            self._client.session_timeout = session_timeout

            security_policy = self.config.get("security_policy")
            if security_policy:
                certificate = self.config.get("certificate")
                private_key = self.config.get("private_key")
                if certificate and private_key:
                    await self._client.set_security_string(
                        f"{security_policy},{certificate},{private_key}"
                    )

            username = self.config.get("username")
            password = self.config.get("password")
            if username and password:
                self._client.set_user(username)
                self._client.set_password(password)

            timeout = self.config.get("connect_timeout", 10)
            await asyncio.wait_for(
                self._client.connect(
                    auto_reconnect=True,
                    reconnect_request_timeout=float(
                        self.config.get("reconnect_request_timeout", _RECONNECT_REQUEST_TIMEOUT)
                    ),
                    reconnect_max_delay=_RECONNECT_MAX_DELAY,
                ),
                timeout=timeout,
            )
            self.connected = True
            self._state_task = asyncio.create_task(self._watch_client_state(self._client))
            self._browse_cache.clear()
            self._variant_type_cache.clear()
            self._bad_addresses.clear()
            self._read_batch_size = self._configured_read_batch_size
            await self._read_server_limits()
            self._apply_server_read_limit()
            # Subscribe to every address now, so values flow before connect returns
            await self._sync()
            self._sync_task = asyncio.create_task(self._sync_loop())
            self._health_task = asyncio.create_task(self._health_loop())
        except Exception:
            self.connected = False
            await self._close_client()
            raise

    async def _watch_client_state(self, client: Any) -> None:
        """Follow the asyncua client's state: connected only while it is CONNECTED.

        asyncua reconnects on its own (auto_reconnect). While it does, the driver
        reports disconnected so the tag engine shows this source's tags as bad, and
        it reports connected again once asyncua has the session back.
        """
        try:
            async with client.subscribe_state() as states:
                self._on_client_state(client.state)
                while True:
                    self._on_client_state(await states.next_change())
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.warning(f"OPC UA driver {self.name}: stopped following connection state ({e})")

    def _on_client_state(self, state: Any) -> None:
        from asyncua.client.ua_client import UaClientState

        connected = state is UaClientState.CONNECTED
        if connected == self.connected:
            return
        self.connected = connected
        if connected:
            logger.info(f"OPC UA driver {self.name}: reconnected")
            self._on_reconnected()
        else:
            logger.warning(
                f"OPC UA driver {self.name}: connection lost ({state.name}), "
                f"reconnecting automatically; its tags show bad until it is back"
            )
        self._emit_status()

    def _on_reconnected(self) -> None:
        """asyncua has the connection back and has restored or re-created the
        subscription (re-sending missed or initial values). Show the latest values
        as good again and check the monitored items against the tag list: asyncua
        drops any item it could not re-create, and refused tags get another try."""
        self._sub_dead = False
        self._last_publish = time.monotonic()
        self._emit_latest()
        self._sync_event.set()

    async def _read_server_limits(self) -> None:
        """Read the server's subscription, monitored-item and read limits, and log them.

        One Read request for all of them. A limit the server doesn't have (older
        servers lack the subscription ones) is stored as None.
        """
        from asyncua import ua

        self.server_limits = {name: None for name in _SERVER_LIMIT_NODES}
        try:
            nodes = [
                self._client.get_node(ua.NodeId(getattr(ua.ObjectIds, attr)))
                for attr in _SERVER_LIMIT_NODES.values()
            ]
            values = await asyncio.wait_for(
                self._client.read_values(nodes), timeout=_SERVER_LIMIT_READ_TIMEOUT
            )
        except Exception as e:
            logger.info(f"OPC UA driver {self.name}: could not read server limits ({e})")
            return
        for name, value in zip(_SERVER_LIMIT_NODES, values):
            try:
                self.server_limits[name] = int(value) if value is not None else None
            except (TypeError, ValueError):
                pass
        shown = ", ".join(
            f"{name}={'not reported' if v is None else ('no limit' if v == 0 else v)}"
            for name, v in self.server_limits.items()
        )
        logger.info(f"OPC UA driver {self.name}: server limits: {shown}")

    def _apply_server_read_limit(self) -> None:
        """Lower the read batch size to the server's MaxNodesPerRead, if it has one.

        Servers that cap reads below our batch size refuse the whole batch, which
        used to send every read down the slow one-tag-at-a-time path (issue #208).
        """
        limit = self.server_limits.get("MaxNodesPerRead")
        if limit is None:
            return
        # 0 means "no limit" in the OPC UA spec
        if 0 < limit < self._read_batch_size:
            logger.info(
                f"OPC UA driver {self.name}: server allows {limit} nodes per read, "
                f"using batches of {limit} instead of {self._read_batch_size}"
            )
            self._read_batch_size = limit

    async def disconnect(self):
        await self._close_client()
        self.connected = False
        self._browse_cache.clear()
        self._variant_type_cache.clear()

    def _resolve_address(self, address: str) -> str:
        """Prepend address_prefix to relative addresses."""
        if not self._address_prefix or address.startswith("ns="):
            return address
        return f"{self._address_prefix}{address}"

    async def read_tag(self, address: str) -> Any:
        """Read one tag from the PLC now."""
        if not self._client:
            return None
        node = self._client.get_node(self._resolve_address(address))
        return await node.read_value()

    async def write_tag(self, address: str, value: Any) -> bool:
        if not self._client:
            return False
        from asyncua import ua

        resolved = self._resolve_address(address)
        node = self._client.get_node(resolved)
        # Use cached variant type to avoid an extra round-trip on every write
        variant_type = self._variant_type_cache.get(resolved)
        if variant_type is None:
            variant_type = await node.read_data_type_as_variant_type()
            self._variant_type_cache[resolved] = variant_type
        await node.write_value(ua.DataValue(ua.Variant(value, variant_type)))
        return True

    def _warn_fallback(self, count: int, exc: Exception) -> None:
        """Warn (at most once a minute) that a batch read failed and tags are read one by one."""
        self._fallbacks_since_warning += 1
        now = time.monotonic()
        if now - self._last_fallback_warning < _FALLBACK_WARNING_INTERVAL:
            return
        repeats = self._fallbacks_since_warning - 1
        logger.warning(
            f"OPC UA driver {self.name}: batch read of {count} tags failed ({exc!r}), "
            f"reading them one at a time, which is much slower"
            + (f" ({repeats} more since the last warning)" if repeats else "")
        )
        self._last_fallback_warning = now
        self._fallbacks_since_warning = 0

    async def _read_individually(self, nodes: list[Any]) -> list[Any]:
        """Read nodes one per request, in parallel, None for any that fail."""

        async def read_one(node: Any) -> Any:
            async with self._read_semaphore:
                try:
                    return await node.read_value()
                except Exception:
                    return None

        return list(await asyncio.gather(*(read_one(node) for node in nodes)))

    async def read_tags(self, addresses: list[str]) -> dict[str, Any]:
        """Latest values from the subscription (no request to the PLC); None for
        addresses that are not monitored or whose last status was bad."""
        result: dict[str, Any] = {}
        for addr in addresses:
            latest = self._latest.get(addr)
            result[addr] = latest[0] if latest and latest[1] != "bad" else None
        return result

    async def read_tags_direct(self, addresses: list[str]) -> dict[str, Any]:
        """Read tags from the PLC now, in as few Read requests as the server allows.

        For the places that need the PLC's value at that moment, once per button
        press: job download guards and upload from machine. None for any tag that
        can't be read.
        """
        result: dict[str, Any] = {}
        if not self._client or not addresses:
            return result

        # Resolve each address on its own, so one badly formed address only blanks
        # that tag instead of failing the whole read.
        nodes: list[tuple[str, Any]] = []
        for addr in addresses:
            try:
                nodes.append((addr, self._client.get_node(self._resolve_address(addr))))
            except Exception as e:
                result[addr] = None
                if addr not in self._bad_addresses:
                    self._bad_addresses.add(addr)
                    logger.warning(
                        f"OPC UA driver {self.name}: skipping tag address {addr!r}, "
                        f"it is not a valid OPC UA node id ({e})"
                    )

        i = 0
        while i < len(nodes):
            batch = nodes[i : i + self._read_batch_size]
            try:
                # read_values returns None for nodes with a bad status (e.g. a node that
                # doesn't exist); it only raises when the whole request fails.
                values = await self._client.read_values([node for _, node in batch])
            except Exception as e:
                if _is_batch_too_large(e) and len(batch) > 1:
                    smaller = max(1, len(batch) // 2)
                    logger.warning(
                        f"OPC UA driver {self.name}: server refused a read of {len(batch)} "
                        f"tags ({e}), retrying in batches of {smaller}"
                    )
                    self._read_batch_size = smaller
                    continue  # retry the same tags with the smaller batch
                self._warn_fallback(len(batch), e)
                values = await self._read_individually([node for _, node in batch])
            for (addr, _), val in zip(batch, values):
                result[addr] = val
            i += len(batch)
        return result

    # ── Subscriptions ──

    def set_addresses(self, addresses: dict[str, dict]) -> None:
        super().set_addresses(addresses)
        self._sync_event.set()

    def _forget_subscription(self) -> None:
        self._sub = None
        self._sub_dead = False
        self._items.clear()
        self._by_handle.clear()
        self._latest.clear()
        self.refused.clear()
        self.subscription_error = None
        self.revised_publishing_interval_ms = None
        self.revised_keepalive_count = None

    def _wanted(self, options: dict) -> tuple[float | None, int]:
        """Deadband and queue size an address should have."""
        deadband = options.get("deadband")
        deadband = float(deadband) if deadband else None
        queue = self._alarm_queue_size if options.get("alarm") else self._queue_size
        return deadband, queue

    async def _sync_loop(self) -> None:
        """Bring the monitored items in line with the tag list whenever it changes,
        after a reconnect, and when refused tags should be tried again."""
        try:
            while True:
                await self._sync_event.wait()
                await asyncio.sleep(_SYNC_DEBOUNCE_S)
                self._sync_event.clear()
                try:
                    await self._sync()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception(f"OPC UA driver {self.name}: updating subscriptions failed")
        except asyncio.CancelledError:
            pass

    async def _sync(self) -> None:
        async with self._sync_lock:
            if not self._client or not self.connected:
                return  # runs again on reconnect
            self._sync_event.clear()
            if self._sub is None and not await self._create_subscription():
                return
            await self._sync_items()

    async def _create_subscription(self) -> bool:
        """Make the subscription. Built here rather than with Client.create_subscription,
        which would replace our 10-interval keep-alive with one based on the 30-minute
        session timeout whenever the server revises the publishing interval, and then
        a dead subscription would go unnoticed for many minutes."""
        from asyncua import ua
        from asyncua.common.subscription import Subscription

        params = ua.CreateSubscriptionParameters()
        params.RequestedPublishingInterval = self.publishing_interval_ms
        params.RequestedLifetimeCount = _LIFETIME_COUNT
        params.RequestedMaxKeepAliveCount = _KEEPALIVE_COUNT
        params.MaxNotificationsPerPublish = _MAX_NOTIFICATIONS_PER_PUBLISH
        params.PublishingEnabled = True
        params.Priority = 0
        sub = Subscription(self._client.uaclient.session, params, self)
        # Note every publish, keep-alives included, for the dead-subscription check.
        # asyncua looks the callback up on the instance, also when it restores or
        # re-creates the subscription after a reconnect.
        original = sub.publish_callback

        async def publish_callback(result: Any) -> None:
            self._note_publish()
            await original(result)

        sub.publish_callback = publish_callback
        try:
            result = await sub.init()
        except Exception as e:
            self.subscription_error = f"Server refused subscriptions: {e}"
            logger.error(f"OPC UA driver {self.name}: {self.subscription_error}; "
                         f"its tags show bad until it accepts them")
            self._emit_values([(a, None, "bad") for a in self._addresses])
            return False
        # Have asyncua restore it after a reconnect and watch it for going stale
        self._client._subscriptions.append(sub)
        self.subscription_error = None
        self.revised_publishing_interval_ms = float(result.RevisedPublishingInterval)
        self.revised_keepalive_count = int(result.RevisedMaxKeepAliveCount)
        # Keep what the server granted, so asyncua's stale check and any re-create use it
        params.RequestedPublishingInterval = result.RevisedPublishingInterval
        params.RequestedMaxKeepAliveCount = result.RevisedMaxKeepAliveCount
        params.RequestedLifetimeCount = result.RevisedLifetimeCount
        self._sub = sub
        self._last_publish = time.monotonic()
        revised = ""
        if self.revised_publishing_interval_ms != self.publishing_interval_ms:
            revised = f" (asked for {self.publishing_interval_ms:g} ms)"
        logger.info(
            f"OPC UA driver {self.name}: subscription made, publishing every "
            f"{self.revised_publishing_interval_ms:g} ms{revised}, "
            f"keep-alive every {self.revised_keepalive_count} intervals"
        )
        return True

    async def _sync_items(self) -> None:
        sub = self._sub
        # asyncua drops items it could not re-create after a reconnect: add them again
        for addr, item in list(self._items.items()):
            if item.client_handle not in sub._monitored_items:
                self._drop_item(item)
        wanted = self._addresses
        remove = [item for addr, item in self._items.items() if addr not in wanted]
        if remove:
            await self._delete_items(remove)
        for addr in list(self.refused):
            if addr not in wanted:
                self.refused.pop(addr, None)
                self._warned_refused.discard(addr)
        modify = []
        add = []
        for addr, options in wanted.items():
            deadband, queue = self._wanted(options)
            item = self._items.get(addr)
            if item is None:
                add.append((addr, deadband, queue))
            elif item.deadband != deadband or item.queue_size != queue:
                modify.append((item, deadband, queue))
        if modify:
            await self._modify_items(modify)
        if add:
            await self._create_items(add)

    def _request(self, node_id: Any, client_handle: int, deadband: float | None,
                 queue: int) -> Any:
        from asyncua import ua

        rv = ua.ReadValueId()
        rv.NodeId = node_id
        rv.AttributeId = ua.AttributeIds.Value
        mp = ua.MonitoringParameters()
        mp.ClientHandle = client_handle
        mp.SamplingInterval = self.sampling_interval_ms
        mp.QueueSize = queue
        mp.DiscardOldest = True
        mp.Filter = self._deadband_filter(deadband)
        req = ua.MonitoredItemCreateRequest()
        req.ItemToMonitor = rv
        req.MonitoringMode = ua.MonitoringMode.Reporting
        req.RequestedParameters = mp
        return req

    @staticmethod
    def _deadband_filter(deadband: float | None) -> Any:
        """An absolute deadband on "status or value" changes, so a quality change is
        reported even when the value stays inside the band."""
        if deadband is None:
            return None
        from asyncua import ua

        f = ua.DataChangeFilter()
        f.Trigger = ua.DataChangeTrigger.StatusValue
        f.DeadbandType = ua.DeadbandType.Absolute
        f.DeadbandValue = float(deadband)
        return f

    async def _create_items(self, wanted: list[tuple[str, float | None, int]]) -> None:
        """Add monitored items. An item whose deadband filter the server refuses is
        added again without one; any other refusal shows that tag bad."""
        from asyncua import ua

        sub = self._sub
        pending: list[_Item] = []
        requests = []
        for addr, deadband, queue in wanted:
            try:
                node_id = ua.NodeId.from_string(self._resolve_address(addr))
            except Exception as e:
                self._refuse(addr, f"not a valid OPC UA node id ({e})")
                continue
            item = _Item(addr, self._next_handle, deadband, queue, sub)
            self._next_handle += 1
            pending.append(item)
            requests.append(self._request(node_id, item.client_handle, deadband, queue))
        if not requests:
            return
        try:
            results = await sub.create_monitored_items(requests)
        except Exception as e:
            reason = _status_name(getattr(e, "code", None)) if getattr(e, "code", None) else str(e)
            for item in pending:
                self._refuse(item.address, reason)
            return
        retry = []
        for item, req, result in zip(pending, requests, results):
            if isinstance(result, int):
                item.server_handle = result
                self._items[item.address] = item
                self._by_handle[item.client_handle] = item
                if self.refused.pop(item.address, None) is not None:
                    self._warned_refused.discard(item.address)
                continue
            if req.RequestedParameters.Filter is not None and _filter_refused(result):
                retry.append(item)
                continue
            self._refuse(item.address, _status_name(result))
        if retry:
            logger.info(
                f"OPC UA driver {self.name}: server refused a deadband filter on "
                f"{len(retry)} tag(s); monitoring them without one (the HMI still "
                f"applies the deadband)"
            )
            await self._create_unfiltered(retry)

    async def _create_unfiltered(self, items: list[_Item]) -> None:
        from asyncua import ua

        requests = []
        for item in items:
            item.filtered = False
            requests.append(self._request(
                ua.NodeId.from_string(self._resolve_address(item.address)),
                item.client_handle, None, item.queue_size))
        try:
            results = await self._sub.create_monitored_items(requests)
        except Exception as e:
            for item in items:
                self._refuse(item.address, str(e))
            return
        for item, result in zip(items, results):
            if isinstance(result, int):
                item.server_handle = result
                self._items[item.address] = item
                self._by_handle[item.client_handle] = item
                self.refused.pop(item.address, None)
            else:
                self._refuse(item.address, _status_name(result))

    def _refuse(self, address: str, reason: str) -> None:
        """The server won't monitor this address: show the tag bad, warn once."""
        self.refused[address] = reason
        self._latest.pop(address, None)
        self._emit_values([(address, None, "bad")])
        if address not in self._warned_refused:
            self._warned_refused.add(address)
            logger.warning(
                f"OPC UA driver {self.name}: server will not monitor {address!r} "
                f"({reason}); that tag shows bad"
            )

    def _drop_item(self, item: _Item) -> None:
        self._items.pop(item.address, None)
        self._by_handle.pop(item.client_handle, None)
        self._latest.pop(item.address, None)

    async def _delete_items(self, items: list[_Item]) -> None:
        handles = [item.server_handle for item in items if item.server_handle is not None]
        for item in items:
            self._drop_item(item)
        if not handles:
            return
        try:
            await self._sub.unsubscribe(handles)
        except Exception as e:
            logger.debug(f"OPC UA driver {self.name}: deleting monitored items failed ({e})")
        # Forget them locally even if the server call failed, so a re-create
        # after a reconnect doesn't bring them back
        for item in items:
            self._sub._monitored_items.pop(item.client_handle, None)

    async def _modify_items(self, changes: list[tuple[_Item, float | None, int]]) -> None:
        """Change deadband and queue size in place (ModifyMonitoredItems), keeping the
        item and its latest value."""
        from asyncua import ua

        sub = self._sub
        params = ua.ModifyMonitoredItemsParameters()
        params.SubscriptionId = sub.subscription_id
        params.TimestampsToReturn = ua.TimestampsToReturn.Neither
        for item, deadband, queue in changes:
            mp = ua.MonitoringParameters()
            mp.ClientHandle = item.client_handle
            mp.SamplingInterval = self.sampling_interval_ms
            mp.QueueSize = queue
            mp.DiscardOldest = True
            mp.Filter = self._deadband_filter(deadband)
            req = ua.MonitoredItemModifyRequest()
            req.MonitoredItemId = item.server_handle
            req.RequestedParameters = mp
            params.ItemsToModify.append(req)
        try:
            results = await sub.server.modify_monitored_items(params)
        except Exception as e:
            logger.warning(f"OPC UA driver {self.name}: changing monitored items failed ({e})")
            return
        unfiltered = []
        for (item, deadband, queue), req, result in zip(changes, params.ItemsToModify, results):
            status = result.StatusCode
            if not status.is_good() and deadband is not None and _filter_refused(status.value):
                unfiltered.append((item, None, queue, deadband))
                continue
            if not status.is_good():
                logger.warning(f"OPC UA driver {self.name}: could not change "
                               f"{item.address!r} ({_status_name(status.value)})")
                continue
            self._record_settings(item, deadband, queue, req.RequestedParameters.Filter)
        if unfiltered:
            # Server won't take a filter on these: same change without one
            await self._modify_items([(item, None, queue) for item, _, queue, _ in unfiltered])
            for item, _, _, deadband in unfiltered:
                item.deadband = deadband
                item.filtered = False

    def _record_settings(self, item: _Item, deadband: float | None, queue: int,
                         mfilter: Any) -> None:
        item.deadband = deadband
        item.queue_size = queue
        item.filtered = mfilter is not None
        data = self._sub._monitored_items.get(item.client_handle)
        if data is not None:  # what asyncua uses if it re-creates the item
            data.mfilter = mfilter
            data.queuesize = queue
            data.sampling_interval = self.sampling_interval_ms

    # Subscription handler, called by asyncua for each notification

    def datachange_notification(self, node: Any, val: Any, data: Any) -> None:
        item = self._by_handle.get(data.subscription_data.client_handle)
        if item is None:
            return
        quality = _quality(data.monitored_item.Value.StatusCode)
        if quality == "bad":
            previous = self._latest.get(item.address)
            self._latest[item.address] = (previous[0] if previous else None, "bad")
            val = None
        else:
            self._latest[item.address] = (val, quality)
        self._emit_values([(item.address, val, quality)])

    def status_change_notification(self, status: Any) -> None:
        """The server (or asyncua, when the connection is lost) says the subscription
        has a problem: show its tags bad until values arrive again."""
        code = getattr(status, "Status", None)
        if code is not None and code.is_good():
            return
        logger.warning(f"OPC UA driver {self.name}: subscription status "
                       f"{_status_name(getattr(code, 'value', code))}; its tags show bad")
        self._mark_dead()

    def event_notification(self, event: Any) -> None:
        pass

    # Dead-subscription check

    def _note_publish(self) -> None:
        self._last_publish = time.monotonic()
        if self._sub_dead and self.connected:
            self._sub_dead = False
            logger.info(f"OPC UA driver {self.name}: subscription is sending again")
            self._emit_latest()

    def _dead_after(self) -> float:
        interval = (self.revised_publishing_interval_ms or self.publishing_interval_ms) / 1000.0
        keepalive = self.revised_keepalive_count or _KEEPALIVE_COUNT
        return max(interval * keepalive * _DEAD_SUBSCRIPTION_MARGIN, _MIN_DEAD_AFTER_S)

    async def _health_loop(self) -> None:
        """Show the tags bad when the subscription goes quiet while the connection
        still looks up, so a value is never shown good after it stopped updating."""
        try:
            while True:
                await asyncio.sleep(_HEALTH_CHECK_INTERVAL_S)
                if self._sub is None or not self.connected or self._sub_dead:
                    continue
                silent = time.monotonic() - self._last_publish
                if silent >= self._dead_after():
                    logger.warning(
                        f"OPC UA driver {self.name}: nothing from the subscription for "
                        f"{silent:.1f} s; its tags show bad until it sends again"
                    )
                    self._mark_dead()
        except asyncio.CancelledError:
            pass

    def _mark_dead(self) -> None:
        self._sub_dead = True
        self._emit_values([(addr, None, "bad") for addr in self._items])

    def _emit_latest(self) -> None:
        """Send the latest value of every monitored tag again (after the connection or
        subscription came back, so tags that didn't change go good again)."""
        self._emit_values([
            (addr, value, quality)
            for addr, (value, quality) in self._latest.items()
            if addr in self._items
        ])

    @property
    def subscription_status(self) -> dict:
        """Counts and settings for the data source status line."""
        return {
            "subscribed": len(self._items),
            "refused": len(self.refused),
            "error": self.subscription_error,
            "publishing_interval_ms": self.publishing_interval_ms,
            "sampling_interval_ms": self.sampling_interval_ms,
            "revised_publishing_interval_ms": self.revised_publishing_interval_ms,
            "server_limits": dict(self.server_limits),
        }

    async def detect_address_prefix(self) -> str | None:
        """Detect CODESYS-style address prefix by browsing for variable nodes.

        Looks for node IDs matching: ns=N;s=|var|<runtime>.Application.<path>
        Returns the prefix up to and including '.Application.' or None.
        """
        if not self._client:
            return None
        try:
            root = self._client.get_objects_node()
            prefix = await self._find_prefix(root, depth=0, max_depth=8)
            if prefix:
                self._address_prefix = prefix
                logger.info(f"Detected OPC UA address prefix for {self.name}: {prefix}")
            else:
                logger.debug(f"No CODESYS address prefix found for {self.name}")
            return prefix
        except Exception as e:
            logger.debug(f"Address prefix detection failed for {self.name}: {e}")
            return None

    async def _find_prefix(self, node, depth: int, max_depth: int) -> str | None:
        """Recursively browse to find a CODESYS variable node and extract prefix."""
        if depth >= max_depth:
            return None
        try:
            children = await node.get_children()
            for child in children:
                cls = await child.read_node_class()
                if cls.value == 2:  # Variable
                    node_id = child.nodeid.to_string()
                    m = _CODESYS_APP_RE.match(node_id)
                    if m:
                        return m.group(1)
                elif cls.value == 1:  # Object — recurse
                    result = await self._find_prefix(child, depth + 1, max_depth)
                    if result:
                        return result
        except Exception:
            pass
        return None

    # ── Full tree browse (original behavior, now parallelized) ──

    async def browse(self) -> list[dict]:
        if not self._client:
            return []
        tags: list[dict] = []
        root = self._client.get_objects_node()
        await self._browse_recursive(root, tags, depth=0, max_depth=10)
        # Add relative_address for tags with a detected prefix
        if self._address_prefix:
            for tag in tags:
                node_id = tag.get("node_id", "")
                if node_id.startswith(self._address_prefix):
                    tag["relative_address"] = node_id[len(self._address_prefix):]
        return tags

    async def _browse_recursive(self, node, tags: list, depth: int, max_depth: int):
        if depth >= max_depth:
            return
        try:
            children = await node.get_children()
            # Read node classes in parallel batches
            child_classes = await self._read_node_classes_parallel(children)

            # Separate variables and objects
            variables = []
            objects = []
            for child, cls_value in zip(children, child_classes):
                if cls_value == 2:
                    variables.append(child)
                elif cls_value == 1:
                    objects.append(child)

            # Read variable attributes in parallel
            if variables:
                var_infos = await self._read_variable_attrs_parallel(variables)
                tags.extend(var_infos)

            # Recurse into objects in parallel
            if objects:
                child_tags: list[list[dict]] = [[] for _ in objects]
                tasks = [
                    self._browse_recursive(obj, child_tags[i], depth + 1, max_depth)
                    for i, obj in enumerate(objects)
                ]
                await asyncio.gather(*tasks)
                for ct in child_tags:
                    tags.extend(ct)
        except Exception:
            pass

    async def _read_node_classes_parallel(self, nodes: list) -> list[int]:
        """Read node classes for a list of nodes with concurrency limiting."""
        async def read_class(node):
            async with self._read_semaphore:
                try:
                    cls = await node.read_node_class()
                    return cls.value
                except Exception:
                    return -1

        return await asyncio.gather(*[read_class(n) for n in nodes])

    async def _read_variable_attrs_parallel(self, variables: list) -> list[dict]:
        """Read display_name and data_type for variable nodes in parallel."""
        async def read_attrs(node):
            async with self._read_semaphore:
                try:
                    display_name, data_type = await asyncio.gather(
                        node.read_display_name(),
                        node.read_data_type_as_variant_type(),
                    )
                    return {
                        "node_id": node.nodeid.to_string(),
                        "name": display_name.Text,
                        "data_type": _variant_type_name(data_type),
                    }
                except Exception:
                    return None

        results = await asyncio.gather(*[read_attrs(v) for v in variables])
        return [r for r in results if r is not None]

    # ── Lazy browse (one level at a time, cached) ──

    async def browse_level(self, parent_node_id: str | None = None) -> list[dict]:
        """Browse a single level of the OPC UA tree.

        Args:
            parent_node_id: Node ID to browse children of.
                           None means browse from the Objects folder root.

        Returns:
            List of dicts with keys: node_id, name, node_class ("variable" or "object"),
            data_type (for variables), relative_address (if prefix detected),
            has_children (for objects).
        """
        if not self._client:
            return []

        cache_key = parent_node_id or "__root__"
        cached = self._browse_cache.get(cache_key)
        if cached:
            ts, result = cached
            if time.monotonic() - ts < self._browse_cache_ttl:
                return result

        if parent_node_id:
            node = self._client.get_node(parent_node_id)
        else:
            node = self._client.get_objects_node()

        try:
            children = await node.get_children()
        except Exception:
            return []

        # Read all node classes in parallel
        child_classes = await self._read_node_classes_parallel(children)

        variables = []
        objects = []
        for child, cls_value in zip(children, child_classes):
            if cls_value == 2:
                variables.append(child)
            elif cls_value == 1:
                objects.append(child)

        result: list[dict] = []

        # Read variable attributes in parallel
        if variables:
            var_infos = await self._read_variable_attrs_parallel(variables)
            for info in var_infos:
                info["node_class"] = "variable"
                if self._address_prefix:
                    nid = info.get("node_id", "")
                    if nid.startswith(self._address_prefix):
                        info["relative_address"] = nid[len(self._address_prefix):]
                result.append(info)

        # Read object display names in parallel
        if objects:
            async def read_object_info(obj_node):
                async with self._read_semaphore:
                    try:
                        display_name = await obj_node.read_display_name()
                        # Check if it has children (for UI expand indicator)
                        try:
                            obj_children = await obj_node.get_children()
                            has_children = len(obj_children) > 0
                        except Exception:
                            has_children = False
                        return {
                            "node_id": obj_node.nodeid.to_string(),
                            "name": display_name.Text,
                            "node_class": "object",
                            "has_children": has_children,
                        }
                    except Exception:
                        return None

            obj_results = await asyncio.gather(*[read_object_info(o) for o in objects])
            result.extend([r for r in obj_results if r is not None])

        # Sort: objects first (folders), then variables (leaves), alphabetical
        result.sort(key=lambda x: (0 if x.get("node_class") == "object" else 1, x.get("name", "").lower()))

        # Cache result
        self._browse_cache[cache_key] = (time.monotonic(), result)
        return result

    def clear_browse_cache(self):
        """Clear the browse cache."""
        self._browse_cache.clear()
