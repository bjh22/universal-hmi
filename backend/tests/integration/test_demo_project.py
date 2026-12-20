"""The demo project is a feature tour: every palette widget, the main tag,
alarm, job and screen features, all bound to tags that exist, and it survives a
save and load through the project file."""

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.api.production_settings import invalidate_production_settings_cache, load_production_settings
from app.core.config import settings
from app.core.security import create_access_token
from app.models.alarm import AlarmHistory, AlarmSeverity
from app.models.app_setting import AppSetting
from app.models.datasource import DataSource, ProtocolType
from app.models.downtime_annotation import DowntimeAnnotation
from app.models.job import Job, JobHistory
from app.models.screen import Screen, ScreenTemplate
from app.models.tag import SimulationBehavior, Tag, TagAccessMode, TagDataType, TagLabel
from app.services.demo_project import DEMO_RESOLUTION, create_demo_resources
from app.services.reporting_service import compute_report, compute_time_series
from app.services.tag_engine import TagEngine, TagValue
from app.services.trend_service import TrendService

WIDGET_TYPES_TS = Path(__file__).resolve().parents[3] / "frontend/src/components/designer/widgetTypes.ts"

# Widgets whose tags come from a prefix + fixed suffixes
PREFIX_SUFFIXES = {
    "cognex_viewer": ["status", "last_result", "total_reads"],
    "zebra_printer": ["status", "labels_in_queue", "print_speed", "darkness", "head_open", "paper_out", "ribbon_out", "paused"],
}
SINGLE_TAG_PROPS = ["tag", "writeTag", "targetTag", "availabilityTag", "performanceTag", "qualityTag", "oeeTag"]


def _palette_types() -> set[str]:
    text = WIDGET_TYPES_TS.read_text(encoding="utf-8")
    return set(re.findall(r"type: '([a-z_]+)', label:", text))


def _resolve(tag: str, prefix: str) -> str:
    return prefix + tag if prefix and tag.startswith(".") else tag


def _widget_tags(widget: dict, prefix: str = "") -> set[str]:
    p = widget["props"]
    found = {p[k] for k in SINGLE_TAG_PROPS if isinstance(p.get(k), str) and p.get(k)}
    for key in ("visibleTag", "enabledTag"):
        if widget.get(key):
            found.add(widget[key])
    for item in p.get("tags") or []:
        found.add(item["tag"])
    for item in p.get("controls") or []:
        if item.get("tag"):
            found.add(item["tag"])
    if widget["type"] in PREFIX_SUFFIXES:
        found |= {f"{p['tagPrefix']}.{s}" for s in PREFIX_SUFFIXES[widget["type"]]}
    return {_resolve(t, prefix) for t in found}


@pytest.fixture
async def demo(db_session):
    await create_demo_resources(db_session)
    await db_session.commit()
    tags = {t.name: t for t in (await db_session.execute(select(Tag))).scalars()}
    screens = (await db_session.execute(select(Screen).order_by(Screen.sort_order))).scalars().all()
    templates = {t.name: json.loads(t.layout) for t in (await db_session.execute(select(ScreenTemplate))).scalars()}
    return SimpleNamespace(session=db_session, tags=tags, screens=screens, templates=templates)


def _all_widgets(demo) -> list[dict]:
    widgets = [w for s in demo.screens for w in json.loads(s.layout)]
    return widgets + [w for layout in demo.templates.values() for w in layout]


