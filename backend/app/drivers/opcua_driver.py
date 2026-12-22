"""
OPC UA protocol driver using asyncua.

Supports automatic address prefix detection for CODESYS-style servers where
the node ID prefix (containing the runtime name) varies between machines but
the variable path remains the same.

Live values come from OPC UA subscriptions: the driver keeps one monitored item
per tag address and pushes every change to the tag engine as the server reports
it. Nothing is polled. read_tags_direct() reads the PLC once, for the few places
that need the value at that moment (job download guards, Capture from Machine).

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

# OPC UA node classes used when browsing
_NODE_CLASS_OBJECT = 1
_NODE_CLASS_VARIABLE = 2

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

# Publish requests kept waiting at the server. The server can only answer a
# subscription when it holds a Publish request, and asyncua sends the next one only
# after the previous answer arrives, so a server that takes a second to turn a
# request around sends changes once a second whatever the publishing interval. The
# OPC UA spec expects clients to keep several waiting. A CODESYS PLC sent changes
# every 1.3 s with one (December 21, 2026).
_PUBLISH_REQUESTS = 3

# Session timeout (ms) the client asks for; see connect()
_SESSION_TIMEOUT_MS = 2 * 60 * 1000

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
# Keep-alive every 30 publishing intervals (3 s at 100 ms) when nothing changes. Ten
# (1 s) let a PLC busy with other requests miss a keep-alive, and asyncua then
# re-created the subscription in the middle of adding items (December 21, 2026).
_KEEPALIVE_COUNT = 30
_LIFETIME_COUNT = 10000
_MAX_NOTIFICATIONS_PER_PUBLISH = 10000

# A subscription that sends nothing, not even a keep-alive, for this many
# keep-alive periods is treated as dead and its tags shown bad (never less than
# _MIN_DEAD_AFTER_S). asyncua's own watchdog re-creates it after 1.5 periods.
_DEAD_SUBSCRIPTION_MARGIN = 2.0
_MIN_DEAD_AFTER_S = 2.0
_HEALTH_CHECK_INTERVAL_S = 0.5
# A subscription silent this long on a connection that still answers is made again
_RECREATE_AFTER_S = 60.0
# Pause between the calls that add or change monitored items (see _in_chunks)
_BETWEEN_CALLS_S = 0.2
# Warn when one subscription update runs longer than this
_LONG_SYNC_S = 120.0

# Wait this long after a tag-list change before updating the monitored items,
# so a project load or bulk edit is one round of calls, not hundreds
_SYNC_DEBOUNCE_S = 0.2

# Monitored items per create/modify/delete call. The server's
# MaxMonitoredItemsPerCall can be higher, but a CODESYS PLC took more than a second
# for 1,000 items, long enough for asyncua's connection check to give up and drop
# the connection (December 21, 2026). Smaller calls keep each one short.
_ITEMS_PER_CALL = 250

# The first create/modify/delete call sends this many items; later calls grow
# (up to the cap above) while the server answers quickly and shrink when it is slow,
# so each call stays well inside the connection check's wait. A CODESYS PLC took
# more than 5 s for 250 array-of-struct members (December 21, 2026).
_FIRST_ITEMS_PER_CALL = 50
_SLOW_CALL_S = 2.0
_FAST_CALL_S = 0.5

# Seconds a single OPC UA request may take before it fails (asyncua's default is 4).
_REQUEST_TIMEOUT = 10.0

# Seconds between asyncua's checks that the server still answers; it also waits
# this long for each answer. asyncua's default of 1 s dropped the connection while
# a busy PLC was still working on a large request. Tags still go bad within about
# a second of a lost connection, from the dead-subscription check.
_WATCHDOG_INTERVAL = 10.0

# Server capability nodes read and logged on connect. Missing or 0 means the
# server reports no limit (OPC UA Part 5, ServerCapabilities and OperationLimits).
# How many refused addresses the data source status lists.
_REFUSED_SHOWN = 20

_SERVER_LIMIT_NODES = {
    "MaxNodesPerRead": "Server_ServerCapabilities_OperationLimits_MaxNodesPerRead",
    "MaxMonitoredItemsPerCall": "Server_ServerCapabilities_OperationLimits_MaxMonitoredItemsPerCall",
    "MaxSubscriptions": "Server_ServerCapabilities_MaxSubscriptions",
    "MaxSubscriptionsPerSession": "Server_ServerCapabilities_MaxSubscriptionsPerSession",
    "MaxMonitoredItemsPerSubscription": "Server_ServerCapabilities_MaxMonitoredItemsPerSubscription",
    "MaxMonitoredItems": "Server_ServerCapabilities_MaxMonitoredItems",
    "MaxSessions": "Server_ServerCapabilities_MaxSessions",
}


# Port an opc.tcp endpoint uses when its URL names none (IANA-registered OPC UA port).
_DEFAULT_OPCUA_PORT = 4840


def _endpoint_url(raw: Any, port: Any = None) -> str:
    """The endpoint as asyncua needs it: opc.tcp:// in front and an explicit port.

    ``raw`` is the data source's address: a bare host ("192.168.10.10") or a full
    URL. ``port`` is the separate Port setting; when given it wins over any port
    in the address. With neither, the port is 4840. asyncua passes the URL's port
    straight to the socket, so a URL with no port would try port 0, which
    Windows answers with WinError 10049.
    """
    from urllib.parse import urlsplit, urlunsplit

    url = str(raw or "").strip() or "localhost"
    if "://" not in url:
        url = f"opc.tcp://{url}"
    parts = urlsplit(url)
    if not parts.hostname:
        return url
    if port in (None, ""):
        try:
            port = parts.port
        except ValueError as e:
            raise ValueError(f"OPC UA address {raw!r} has an invalid port") from e
        port = port or _DEFAULT_OPCUA_PORT
    else:
        try:
            port = int(port)
        except (TypeError, ValueError) as e:
            raise ValueError(f"OPC UA port {port!r} is not a number") from e
        if not 0 < port < 65536:
            raise ValueError(f"OPC UA port {port} is not between 1 and 65535")
    userinfo, _, _ = parts.netloc.rpartition("@")
    host = parts.hostname
    if ":" in host:  # IPv6 literal
        host = f"[{host}]"
    netloc = f"{userinfo + '@' if userinfo else ''}{host}:{port}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


def _interval_setting(config: dict, key: str, default: float) -> float:
    """An interval from the data source settings, or the default when blank or not a positive number."""
    try:
        value = float(config.get(key) or default)
    except (TypeError, ValueError):
        logger.warning(f"OPC UA setting {key}={config.get(key)!r} is not a number; using {default} ms")
        return float(default)
    return value if value > 0 else float(default)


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
    if isinstance(code, Exception):
        code = getattr(code, "code", None)
    name = getattr(code, "name", None)
    if isinstance(name, str):
        return name
    try:
        from asyncua.ua.status_codes import get_name_and_doc

        return get_name_and_doc(getattr(code, "value", code))[0]
    except Exception:
        return str(code)


def _code(result: Any) -> int | None:
    """The status code number in a StatusCode or an asyncua error, else None."""
    if isinstance(result, Exception):
        return getattr(result, "code", None)
    value = getattr(result, "value", None)
    return value if isinstance(value, int) else None


# Plain words for the refusals a user can do something about
_REFUSAL_TEXT = {
    "BadNodeIdUnknown": "no such node on the server",
    "BadNodeIdInvalid": "not a valid node id",
    "BadAttributeIdInvalid": "not a variable",
    "BadNotReadable": "the server does not allow reading it",
    "BadUserAccessDenied": "access denied for this user",
    "BadTooManyMonitoredItems": "server monitored-item limit",
    "BadTooManySubscriptions": "server subscription limit",
    "BadSubscriptionIdInvalid": "subscription replaced while adding",
}


def _refusal_reason(result: Any) -> str:
    """Why the server refused, e.g. "no such node on the server (BadNodeIdUnknown)"."""
    code = _code(result)
    if code is None:
        if isinstance(result, (asyncio.TimeoutError, TimeoutError)):
            return _NO_ANSWER
        if isinstance(result, ConnectionError):
            return _CONNECTION_LOST
        return str(result) or type(result).__name__
    name = _status_name(code)
    text = _REFUSAL_TEXT.get(name)
    return f"{text} ({name})" if text else name


# Refusals that are not the server's answer: tried again after _RETRY_TRANSIENT_S
_NO_ANSWER = "no answer from the server in time"
_CONNECTION_LOST = "connection lost while subscribing"
_SUB_REPLACED = "subscription replaced while adding (BadSubscriptionIdInvalid)"
_TRANSIENT_REFUSALS = (_NO_ANSWER, _CONNECTION_LOST, _SUB_REPLACED)
_RETRY_TRANSIENT_S = 10.0

# Seconds between the log lines that say how fast the server sends changes
_STATS_INTERVAL_S = 30.0


def _stop_client_tasks(client: Any) -> None:
    """Make sure nothing of a closed client keeps running. A slow PLC can take longer
    than _CLOSE_TIMEOUT to close the session, and the cut-off close left asyncua's
    publish loop asking a closed connection every second (December 21, 2026)."""
    for name in ("_supervisor_task", "_stale_watchdog_task", "_renew_channel_task"):
        task = getattr(client, name, None)
        if task is not None and not task.done():
            task.cancel()
    uaclient = getattr(client, "uaclient", None)
    for session in list(getattr(uaclient, "_sessions", {}).values()):
        task = getattr(session, "_publish_task", None)
        if task is not None and not task.done():
            task.cancel()
    try:
        client.disconnect_socket()
    except Exception:
        pass


class _PublishStats:
    """Counts what the server's publish responses carry, for a periodic log line
    that shows whether changes arrive every publishing interval or seconds apart,
    how old the values already are when they arrive (by the server's own
    timestamps, so any difference between the two clocks is included), and whether
    the server says it has more notifications waiting than it sent."""

    _MAX_AGES = 5000

    def __init__(self) -> None:
        self.reset(time.monotonic())

    def reset(self, now: float) -> None:
        self.since = now
        self.publishes = 0
        self.with_changes = 0
        self.values = 0
        self.more_waiting = 0
        self.longest_gap = 0.0
        self.ages: list[float] = []
        self._last_change_at: float | None = None

    def note(self, result: Any) -> None:
        from datetime import datetime, timezone

        self.publishes += 1
        if getattr(result, "MoreNotifications", False):
            self.more_waiting += 1
        message = getattr(result, "NotificationMessage", None)
        count = 0
        wall = datetime.now(timezone.utc)
        for data in getattr(message, "NotificationData", None) or []:
            items = getattr(data, "MonitoredItems", None) or []
            count += len(items)
            for item in items:
                value = getattr(item, "Value", None)
                stamp = (getattr(value, "SourceTimestamp", None)
                         or getattr(value, "ServerTimestamp", None))
                if stamp is None or len(self.ages) >= self._MAX_AGES:
                    continue
                if stamp.tzinfo is None:
                    stamp = stamp.replace(tzinfo=timezone.utc)
                self.ages.append((wall - stamp).total_seconds())
        if not count:
            return
        now = time.monotonic()
        self.with_changes += 1
        self.values += count
        if self._last_change_at is not None:
            self.longest_gap = max(self.longest_gap, now - self._last_change_at)
        self._last_change_at = now

    def line(self, now: float) -> str:
        span = now - self.since
        text = (f"last {span:.0f} s: {self.publishes} publish responses, "
                f"{self.with_changes} with changes ({self.values} values), longest gap "
                f"between responses with changes {self.longest_gap:.1f} s")
        if self.more_waiting:
            text += f"; {self.more_waiting} said the server had more changes waiting"
        if self.ages:
            # The PLC's clock may be far off, so measure from the freshest value:
            # how much older than it the others were when they arrived
            ages = sorted(self.ages)
            freshest = ages[0]
            text += (f"; values arrived up to {ages[-1] - freshest:.1f} s staler than the "
                     f"freshest one (median {ages[len(ages) // 2] - freshest:.1f} s), by the "
                     f"server's timestamps")
        return text


_SUBSCRIPTION_CLASS: Any = None


def _subscription_class() -> Any:
    """asyncua's Subscription, except that a re-create after a reconnect or a stale
    subscription makes the subscription empty and lets the driver add the items back.

    asyncua re-creates every monitored item in one call. With more items than the
    server's MaxMonitoredItemsPerCall that call is refused, and asyncua then keeps
    the items listed as if they still existed. The driver adds them back in chunks.
    """
    global _SUBSCRIPTION_CLASS
    if _SUBSCRIPTION_CLASS is None:
        from asyncua.common.subscription import Subscription

        class _DriverSubscription(Subscription):
            driver: Any = None

            def is_stale(self, margin: float) -> bool:
                # Never let asyncua re-create a quiet subscription. Re-creating it
                # deletes every monitored item and adds them all again, which on a
                # slow PLC (2,102 tags, 2 s per 50 items) is minutes of work, and on
                # Ben's PLC a few quiet seconds turned into a dropped connection
                # (December 21, 2026). A quiet subscription shows its tags bad
                # (the driver's health check) and good again when it sends; a dead
                # connection is caught by asyncua's connection check and reconnect.
                return False

            async def recreate(self) -> None:
                lock = self.driver._sync_lock if self.driver is not None else None
                try:
                    if lock is None:
                        self._monitored_items.clear()
                        await super().recreate()
                    else:
                        # Wait for any add in progress, so its calls don't go to
                        # a subscription that is being replaced
                        async with lock:
                            self._monitored_items.clear()
                            try:
                                await super().recreate()
                            except BaseException:
                                # Left without a server id, asyncua would never try
                                # it again: the driver makes a new one instead
                                self.driver._abandon_subscription(self)
                                raise
                finally:
                    if self.driver is not None:
                        self.driver._sync_event.set()

        _SUBSCRIPTION_CLASS = _DriverSubscription
    return _SUBSCRIPTION_CLASS


class _Handler:
    """asyncua's handler for one subscription: passes notifications to the driver,
    saying which subscription a status change is about."""

    def __init__(self, driver: "OpcuaDriver"):
        self.driver = driver
        self.sub: Any = None

    def datachange_notification(self, node: Any, val: Any, data: Any) -> None:
        self.driver.datachange_notification(node, val, data)

    def status_change_notification(self, status: Any) -> None:
        self.driver.status_change_notification(status, self.sub)

    def event_notification(self, event: Any) -> None:
        pass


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
        self.publishing_interval_ms = _interval_setting(
            config, "publishing_interval_ms", _PUBLISHING_INTERVAL_MS)
        self.sampling_interval_ms = _interval_setting(
            config, "sampling_interval_ms", _SAMPLING_INTERVAL_MS)
        self._queue_size = max(1, int(config.get("queue_size", _QUEUE_SIZE)))
        self._alarm_queue_size = max(1, int(config.get("alarm_queue_size", _ALARM_QUEUE_SIZE)))
        # What the server granted (None until the first subscription is made)
        self.revised_publishing_interval_ms: float | None = None
        self.revised_keepalive_count: int | None = None
        # Cap on items per subscription if a server misreports its limits (0 = use the
        # server's own limit)
        self._configured_items_per_subscription = int(
            config.get("max_items_per_subscription", 0) or 0)
        # Monitored items per create/modify/delete call: this setting, or the
        # server's MaxMonitoredItemsPerCall if lower, halved if a call still fails
        self._configured_items_per_call = max(
            1, int(config.get("items_per_call", _ITEMS_PER_CALL) or _ITEMS_PER_CALL))
        self._max_items_per_call = self._configured_items_per_call
        self._items_per_call = min(_FIRST_ITEMS_PER_CALL, self._max_items_per_call)
        self._request_timeout = float(config.get("request_timeout", _REQUEST_TIMEOUT))
        self._watchdog_interval = float(config.get("watchdog_interval", _WATCHDOG_INTERVAL))
        # Usually one subscription; more only when the server says one is full
        self._subs: list[Any] = []
        self._full: set[int] = set()  # id() of subscriptions the server called full
        self._dead: set[int] = set()  # id() of subscriptions gone quiet
        self._last_publish: dict[int, float] = {}  # id(sub) -> last publish or keep-alive
        # For the periodic "how fast is the server sending" log line
        self._stats = _PublishStats()
        # Extra Publish requests kept waiting at the server (see _PUBLISH_REQUESTS)
        self._publish_tasks: list[asyncio.Task] = []
        self._recreate_task: asyncio.Task | None = None
        self._calls_made = 0
        # What the subscription update is doing, for the 30 s line and a long-run warning
        self._sync_started: float | None = None
        self._sync_doing = "idle"
        self._long_sync_warned = False
        self._publish_session: Any = None
        # Sampling interval the server granted -> number of items (from create results)
        self._revised_sampling: dict[float, int] = {}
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
        self._stop_publish_pipeline()
        if self._recreate_task is not None:
            self._recreate_task.cancel()
            self._recreate_task = None
        self._forget_subscription()
        client, self._client = self._client, None
        if client is None:
            return
        try:
            await asyncio.wait_for(client.disconnect(), timeout=_CLOSE_TIMEOUT)
        except Exception as e:
            logger.debug(f"OPC UA driver {self.name}: closing old client failed ({e})")
        finally:
            _stop_client_tasks(client)

    async def connect(self):
        await self._close_client()
        try:
            from asyncua import Client

            url = _endpoint_url(self.config.get("endpoint"), self.config.get("port"))
            self._client = Client(
                url=url,
                timeout=self._request_timeout,
                watchdog_intervall=self._watchdog_interval,
            )
            self._client.connection_lost_callback = self._on_connection_lost
            # Session timeout the server should keep a session for after the client
            # goes quiet. asyncua keeps a live session alive itself, and reuses it after
            # a short drop. It used to be 30 minutes: on a PLC test, sessions left by a
            # dropped connection and failed reconnects stayed on the PLC that long and
            # used up its connections (December 21, 2026).
            self._client.session_timeout = float(
                self.config.get("session_timeout", _SESSION_TIMEOUT_MS))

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
            server_cap = self.server_limits.get("MaxMonitoredItemsPerCall")
            self._max_items_per_call = min(
                self._configured_items_per_call, server_cap or self._configured_items_per_call)
            self._items_per_call = min(_FIRST_ITEMS_PER_CALL, self._max_items_per_call)
            # Subscribe to every address now, so values flow before connect returns
            await self._sync()
            self._sync_task = asyncio.create_task(self._sync_loop())
            self._health_task = asyncio.create_task(self._health_loop())
        except Exception as e:
            self.connected = False
            await self._close_client()
            raise ConnectionError(self._connect_failure(e)) from e

    def _connect_failure(self, error: Exception) -> str:
        """Why connecting failed, naming the host and port that were tried."""
        from urllib.parse import urlsplit

        detail = str(error) or type(error).__name__
        if isinstance(error, (asyncio.TimeoutError, TimeoutError)) and not str(error):
            detail = "no answer before the connect timeout"
        try:
            parts = urlsplit(_endpoint_url(self.config.get("endpoint"), self.config.get("port")))
            where = f"{parts.hostname} port {parts.port}"
        except ValueError:
            where = repr(self.config.get("endpoint"))
        return f"could not connect to {where}: {detail}"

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
        self._dead.clear()
        self._full.clear()  # the server may have room again
        now = time.monotonic()
        for sub in self._subs:
            self._last_publish[id(sub)] = now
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
        addresses that are not monitored or whose last status was bad.

        Addresses the tag engine never listed get monitored from now on."""
        unseen = [a for a in addresses if a not in self._addresses]
        if unseen:
            for addr in unseen:
                self._addresses[addr] = {"deadband": None, "alarm": False}
            self._sync_event.set()
        result: dict[str, Any] = {}
        for addr in addresses:
            latest = self._latest.get(addr)
            result[addr] = latest[0] if latest and latest[1] != "bad" else None
        return result

    async def read_tags_direct(self, addresses: list[str]) -> dict[str, Any]:
        """Read tags from the PLC now, in as few Read requests as the server allows.

        For the places that need the PLC's value at that moment, once per button
        press: job download guards and Capture from Machine. None for any tag that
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
        self._subs.clear()
        self._revised_sampling.clear()
        self._stats.reset(time.monotonic())
        self._last_publish.clear()
        self._dead.clear()
        self._full.clear()
        self._items.clear()
        self._by_handle.clear()
        self._latest.clear()
        self.refused.clear()
        self._warned_refused.clear()
        self.subscription_error = None
        self.revised_publishing_interval_ms = None
        self.revised_keepalive_count = None

    def _watch_revised_sampling(self, session: Any) -> None:
        """Note the sampling interval the server grants each new item. asyncua's
        Subscription drops it, and a server that samples slower than asked is a
        direct cause of slow updates."""
        if getattr(session, "_hmi_watches_sampling", False):
            return
        original = session.create_monitored_items

        async def create_monitored_items(params: Any) -> Any:
            results = await original(params)
            for result in results or []:
                if result.StatusCode.is_good():
                    ms = float(result.RevisedSamplingInterval)
                    self._revised_sampling[ms] = self._revised_sampling.get(ms, 0) + 1
            return results

        session.create_monitored_items = create_monitored_items
        session._hmi_watches_sampling = True

    def _log_revised_sampling(self) -> None:
        slower = {ms: n for ms, n in self._revised_sampling.items()
                  if ms > self.sampling_interval_ms}
        key = tuple(sorted(slower.items()))
        if not slower or key == getattr(self, "_logged_sampling", None):
            return
        self._logged_sampling = key
        parts = ", ".join(f"{n} at {ms:g} ms" for ms, n in sorted(slower.items()))
        logger.warning(
            f"OPC UA driver {self.name}: the server samples some tags slower than the "
            f"{self.sampling_interval_ms:g} ms asked for ({parts}); those tags update no faster")

    def _start_publish_pipeline(self) -> None:
        """Keep _PUBLISH_REQUESTS Publish requests waiting at the server: asyncua's own
        loop keeps one, and these tasks the rest. Restarted for a new session."""
        wanted = max(1, int(self.config.get("publish_requests", _PUBLISH_REQUESTS))) - 1
        if not wanted or not self._client or not self._subs:
            return
        session = self._client.uaclient.session
        if session is not self._publish_session:
            self._stop_publish_pipeline()
            self._publish_session = session
        self._publish_tasks = [t for t in self._publish_tasks if not t.done()]
        while len(self._publish_tasks) < wanted:
            self._publish_tasks.append(asyncio.create_task(self._extra_publish_loop(session)))

    def _stop_publish_pipeline(self) -> None:
        for task in self._publish_tasks:
            task.cancel()
        self._publish_tasks = []
        self._publish_session = None

    async def _extra_publish_loop(self, session: Any) -> None:
        """One more Publish request kept at the server, answered like asyncua's own
        loop does: hand the result to its subscription, acknowledge it next time.
        Ends when the session or connection goes; the next sync starts it again."""
        from asyncua import ua

        acks: list = []
        while True:
            try:
                response = await session.publish(acks)
                acks = []
            except asyncio.CancelledError:
                raise
            except Exception as e:
                code = getattr(e, "code", None)
                if code == ua.StatusCodes.BadTooManyPublishRequests:
                    logger.info(f"OPC UA driver {self.name}: the server takes fewer waiting "
                                f"publish requests; using fewer")
                    return
                if (code == ua.StatusCodes.BadNoSubscription or not self.connected
                        or self._client is None or self._client.uaclient.session is not session):
                    return
                acks = []
                await asyncio.sleep(1.0)
                continue
            params = response.Parameters
            if not params.SubscriptionId:
                return
            callback = session._subscription_callbacks.get(params.SubscriptionId)
            if callback is not None:
                try:
                    result = callback(params)
                    if asyncio.iscoroutine(result):
                        await result
                except Exception:
                    logger.exception(f"OPC UA driver {self.name}: handling a publish response failed")
            if params.NotificationMessage.NotificationData:
                acks.append(ua.SubscriptionAcknowledgement(
                    SubscriptionId=params.SubscriptionId,
                    SequenceNumber=params.NotificationMessage.SequenceNumber,
                ))

    async def _recreate_quiet(self, sub: Any) -> None:
        try:
            logger.warning(f"OPC UA driver {self.name}: a subscription has sent nothing for "
                           f"{_RECREATE_AFTER_S:g} s; making it again")
            await sub.recreate()
        except Exception as e:
            logger.warning(f"OPC UA driver {self.name}: making the subscription again failed ({e})")
        finally:
            self._last_publish[id(sub)] = time.monotonic()
            self._recreate_task = None

    def _abandon_subscription(self, sub: Any) -> None:
        """Stop using a subscription that could not be re-created. Its tags are added
        again, on a new subscription, by the next sync (the caller sets the event)."""
        if sub in self._subs:
            self._subs.remove(sub)
        if self._client is not None and sub in self._client._subscriptions:
            self._client._subscriptions.remove(sub)
        self._last_publish.pop(id(sub), None)
        self._dead.discard(id(sub))
        self._full.discard(id(sub))
        for item in [i for i in self._items.values() if i.sub is sub]:
            self._drop_item(item)
        logger.warning(f"OPC UA driver {self.name}: could not re-create a subscription; "
                       f"making a new one")

    async def _on_connection_lost(self, exc: Exception) -> None:
        """Say why asyncua decided the connection was lost (called before it reconnects)."""
        if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
            why = (f"the server did not answer the connection check within "
                   f"{self._watchdog_interval:g} s")
        elif isinstance(exc, ConnectionError):
            why = "the connection was closed by the server or the network"
        else:
            why = repr(exc)
        logger.warning(f"OPC UA driver {self.name}: connection lost because {why}")

    def _wanted(self, options: dict) -> tuple[float | None, int]:
        """Deadband and queue size an address should have."""
        deadband = options.get("deadband")
        deadband = float(deadband) if deadband else None
        queue = self._alarm_queue_size if options.get("alarm") else self._queue_size
        return deadband, queue

    def _max_items_per_subscription(self) -> int | None:
        """The setting if given, else what the server reports; the smaller of the two
        when both are known. None means no cap is known."""
        caps = [c for c in (self._configured_items_per_subscription,
                            self.server_limits.get("MaxMonitoredItemsPerSubscription")) if c]
        return min(caps) if caps else None

    def _max_subscriptions(self) -> int | None:
        caps = [c for c in (self.server_limits.get("MaxSubscriptionsPerSession"),
                            self.server_limits.get("MaxSubscriptions")) if c]
        return min(caps) if caps else None

    async def _sync_loop(self) -> None:
        """Bring the monitored items in line with the tag list whenever it changes,
        after a reconnect, and when refused tags should be tried again."""
        try:
            while True:
                # Tags refused for lack of an answer, not by the server, get another
                # try after a pause, so a busy PLC isn't left with bad tags.
                transient = any(r in _TRANSIENT_REFUSALS for r in self.refused.values())
                try:
                    await asyncio.wait_for(
                        self._sync_event.wait(), _RETRY_TRANSIENT_S if transient else None)
                except asyncio.TimeoutError:
                    pass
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
            self._sync_started = time.monotonic()
            self._long_sync_warned = False
            self._sync_doing = "starting"
            try:
                await self._sync_locked()
            finally:
                self._sync_started = None
                self._sync_doing = "idle"

    async def _sync_locked(self) -> None:
        if not self._client or not self.connected:
            return  # runs again on reconnect
        self._sync_event.clear()
        if not self._subs:
            try:
                await self._create_subscription()
            except Exception as e:
                self.subscription_error = (
                    f"Server refused subscriptions: {_refusal_reason(e)}")
                logger.error(f"OPC UA driver {self.name}: {self.subscription_error}; "
                             f"its tags show bad until it accepts them")
                self._emit_values([(a, None, "bad") for a in self._addresses])
                return
        if any(sub.subscription_id is None for sub in self._subs):
            return  # being re-created; runs again when that is done
        self.subscription_error = None
        await self._sync_items()
        self._log_refused()
        self._log_revised_sampling()
        self._start_publish_pipeline()
        # A busy PLC may not have published while items were added: start the
        # quiet-subscription checks over rather than count that time
        now = time.monotonic()
        for sub in self._subs:
            self._last_publish[id(sub)] = now
            if sub.last_publish_at is not None:
                sub.last_publish_at = now

    async def _create_subscription(self) -> Any:
        """Make a subscription and return it; raises if the server refuses.

        Built here rather than with Client.create_subscription, which would replace our
        10-interval keep-alive with one based on the 30-minute session timeout whenever
        the server revises the publishing interval, and then a dead subscription would
        go unnoticed for many minutes."""
        from asyncua import ua

        params = ua.CreateSubscriptionParameters()
        params.RequestedPublishingInterval = self.publishing_interval_ms
        params.RequestedLifetimeCount = _LIFETIME_COUNT
        params.RequestedMaxKeepAliveCount = _KEEPALIVE_COUNT
        params.MaxNotificationsPerPublish = _MAX_NOTIFICATIONS_PER_PUBLISH
        params.PublishingEnabled = True
        params.Priority = 0
        handler = _Handler(self)
        self._watch_revised_sampling(self._client.uaclient.session)
        sub = _subscription_class()(self._client.uaclient.session, params, handler)
        sub.driver = self
        handler.sub = sub
        # Note every publish, keep-alives included, for the dead-subscription check.
        # asyncua looks the callback up on the instance, also when it restores or
        # re-creates the subscription after a reconnect.
        original = sub.publish_callback

        async def publish_callback(result: Any) -> None:
            self._note_publish(sub)
            self._stats.note(result)
            await original(result)

        sub.publish_callback = publish_callback
        result = await sub.init()
        # Have asyncua restore it after a reconnect and watch it for going stale
        self._client._subscriptions.append(sub)
        # Keep what the server granted, so asyncua's stale check and any re-create use it
        params.RequestedPublishingInterval = result.RevisedPublishingInterval
        params.RequestedMaxKeepAliveCount = result.RevisedMaxKeepAliveCount
        params.RequestedLifetimeCount = result.RevisedLifetimeCount
        self._subs.append(sub)
        self._last_publish[id(sub)] = time.monotonic()
        if len(self._subs) == 1:
            self.revised_publishing_interval_ms = float(result.RevisedPublishingInterval)
            self.revised_keepalive_count = int(result.RevisedMaxKeepAliveCount)
            revised = ""
            if self.revised_publishing_interval_ms != self.publishing_interval_ms:
                revised = f" (asked for {self.publishing_interval_ms:g} ms)"
            logger.info(
                f"OPC UA driver {self.name}: subscription made, publishing every "
                f"{self.revised_publishing_interval_ms:g} ms{revised}, "
                f"keep-alive every {self.revised_keepalive_count} intervals"
            )
        else:
            logger.info(f"OPC UA driver {self.name}: subscription {len(self._subs)} made "
                        f"(the server would not take more items on the others)")
        return sub

    async def _remove_subscription(self, sub: Any) -> None:
        if sub in self._subs:
            self._subs.remove(sub)
        if self._client and sub in self._client._subscriptions:
            self._client._subscriptions.remove(sub)
        self._last_publish.pop(id(sub), None)
        self._dead.discard(id(sub))
        self._full.discard(id(sub))
        try:
            await sub.delete()
        except Exception as e:
            logger.debug(f"OPC UA driver {self.name}: deleting a subscription failed ({e})")

    async def _sync_items(self) -> None:
        # asyncua drops items it could not re-create after a reconnect: add them again
        for item in list(self._items.values()):
            if item.sub not in self._subs or item.client_handle not in item.sub._monitored_items:
                self._drop_item(item)
        wanted = self._addresses
        remove = [item for addr, item in self._items.items() if addr not in wanted]
        if remove:
            self._sync_doing = f"removing {len(remove)} tags"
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
            self._sync_doing = f"changing {len(modify)} tags"
            await self._modify_items(modify)
        if add:
            started = time.monotonic()
            calls_before = self._calls_made
            logger.info(f"OPC UA driver {self.name}: subscribing {len(add)} tags, "
                        f"{self._items_per_call} per call to start")
            self._sync_doing = f"adding {len(add)} tags"
            await self._create_items(add)
            took = time.monotonic() - started
            done = sum(1 for addr, _, _ in add if addr in self._items)
            logger.info(f"OPC UA driver {self.name}: subscribed {done} of {len(add)} tags in "
                        f"{took:.1f} s over {self._calls_made - calls_before} calls "
                        f"({self._items_per_call} per call now)")

    async def _in_chunks(self, items: list, call: Any) -> list:
        """Run call(chunk) over items in chunks sized to how fast the server answers:
        doubling (up to the cap) after a quick call, halving after a slow one, a
        refused one (too many operations) or one with no answer. Returns the results
        in order; each item of a chunk whose call failed otherwise gets the
        exception, and after a lost connection every remaining item does."""
        results: list = []
        i = 0
        while i < len(items):
            size = self._items_per_call
            chunk = items[i:i + size]
            if i:
                # Leave the server a moment between calls to answer the Publish
                # requests waiting there, so tags already added update on screen
                # while a slow PLC works through the rest
                await asyncio.sleep(_BETWEEN_CALLS_S)
            started = time.monotonic()
            self._calls_made += 1
            self._sync_doing = (self._sync_doing.split(",")[0]
                                + f", call {self._calls_made} at item {i + 1} of {len(items)}")
            try:
                out = await call(chunk)
            except Exception as e:
                too_large = _is_batch_too_large(e)
                timed_out = isinstance(e, (asyncio.TimeoutError, TimeoutError))
                if (too_large or timed_out) and len(chunk) > 1:
                    self._items_per_call = max(1, len(chunk) // 2)
                    # Never grow back to a size the server refused or couldn't answer
                    self._max_items_per_call = (len(chunk) - 1) if too_large else self._items_per_call
                    why = _status_name(e.code) if too_large else _NO_ANSWER
                    logger.warning(
                        f"OPC UA driver {self.name}: {len(chunk)} monitored items in one "
                        f"call failed ({why}); sending {self._items_per_call} per call"
                    )
                    if timed_out:
                        # Give the server time to finish the call the client gave up on
                        await asyncio.sleep(self._request_timeout)
                    continue
                if isinstance(e, ConnectionError):
                    results.extend([e] * (len(items) - i))
                    break
                out = [e] * len(chunk)
            else:
                took = time.monotonic() - started
                if took > _SLOW_CALL_S and len(chunk) > 1:
                    self._items_per_call = max(1, len(chunk) // 2)
                    self._max_items_per_call = self._items_per_call
                    logger.warning(
                        f"OPC UA driver {self.name}: the server took {took:.1f} s for "
                        f"{len(chunk)} monitored items; sending {self._items_per_call} per call"
                    )
                elif took < _FAST_CALL_S and len(chunk) == size:
                    self._items_per_call = min(self._max_items_per_call, size * 2)
            results.extend(out if out is not None else [None] * len(chunk))
            i += len(chunk)
        return results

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

    def _room(self, sub: Any) -> int | None:
        """How many more items this subscription may take, None if no cap is known."""
        cap = self._max_items_per_subscription()
        if cap is None:
            return None
        return max(0, cap - len(sub._monitored_items))

    def _sub_with_room(self) -> Any:
        for sub in self._subs:
            if id(sub) not in self._full and self._room(sub) != 0:
                return sub
        return None

    async def _new_subscription(self) -> tuple[Any, str | None]:
        """Another subscription for items the others can't take: (sub, None), or
        (None, why) when the server won't allow one."""
        limit = self._max_subscriptions()
        if limit is not None and len(self._subs) >= limit:
            return None, (f"server monitored-item limit; no more subscriptions "
                          f"(MaxSubscriptions {limit})")
        try:
            return await self._create_subscription(), None
        except Exception as e:
            return None, f"server monitored-item limit; no more subscriptions ({_refusal_reason(e)})"

    def _limit_reason(self) -> str:
        """Why the server's monitored-item limit refused an item, with any limits it reported."""
        known = [f"{name} {self.server_limits[name]}"
                 for name in ("MaxMonitoredItemsPerSubscription", "MaxMonitoredItems")
                 if self.server_limits.get(name)]
        if self._configured_items_per_subscription:
            known.append(f"max_items_per_subscription {self._configured_items_per_subscription}")
        return "server monitored-item limit (BadTooManyMonitoredItems" + \
            "".join(f"; {k}" for k in known) + ")"

    async def _create_items(self, wanted: list[tuple[str, float | None, int]]) -> None:
        """Add monitored items, on the existing subscriptions while they have room and
        on new ones when the server says a subscription is full. An item whose deadband
        filter the server refuses is added again without one; any other refusal shows
        that tag bad."""
        from asyncua import ua

        queue: list[tuple[_Item, Any]] = []
        for addr, deadband, queue_size in wanted:
            try:
                node_id = ua.NodeId.from_string(self._resolve_address(addr))
            except Exception as e:
                self._refuse(addr, f"not a valid OPC UA node id ({e})")
                continue
            item = _Item(addr, self._next_handle, deadband, queue_size, None)
            self._next_handle += 1
            # Known before it is made: its first value can arrive while later
            # chunks are still being created
            self._by_handle[item.client_handle] = item
            queue.append((item, self._request(node_id, item.client_handle, deadband, queue_size)))
        while queue:
            sub = self._sub_with_room()
            fresh = False
            if sub is None:
                sub, why = await self._new_subscription()
                if sub is None:
                    for item, _ in queue:
                        self._reject(item, why)
                    return
                fresh = True
            room = self._room(sub)
            batch = queue if room is None else queue[:room]
            queue = queue[len(batch):]
            results = await self._in_chunks(
                [req for _, req in batch], sub.create_monitored_items)
            full: list[tuple[_Item, Any]] = []
            unfiltered: list[_Item] = []
            for (item, req), result in zip(batch, results):
                if isinstance(result, int):
                    self._accept(item, sub, result)
                elif _code(result) == ua.StatusCodes.BadTooManyMonitoredItems:
                    full.append((item, req))
                elif req.RequestedParameters.Filter is not None and _filter_refused(result):
                    unfiltered.append(item)
                else:
                    self._reject(item, _refusal_reason(result))
            if unfiltered:
                logger.info(
                    f"OPC UA driver {self.name}: server refused a deadband filter on "
                    f"{len(unfiltered)} tag(s); monitoring them without one (the HMI "
                    f"still applies the deadband)"
                )
                await self._create_unfiltered(sub, unfiltered)
            if full:
                self._full.add(id(sub))
                if fresh and len(full) == len(batch):
                    # A new, empty subscription took nothing: the server's total limit
                    for item, _ in full + queue:
                        self._reject(item, self._limit_reason())
                    await self._remove_subscription(sub)
                    return
                queue = full + queue

    async def _create_unfiltered(self, sub: Any, items: list[_Item]) -> None:
        from asyncua import ua

        requests = []
        for item in items:
            item.filtered = False
            requests.append(self._request(
                ua.NodeId.from_string(self._resolve_address(item.address)),
                item.client_handle, None, item.queue_size))
        results = await self._in_chunks(requests, sub.create_monitored_items)
        for item, result in zip(items, results):
            if isinstance(result, int):
                self._accept(item, sub, result)
            elif _code(result) == ua.StatusCodes.BadTooManyMonitoredItems:
                self._reject(item, self._limit_reason())
            else:
                self._reject(item, _refusal_reason(result))

    def _accept(self, item: _Item, sub: Any, server_handle: int) -> None:
        item.sub = sub
        item.server_handle = server_handle
        self._items[item.address] = item
        self._by_handle[item.client_handle] = item
        if self.refused.pop(item.address, None) is not None:
            self._warned_refused.discard(item.address)

    def _reject(self, item: _Item, reason: str) -> None:
        self._by_handle.pop(item.client_handle, None)
        self._refuse(item.address, reason)

    def _refuse(self, address: str, reason: str) -> None:
        """The server won't monitor this address: show the tag bad. The warning comes
        once per sync, for all refused tags together (_log_refused)."""
        self.refused[address] = reason
        self._latest.pop(address, None)
        self._emit_values([(address, None, "bad")])

    def _log_refused(self) -> None:
        """One warning naming how many tags were refused and why, when that changed."""
        new = set(self.refused) - self._warned_refused
        if not new:
            return
        self._warned_refused |= new
        by_reason: dict[str, list[str]] = {}
        for addr, reason in self.refused.items():
            by_reason.setdefault(reason, []).append(addr)
        parts = []
        for reason, addrs in by_reason.items():
            examples = ", ".join(repr(a) for a in addrs[:3])
            more = f" and {len(addrs) - 3} more" if len(addrs) > 3 else ""
            parts.append(f"{len(addrs)} {reason}: {examples}{more}")
        logger.warning(
            f"OPC UA driver {self.name}: subscribed {len(self._items)} tags, "
            f"{len(self.refused)} refused ({'; '.join(parts)}). Refused tags show bad "
            f"and are tried again on reconnect and when the tag list changes"
        )

    def _drop_item(self, item: _Item) -> None:
        self._items.pop(item.address, None)
        self._by_handle.pop(item.client_handle, None)
        self._latest.pop(item.address, None)

    async def _delete_items(self, items: list[_Item]) -> None:
        for item in items:
            self._drop_item(item)
        by_sub: dict[int, tuple[Any, list[_Item]]] = {}
        for item in items:
            by_sub.setdefault(id(item.sub), (item.sub, []))[1].append(item)
        for sub, sub_items in by_sub.values():
            handles = [i.server_handle for i in sub_items if i.server_handle is not None]
            results = await self._in_chunks(handles, sub.unsubscribe)
            failed = [r for r in results if isinstance(r, Exception)]
            if failed:
                logger.debug(f"OPC UA driver {self.name}: deleting monitored items "
                             f"failed ({failed[0]})")
            # Forget them locally even if the server call failed, so a re-create
            # after a reconnect doesn't bring them back
            for item in sub_items:
                sub._monitored_items.pop(item.client_handle, None)
            self._full.discard(id(sub))

    async def _modify_items(self, changes: list[tuple[_Item, float | None, int]]) -> None:
        """Change deadband and queue size in place (ModifyMonitoredItems), keeping the
        item and its latest value."""
        by_sub: dict[int, tuple[Any, list]] = {}
        for change in changes:
            by_sub.setdefault(id(change[0].sub), (change[0].sub, []))[1].append(change)
        for sub, sub_changes in by_sub.values():
            await self._in_chunks(sub_changes, lambda chunk, s=sub: self._modify_on(s, chunk))

    async def _modify_on(self, sub: Any, changes: list[tuple[_Item, float | None, int]]) -> list:
        from asyncua import ua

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
            if _is_batch_too_large(e):
                raise  # _in_chunks sends smaller calls
            logger.warning(f"OPC UA driver {self.name}: changing monitored items failed ({e})")
            return [e] * len(changes)
        unfiltered = []
        for (item, deadband, queue), req, result in zip(changes, params.ItemsToModify, results):
            status = result.StatusCode
            if not status.is_good() and deadband is not None and _filter_refused(status):
                unfiltered.append((item, queue, deadband))
                continue
            if not status.is_good():
                logger.warning(f"OPC UA driver {self.name}: could not change "
                               f"{item.address!r} ({_status_name(status)})")
                continue
            self._record_settings(item, deadband, queue, req.RequestedParameters.Filter)
        if unfiltered:
            # Server won't take a filter on these: same change without one
            await self._modify_on(sub, [(item, None, queue) for item, queue, _ in unfiltered])
            for item, _, deadband in unfiltered:
                item.deadband = deadband
                item.filtered = False
        return results

    def _record_settings(self, item: _Item, deadband: float | None, queue: int,
                         mfilter: Any) -> None:
        item.deadband = deadband
        item.queue_size = queue
        item.filtered = mfilter is not None
        data = item.sub._monitored_items.get(item.client_handle)
        if data is not None:  # what asyncua uses if it re-creates the item
            data.mfilter = mfilter
            data.queuesize = queue
            data.sampling_interval = self.sampling_interval_ms

    # Subscription handler, called by asyncua (through _Handler) for each notification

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

    def status_change_notification(self, status: Any, sub: Any = None) -> None:
        """The server (or asyncua, when the connection is lost) says a subscription
        has a problem: show its tags bad until values arrive again."""
        code = getattr(status, "Status", None)
        if code is not None and code.is_good():
            return
        logger.warning(f"OPC UA driver {self.name}: subscription status "
                       f"{_status_name(code)}; its tags show bad")
        self._mark_dead(sub)

    # Dead-subscription check

    def _note_publish(self, sub: Any) -> None:
        key = id(sub)
        self._last_publish[key] = time.monotonic()
        if key in self._dead and self.connected:
            self._dead.discard(key)
            logger.info(f"OPC UA driver {self.name}: subscription is sending again")
            self._emit_latest(sub)

    def _dead_after(self) -> float:
        interval = (self.revised_publishing_interval_ms or self.publishing_interval_ms) / 1000.0
        keepalive = self.revised_keepalive_count or _KEEPALIVE_COUNT
        return max(interval * keepalive * _DEAD_SUBSCRIPTION_MARGIN, _MIN_DEAD_AFTER_S)

    async def _health_loop(self) -> None:
        """Show a subscription's tags bad when it goes quiet while the connection still
        looks up, so a value is never shown good after it stopped updating. Never ends
        on an error: a check that fails is logged and the next one runs."""
        try:
            while True:
                await asyncio.sleep(_HEALTH_CHECK_INTERVAL_S)
                try:
                    self._health_check()
                except Exception:
                    logger.exception(f"OPC UA driver {self.name}: health check failed")
        except asyncio.CancelledError:
            pass

    def _health_check(self) -> None:
        now = time.monotonic()
        syncing = self._sync_lock.locked()
        if self._addresses and now - self._stats.since >= _STATS_INTERVAL_S:
            logger.info(f"OPC UA driver {self.name}: {self._stats.line(now)}"
                        f"{self._state_note(now, syncing)}")
            self._stats.reset(now)
        if syncing and self._sync_started is not None:
            running = now - self._sync_started
            if running >= _LONG_SYNC_S and not self._long_sync_warned:
                self._long_sync_warned = True
                logger.warning(f"OPC UA driver {self.name}: updating subscriptions has run "
                               f"for {running:.0f} s ({self._sync_doing}); values may not "
                               f"update until it finishes")
        if not self.connected or syncing:
            return  # adding items: a busy PLC may publish late
        for sub in list(self._subs):
            key = id(sub)
            silent = now - self._last_publish.get(key, now)
            if (key in self._dead and silent >= _RECREATE_AFTER_S
                    and self._recreate_task is None):
                # Quiet for a minute on a connection that still answers: the
                # server may have dropped the subscription. Make it again
                # (asyncua itself never does, see is_stale).
                self._recreate_task = asyncio.create_task(self._recreate_quiet(sub))
            if key in self._dead:
                continue
            if silent >= self._dead_after():
                logger.warning(
                    f"OPC UA driver {self.name}: nothing from a subscription for "
                    f"{silent:.1f} s; its tags show bad until it sends again"
                )
                self._mark_dead(sub)

    def _state_note(self, now: float, syncing: bool) -> str:
        """What the 30 s line should add about why values may not be arriving."""
        notes = []
        if not self.connected:
            notes.append("not connected")
        if syncing:
            started = self._sync_started
            took = f" for {now - started:.0f} s" if started is not None else ""
            notes.append(f"updating subscriptions{took} ({self._sync_doing})")
        if not self._subs:
            notes.append("no subscription")
        if self._dead:
            notes.append(f"{len(self._dead)} subscription(s) silent")
        if self.refused:
            notes.append(f"{len(self.refused)} tags refused")
        notes.append(f"{len(self._items)} tags subscribed")
        return "; " + "; ".join(notes)

    def _mark_dead(self, sub: Any = None) -> None:
        """Show the tags of one subscription (all of them when sub is None) bad."""
        subs = [sub] if sub is not None else list(self._subs)
        self._dead.update(id(s) for s in subs)
        self._emit_values([(addr, None, "bad") for addr, item in self._items.items()
                           if sub is None or item.sub is sub])

    def _emit_latest(self, sub: Any = None) -> None:
        """Send the latest value of every monitored tag again (after the connection or
        a subscription came back, so tags that didn't change go good again)."""
        self._emit_values([
            (addr, value, quality)
            for addr, (value, quality) in self._latest.items()
            if addr in self._items and (sub is None or self._items[addr].sub is sub)
        ])

    @property
    def subscription_status(self) -> dict:
        """Counts and settings for the data source status line."""
        reasons: dict[str, int] = {}
        for reason in self.refused.values():
            reasons[reason] = reasons.get(reason, 0) + 1
        return {
            "subscribed": len(self._items),
            "refused": len(self.refused),
            "refused_reasons": reasons,
            # A few refused addresses, so the settings page can say which tags to fix.
            "refused_addresses": sorted(self.refused)[:_REFUSED_SHOWN],
            "subscriptions": len(self._subs),
            "error": self.subscription_error,
            "publishing_interval_ms": self.publishing_interval_ms,
            "sampling_interval_ms": self.sampling_interval_ms,
            "revised_publishing_interval_ms": self.revised_publishing_interval_ms,
            # The sampling interval the server granted to most items (None until known)
            "revised_sampling_interval_ms": (
                max(self._revised_sampling, key=self._revised_sampling.get)
                if self._revised_sampling else None),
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
        """Every variable in the tree below Objects, up to 10 levels deep.

        Walks the tree one level at a time with batched Browse and Read requests, so
        a large PLC gets a few dozen requests instead of thousands at once (a CODESYS
        PLC dropped the connection while answering a request per node)."""
        if not self._client:
            return []
        tags: list[dict] = []
        frontier = [self._client.get_objects_node().nodeid]
        seen: set[str] = set()
        for _depth in range(10):
            if not frontier:
                break
            children = await self._browse_children(frontier)
            variables = []
            next_frontier = []
            for refs in children:
                for ref in refs:
                    key = ref.NodeId.to_string()
                    if key in seen:
                        continue
                    seen.add(key)
                    if ref.NodeClass == _NODE_CLASS_VARIABLE:
                        variables.append(ref)
                    elif ref.NodeClass == _NODE_CLASS_OBJECT:
                        next_frontier.append(ref.NodeId)
            tags.extend(await self._variable_infos(variables))
            frontier = next_frontier
        # Add relative_address for tags with a detected prefix
        if self._address_prefix:
            for tag in tags:
                node_id = tag.get("node_id", "")
                if node_id.startswith(self._address_prefix):
                    tag["relative_address"] = node_id[len(self._address_prefix):]
        return tags

    async def _browse_children(self, parent_ids: list) -> list[list]:
        """Child objects and variables of each parent (ReferenceDescriptions, which
        carry the display name and node class), browsing up to one read batch of
        parents per request."""
        from asyncua import ua

        out: list[list] = []
        size = max(1, self._read_batch_size)
        for i in range(0, len(parent_ids), size):
            chunk = parent_ids[i:i + size]
            params = ua.BrowseParameters()
            params.View = ua.ViewDescription()
            params.RequestedMaxReferencesPerNode = 0
            params.NodesToBrowse = []
            for nid in chunk:
                desc = ua.BrowseDescription()
                desc.NodeId = nid
                desc.BrowseDirection = ua.BrowseDirection.Forward
                desc.ReferenceTypeId = ua.NodeId(ua.ObjectIds.HierarchicalReferences)
                desc.IncludeSubtypes = True
                desc.NodeClassMask = _NODE_CLASS_OBJECT | _NODE_CLASS_VARIABLE
                desc.ResultMask = ua.BrowseResultMask.All
                params.NodesToBrowse.append(desc)
            try:
                results = await self._client.uaclient.browse(params)
            except Exception as e:
                logger.debug(f"OPC UA driver {self.name}: browse failed ({e})")
                out.extend([] for _ in chunk)
                continue
            for result in results:
                refs = list(result.References or [])
                cont = result.ContinuationPoint
                while cont:
                    nxt = ua.BrowseNextParameters()
                    nxt.ContinuationPoints = [cont]
                    try:
                        more = (await self._client.uaclient.browse_next(nxt))[0]
                    except Exception:
                        break
                    refs.extend(more.References or [])
                    cont = more.ContinuationPoint
                out.append(refs if result.StatusCode.is_good() else [])
        return out

    async def _variable_infos(self, refs: list) -> list[dict]:
        """node_id, name and data type name for browsed variables, reading the data
        types in batches and resolving each distinct type once."""
        from asyncua import ua
        from asyncua.common import ua_utils

        if not refs:
            return []
        type_ids: list = []
        size = max(1, self._read_batch_size)
        for i in range(0, len(refs), size):
            chunk = [ref.NodeId for ref in refs[i:i + size]]
            try:
                values = await self._client.uaclient.read_attributes(chunk, ua.AttributeIds.DataType)
                type_ids.extend(v.Value.Value if v.Value is not None else None for v in values)
            except Exception as e:
                logger.debug(f"OPC UA driver {self.name}: reading data types failed ({e})")
                type_ids.extend([None] * len(chunk))
        names: dict[str, str] = {}
        infos = []
        for ref, type_id in zip(refs, type_ids):
            if type_id is None:
                continue
            key = type_id.to_string()
            if key not in names:
                builtin = (type_id.NamespaceIndex == 0 and isinstance(type_id.Identifier, int)
                           and type_id.Identifier in ua.VariantType._value2member_map_)
                if builtin:
                    names[key] = _variant_type_name(ua.VariantType(type_id.Identifier))
                else:
                    try:
                        vt = await ua_utils.data_type_to_variant_type(self._client.get_node(type_id))
                        names[key] = _variant_type_name(vt)
                    except Exception:
                        names[key] = "Unknown"
            infos.append({
                "node_id": ref.NodeId.to_string(),
                "name": ref.DisplayName.Text if ref.DisplayName else ref.BrowseName.Name,
                "data_type": names[key],
            })
        return infos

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
            parent = self._client.get_node(parent_node_id).nodeid
        else:
            parent = self._client.get_objects_node().nodeid

        # One Browse for the level, one batched Read for the variables' data types and
        # one batched Browse to see which folders have children: a handful of
        # requests however many nodes the level holds.
        refs = (await self._browse_children([parent]))[0]
        variables = [r for r in refs if r.NodeClass == _NODE_CLASS_VARIABLE]
        objects = [r for r in refs if r.NodeClass == _NODE_CLASS_OBJECT]

        result: list[dict] = []
        for info in await self._variable_infos(variables):
            info["node_class"] = "variable"
            if self._address_prefix:
                nid = info.get("node_id", "")
                if nid.startswith(self._address_prefix):
                    info["relative_address"] = nid[len(self._address_prefix):]
            result.append(info)

        if objects:
            grandchildren = await self._browse_children([o.NodeId for o in objects])
            for obj, below in zip(objects, grandchildren):
                result.append({
                    "node_id": obj.NodeId.to_string(),
                    "name": obj.DisplayName.Text if obj.DisplayName else obj.BrowseName.Name,
                    "node_class": "object",
                    "has_children": len(below) > 0,
                })

        # Sort: objects first (folders), then variables (leaves), alphabetical
        result.sort(key=lambda x: (0 if x.get("node_class") == "object" else 1, x.get("name", "").lower()))

        # Cache result
        self._browse_cache[cache_key] = (time.monotonic(), result)
        return result

    def clear_browse_cache(self):
        """Clear the browse cache."""
        self._browse_cache.clear()
