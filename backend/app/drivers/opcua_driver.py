"""
OPC UA protocol driver using asyncua.

Supports automatic address prefix detection for CODESYS-style servers where
the node ID prefix (containing the runtime name) varies between machines but
the variable path remains the same.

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
        # it to the server's MaxNodesPerRead and read_tags() halves it if the server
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
        # Consecutive read failure counter — used to detect dead sessions
        self._consecutive_failures: int = 0
        self._max_consecutive_failures: int = int(config.get("max_consecutive_failures", 3))

    @property
    def address_prefix(self) -> str | None:
        return self._address_prefix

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
        task, self._state_task = self._state_task, None
        if task is not None:
            task.cancel()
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
            self._consecutive_failures = 0
            self._browse_cache.clear()
            self._variant_type_cache.clear()
            self._bad_addresses.clear()
            self._read_batch_size = self._configured_read_batch_size
            await self._read_server_limits()
            self._apply_server_read_limit()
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
            self._consecutive_failures = 0
            logger.info(f"OPC UA driver {self.name}: reconnected")
            self._on_reconnected()
        else:
            logger.warning(
                f"OPC UA driver {self.name}: connection lost ({state.name}), "
                f"reconnecting automatically; its tags show bad until it is back"
            )

    def _on_reconnected(self) -> None:
        """Hook run each time asyncua restores the connection."""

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
        result: dict[str, Any] = {}
        if not self._client or not addresses:
            return result

        # Resolve each address on its own, so one badly formed address only blanks
        # that tag instead of failing the whole poll and dropping the data source.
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

        batch_failed = False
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
                batch_failed = True
                self._warn_fallback(len(batch), e)
                values = await self._read_individually([node for _, node in batch])
            for (addr, _), val in zip(batch, values):
                result[addr] = val
            i += len(batch)

        # Track consecutive total failures to detect dead sessions
        if batch_failed and not any(v is not None for v in result.values()):
            self._consecutive_failures += 1
            if self._consecutive_failures >= self._max_consecutive_failures:
                logger.warning(
                    f"OPC UA driver {self.name}: {self._consecutive_failures} consecutive "
                    f"poll failures — marking connection as lost"
                )
                self.connected = False
                # Have asyncua's supervisor treat it as a lost connection and reconnect
                try:
                    self._client.uaclient.notify_transport_lost()
                except Exception:
                    pass
        else:
            self._consecutive_failures = 0

        return result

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
