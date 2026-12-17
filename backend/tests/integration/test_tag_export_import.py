"""Round trips through the native tag export and import.

A tag with every exported setting filled in goes out through each export and
back in through the matching import, and must come back unchanged. The list of
settings comes from app.services.tag_io.TAG_FIELDS, so a new tag setting is
checked here as soon as it is added there (and tests/unit/test_tag_io_fields.py
fails until it is).
"""

import csv
import io
import json

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.api.projects import _build_changes, _build_snapshot, _import_tag_labels, _import_tags
from app.models.project import Project
from app.models.tag import Tag, TagLabel
from app.services.tag_io import TAG_FIELDS, snapshot_tag_defaults
from tests.unit.tag_io_samples import SAMPLE_COLUMNS

JSON_FIELDS = {f.name for f in TAG_FIELDS if f.kind == "json"}


def _assert_same_settings(tag: Tag, expected: dict, how: str) -> None:
    for field in TAG_FIELDS:
        got = getattr(tag, field.name)
        want = expected[field.name]
        if field.name in JSON_FIELDS and got is not None and want is not None:
            got, want = json.loads(got), json.loads(want)
        assert got == want, f"{how} changed {field.name}: {want!r} -> {got!r}"


async def _add_sample_tag(session, name: str) -> Tag:
    labels = [TagLabel(name="Line 1", color="#ff0000", description="First line"), TagLabel(name="Motors")]
    for lbl in labels:
        session.add(lbl)
    tag = Tag(name=name, **SAMPLE_COLUMNS)
    tag.labels = labels
    session.add(tag)
    await session.commit()
    return tag


async def _load_tag(session_factory, name: str) -> Tag | None:
    async with session_factory() as s:
        result = await s.execute(select(Tag).options(selectinload(Tag.labels)).where(Tag.name == name))
        return result.scalar_one_or_none()


