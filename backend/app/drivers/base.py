"""
Base protocol driver interface. All protocol drivers implement this ABC.
"""

from abc import ABC, abstractmethod
from collections.abc import Callable
from typing import Any

# One live value from a driver: (address, value, quality), quality "good",
# "uncertain" or "bad". A None value with a bad quality marks the tag bad
# without changing its value.
ValueUpdate = tuple[str, Any, str]
ChangeCallback = Callable[[list[ValueUpdate]], None]
StatusCallback = Callable[[bool], None]


class ProtocolDriver(ABC):
    def __init__(self, name: str, config: dict):
        self.name = name
        self.config = config
        self.connected = False
        self._change_callback: ChangeCallback | None = None
        self._status_callback: StatusCallback | None = None
        # address -> options ({"deadband": float | None, "alarm": bool}), from set_addresses()
        self._addresses: dict[str, dict] = {}

    # ── Push path (optional) ──
    #
    # Drivers that receive values by push (OPC UA subscriptions, MQTT) report them
    # through the change callback instead of being polled. The tag engine installs
    # the callbacks and tells every driver which addresses it needs.

    @property
    def pushes_values(self) -> bool:
        """True when the driver reports values through the change callback, so the
        tag engine does not poll it with read_tags()."""
        return False

    def set_change_callback(self, callback: ChangeCallback | None) -> None:
        """Install the function that receives value changes (plain, not async)."""
        self._change_callback = callback

    def set_status_callback(self, callback: StatusCallback | None) -> None:
        """Install the function told when the connection is lost or restored."""
        self._status_callback = callback

    def set_addresses(self, addresses: dict[str, dict]) -> None:
        """The addresses the tag engine needs from this data source, with per-address
        options: "deadband" (absolute, numeric tags only, or None) and "alarm" (the
        address feeds an alarm-enabled tag). Called again whenever the tag list changes."""
        self._addresses = dict(addresses)

    def _emit_values(self, updates: list[ValueUpdate]) -> None:
        if updates and self._change_callback is not None:
            self._change_callback(updates)

    def _emit_status(self) -> None:
        if self._status_callback is not None:
            self._status_callback(self.connected)

    @property
    def recovers_itself(self) -> bool:
        """True when the driver restores a lost connection on its own.

        The DriverManager only schedules its own reconnect retries for drivers
        that don't (and, for every driver, until the first connect succeeds).
        """
        return False

    @property
    def address_prefix(self) -> str | None:
        """Return the detected address prefix, if any."""
        return None

    @abstractmethod
    async def connect(self):
        """Establish connection to the data source."""

    @abstractmethod
    async def disconnect(self):
        """Close the connection."""

    @abstractmethod
    async def read_tag(self, address: str) -> Any:
        """Read a single tag value by address."""

    @abstractmethod
    async def write_tag(self, address: str, value: Any) -> bool:
        """Write a value to a tag by address."""

    @abstractmethod
    async def read_tags(self, addresses: list[str]) -> dict[str, Any]:
        """Read multiple tag values. Returns {address: value}."""

    @abstractmethod
    async def browse(self) -> list[dict]:
        """Browse available tags/nodes. Returns list of tag metadata dicts."""

    async def browse_level(self, parent_node_id: str | None = None) -> list[dict]:
        """Browse a single level of the tag tree (lazy browsing).

        Args:
            parent_node_id: Protocol-specific parent identifier.
                           None means browse from the root.

        Returns:
            List of dicts. Each dict has at minimum: node_id, name, node_class
            ("variable" or "object"). Variables include data_type.
            Objects include has_children boolean.

        Default implementation falls back to full browse() for drivers
        that don't support incremental browsing.
        """
        tags = await self.browse()
        # Convert flat tag list to variable entries
        return [
            {**tag, "node_class": "variable", "has_children": False}
            for tag in tags
        ]

    def clear_browse_cache(self):
        """Clear any cached browse results. No-op by default."""

    async def reconnect(self):
        """Disconnect and reconnect with backoff."""
        await self.disconnect()
        await self.connect()