class TestScreens:
    async def test_every_palette_widget_is_in_the_demo(self, demo):
        palette = _palette_types()
        assert len(palette) >= 20, "couldn't read the widget palette"
        used = {w["type"] for w in _all_widgets(demo)}
        missing = palette - used
        assert not missing, f"demo has no example of: {sorted(missing)}"

    async def test_every_bound_tag_exists(self, demo):
        labels = {lbl.name for lbl in (await demo.session.execute(select(TagLabel))).scalars()}
        problems = []
        for screen in demo.screens:
            layout = json.loads(screen.layout)
            by_id = {w["id"]: w for w in layout}
            for w in layout:
                parent = by_id.get(w.get("parentId")) if w.get("parentId") else None
                prefix = parent["props"].get("tagPrefix", "") if parent else ""
                for tag in _widget_tags(w, prefix):
                    if tag not in demo.tags and not tag.startswith("$"):
                        problems.append(f"{screen.name}/{w['id']}: {tag}")
                if w["type"] == "template_instance":
                    template = demo.templates.get(w["props"]["templateName"])
                    assert template is not None, w["props"]["templateName"]
                    for child in template:
                        for tag in _widget_tags(child, w["props"]["tagPrefix"]):
                            if tag not in demo.tags:
                                problems.append(f"{screen.name}/{w['id']}/{child['id']}: {tag}")
                if w["type"] == "auto_fill":
                    assert w["props"]["labelName"] in labels
        assert not problems, problems

    async def test_layouts_are_consistent(self, demo):
        assert [s.is_default for s in demo.screens].count(True) == 1
        assert len({s.slug for s in demo.screens}) == len(demo.screens)
        for screen in demo.screens:
            layout = json.loads(screen.layout)
            ids = [w["id"] for w in layout]
            assert len(ids) == len(set(ids)), screen.name
            by_id = {w["id"]: w for w in layout}
            if screen.layout_mode != "absolute":
                continue
            assert json.loads(screen.target_resolution) == DEMO_RESOLUTION
            for w in layout:
                assert 0 <= w["x"] and w["x"] + w["w"] <= DEMO_RESOLUTION["width"], (screen.name, w["id"])
                assert 0 <= w["y"] and w["y"] + w["h"] <= DEMO_RESOLUTION["height"], (screen.name, w["id"])
                if w.get("parentId"):
                    parent = by_id[w["parentId"]]
                    assert parent["type"] == "container"
                    # A container is listed before its children, so it draws underneath them
                    assert ids.index(parent["id"]) < ids.index(w["id"])
                    assert parent["x"] <= w["x"] and w["x"] + w["w"] <= parent["x"] + parent["w"], (screen.name, w["id"])
                    assert parent["y"] <= w["y"] and w["y"] + w["h"] <= parent["y"] + parent["h"], (screen.name, w["id"])

    async def test_screens_show_the_main_widget_options(self, demo):
        widgets = _all_widgets(demo)
        assert {"absolute", "grid"} <= {s.layout_mode for s in demo.screens}
        containers = [w["props"] for w in widgets if w["type"] == "container"]
        assert {"standard", "collapsible", "carousel"} <= {c["containerMode"] for c in containers}
        assert any(c.get("tagPrefix") for c in containers)
        gauges = {w["props"].get("displayMode") for w in widgets if w["type"] == "gauge"}
        assert {"bar", "radial", "donut", "vertical", "numeric"} <= gauges
        assert {"full", "compact", "none"} <= {w.get("chrome", "full") for w in widgets}
        buttons = [w["props"] for w in widgets if w["type"] == "command_button"]
        assert {"filled", "outline", "ghost"} <= {b["variant"] for b in buttons}
        assert {"rectangle", "pill", "circle"} <= {b["shape"] for b in buttons}
        assert any(b.get("script") for b in buttons)
        controls = {c["type"] for w in widgets if w["type"] == "control_group" for c in w["props"]["controls"]}
        assert controls == {"toggle", "value", "button", "input", "dropdown"}
        for key in ("visibleTag", "visibleRoles", "enabledTag", "enabledRoles"):
            assert any(w.get(key) for w in widgets), key
        assert any(w.get("showInfo") is False for w in widgets)
        assert any(w["props"].get("titleStyle") and w["props"].get("valueStyle") for w in widgets)
        assert any(w["props"].get("tag", "").startswith("$") for w in widgets)


