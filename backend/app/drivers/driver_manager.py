"""
Driver Manager: Creates and manages protocol driver instances based on data source config.

A "data source" is a configured connection to an industrial device — a PLC, sensor gateway,
or MQTT broker. Each data source has a protocol type (OPC UA, Modbus, EtherNet/IP, MQTT)
and connection parameters. The DriverManager maps each data source to the correct protocol
driver class, manages connection/reconnection lifecycle, and provides a lookup API so the
TagEngine can poll tag values from the right driver.
"""

import asyncio
import json
import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.drivers.base import ProtocolDriver
from app.drivers.ethernet_ip_driver import EthernetIpDriver
from app.drivers.modbus_driver import ModbusDriver
from app.drivers.mqtt_driver import MqttDriver
from app.drivers.opcua_driver import OpcuaDriver
from app.models.datasource import DataSource, ProtocolType

logger = logging.getLogger(__name__)

DRIVER_MAP = {
    ProtocolType.OPCUA: OpcuaDriver,
    ProtocolType.ETHERNET_IP: EthernetIpDriver,
    ProtocolType.MODBUS_TCP: ModbusDriver,
    ProtocolType.MQTT: MqttDriver,
}


class DriverManager:
    def __init__(self):
        self._drivers: dict[int, ProtocolDriver] = {}  # datasource_id -> driver
        self._reconnect_tasks: dict[int, asyncio.Task] = {}
        # Called with (datasource_id, driver) for each new driver, before it connects,
        # so the tag engine can install its callbacks and address list first.
        self._driver_listeners: list = []

    def add_driver_listener(self, listener) -> None:
        self._driver_listeners.append(listener)

    @property
    def drivers(self) -> dict[int, ProtocolDriver]:
        return self._drivers

    async def load_and_connect(self, session: AsyncSession):
        result = await session.execute(
            select(DataSource).where(
                DataSource.enabled == True,  # noqa: E712
                DataSource.protocol != ProtocolType.SIMULATION,
            )
        )
        sources = result.scalars().all()
        for ds in sources:
            await self.connect_source(ds)

    async def connect_source(self, ds: DataSource):
        driver_cls = DRIVER_MAP.get(ds.protocol)
        if not driver_cls:
            logger.warning(f"No driver for protocol: {ds.protocol}")
            return

        # Close the driver being replaced (Connect button, config edit) so its
        # session doesn't stay open on the device alongside the new one.
        await self.disconnect_source(ds.id)

        config = json.loads(ds.config) if isinstance(ds.config, str) else ds.config
        driver = driver_cls(name=ds.name, config=config)
        self._drivers[ds.id] = driver
        for listener in self._driver_listeners:
            try:
                listener(ds.id, driver)
            except Exception:
                logger.exception(f"Driver listener failed for {ds.name}")
        try:
            await driver.connect()
            logger.info(f"Connected to {ds.name} ({ds.protocol.value})")
            # Auto-detect OPC UA address prefix if not already configured
            if driver.connected and hasattr(driver, "detect_address_prefix"):
                if not config.get("address_prefix"):
                    await driver.detect_address_prefix()
        except Exception as e:
            logger.error(f"Failed to connect to {ds.name}: {e}")
            self._schedule_reconnect(ds.id, driver)

    def _schedule_reconnect(self, ds_id: int, driver: ProtocolDriver, max_retries: int = 50):
        """Schedule exponential-backoff reconnection for a failed driver.

        Uses exponential backoff (2s → 4s → 8s → ... → 60s cap) to avoid
        hammering a down PLC or network. The 60s cap balances responsiveness
        (reconnect within a minute of recovery) with network politeness.
        50 retries at max backoff ≈ 50 minutes of retry window, after which
        the operator must fix the issue and restart the server.
        """
        async def _reconnect():
            delay = 2
            attempts = 0
            while not driver.connected and not driver.recovers_itself and attempts < max_retries:
                await asyncio.sleep(delay)
                attempts += 1
                try:
                    await asyncio.wait_for(driver.connect(), timeout=15)
                    logger.info(f"Reconnected to {driver.name}")
                except Exception:
                    delay = min(delay * 2, 60)
                    logger.debug(
                        f"Reconnect attempt {attempts}/{max_retries} for {driver.name} "
                        f"failed, next retry in {delay}s"
                    )
            if not driver.connected:
                logger.error(
                    f"Gave up reconnecting to {driver.name} after {max_retries} attempts"
                )

        if ds_id in self._reconnect_tasks:
            self._reconnect_tasks[ds_id].cancel()
        self._reconnect_tasks[ds_id] = asyncio.create_task(_reconnect())

    async def disconnect_source(self, ds_id: int) -> None:
        """Stop retries for a data source and disconnect its driver, if it has one."""
        task = self._reconnect_tasks.pop(ds_id, None)
        if task:
            task.cancel()
        driver = self._drivers.pop(ds_id, None)
        if driver:
            try:
                await driver.disconnect()
            except Exception as e:
                logger.debug(f"Disconnecting {driver.name} failed: {e}")

    async def disconnect_all(self):
        for task in self._reconnect_tasks.values():
            task.cancel()
        self._reconnect_tasks.clear()
        for driver in self._drivers.values():
            try:
                await driver.disconnect()
            except Exception:
                pass
        self._drivers.clear()

    def get_driver(self, datasource_id: int) -> ProtocolDriver | None:
        return self._drivers.get(datasource_id)

    def trigger_reconnect(self, datasource_id: int):
        """Trigger reconnection for a driver that has lost its connection at runtime.

        Called by the polling loop when it detects that a previously-connected
        driver is no longer responding (driver.connected flipped to False).
        """
        driver = self._drivers.get(datasource_id)
        if not driver:
            return
        # Drivers such as OPC UA (asyncua auto-reconnect) recover on their own once
        # their first connect has succeeded; a second, app-side reconnect would only
        # tear down the session they are trying to resume.
        if driver.recovers_itself:
            return
        # Don't schedule a second reconnect if one is already running
        existing = self._reconnect_tasks.get(datasource_id)
        if existing and not existing.done():
            return
        logger.info(f"Scheduling reconnect for {driver.name} (data source {datasource_id})")
        self._schedule_reconnect(datasource_id, driver)


driver_manager = DriverManager()