class TestTagCsvRoundTrip:
    async def _export_rows(self, test_client, admin_token) -> list[dict]:
        resp = await test_client.get("/api/tags/export/csv", headers={"Authorization": f"Bearer {admin_token}"})
        assert resp.status_code == 200
        return list(csv.DictReader(io.StringIO(resp.text)))

    async def test_export_then_import_keeps_every_setting(self, test_client, seeded_db, session_factory, admin_token):
        await _add_sample_tag(seeded_db, "Sample.Speed")
        rows = await self._export_rows(test_client, admin_token)
        row = next(r for r in rows if r["name"] == "Sample.Speed")

        # Import the same row as a new tag
        row = {**row, "name": "Sample.SpeedCopy"}
        resp = await test_client.post(
            "/api/tags/import/csv",
            json={"tags": [row], "on_conflict": "skip"},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["imported"] == 1

        copy = await _load_tag(session_factory, "Sample.SpeedCopy")
        assert copy is not None
        _assert_same_settings(copy, SAMPLE_COLUMNS, "CSV export and import")
        assert sorted(lbl.name for lbl in copy.labels) == ["Line 1", "Motors"]

    async def test_export_leaves_out_system_tags(self, test_client, seeded_db, admin_token):
        seeded_db.add(Tag(name="$System.Clock", display_name="Clock", is_system=True))
        await seeded_db.commit()
        names = [r["name"] for r in await self._export_rows(test_client, admin_token)]
        assert "$System.Clock" not in names
        assert "Tank.Level" in names

    async def test_update_existing_changes_only_chosen_settings(self, test_client, seeded_db, session_factory, admin_token):
        await _add_sample_tag(seeded_db, "Sample.Level")
        row = {
            "name": "Sample.Level",
            "display_name": "Renamed",
            "visibility_enabled": "false",
            "visibility_conditions": "[]",
            "engineering_units": "ft",
        }
        resp = await test_client.post(
            "/api/tags/import/csv",
            json={"tags": [row], "on_conflict": "update", "update_fields": ["visibility"]},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert resp.status_code == 200, resp.text
        tag = await _load_tag(session_factory, "Sample.Level")
        assert tag.visibility_enabled is False
        assert json.loads(tag.visibility_conditions) == []
        # Not chosen, so unchanged
        assert tag.display_name == SAMPLE_COLUMNS["display_name"]
        assert tag.engineering_units == SAMPLE_COLUMNS["engineering_units"]
        assert sorted(lbl.name for lbl in tag.labels) == ["Line 1", "Motors"]

    async def test_bad_value_stops_the_import(self, test_client, seeded_db, session_factory, admin_token):
        rows = [
            {"name": "Good.Tag", "data_type": "float"},
            {"name": "Bad.Tag", "alarm_enabled": "maybe"},
        ]
        resp = await test_client.post(
            "/api/tags/import/csv",
            json={"tags": rows},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert resp.status_code == 400
        assert "Bad.Tag" in resp.json()["detail"]
        assert await _load_tag(session_factory, "Good.Tag") is None

    async def test_older_csv_without_new_columns_still_imports(self, test_client, seeded_db, session_factory, admin_token):
        row = {"name": "Old.Tag", "description": "Old display name", "data_type": "bool", "access_mode": "read"}
        resp = await test_client.post(
            "/api/tags/import/csv",
            json={"tags": [row]},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert resp.status_code == 200, resp.text
        tag = await _load_tag(session_factory, "Old.Tag")
        assert tag.display_name == "Old display name"
        assert tag.visibility_enabled is False


class TestProjectTagRoundTrip:
    async def test_project_snapshot_keeps_every_setting(self, db_session):
        project = Project(name="Round trip")
        db_session.add(project)
        await _add_sample_tag(db_session, "Sample.Temp")

        snap = await _build_snapshot(db_session, project)
        snap = json.loads(json.dumps(snap))  # as written to a project file
        entry = next(t for t in snap["tags"] if t["name"] == "Sample.Temp")
        for field in TAG_FIELDS:
            assert field.name in entry, f"project files leave out tag setting {field.name}"
        labels = {lbl["name"]: lbl for lbl in snap["tag_labels"]}
        assert labels["Line 1"] == {"name": "Line 1", "color": "#ff0000", "description": "First line"}

        # Load it back as a new tag
        entry = {**entry, "name": "Sample.TempCopy"}
        lbl_rows = (await db_session.execute(select(TagLabel.name, TagLabel.id))).all()
        existing_labels = {name: (lbl_id, None) for name, lbl_id in lbl_rows}
        label_map, _ = await _import_tag_labels(snap["tag_labels"], project.id, db_session, "overwrite", existing_labels)
        result = await _import_tags([entry], project.id, db_session, "overwrite", {}, {}, label_map)
        await db_session.commit()
        assert result.created == 1

        res = await db_session.execute(
            select(Tag).options(selectinload(Tag.labels)).where(Tag.name == "Sample.TempCopy")
        )
        copy = res.scalar_one()
        _assert_same_settings(copy, SAMPLE_COLUMNS, "project save and load")
        assert sorted(lbl.name for lbl in copy.labels) == ["Line 1", "Motors"]

    async def test_project_load_overwrites_every_setting(self, db_session):
        project = Project(name="Overwrite")
        db_session.add(project)
        tag = Tag(name="Sample.Flow", display_name="Before", visibility_enabled=False)
        db_session.add(tag)
        await db_session.commit()

        entry = {"name": "Sample.Flow", **{f.name: v for f, v in ((f, SAMPLE_COLUMNS[f.name]) for f in TAG_FIELDS)}}
        for name in JSON_FIELDS:
            entry[name] = json.loads(entry[name])
        for name in ("data_type", "access_mode", "simulation_behavior"):
            entry[name] = entry[name].value
        result = await _import_tags(
            [entry], project.id, db_session, "overwrite", {"Sample.Flow": (tag.id, None)}, {}, {}
        )
        await db_session.commit()
        assert result.updated == 1
        await db_session.refresh(tag)
        _assert_same_settings(tag, SAMPLE_COLUMNS, "project load over an existing tag")

    async def test_system_tags_in_a_project_file_are_skipped(self, db_session):
        project = Project(name="System")
        db_session.add(project)
        await db_session.commit()
        result = await _import_tags([{"name": "$System.Clock"}], project.id, db_session, "overwrite", {}, {}, {})
        assert result.skipped == 1

    async def test_older_project_file_is_not_shown_as_changed(self, db_session):
        project = Project(name="Older file")
        db_session.add(project)
        db_session.add(Tag(name="Plain.Tag", display_name="Plain"))
        await db_session.commit()

        current = await _build_snapshot(db_session, project)
        saved = json.loads(json.dumps(current))
        # A file saved before visibility was in project files
        for entry in saved["tags"]:
            for key in ("visibility_enabled", "visibility_conditions"):
                entry.pop(key)
        assert _build_changes(current, saved) == []

        # A real change is still found
        saved["tags"][0]["visibility_enabled"] = not snapshot_tag_defaults()["visibility_enabled"]
        assert _build_changes(current, saved) != []