class TestTags:
    async def test_tags_show_each_setting(self, demo):
        tags = list(demo.tags.values())
        sim = {t.simulation_behavior for t in tags if t.simulation_enabled}
        # Script simulation isn't run by the tag engine yet, so the demo leaves it out
        assert sim == set(SimulationBehavior) - {SimulationBehavior.SCRIPT}
        assert {t.data_type for t in tags} == set(TagDataType)
        assert {t.access_mode for t in tags} == set(TagAccessMode)
        assert any(t.enum_mapping for t in tags)
        assert any(t.trending_enabled for t in tags)
        assert any(t.deadband for t in tags)
        internal = [t for t in tags if t.data_source_id is None and not t.simulation_enabled and not t.is_system]
        assert internal and all(t.persisted_value for t in internal)

    async def test_alarms_cover_each_severity_with_help(self, demo):
        configs = [json.loads(t.alarm_config) for t in demo.tags.values() if t.alarm_enabled]
        assert {c["severity"] for c in configs} == {s.value for s in AlarmSeverity}
        assert any(c["trigger_on"] is False for c in configs)
        assert any(c.get("help_enabled") and c.get("help_text") for c in configs)

    async def test_visibility_conditions_use_existing_tags(self, demo):
        conditional = [t for t in demo.tags.values() if t.visibility_enabled]
        assert conditional
        for tag in conditional:
            for cond in json.loads(tag.visibility_conditions):
                assert cond["tag"] in demo.tags

    async def test_writable_simulated_values_hold_a_write(self, demo):
        """STATIC simulation with a "value" puts the value back every cycle, so a
        writable demo tag keeps only an "initial" value and holds what's written."""
        engine = TagEngine()
        for tag in demo.tags.values():
            if not tag.simulation_enabled or tag.access_mode == TagAccessMode.READ:
                continue
            if tag.simulation_behavior != SimulationBehavior.STATIC:
                continue
            config = json.loads(tag.simulation_config)
            assert "value" not in config and "initial" in config, tag.name
            current = TagValue(tag_id=tag.id, name=tag.name, value="written", data_type=tag.data_type.value)
            assert engine._compute_sim_value(SimulationBehavior.STATIC, config, 10.0, current) == "written"

    async def test_labels_feed_the_service_and_factory_config_pages(self, demo):
        used = {lbl.name for t in demo.tags.values() for lbl in t.labels}
        assert {"Service", "Input", "Output", "Factory Config", "Job Setpoint"} <= used


class TestProjectSettings:
    async def test_jobs_are_valid(self, demo):
        jobs = (await demo.session.execute(select(Job))).scalars().all()
        assert len(jobs) >= 3
        for job in jobs:
            for name, value in json.loads(job.setpoints).items():
                tag = demo.tags[name]
                assert tag.access_mode != TagAccessMode.READ, name
                if tag.min_value is not None:
                    assert tag.min_value <= value <= tag.max_value, (job.name, name)
            if job.download_conditions:
                for guard in json.loads(job.download_conditions)["guards"]:
                    assert guard["tag"] in demo.tags
        assert any(j.download_conditions for j in jobs)
        history = (await demo.session.execute(select(JobHistory))).scalars().all()
        assert history and all(h.job_id in {j.id for j in jobs} for h in history)

    async def test_settings_point_at_demo_tags(self, demo):
        rows = {r.key: r.value for r in (await demo.session.execute(select(AppSetting))).scalars()}
        for key in ("production.good_count_tag", "production.cycling_tag", "production.machine_status_tag",
                    "production.cycle_start_tag", "production.reset_tag", "system.plc_version_tag"):
            assert rows[key] in demo.tags, key
        for key in ("production.reject_fault_tags", "production.downtime_exception_tags"):
            names = json.loads(rows[key])
            assert names and all(n in demo.tags for n in names)
        service = json.loads(rows["service.config"])
        assert all(name in demo.tags for name in service["overrides"])
        assert rows["default_screen_layout"] == "absolute"

    async def test_example_data_sources_are_disabled(self, demo):
        sources = (await demo.session.execute(select(DataSource))).scalars().all()
        enabled = [s for s in sources if s.enabled]
        assert [s.protocol for s in enabled] == [ProtocolType.SIMULATION]
        assert {s.protocol for s in sources} == set(ProtocolType)
        assert all(t.data_source_id in {s.id for s in enabled} for t in demo.tags.values() if t.data_source_id)

    async def test_history_has_annotated_downtime(self, demo):
        history = (await demo.session.execute(select(AlarmHistory))).scalars().all()
        critical_starts = {h.triggered_at.replace(tzinfo=None) for h in history if h.severity == AlarmSeverity.CRITICAL}
        assert critical_starts
        notes = (await demo.session.execute(select(DowntimeAnnotation))).scalars().all()
        assert notes
        for note in notes:
            assert note.start_time.replace(tzinfo=None) in critical_starts


    async def test_week_report_counts_across_daily_counter_resets(self, demo):
        """The demo counter resets every day, so Last 7 Days must add up each day."""
        invalidate_production_settings_cache()
        settings = await load_production_settings(demo.session)
        end = datetime.now(timezone.utc)
        start = end - timedelta(days=8)
        report = await compute_report(demo.session, settings, start, end)
        # 7 shifts of 216 samples, each adding at least 520 parts
        assert report["count"] >= 7 * 215 * 520
        assert report["rate"] and report["oee"]
        series = await compute_time_series(demo.session, settings, start, end, "day")
        assert sum(entry["count"] for entry in series) == report["count"]

