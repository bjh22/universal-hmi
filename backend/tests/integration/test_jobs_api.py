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


class TestDownloadWriteFailures:
    """A download only reports success once every value reached the machine."""

    async def _add_job(self, db, setpoints):
        job = Job(name="Stored", setpoints=json.dumps(setpoints))
        db.add(job)
        await db.commit()
        return job.id

    async def test_failed_write_reports_which_settings(self, test_client, ranged_tags, admin_token):
        from app.services.tag_engine import WriteResult

        async def fake_write(tag_name, value):
            if tag_name == "Batch.Count":
                return WriteResult(False, "data source is disconnected")
            return WriteResult(True)

        job_id = await self._add_job(ranged_tags, {"Oven.Temp": 120, "Batch.Count": 3})
        with patch("app.api.jobs.tag_engine.write_value", new=AsyncMock(side_effect=fake_write)), \
                patch("app.api.jobs.tag_engine.set_value") as set_value:
            resp = await test_client.post(f"/api/jobs/{job_id}/download", headers=_auth(admin_token))
        assert resp.status_code == 400
        body = resp.json()
        assert "Job not fully downloaded" in body["detail"]
        assert "1 of 2 settings were written" in body["detail"]
        assert "Batch.Count (data source is disconnected)" in body["detail"]
        assert body["results"] == {"Oven.Temp": True, "Batch.Count": False}
        assert body["errors"] == {"Batch.Count": "data source is disconnected"}
        # The job isn't marked active when it didn't fully reach the machine.
        set_value.assert_not_called()

        # The partial download is still recorded in the audit log.
        audit = await test_client.get("/api/audit/", headers=_auth(admin_token))
        assert audit.status_code == 200
        entries = audit.json()
        entries = entries.get("items", entries) if isinstance(entries, dict) else entries
        assert any("incomplete" in (e.get("details") or "") for e in entries)

    async def test_nothing_written(self, test_client, ranged_tags, admin_token):
        from app.services.tag_engine import WriteResult

        job_id = await self._add_job(ranged_tags, {"Oven.Temp": 120})
        with patch("app.api.jobs.tag_engine.write_value",
                   new=AsyncMock(return_value=WriteResult(False, "data source is not running"))):
            resp = await test_client.post(f"/api/jobs/{job_id}/download", headers=_auth(admin_token))
        assert resp.status_code == 400
        assert "No settings were written: Oven.Temp (data source is not running)" in resp.json()["detail"]


def _now(**values):
    """What tag_engine.read_now returns: name -> value (None = could not be read)."""
    from app.services.tag_engine import TagValue

    out = {}
    for name, value in values.items():
        tv = TagValue(0, name, value, "float")
        tv.quality = "bad" if value is None else "good"
        out[name] = tv
    return out


class TestReadAtThePress:
    """Guards and upload use the machine's value at the moment of the press."""

    async def _add_job(self, db, guard_value):
        job = Job(name="Guarded", setpoints=json.dumps({"Oven.Temp": 120}),
                  download_conditions=json.dumps(
                      {"guards": [{"tag": "Batch.Count", "value": guard_value}]}))
        db.add(job)
        await db.commit()
        return job.id

    async def test_guard_met_downloads(self, test_client, ranged_tags, admin_token):
        job_id = await self._add_job(ranged_tags, 0)
        read = AsyncMock(return_value=_now(**{"Batch.Count": 0}))
        with patch("app.api.jobs.tag_engine.read_now", new=read), \
                patch("app.api.jobs.tag_engine.write_value", new=AsyncMock(return_value=True)), \
                patch("app.api.jobs.tag_engine.set_value"):
            resp = await test_client.post(f"/api/jobs/{job_id}/download", headers=_auth(admin_token))
        assert resp.status_code == 200
        read.assert_awaited_once_with(["Batch.Count"])

    async def test_guard_not_met_writes_nothing(self, test_client, ranged_tags, admin_token):
        job_id = await self._add_job(ranged_tags, 0)
        with patch("app.api.jobs.tag_engine.read_now",
                   new=AsyncMock(return_value=_now(**{"Batch.Count": 4}))), \
                patch("app.api.jobs.tag_engine.write_value", new=AsyncMock(return_value=True)) as write:
            resp = await test_client.post(f"/api/jobs/{job_id}/download", headers=_auth(admin_token))
        assert resp.status_code == 400
        assert "Batch.Count must be 0 (current: 4)" in resp.json()["detail"]
        write.assert_not_called()

    async def test_unreadable_guard_writes_nothing(self, test_client, ranged_tags, admin_token):
        job_id = await self._add_job(ranged_tags, 0)
        with patch("app.api.jobs.tag_engine.read_now",
                   new=AsyncMock(return_value=_now(**{"Batch.Count": None}))), \
                patch("app.api.jobs.tag_engine.write_value", new=AsyncMock(return_value=True)) as write:
            resp = await test_client.post(f"/api/jobs/{job_id}/download", headers=_auth(admin_token))
        assert resp.status_code == 400
        assert "could not be checked: Batch.Count could not be read" in resp.json()["detail"]
        write.assert_not_called()

    async def test_upload_captures_values_read_now(self, test_client, ranged_tags, admin_token):
        read = AsyncMock(return_value=_now(**{"Oven.Temp": 181.5, "Belt.Speed": 3}))
        with patch("app.api.jobs.tag_engine.read_now", new=read):
            resp = await test_client.post(
                "/api/jobs/upload-from-machine",
                json={"name": "Captured", "tag_names": ["Oven.Temp", "Belt.Speed"]},
                headers=_auth(admin_token),
            )
        assert resp.status_code in (200, 201)
        read.assert_awaited_once_with(["Oven.Temp", "Belt.Speed"])
        jobs = (await test_client.get("/api/jobs/", headers=_auth(admin_token))).json()
        captured = next(j for j in jobs if j["name"] == "Captured")
        setpoints = captured["setpoints"]
        if isinstance(setpoints, str):
            setpoints = json.loads(setpoints)
        assert setpoints == {"Oven.Temp": 181.5, "Belt.Speed": 3}

    async def test_upload_fails_when_a_tag_cannot_be_read(self, test_client, ranged_tags, admin_token):
        with patch("app.api.jobs.tag_engine.read_now",
                   new=AsyncMock(return_value=_now(**{"Oven.Temp": 181.5, "Belt.Speed": None}))):
            resp = await test_client.post(
                "/api/jobs/upload-from-machine",
                json={"name": "Partial", "tag_names": ["Oven.Temp", "Belt.Speed"]},
                headers=_auth(admin_token),
            )
        assert resp.status_code == 400
        assert "could not read Belt.Speed" in resp.json()["detail"]
        jobs = (await test_client.get("/api/jobs/", headers=_auth(admin_token))).json()
        assert all(j["name"] != "Partial" for j in jobs)
