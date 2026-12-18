"""Integration tests for the data source list and its OPC UA subscription status."""

import json

import pytest

from app.drivers.driver_manager import driver_manager
from app.models.datasource import DataSource


class _FakeOpcua:
    connected = True
    name = "PLC"
    subscription_status = {
        "subscribed": 3,
        "refused": 1,
        "refused_reasons": {"no such node on the server (BadNodeIdUnknown)": 1},
        "refused_addresses": ["ns=4;s=Missing"],
        "subscriptions": 1,
        "error": None,
        "publishing_interval_ms": 100.0,
        "sampling_interval_ms": 100.0,
        "revised_publishing_interval_ms": 200.0,
        "server_limits": {"MaxMonitoredItemsPerCall": 1000},
    }


class _FakeModbus:
    connected = False
    name = "Modbus"


@pytest.fixture
async def two_sources(db_session):
    opc = DataSource(name="PLC", protocol="opcua", enabled=True, config=json.dumps({}))
    mb = DataSource(name="Modbus", protocol="modbus_tcp", enabled=True, config=json.dumps({}))
    db_session.add_all([opc, mb])
    await db_session.commit()
    driver_manager._drivers[opc.id] = _FakeOpcua()
    driver_manager._drivers[mb.id] = _FakeModbus()
    yield opc, mb
    driver_manager._drivers.pop(opc.id, None)
    driver_manager._drivers.pop(mb.id, None)


async def test_list_includes_subscription_status(test_client, seeded_db, two_sources, admin_token):
    opc, mb = two_sources
    resp = await test_client.get("/api/datasources/", headers={"Authorization": f"Bearer {admin_token}"})
    assert resp.status_code == 200
    by_id = {d["id"]: d for d in resp.json()}

    sub = by_id[opc.id]["subscription"]
    assert by_id[opc.id]["connected"] is True
    assert sub["subscribed"] == 3
    assert sub["refused"] == 1
    assert sub["refused_addresses"] == ["ns=4;s=Missing"]
    assert sub["revised_publishing_interval_ms"] == 200.0
    assert sub["server_limits"] == {"MaxMonitoredItemsPerCall": 1000}

    # Drivers without subscriptions report none.
    assert by_id[mb.id]["subscription"] is None
    assert by_id[mb.id]["connected"] is False


async def test_created_source_has_no_subscription_yet(test_client, seeded_db, admin_token):
    resp = await test_client.post(
        "/api/datasources/",
        json={"name": "New PLC", "protocol": "opcua", "config": {"endpoint": "opc.tcp://x:4840"}},
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert resp.status_code == 201
    assert resp.json()["subscription"] is None