# ─── Through the API: create the demo, save it, load it back ───


@pytest.fixture
def projects_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "projects_dir", str(tmp_path))
    return tmp_path


@pytest.fixture
def services_stubbed(monkeypatch):
    from app.main import app
    from app.services.tag_engine import tag_engine

    async def _noop(*_a, **_k):
        return None

    monkeypatch.setattr(tag_engine, "reload", _noop)
    app.state.alarm_service = SimpleNamespace(load_alarm_configs=_noop, broadcast_alarms_snapshot=lambda: None)
    # A real TrendService (never started), so tests can see which tags it would sample
    app.state.trend_service = TrendService(TagEngine())
    yield
    del app.state.alarm_service
    del app.state.trend_service


ADMIN = {"Authorization": f"Bearer {create_access_token({'sub': 'admin', 'role': 'designer'})}"}


def _comparable(export: dict) -> dict:
    return {k: v for k, v in export.items() if k not in ("exported_at", "users")}


class TestDemoProjectFile:
    async def test_demo_survives_save_and_load(self, test_client, projects_dir, services_stubbed):
        resp = await test_client.post("/api/projects/create-demo", json={"name": "Demo"}, headers=ADMIN)
        assert resp.status_code == 201, resp.text
        pid = resp.json()["id"]
        first = (await test_client.get(f"/api/projects/{pid}/export", headers=ADMIN)).json()
        assert [s["name"] for s in first["screens"]][0] == "Overview"
        assert len(first["screen_templates"]) == 1
        assert len(first["jobs"]) == 3
        assert first["production_settings"]["plc_version_tag"] == "PLC.Version"
        assert first["service_config"]["overrides"]

        dirty = (await test_client.get("/api/projects/active/dirty", headers=ADMIN)).json()
        assert dirty["dirty"] is False, dirty

        resp = await test_client.post(f"/api/projects/{pid}/load", headers=ADMIN)
        assert resp.status_code == 200, resp.text
        second = (await test_client.get(f"/api/projects/{pid}/export", headers=ADMIN)).json()
        assert _comparable(second) == _comparable(first)

    async def test_trend_logging_follows_the_new_project(self, test_client, projects_dir, services_stubbed):
        # The trend service must see the new project's tags straight away, not
        # only after a restart (it used to read them before the request committed).
        from app.main import app

        resp = await test_client.post("/api/projects/create-demo", json={"name": "Demo"}, headers=ADMIN)
        assert resp.status_code == 201, resp.text
        trending = {t["name"] for t in app.state.trend_service._trending_tags}
        assert {"Machine.Speed", "Machine.Temperature"} <= trending

        resp = await test_client.post("/api/projects/create-blank", json={"name": "Blank"}, headers=ADMIN)
        assert resp.status_code == 201, resp.text
        assert app.state.trend_service._trending_tags == []

    async def test_blank_project_after_demo_drops_demo_settings(self, test_client, db_engine, projects_dir, services_stubbed):
        from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

        await test_client.post("/api/projects/create-demo", json={"name": "Demo"}, headers=ADMIN)
        resp = await test_client.post("/api/projects/create-blank", json={"name": "Blank"}, headers=ADMIN)
        assert resp.status_code == 201, resp.text
        factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
        async with factory() as session:
            assert (await session.execute(select(JobHistory))).first() is None
            plc = await session.get(AppSetting, "system.plc_version_tag")
            assert plc is None
