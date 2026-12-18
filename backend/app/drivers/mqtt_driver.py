"""
MQTT protocol driver using aiomqtt.
"""

import asyncio
import json
from typing import Any

from app.drivers.base import ProtocolDriver


class MqttDriver(ProtocolDriver):
    def __init__(self, name: str, config: dict):
        super().__init__(name, config)
        self._client = None
        self._values: dict[str, Any] = {}
        self._listen_task: asyncio.Task | None = None

    async def connect(self):
        try:
            import aiomqtt

            hostname = self.config.get("hostname", "localhost")
            port = self.config.get("port", 1883)
            self._client = aiomqtt.Client(hostname=hostname, port=port)
            await self._client.__aenter__()
            self.connected = True

            # Subscribe to configured topics
            topics = self.config.get("topics", ["#"])
            for topic in topics:
                await self._client.subscribe(topic)

            self._listen_task = asyncio.create_task(self._listen())
        except Exception:
            self.connected = False
            raise

    async def disconnect(self):
        if self._listen_task:
            self._listen_task.cancel()
            try:
                await self._listen_task
            except asyncio.CancelledError:
                pass
        if self._client:
            try:
                await self._client.__aexit__(None, None, None)
            except Exception:
                pass
        self.connected = False

    @property
    def pushes_values(self) -> bool:
        # Every broker message is pushed to the tag engine as it arrives
        return True

    async def _listen(self):
        try:
            async for message in self._client.messages:
                topic = str(message.topic)
                try:
                    payload = json.loads(message.payload.decode())
                except (json.JSONDecodeError, UnicodeDecodeError):
                    payload = message.payload.decode()
                self._handle_message(topic, payload)
        except asyncio.CancelledError:
            pass

    def _handle_message(self, topic: str, payload: Any) -> None:
        """Store a broker message and push the tag values it carries."""
        self._values[topic] = payload
        updates = []
        for address in self._addresses:
            if address.split(":", 1)[0] == topic:
                value = self._extract(address)
                if value is not None:
                    updates.append((address, value, "good"))
        self._emit_values(updates)

    def _extract(self, address: str) -> Any:
        parts = address.split(":", 1)
        value = self._values.get(parts[0])
        if value is not None and len(parts) > 1:
            try:
                for key in parts[1].split("."):
                    value = value[key]
            except (KeyError, TypeError, IndexError):
                return None
        return value

    def set_addresses(self, addresses: dict[str, dict]) -> None:
        super().set_addresses(addresses)
        # Push what the broker already sent for addresses that are new to us
        self._emit_values([
            (address, value, "good")
            for address in self._addresses
            if (value := self._extract(address)) is not None
        ])

    async def read_tag(self, address: str) -> Any:
        """Address format: 'topic' or 'topic:json_path' (e.g. 'sensors/temp:value')."""
        return self._extract(address)

    async def write_tag(self, address: str, value: Any) -> bool:
        if not self._client:
            return False
        topic = address.split(":")[0]
        qos = self.config.get("qos", 0)
        payload = json.dumps(value) if not isinstance(value, str) else value
        await self._client.publish(topic, payload, qos=qos)
        return True

    async def read_tags(self, addresses: list[str]) -> dict[str, Any]:
        return {addr: await self.read_tag(addr) for addr in addresses}

    async def browse(self) -> list[dict]:
        return [
            {"name": topic, "address": topic, "data_type": "string"}
            for topic in self._values.keys()
        ]
