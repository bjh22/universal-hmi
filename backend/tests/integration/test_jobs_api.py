"""Integration tests for job setpoint limits (issue #201).

Job setpoints must stay inside their tag's min_value/max_value, both when a
job is saved and right before a download writes anything to the machine.
"""

import json
from unittest.mock import AsyncMock, patch

import pytest

from app.models.job import Job
from app.models.tag import Tag, TagDataType


@pytest.fixture
async def ranged_tags(seeded_db):
    seeded_db.add_all([
        Tag(name="Oven.Temp", display_name="Oven Temp", data_type=TagDataType.FLOAT,
            min_value=50, max_value=250, engineering_units="°C"),
        Tag(name="Belt.Speed", data_type=TagDataType.INT, min_value=0),
        Tag(name="Batch.Count", data_type=TagDataType.INT, max_value=10),
    ])
    await seeded_db.commit()
    return seeded_db


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


class TestSaveLimits:
    async def test_create_in_range(self, test_client, ranged_tags, admin_token):
        resp = await test_client.post(
            "/api/jobs/",
            json={"name": "Good", "setpoints": {"Oven.Temp": 180, "Belt.Speed": 0, "Batch.Count": 10}},
            headers=_auth(admin_token),
        )
        assert resp.status_code == 201

    async def test_create_above_max_rejected(self, test_client, ranged_tags, admin_token):
        resp = await test_client.post(
            "/api/jobs/",
            json={"name": "Too hot", "setpoints": {"Oven.Temp": 300}},
            headers=_auth(admin_token),
        )
        assert resp.status_code == 400
        detail = resp.json()["detail"]
        assert "Oven Temp = 300" in detail
        assert "50 to 250 °C" in detail
        list_resp = await test_client.get("/api/jobs/", headers=_auth(admin_token))
        assert all(j["name"] != "Too hot" for j in list_resp.json())

    async def test_create_below_min_only_limit(self, test_client, ranged_tags, admin_token):
        resp = await test_client.post(
            "/api/jobs/",
            json={"name": "Reverse", "setpoints": {"Belt.Speed": -5}},
            headers=_auth(admin_token),
        )
        assert resp.status_code == 400
        assert "at least 0" in resp.json()["detail"]

    async def test_numeric_string_is_checked(self, test_client, ranged_tags, admin_token):
        resp = await test_client.post(
            "/api/jobs/",
            json={"name": "Text", "setpoints": {"Batch.Count": "11"}},
            headers=_auth(admin_token),
        )
        assert resp.status_code == 400
        assert "at most 10" in resp.json()["detail"]

    async def test_blank_unlimited_and_bool_values_pass(self, test_client, ranged_tags, admin_token):
        resp = await test_client.post(
            "/api/jobs/",
            json={"name": "Defaults", "setpoints": {
                "Oven.Temp": "", "Tank.Level": 9999, "Pump1.Running": True, "Unknown.Tag": 5,
            }},
            headers=_auth(admin_token),
        )
        assert resp.status_code == 201

    async def test_update_out_of_range_rejected_and_job_unchanged(self, test_client, ranged_tags, admin_token):
        created = await test_client.post(
            "/api/jobs/",
            json={"name": "Edit me", "setpoints": {"Oven.Temp": 100}},
            headers=_auth(admin_token),
        )
        job_id = created.json()["id"]
        resp = await test_client.put(
            f"/api/jobs/{job_id}",
            json={"name": "Edit me", "setpoints": {"Oven.Temp": 10}},
            headers=_auth(admin_token),
        )
        assert resp.status_code == 400
        job = (await test_client.get(f"/api/jobs/{job_id}", headers=_auth(admin_token))).json()
        assert json.loads(job["setpoints"]) == {"Oven.Temp": 100}
        assert job["version"] == 1


class TestDownloadLimits:
    async def _add_job(self, db, setpoints):
        job = Job(name="Stored", setpoints=json.dumps(setpoints))
        db.add(job)
        await db.commit()
        return job.id

    async def test_out_of_range_job_writes_nothing(self, test_client, ranged_tags, admin_token):
        # A job saved before the limits existed (or imported) still can't reach the PLC.
        job_id = await self._add_job(ranged_tags, {"Oven.Temp": 120, "Batch.Count": 99})
        with patch("app.api.jobs.tag_engine.write_value", new=AsyncMock(return_value=True)) as write:
            resp = await test_client.post(f"/api/jobs/{job_id}/download", headers=_auth(admin_token))
        assert resp.status_code == 400
        assert "Job not downloaded" in resp.json()["detail"]
        assert "Batch.Count = 99" in resp.json()["detail"]
        write.assert_not_called()

    async def test_in_range_job_downloads(self, test_client, ranged_tags, admin_token):
        job_id = await self._add_job(ranged_tags, {"Oven.Temp": 120, "Batch.Count": 3})
        with patch("app.api.jobs.tag_engine.write_value", new=AsyncMock(return_value=True)) as write, \
                patch("app.api.jobs.tag_engine.set_value"):
            resp = await test_client.post(f"/api/jobs/{job_id}/download", headers=_auth(admin_token))
        assert resp.status_code == 200
        assert write.await_count == 2
