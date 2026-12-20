import json
import re
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_role
from app.core.database import get_db
from app.core.routing import CommitBeforeResponseRoute
from app.models.datasource import DataSource
from app.models.job import Job, JobHistory
from app.models.project import Project
from app.models.alarm import Alarm, AlarmHistory
from app.models.screen import Screen, ScreenTemplate
from app.models.tag import Tag, TagLabel, TagTemplate, tag_label_assignments
from app.services.tag_io import (
    TagFieldError,
    snapshot_fields_to_columns,
    snapshot_tag_defaults,
    tag_to_snapshot_fields,
)
from app.models.app_setting import AppSetting
from app.models.downtime_annotation import DowntimeAnnotation
from app.models.reason_code import ReasonCode
from app.models.user import User, UserRole
from app.services.demo_project import create_demo_resources
from app.services.project_defaults import (
    add_default_reason_codes_if_none,
    add_default_users_if_none,
)

router = APIRouter(prefix="/api/projects", tags=["projects"], route_class=CommitBeforeResponseRoute)

EXPORT_FORMAT_VERSION = "1.0"

BRANDING_KEYS = ["site_title", "nav_title", "favicon", "theme_accent", "theme_preset", "custom_themes"]

PRODUCTION_SETTINGS_KEYS = [
    "production.good_count_tag",
    "production.reject_fault_tags",
    "production.cycling_tag",
    "production.downtime_exception_tags",
    "production.target_rate",
    "production.machine_status_tag",
    "production.cycle_start_tag",
    "production.reset_tag",
    "production.alarm_marquee_speed",
]

# Keys that store JSON arrays/objects (need json.loads/json.dumps)
_PRODUCTION_JSON_KEYS = {"production.reject_fault_tags", "production.downtime_exception_tags"}

PREFERENCES_KEYS = ["default_screen_layout", "default_screen_resolution"]


# ─── Pydantic schemas ───


class ProjectCreate(BaseModel):
    name: str
    description: str | None = None
    version: str = "1.0.0"


class ProjectUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    version: str | None = None


class ProjectOut(BaseModel):
    id: int
    name: str
    description: str | None
    version: str
    is_active: bool = False
    has_snapshot: bool = False
    snapshot_saved_at: datetime | None = None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class ProjectDetail(ProjectOut):
    tag_count: int = 0
    screen_count: int = 0
    data_source_count: int = 0
    job_count: int = 0


class ImportOptions(BaseModel):
    name_override: str | None = None
    on_conflict: str = "skip"  # "skip" or "overwrite"


# ─── Import schemas ───

SECTION_KEYS = [
    "data_sources", "tag_labels", "tags", "tag_templates",
    "screens", "screen_templates", "jobs",
]

SECTION_LABELS = {
    "data_sources": "Data Sources",
    "tag_labels": "Tag Labels",
    "tags": "Tags",
    "tag_templates": "Tag Templates",
    "screens": "Screens",
    "screen_templates": "Screen Templates",
    "jobs": "Jobs",
}

SECTION_DEPENDS_ON: dict[str, list[str]] = {
    "data_sources": [],
    "tag_labels": [],
    "tags": ["data_sources", "tag_labels"],
    "tag_templates": [],
    "screens": [],
    "screen_templates": [],
    "jobs": [],
}


class SectionItemPreview(BaseModel):
    name: str
    conflict: bool = False
    conflict_project: str | None = None


class SectionPreview(BaseModel):
    key: str
    label: str
    count: int
    conflict_count: int = 0
    items: list[SectionItemPreview] = []
    depends_on: list[str] = []
    warnings: list[str] = []


class ImportPreviewResponse(BaseModel):
    format_version: str
    project_name: str
    project_version: str
    target_project_name: str | None = None
    sections: list[SectionPreview] = []
    dependency_warnings: list[str] = []


class ImportSectionResult(BaseModel):
    section: str
    created: int = 0
    updated: int = 0
    skipped: int = 0


class ImportResultResponse(BaseModel):
    project_id: int
    project_name: str
    results: list[ImportSectionResult] = []
    warnings: list[str] = []


# ─── Helpers ───

from app.core.config import settings
from app.core.paths import data_dir


def _get_projects_dir() -> Path:
    """Return the projects directory, configurable via HMI_PROJECTS_DIR."""
    if settings.projects_dir:
        p = Path(settings.projects_dir)
        return p if p.is_absolute() else Path.cwd() / p
    return data_dir() / "projects"


def _project_name_to_filename(name: str) -> str:
    """Convert a project name to its canonical .hmi.json filename."""
    safe_name = re.sub(r"[^\w\-]+", "_", name).strip("_").lower()
    return f"{safe_name}.hmi.json"


def _save_snapshot_to_disk(project_name: str, snapshot_data: dict) -> None:
    """Write a project snapshot to the projects/ directory as a .hmi.json file."""
    _get_projects_dir().mkdir(parents=True, exist_ok=True)
    path = _get_projects_dir() / _project_name_to_filename(project_name)
    path.write_text(json.dumps(snapshot_data, indent=2) + "\n", encoding="utf-8")


async def _set_active_project(session: AsyncSession, project_id: int) -> None:
    """Clear is_active on all projects, then set it on the given project."""
    await session.execute(update(Project).values(is_active=False))
    await session.execute(
        update(Project).where(Project.id == project_id).values(is_active=True)
    )


STARTING_PROJECT_NAME = "New Project"


async def ensure_starting_project(session: AsyncSession) -> None:
    """Give a new install something to sign in to. Called at startup.

    There is no seed step: when the database has no users, the four default
    users are added, and when it has no project at all, a blank project is
    made from whatever is in the database (nothing, on a new install) with the
    default reason codes, saved to the projects folder and made active. An
    install that already has projects and users is left alone. Does NOT commit.
    """
    await add_default_users_if_none(session)

    has_project = await session.scalar(select(Project.id).limit(1))
    if has_project is not None:
        return

    # Don't overwrite a project file already in the projects folder (for
    # example one kept from an earlier install)
    projects_dir = _get_projects_dir()
    name = STARTING_PROJECT_NAME
    n = 2
    while (projects_dir / _project_name_to_filename(name)).exists():
        name = f"{STARTING_PROJECT_NAME} {n}"
        n += 1

    await add_default_reason_codes_if_none(session)
    project = Project(name=name, source_filename=_project_name_to_filename(name))
    session.add(project)
    await session.flush()
    snapshot_data = await _build_snapshot(session, project)
    project.snapshot = json.dumps(snapshot_data)
    project.snapshot_saved_at = datetime.now(timezone.utc)
    await session.flush()
    _save_snapshot_to_disk(project.name, snapshot_data)
    await _set_active_project(session, project.id)
    await session.flush()


# ─── CRUD endpoints ───


@router.get("/", response_model=list[ProjectOut])
async def list_projects(session: AsyncSession = Depends(get_db)):
    result = await session.execute(select(Project).order_by(Project.name))
    projects = result.scalars().all()
    return [
        ProjectOut(
            id=p.id, name=p.name, description=p.description, version=p.version,
            is_active=p.is_active, has_snapshot=p.snapshot is not None,
            snapshot_saved_at=p.snapshot_saved_at,
            created_at=p.created_at, updated_at=p.updated_at,
        )
        for p in projects
    ]


@router.get("/active")
async def get_active_project(session: AsyncSession = Depends(get_db)):
    """Return the currently active project's id, name, and filename, or null if none."""
    result = await session.execute(select(Project).where(Project.is_active == True))  # noqa: E712
    project = result.scalar_one_or_none()
    if not project:
        return {"id": None, "name": None, "filename": None}
    return {"id": project.id, "name": project.name, "filename": project.source_filename}


def _snapshot_comparable(snapshot: dict) -> dict:
    """Strip volatile fields so two snapshots can be compared for equality."""
    s = {k: v for k, v in snapshot.items() if k not in ("exported_at", "project")}
    return s


def _summarize_item_diff(cur_item: dict, sav_item: dict) -> list[str]:
    """Return a list of human-readable field change descriptions."""
    diffs = []
    all_keys = sorted(set(list(cur_item) + list(sav_item)) - {"name"})
    for key in all_keys:
        old = sav_item.get(key)
        new = cur_item.get(key)
        if old != new:
            # Truncate long values (e.g. layout JSON)
            def _short(v: object) -> str:
                if v is None:
                    return "none"
                s = str(v)
                return s if len(s) <= 60 else s[:57] + "..."
            diffs.append(f"{key}: {_short(old)} → {_short(new)}")
    return diffs


def _diff_named_list(
    current: list[dict], saved: list[dict],
) -> dict | None:
    """Compare two lists of named items, returning detailed change info."""
    cur_by_name = {item["name"]: item for item in current}
    sav_by_name = {item["name"]: item for item in saved}
    cur_names = set(cur_by_name)
    sav_names = set(sav_by_name)
    added = sorted(cur_names - sav_names)
    removed = sorted(sav_names - cur_names)
    modified = []
    for name in sorted(cur_names & sav_names):
        if cur_by_name[name] != sav_by_name[name]:
            fields = _summarize_item_diff(cur_by_name[name], sav_by_name[name])
            modified.append({"name": name, "fields": fields})
    if not added and not removed and not modified:
        return None
    return {"added": added, "removed": removed, "modified": modified}


def _users_for_diff(snapshot: dict) -> list[dict]:
    """Users keyed by username, with the hash under 'password' so a change shows
    as "password changed" rather than as two hashes."""
    return [
        {
            "name": u.get("username"),
            "display_name": u.get("display_name"),
            "role": u.get("role"),
            "is_active": u.get("is_active", True),
            "password": u.get("hashed_password"),
        }
        for u in snapshot.get("users", [])
    ]


def _build_changes(current: dict, saved: dict) -> list[dict]:
    """Build a human-readable list of changes between current and saved snapshots."""
    changes: list[dict] = []
    section_labels = {
        "tags": "Tags",
        "screens": "Screens",
        "data_sources": "Data Sources",
        "jobs": "Jobs",
        "tag_templates": "Tag Templates",
        "screen_templates": "Screen Templates",
        "tag_labels": "Tag Labels",
    }
    for key, label in section_labels.items():
        cur_items = current.get(key, [])
        sav_items = saved.get(key, [])
        if key == "tags":
            # A project saved before a tag setting was added has no value for it.
            # Count that as the default, so the project doesn't look changed.
            defaults = snapshot_tag_defaults()
            sav_items = [{**defaults, **item} for item in sav_items]
        diff = _diff_named_list(cur_items, sav_items)
        if diff:
            changes.append({"section": label, **diff})

    user_diff = _diff_named_list(_users_for_diff(current), _users_for_diff(saved))
    if user_diff:
        for item in user_diff["modified"]:
            item["fields"] = [
                "password changed" if f.startswith("password:") else f
                for f in item["fields"]
            ]
        changes.append({"section": "Users", **user_diff})

    cur_branding = current.get("branding", {})
    sav_branding = saved.get("branding", {})
    if cur_branding != sav_branding:
        modified = []
        for k in sorted(set(list(cur_branding) + list(sav_branding))):
            old, new = sav_branding.get(k), cur_branding.get(k)
            if old != new:
                modified.append({
                    "name": k,
                    "fields": [f"{old or 'none'} → {new or 'none'}"],
                })
        changes.append({
            "section": "Branding",
            "added": [], "removed": [],
            "modified": modified,
        })
    return changes


@router.get("/active/dirty")
async def get_active_project_dirty(session: AsyncSession = Depends(get_db)):
    """Check if the current HMI state differs from the active project's saved snapshot."""
    result = await session.execute(select(Project).where(Project.is_active == True))  # noqa: E712
    project = result.scalar_one_or_none()
    if not project:
        return {"dirty": False, "changes": []}
    if not project.snapshot:
        return {"dirty": True, "changes": []}
    saved = json.loads(project.snapshot)
    current = await _build_snapshot(session, project)
    changes = _build_changes(current, saved)
    return {"dirty": len(changes) > 0, "changes": changes}


@router.post("/", response_model=ProjectOut, status_code=status.HTTP_201_CREATED)
async def create_project(
    body: ProjectCreate,
    session: AsyncSession = Depends(get_db),
    _user: User = Depends(require_role(UserRole.ENGINEER, UserRole.DESIGNER)),
):
    existing = await session.execute(select(Project).where(Project.name == body.name))
    if existing.scalar_one_or_none():
        raise HTTPException(status_code=409, detail="Project name already exists")
    project = Project(**body.model_dump())
    session.add(project)
    await session.flush()

    # Save an empty snapshot so the project can be loaded later
    empty_snapshot = {
        "format_version": EXPORT_FORMAT_VERSION,
        "project": {"name": project.name, "description": project.description, "version": project.version},
        "data_sources": [], "tag_labels": [], "tags": [], "tag_templates": [],
        "screens": [], "screen_templates": [], "jobs": [],
    }
    project.snapshot = json.dumps(empty_snapshot)
    project.snapshot_saved_at = datetime.now(timezone.utc)
    await session.flush()
    _save_snapshot_to_disk(project.name, empty_snapshot)

    return ProjectOut(
        id=project.id, name=project.name, description=project.description, version=project.version,
        is_active=project.is_active, has_snapshot=True, snapshot_saved_at=project.snapshot_saved_at,
        created_at=project.created_at, updated_at=project.updated_at,
    )


@router.get("/files")
async def list_project_files(
    session: AsyncSession = Depends(get_db),
    _user: User = Depends(require_role(UserRole.ENGINEER, UserRole.DESIGNER)),
):
    """List .hmi.json files in the projects directory."""
    projects_dir = _get_projects_dir()
    if not projects_dir.is_dir():
        return {"files": []}

    # Determine which file is currently active
    result = await session.execute(select(Project).where(Project.is_active == True))  # noqa: E712
    active_project = result.scalar_one_or_none()
    active_filename = active_project.source_filename if active_project else None

    files = []
    for f in sorted(projects_dir.glob("*.hmi.json")):
        stat = f.stat()
        try:
            raw = json.loads(f.read_text(encoding="utf-8"))
            proj = raw.get("project", {})
            name = proj.get("name", f.stem)
            version = proj.get("version", "")
            description = proj.get("description") or ""
            tag_count = len(raw.get("tags", []))
            screen_count = len(raw.get("screens", []))
            data_source_count = len(raw.get("data_sources", []))
            job_count = len(raw.get("jobs", []))
        except Exception:
            name = f.stem
            version = ""
            description = ""
            tag_count = screen_count = data_source_count = job_count = 0
        files.append({
            "filename": f.name,
            "project_name": name,
            "version": version,
            "description": description,
            "size_bytes": stat.st_size,
            "modified_at": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
            "tag_count": tag_count,
            "screen_count": screen_count,
            "data_source_count": data_source_count,
            "job_count": job_count,
            "is_active": f.name == active_filename,
        })
    return {"files": files}


@router.get("/files/{filename}/download")
async def download_project_file(
    filename: str,
    _user: User = Depends(require_role(UserRole.ENGINEER, UserRole.DESIGNER)),
):
    """Download a .hmi.json file from the projects directory."""
    projects_dir = _get_projects_dir()
    file_path = projects_dir / filename
    if not file_path.resolve().parent == projects_dir.resolve():
        raise HTTPException(status_code=400, detail="Invalid filename")
    if not file_path.is_file():
        raise HTTPException(status_code=404, detail="File not found")

    data = file_path.read_text(encoding="utf-8")
    return JSONResponse(
        content=json.loads(data),
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.delete("/files/{filename}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_project_file(
    filename: str,
    session: AsyncSession = Depends(get_db),
    _user: User = Depends(require_role(UserRole.DESIGNER)),
):
    """Delete a .hmi.json file from the projects directory."""
    projects_dir = _get_projects_dir()
    file_path = projects_dir / filename
    if not file_path.resolve().parent == projects_dir.resolve():
        raise HTTPException(status_code=400, detail="Invalid filename")
    if not file_path.is_file():
        raise HTTPException(status_code=404, detail="File not found")

    # Refuse to delete the currently active project's file
    result = await session.execute(select(Project).where(Project.is_active == True))  # noqa: E712
    active_project = result.scalar_one_or_none()
    if active_project and active_project.source_filename == filename:
        raise HTTPException(status_code=409, detail="Cannot delete the currently active project")

    file_path.unlink()

    # Clean up any DB project record referencing this file
    await session.execute(
        delete(Project).where(Project.source_filename == filename)
    )


@router.get("/{project_id}", response_model=ProjectDetail)
async def get_project(project_id: int, session: AsyncSession = Depends(get_db)):
    project = await session.get(Project, project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    # Count resources from the stored snapshot (not the live DB)
    tag_count = screen_count = ds_count = job_count = 0
    if project.snapshot:
        try:
            snap = json.loads(project.snapshot)
            tag_count = len(snap.get("tags", []))
            screen_count = len(snap.get("screens", []))
            ds_count = len(snap.get("data_sources", []))
            job_count = len(snap.get("jobs", []))
        except (json.JSONDecodeError, TypeError):
            pass

    return ProjectDetail(
        id=project.id,
        name=project.name,
        description=project.description,
        version=project.version,
        has_snapshot=project.snapshot is not None,
        snapshot_saved_at=project.snapshot_saved_at,
        created_at=project.created_at,
        updated_at=project.updated_at,
        tag_count=tag_count,
        screen_count=screen_count,
        data_source_count=ds_count,
        job_count=job_count,
    )


@router.put("/{project_id}", response_model=ProjectOut)
async def update_project(
    project_id: int,
    body: ProjectUpdate,
    session: AsyncSession = Depends(get_db),
    _user: User = Depends(require_role(UserRole.ENGINEER, UserRole.DESIGNER)),
):
    project = await session.get(Project, project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    for key, val in body.model_dump(exclude_unset=True).items():
        setattr(project, key, val)
    await session.flush()
    return project


@router.delete("/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_project(
    project_id: int,
    session: AsyncSession = Depends(get_db),
    _user: User = Depends(require_role(UserRole.DESIGNER)),
):
    project = await session.get(Project, project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    await session.delete(project)




# ─── Export ───


def _safe_json_parse(val: str | None, default=None):
    if val is None:
        return default
    try:
        return json.loads(val)
    except (json.JSONDecodeError, TypeError):
        return default


async def _build_snapshot(session: AsyncSession, project: Project) -> dict:
    """Build a full HMI snapshot dict from all resources in the database."""
    ds_result = await session.execute(select(DataSource))
    data_sources = []
    ds_id_map: dict[int, str] = {}
    for ds in ds_result.scalars().all():
        ds_id_map[ds.id] = ds.name
        data_sources.append({
            "name": ds.name,
            "protocol": ds.protocol.value,
            "enabled": ds.enabled,
            "config": _safe_json_parse(ds.config, {}),
        })

    label_result = await session.execute(select(TagLabel))
    tag_labels = []
    for lbl in label_result.scalars().all():
        tag_labels.append({
            "name": lbl.name,
            "color": lbl.color,
            "description": lbl.description,
        })

    tag_result = await session.execute(select(Tag).where(Tag.is_system != True).order_by(Tag.name))
    tags = []
    for tag in tag_result.scalars().all():
        # Tag settings come from tag_io, shared with the tag CSV export, so a new
        # tag setting is saved in project files too.
        settings = tag_to_snapshot_fields(tag)
        tags.append({
            "name": tag.name,
            "display_name": settings.pop("display_name"),
            "description": settings.pop("description"),
            "data_source_name": ds_id_map.get(tag.data_source_id),
            # Same key order as older project files, so saved files diff cleanly
            "address": settings.pop("address"),
            **settings,
            "labels": [lbl.name for lbl in tag.labels],
        })

    tt_result = await session.execute(select(TagTemplate))
    tag_templates = []
    for tt in tt_result.scalars().all():
        tag_templates.append({
            "name": tt.name,
            "description": tt.description,
            "fields": _safe_json_parse(tt.fields, []),
        })

    scr_result = await session.execute(select(Screen).order_by(Screen.sort_order))
    screens = []
    for scr in scr_result.scalars().all():
        screens.append({
            "name": scr.name,
            "slug": scr.slug,
            "layout": _safe_json_parse(scr.layout, []),
            "layout_mode": scr.layout_mode,
            "target_resolution": _safe_json_parse(scr.target_resolution),
            "sort_order": scr.sort_order,
            "is_default": scr.is_default,
        })

    st_result = await session.execute(select(ScreenTemplate))
    screen_templates = []
    for st in st_result.scalars().all():
        screen_templates.append({
            "name": st.name,
            "description": st.description,
            "layout": _safe_json_parse(st.layout, []),
            "placeholders": _safe_json_parse(st.placeholders, []),
        })

    job_result = await session.execute(select(Job))
    jobs = []
    for job in job_result.scalars().all():
        jobs.append({
            "name": job.name,
            "description": job.description,
            "setpoints": _safe_json_parse(job.setpoints, {}),
            "download_conditions": _safe_json_parse(job.download_conditions),
        })

    # Reason codes
    rc_result = await session.execute(select(ReasonCode).where(ReasonCode.is_active == True).order_by(ReasonCode.sort_order))
    reason_codes = []
    for rc in rc_result.scalars().all():
        reason_codes.append({
            "code": rc.code,
            "description": rc.description,
            "category": rc.category,
            "sort_order": rc.sort_order,
        })

    # Users (with password hashes, so a project opened on another HMI keeps
    # the same sign-ins)
    user_result = await session.execute(select(User).order_by(User.username))
    users = [
        {
            "username": u.username,
            "display_name": u.display_name,
            "role": u.role.value,
            "is_active": u.is_active,
            "hashed_password": u.hashed_password,
        }
        for u in user_result.scalars().all()
    ]

    # Branding settings
    branding_result = await session.execute(
        select(AppSetting).where(AppSetting.key.in_(BRANDING_KEYS))
    )
    branding = {}
    for s in branding_result.scalars().all():
        if s.value:
            if s.key == "custom_themes":
                branding[s.key] = _safe_json_parse(s.value) or {}
            else:
                branding[s.key] = s.value

    # Service config
    service_config_result = await session.execute(
        select(AppSetting).where(AppSetting.key == "service.config")
    )
    service_config_row = service_config_result.scalar_one_or_none()
    service_config = _safe_json_parse(service_config_row.value) if service_config_row and service_config_row.value else None

    # Production settings (tag bindings for reporting/OEE + PLC version)
    all_prod_keys = PRODUCTION_SETTINGS_KEYS + ["system.plc_version_tag"]
    prod_result = await session.execute(
        select(AppSetting).where(AppSetting.key.in_(all_prod_keys))
    )
    production_settings: dict = {}
    for s in prod_result.scalars().all():
        if s.value is not None:
            if s.key == "system.plc_version_tag":
                production_settings["plc_version_tag"] = s.value
            elif s.key in _PRODUCTION_JSON_KEYS:
                short_key = s.key.removeprefix("production.")
                production_settings[short_key] = _safe_json_parse(s.value, [])
            else:
                short_key = s.key.removeprefix("production.")
                production_settings[short_key] = s.value

    # Application preferences (default screen layout/resolution)
    pref_result = await session.execute(
        select(AppSetting).where(AppSetting.key.in_(PREFERENCES_KEYS))
    )
    preferences: dict = {}
    for s in pref_result.scalars().all():
        if s.value is not None:
            preferences[s.key] = s.value

    return {
        "format_version": EXPORT_FORMAT_VERSION,
        "project": {
            "name": project.name,
            "description": project.description,
            "version": project.version,
        },
        "exported_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "branding": branding,
        "production_settings": production_settings,
        "preferences": preferences,
        "service_config": service_config,
        "data_sources": data_sources,
        "tag_labels": tag_labels,
        "tags": tags,
        "tag_templates": tag_templates,
        "screens": screens,
        "screen_templates": screen_templates,
        "jobs": jobs,
        "reason_codes": reason_codes,
        "users": users,
    }


async def _wipe_all_resources(session: AsyncSession):
    """Delete all HMI resources from the database."""
    await session.execute(delete(DowntimeAnnotation))
    await session.execute(delete(AlarmHistory))
    await session.execute(delete(Alarm))
    await session.execute(delete(tag_label_assignments))
    # Preserve system tags during wipe
    await session.execute(delete(Tag).where(Tag.is_system != True))
    for model in [Screen, JobHistory, Job, TagTemplate, ScreenTemplate, TagLabel, DataSource, ReasonCode]:
        await session.execute(delete(model))
    # Clear project-level app_settings (production settings incl. PLC version tag, preferences)
    await session.execute(delete(AppSetting).where(AppSetting.key.in_(PRODUCTION_SETTINGS_KEYS + ["system.plc_version_tag"])))
    await session.execute(delete(AppSetting).where(AppSetting.key.in_(PREFERENCES_KEYS)))
    await session.flush()


async def _restore_production_settings(session: AsyncSession, data: dict) -> None:
    """Restore production_settings from a snapshot dict into app_settings.

    Also handles backward compat: old snapshots stored plc_version_tag under
    system_settings instead of production_settings.
    """
    production_settings = dict(data.get("production_settings", {}))

    # Backward compat: migrate plc_version_tag from old system_settings section
    old_sys = data.get("system_settings", {})
    if "plc_version_tag" not in production_settings and old_sys.get("system.plc_version_tag"):
        production_settings["plc_version_tag"] = old_sys["system.plc_version_tag"]

    all_keys = PRODUCTION_SETTINGS_KEYS + ["system.plc_version_tag"]
    await session.execute(delete(AppSetting).where(AppSetting.key.in_(all_keys)))
    await session.flush()
    for short_key, val in production_settings.items():
        if short_key == "plc_version_tag":
            if val is not None:
                session.add(AppSetting(key="system.plc_version_tag", value=str(val)))
            continue
        db_key = f"production.{short_key}"
        if db_key not in PRODUCTION_SETTINGS_KEYS:
            continue
        if db_key in _PRODUCTION_JSON_KEYS and isinstance(val, list):
            session.add(AppSetting(key=db_key, value=json.dumps(val)))
        elif val is not None:
            session.add(AppSetting(key=db_key, value=str(val)))


async def _restore_preferences(session: AsyncSession, data: dict) -> None:
    """Restore preferences from a snapshot dict into app_settings."""
    preferences = data.get("preferences", {})
    await session.execute(delete(AppSetting).where(AppSetting.key.in_(PREFERENCES_KEYS)))
    await session.flush()
    for key, val in preferences.items():
        if key in PREFERENCES_KEYS and val is not None:
            session.add(AppSetting(key=key, value=str(val)))


async def _restore_users(session: AsyncSession, data: dict) -> None:
    """Replace the users with the ones saved in a project file.

    A file with no users (saved before users were part of projects) keeps the
    current users, so opening it never locks anyone out; they are written into
    the file on the next save.
    """
    items = data.get("users") or []
    valid = []
    for item in items:
        try:
            role = UserRole(item["role"])
        except (KeyError, ValueError):
            continue
        if not item.get("username") or not item.get("hashed_password"):
            continue
        valid.append((item, role))
    if not valid:
        return
    await session.execute(delete(User))
    await session.flush()
    seen: set[str] = set()
    for item, role in valid:
        if item["username"] in seen:
            continue
        seen.add(item["username"])
        session.add(User(
            username=item["username"],
            display_name=item.get("display_name") or item["username"],
            hashed_password=item["hashed_password"],
            role=role,
            is_active=item.get("is_active", True),
        ))
    await session.flush()


@router.get("/{project_id}/export")
async def export_project(
    project_id: int,
    session: AsyncSession = Depends(get_db),
    _user: User = Depends(require_role(UserRole.ENGINEER, UserRole.DESIGNER)),
):
    """Export a full snapshot of ALL HMI resources as a downloadable JSON file."""
    project = await session.get(Project, project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    export_data = await _build_snapshot(session, project)
    filename = f"{project.name}.hmi.json"

    return JSONResponse(
        content=export_data,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
        },
    )


@router.post("/{project_id}/save")
async def save_project(
    project_id: int,
    session: AsyncSession = Depends(get_db),
    _user: User = Depends(require_role(UserRole.ENGINEER, UserRole.DESIGNER)),
):
    """Save the current HMI state as this project's snapshot."""
    project = await session.get(Project, project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    snapshot_data = await _build_snapshot(session, project)
    project.snapshot = json.dumps(snapshot_data)
    project.snapshot_saved_at = datetime.now(timezone.utc)
    if not project.source_filename:
        project.source_filename = _project_name_to_filename(project.name)
    await session.flush()
    _save_snapshot_to_disk(project.name, snapshot_data)
    return {"status": "saved", "snapshot_saved_at": project.snapshot_saved_at.isoformat()}


@router.post("/{project_id}/load")
async def load_project(
    project_id: int,
    request: Request,
    session: AsyncSession = Depends(get_db),
    _user: User = Depends(require_role(UserRole.ENGINEER, UserRole.DESIGNER)),
):
    """Load a project's snapshot, replacing all current HMI resources."""
    from app.services.tag_engine import tag_engine

    project = await session.get(Project, project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    if not project.snapshot:
        raise HTTPException(status_code=400, detail="Project has no saved snapshot")

    data = json.loads(project.snapshot)

    # Wipe everything
    await _wipe_all_resources(session)

    # Import all sections from snapshot
    pid = project.id
    ds_name_map: dict[str, int] = {}
    label_name_map: dict[str, int] = {}

    ds_items = data.get("data_sources", [])
    if ds_items:
        ds_name_map, _ = await _import_data_sources(ds_items, pid, session, "overwrite", {})

    label_items = data.get("tag_labels", [])
    if label_items:
        label_name_map, _ = await _import_tag_labels(label_items, pid, session, "overwrite", {})

    tag_items = data.get("tags", [])
    if tag_items:
        await _import_tags(tag_items, pid, session, "overwrite", {}, ds_name_map, label_name_map)

    tt_items = data.get("tag_templates", [])
    if tt_items:
        await _import_tag_templates(tt_items, pid, session, "overwrite", {})

    scr_items = data.get("screens", [])
    if scr_items:
        await _import_screens(scr_items, pid, session, "overwrite", {})

    st_items = data.get("screen_templates", [])
    if st_items:
        await _import_screen_templates(st_items, pid, session, "overwrite", {})

    job_items = data.get("jobs", [])
    if job_items:
        await _import_jobs(job_items, pid, session, "overwrite", {})

    # Restore reason codes from snapshot, or add the defaults
    rc_items = data.get("reason_codes", [])
    if rc_items:
        for rc_data in rc_items:
            session.add(ReasonCode(
                code=rc_data["code"],
                description=rc_data.get("description"),
                category=rc_data.get("category"),
                sort_order=rc_data.get("sort_order", 0),
            ))
        await session.flush()
    else:
        await add_default_reason_codes_if_none(session)

    # Restore branding settings
    branding = data.get("branding", {})
    if branding:
        # Clear existing branding
        await session.execute(delete(AppSetting).where(AppSetting.key.in_(BRANDING_KEYS)))
        await session.flush()
        for key in BRANDING_KEYS:
            val = branding.get(key)
            if val is not None:
                if key == "custom_themes" and isinstance(val, dict):
                    session.add(AppSetting(key=key, value=json.dumps(val)))
                else:
                    session.add(AppSetting(key=key, value=str(val)))

    # Restore service config
    service_config = data.get("service_config")
    await session.execute(delete(AppSetting).where(AppSetting.key == "service.config"))
    await session.flush()
    if service_config:
        session.add(AppSetting(key="service.config", value=json.dumps(service_config)))

    # Restore production settings (includes plc_version_tag) and preferences
    await _restore_production_settings(session, data)
    await _restore_preferences(session, data)
    await _restore_users(session, data)

    await session.flush()

    await _set_active_project(session, project.id)

    # Reload tag engine, alarm service, and trend service so in-memory state matches new DB
    await tag_engine.reload(session)
    await request.app.state.alarm_service.load_alarm_configs(session)
    request.app.state.alarm_service.broadcast_alarms_snapshot()
    await request.app.state.trend_service.load_trending_tags(session)

    return {"status": "loaded", "project_name": project.name}


@router.post("/create-blank", response_model=ProjectOut, status_code=status.HTTP_201_CREATED)
async def create_blank_project(
    body: ProjectCreate,
    request: Request,
    session: AsyncSession = Depends(get_db),
    _user: User = Depends(require_role(UserRole.ENGINEER, UserRole.DESIGNER)),
):
    """Create a new project and wipe all current HMI resources."""
    from app.services.tag_engine import tag_engine

    existing = await session.execute(select(Project).where(Project.name == body.name))
    if existing.scalar_one_or_none():
        raise HTTPException(status_code=409, detail="Project name already exists")

    project = Project(**body.model_dump())
    project.source_filename = _project_name_to_filename(body.name)
    session.add(project)
    await session.flush()

    # Wipe all resources
    await _wipe_all_resources(session)

    # Seed default reason codes for the new blank project
    await add_default_reason_codes_if_none(session)

    # Save snapshot (includes default reason codes)
    snapshot_data = await _build_snapshot(session, project)
    empty_snapshot = snapshot_data
    project.snapshot = json.dumps(empty_snapshot)
    project.snapshot_saved_at = datetime.now(timezone.utc)
    await session.flush()
    _save_snapshot_to_disk(project.name, empty_snapshot)

    await _set_active_project(session, project.id)

    await tag_engine.reload(session)
    await request.app.state.alarm_service.load_alarm_configs(session)
    request.app.state.alarm_service.broadcast_alarms_snapshot()
    await request.app.state.trend_service.load_trending_tags(session)

    return ProjectOut(
        id=project.id, name=project.name, description=project.description, version=project.version,
        is_active=True, has_snapshot=True, snapshot_saved_at=project.snapshot_saved_at,
        created_at=project.created_at, updated_at=project.updated_at,
    )


@router.post("/create-demo", response_model=ProjectOut, status_code=status.HTTP_201_CREATED)
async def create_demo_project(
    body: ProjectCreate,
    request: Request,
    session: AsyncSession = Depends(get_db),
    _user: User = Depends(require_role(UserRole.ENGINEER, UserRole.DESIGNER)),
):
    """Create a new project with demo packaging machine data."""
    from app.services.tag_engine import tag_engine

    existing = await session.execute(select(Project).where(Project.name == body.name))
    if existing.scalar_one_or_none():
        raise HTTPException(status_code=409, detail="Project name already exists")

    project = Project(**body.model_dump())
    project.source_filename = _project_name_to_filename(body.name)
    session.add(project)
    await session.flush()

    # Wipe all resources, then create demo data + default reason codes
    await _wipe_all_resources(session)
    await create_demo_resources(session)
    await add_default_reason_codes_if_none(session)
    await session.flush()

    # Save snapshot of demo state
    snapshot_data = await _build_snapshot(session, project)
    project.snapshot = json.dumps(snapshot_data)
    project.snapshot_saved_at = datetime.now(timezone.utc)
    await session.flush()
    _save_snapshot_to_disk(project.name, snapshot_data)

    await _set_active_project(session, project.id)

    await tag_engine.reload(session)
    await request.app.state.alarm_service.load_alarm_configs(session)
    request.app.state.alarm_service.broadcast_alarms_snapshot()
    await request.app.state.trend_service.load_trending_tags(session)

    return ProjectOut(
        id=project.id, name=project.name, description=project.description, version=project.version,
        is_active=True, has_snapshot=True, snapshot_saved_at=project.snapshot_saved_at,
        created_at=project.created_at, updated_at=project.updated_at,
    )


# ─── Import helpers ───


def _extract_tag_names_from_layout(layout: list[dict]) -> set[str]:
    """Extract all tag name references from a screen layout."""
    names: set[str] = set()
    for widget in layout:
        for field in ("visibleTag", "enabledTag"):
            if widget.get(field):
                names.add(widget[field])
        props = widget.get("props", {})
        for field in ("tag", "availabilityTag", "performanceTag", "qualityTag", "oeeTag"):
            if props.get(field):
                names.add(props[field])
        for field in ("controls", "tags"):
            for item in props.get(field, []):
                if isinstance(item, dict) and item.get("tag"):
                    names.add(item["tag"])
    return names


async def _get_existing_names(
    session: AsyncSession,
    model,
    name_col: str,
    names: set[str],
) -> dict[str, tuple[int, str | None]]:
    """Batch-query existing items by name, returning {name: (id, project_name)}."""
    if not names:
        return {}
    col = getattr(model, name_col)
    query = select(model.id, col, Project.name).outerjoin(
        Project, model.project_id == Project.id
    ).where(col.in_(names))
    rows = (await session.execute(query)).all()
    return {getattr(row, name_col) if hasattr(row, name_col) else row[1]: (row[0], row[2]) for row in rows}


async def _get_existing_names_simple(
    session: AsyncSession,
    model,
    names: set[str],
) -> dict[str, tuple[int, str | None]]:
    """Batch-query existing items by name column, returning {name: (id, project_name)}."""
    if not names:
        return {}
    query = select(model.id, model.name, Project.name.label("pname")).outerjoin(
        Project, model.project_id == Project.id
    ).where(model.name.in_(names))
    rows = (await session.execute(query)).all()
    return {row[1]: (row[0], row[2]) for row in rows}


async def _get_existing_screen_slugs(
    session: AsyncSession,
    slugs: set[str],
) -> dict[str, tuple[int, str | None]]:
    """Batch-query existing screens by slug, returning {slug: (id, project_name)}."""
    if not slugs:
        return {}
    query = select(Screen.id, Screen.slug, Project.name.label("pname")).outerjoin(
        Project, Screen.project_id == Project.id
    ).where(Screen.slug.in_(slugs))
    rows = (await session.execute(query)).all()
    return {row[1]: (row[0], row[2]) for row in rows}


async def _get_existing_job_names(
    session: AsyncSession,
    names: set[str],
    project_id: int | None,
) -> dict[str, tuple[int, str | None]]:
    """Batch-query existing jobs by name within a project."""
    if not names or project_id is None:
        return {}
    query = select(Job.id, Job.name, Project.name.label("pname")).outerjoin(
        Project, Job.project_id == Project.id
    ).where(Job.name.in_(names), Job.project_id == project_id)
    rows = (await session.execute(query)).all()
    return {row[1]: (row[0], row[2]) for row in rows}


# ─── Import: per-section importers ───


async def _import_data_sources(
    items: list[dict], pid: int, session: AsyncSession,
    conflict_mode: str, existing: dict[str, tuple[int, str | None]],
) -> tuple[dict[str, int], ImportSectionResult]:
    result = ImportSectionResult(section="data_sources")
    name_map: dict[str, int] = {}
    for ds_data in items:
        ds_name = ds_data["name"]
        if ds_name in existing:
            ds_id, _ = existing[ds_name]
            if conflict_mode == "overwrite":
                ds = await session.get(DataSource, ds_id)
                if ds:
                    ds.protocol = ds_data["protocol"]
                    ds.enabled = ds_data.get("enabled", True)
                    ds.config = json.dumps(ds_data.get("config", {}))
                    ds.project_id = pid
                    result.updated += 1
                    name_map[ds_name] = ds_id
            else:
                result.skipped += 1
                name_map[ds_name] = ds_id
        else:
            ds = DataSource(
                name=ds_name,
                protocol=ds_data["protocol"],
                enabled=ds_data.get("enabled", True),
                config=json.dumps(ds_data.get("config", {})),
                project_id=pid,
            )
            session.add(ds)
            await session.flush()
            result.created += 1
            name_map[ds_name] = ds.id
    return name_map, result


async def _import_tag_labels(
    items: list[dict], pid: int, session: AsyncSession,
    conflict_mode: str, existing: dict[str, tuple[int, str | None]],
) -> tuple[dict[str, int], ImportSectionResult]:
    result = ImportSectionResult(section="tag_labels")
    name_map: dict[str, int] = {}
    for lbl_data in items:
        lbl_name = lbl_data["name"]
        if lbl_name in existing:
            lbl_id, _ = existing[lbl_name]
            if conflict_mode == "overwrite":
                lbl = await session.get(TagLabel, lbl_id)
                if lbl:
                    lbl.color = lbl_data.get("color")
                    lbl.description = lbl_data.get("description")
                    lbl.project_id = pid
                    result.updated += 1
                    name_map[lbl_name] = lbl_id
            else:
                result.skipped += 1
                name_map[lbl_name] = lbl_id
        else:
            lbl = TagLabel(
                name=lbl_name,
                color=lbl_data.get("color"),
                description=lbl_data.get("description"),
                project_id=pid,
            )
            session.add(lbl)
            await session.flush()
            result.created += 1
            name_map[lbl_name] = lbl.id
    return name_map, result


async def _import_tags(
    items: list[dict], pid: int, session: AsyncSession,
    conflict_mode: str, existing: dict[str, tuple[int, str | None]],
    ds_name_map: dict[str, int], label_name_map: dict[str, int],
) -> ImportSectionResult:
    result = ImportSectionResult(section="tags")
    # Build complete ds name→id map from the import + existing database
    all_ds = dict(ds_name_map)
    if not all_ds:
        # Look up all data sources so we can resolve names
        ds_rows = (await session.execute(select(DataSource.id, DataSource.name))).all()
        for row in ds_rows:
            if row[1] not in all_ds:
                all_ds[row[1]] = row[0]

    # Build complete label name→id map
    all_labels = dict(label_name_map)
    if not all_labels:
        lbl_rows = (await session.execute(select(TagLabel.id, TagLabel.name))).all()
        for row in lbl_rows:
            if row[1] not in all_labels:
                all_labels[row[1]] = row[0]

    for tag_data in items:
        tag_name = tag_data["name"]
        # Skip system tags — they are managed by the engine
        if tag_name.startswith("$"):
            result.skipped += 1
            continue
        ds_id = all_ds.get(tag_data.get("data_source_name")) if tag_data.get("data_source_name") else None
        if "display_name" not in tag_data:
            # Older project files kept the display name in "description"
            # and the description in "long_description"
            tag_data = {
                **tag_data,
                "display_name": tag_data.get("description"),
                "description": tag_data.get("long_description"),
            }
        try:
            columns = snapshot_fields_to_columns(tag_data)
        except TagFieldError as e:
            raise HTTPException(status_code=400, detail=f"Tag {tag_name}: {e}") from e

        if tag_name in existing:
            tag_id, _ = existing[tag_name]
            if conflict_mode == "overwrite":
                tag = await session.get(Tag, tag_id)
                if tag:
                    for key, value in columns.items():
                        setattr(tag, key, value)
                    tag.data_source_id = ds_id
                    tag.project_id = pid
                    # Re-assign labels: clear existing, add new
                    await session.execute(
                        tag_label_assignments.delete().where(tag_label_assignments.c.tag_id == tag_id)
                    )
                    for lbl_name in tag_data.get("labels", []):
                        lbl_id = all_labels.get(lbl_name)
                        if lbl_id:
                            await session.execute(
                                tag_label_assignments.insert().values(tag_id=tag_id, label_id=lbl_id)
                            )
                    result.updated += 1
            else:
                result.skipped += 1
        else:
            tag = Tag(
                name=tag_name,
                data_source_id=ds_id,
                project_id=pid,
                **columns,
            )
            session.add(tag)
            await session.flush()
            for lbl_name in tag_data.get("labels", []):
                lbl_id = all_labels.get(lbl_name)
                if lbl_id:
                    await session.execute(
                        tag_label_assignments.insert().values(tag_id=tag.id, label_id=lbl_id)
                    )
            result.created += 1
    return result


async def _import_tag_templates(
    items: list[dict], pid: int, session: AsyncSession,
    conflict_mode: str, existing: dict[str, tuple[int, str | None]],
) -> ImportSectionResult:
    result = ImportSectionResult(section="tag_templates")
    for tt_data in items:
        tt_name = tt_data["name"]
        if tt_name in existing:
            tt_id, _ = existing[tt_name]
            if conflict_mode == "overwrite":
                tt = await session.get(TagTemplate, tt_id)
                if tt:
                    tt.description = tt_data.get("description")
                    tt.fields = json.dumps(tt_data.get("fields", []))
                    tt.project_id = pid
                    result.updated += 1
            else:
                result.skipped += 1
        else:
            tt = TagTemplate(
                name=tt_name,
                description=tt_data.get("description"),
                fields=json.dumps(tt_data.get("fields", [])),
                project_id=pid,
            )
            session.add(tt)
            result.created += 1
    await session.flush()
    return result


async def _import_screens(
    items: list[dict], pid: int, session: AsyncSession,
    conflict_mode: str, existing: dict[str, tuple[int, str | None]],
) -> ImportSectionResult:
    result = ImportSectionResult(section="screens")
    for scr_data in items:
        slug = scr_data["slug"]
        if slug in existing:
            scr_id, _ = existing[slug]
            if conflict_mode == "overwrite":
                scr = await session.get(Screen, scr_id)
                if scr:
                    scr.name = scr_data["name"]
                    scr.layout = json.dumps(scr_data.get("layout", []))
                    scr.layout_mode = scr_data.get("layout_mode", "absolute")
                    scr.target_resolution = json.dumps(scr_data["target_resolution"]) if scr_data.get("target_resolution") else None
                    scr.sort_order = scr_data.get("sort_order", 0)
                    scr.is_default = scr_data.get("is_default", False)
                    scr.project_id = pid
                    result.updated += 1
            else:
                result.skipped += 1
        else:
            scr = Screen(
                name=scr_data["name"],
                slug=slug,
                layout=json.dumps(scr_data.get("layout", [])),
                layout_mode=scr_data.get("layout_mode", "absolute"),
                target_resolution=json.dumps(scr_data["target_resolution"]) if scr_data.get("target_resolution") else None,
                sort_order=scr_data.get("sort_order", 0),
                is_default=scr_data.get("is_default", False),
                project_id=pid,
            )
            session.add(scr)
            result.created += 1
    await session.flush()
    return result


async def _import_screen_templates(
    items: list[dict], pid: int, session: AsyncSession,
    conflict_mode: str, existing: dict[str, tuple[int, str | None]],
) -> ImportSectionResult:
    result = ImportSectionResult(section="screen_templates")
    for st_data in items:
        st_name = st_data["name"]
        if st_name in existing:
            st_id, _ = existing[st_name]
            if conflict_mode == "overwrite":
                st = await session.get(ScreenTemplate, st_id)
                if st:
                    st.description = st_data.get("description")
                    st.layout = json.dumps(st_data.get("layout", []))
                    st.placeholders = json.dumps(st_data.get("placeholders", []))
                    st.project_id = pid
                    result.updated += 1
            else:
                result.skipped += 1
        else:
            st = ScreenTemplate(
                name=st_name,
                description=st_data.get("description"),
                layout=json.dumps(st_data.get("layout", [])),
                placeholders=json.dumps(st_data.get("placeholders", [])),
                project_id=pid,
            )
            session.add(st)
            result.created += 1
    await session.flush()
    return result


async def _import_jobs(
    items: list[dict], pid: int, session: AsyncSession,
    conflict_mode: str, existing: dict[str, tuple[int, str | None]],
) -> ImportSectionResult:
    result = ImportSectionResult(section="jobs")
    for job_data in items:
        job_name = job_data["name"]
        if job_name in existing:
            job_id, _ = existing[job_name]
            if conflict_mode == "overwrite":
                job = await session.get(Job, job_id)
                if job:
                    job.description = job_data.get("description")
                    job.setpoints = json.dumps(job_data.get("setpoints", {}))
                    job.download_conditions = json.dumps(job_data["download_conditions"]) if job_data.get("download_conditions") else None
                    job.project_id = pid
                    result.updated += 1
            else:
                result.skipped += 1
        else:
            job = Job(
                name=job_name,
                description=job_data.get("description"),
                setpoints=json.dumps(job_data.get("setpoints", {})),
                download_conditions=json.dumps(job_data["download_conditions"]) if job_data.get("download_conditions") else None,
                project_id=pid,
            )
            session.add(job)
            result.created += 1
    await session.flush()
    return result


# ─── Import endpoints ───


@router.post("/import/preview")
async def preview_import(
    body: dict,
    session: AsyncSession = Depends(get_db),
    _user: User = Depends(require_role(UserRole.ENGINEER, UserRole.DESIGNER)),
):
    """Preview what an import would do, with conflict detection."""
    data = body.get("data", body)
    fmt = data.get("format_version")
    if not fmt:
        raise HTTPException(status_code=400, detail="Missing format_version — not a valid HMI project file")

    target_pid = body.get("target_project_id")
    target_project_name = None
    if target_pid is not None:
        project = await session.get(Project, target_pid)
        if not project:
            raise HTTPException(status_code=404, detail="Target project not found")
        target_project_name = project.name

    project_data = data.get("project", {})
    sections: list[SectionPreview] = []
    dependency_warnings: list[str] = []

    # Collect all names from the import file for dependency analysis
    import_ds_names = {d["name"] for d in data.get("data_sources", [])}
    import_label_names = {l["name"] for l in data.get("tag_labels", [])}
    import_tag_names = {t["name"] for t in data.get("tags", [])}

    # Batch-query existing names for each section
    # When creating a new project (target_pid is None), skip conflict detection —
    # Loading a new project wipes all resources first, so existing items aren't conflicts.
    if target_pid is not None:
        existing_ds = await _get_existing_names_simple(session, DataSource, import_ds_names)
        existing_labels = await _get_existing_names_simple(session, TagLabel, import_label_names)
        existing_tags = await _get_existing_names_simple(session, Tag, import_tag_names)
        existing_tt = await _get_existing_names_simple(
            session, TagTemplate,
            {t["name"] for t in data.get("tag_templates", [])},
        )
        existing_screens = await _get_existing_screen_slugs(
            session, {s["slug"] for s in data.get("screens", [])},
        )
        existing_st = await _get_existing_names_simple(
            session, ScreenTemplate,
            {s["name"] for s in data.get("screen_templates", [])},
        )
        existing_jobs = await _get_existing_job_names(
            session,
            {j["name"] for j in data.get("jobs", [])},
            target_pid,
        )
    else:
        existing_ds = existing_labels = existing_tags = existing_tt = {}
        existing_screens = existing_st = existing_jobs = {}

    # Also query all existing tag/ds names in the database for dependency checking
    all_db_tag_names = set((await session.execute(select(Tag.name))).scalars().all())
    all_db_ds_names = set((await session.execute(select(DataSource.name))).scalars().all())
    all_db_label_names = set((await session.execute(select(TagLabel.name))).scalars().all())

    # Helper to build section preview
    def build_section(key: str, items: list[dict], existing_map: dict, name_field: str = "name"):
        item_previews = []
        conflict_count = 0
        for item in items:
            n = item[name_field]
            is_conflict = n in existing_map
            proj_name = existing_map[n][1] if is_conflict else None
            if is_conflict:
                conflict_count += 1
            item_previews.append(SectionItemPreview(
                name=n,
                conflict=is_conflict,
                conflict_project=proj_name,
            ))
        return SectionPreview(
            key=key,
            label=SECTION_LABELS[key],
            count=len(items),
            conflict_count=conflict_count,
            items=item_previews,
            depends_on=SECTION_DEPENDS_ON.get(key, []),
        )

    # Build previews for each section
    sections.append(build_section("data_sources", data.get("data_sources", []), existing_ds))
    sections.append(build_section("tag_labels", data.get("tag_labels", []), existing_labels))
    sections.append(build_section("tags", data.get("tags", []), existing_tags))
    sections.append(build_section("tag_templates", data.get("tag_templates", []), existing_tt))
    sections.append(build_section("screens", data.get("screens", []), existing_screens, name_field="slug"))
    sections.append(build_section("screen_templates", data.get("screen_templates", []), existing_st))
    sections.append(build_section("jobs", data.get("jobs", []), existing_jobs))

    # Compute dependency warnings
    # Tags → data sources
    for tag_data in data.get("tags", []):
        ds_name = tag_data.get("data_source_name")
        if ds_name and ds_name not in import_ds_names and ds_name not in all_db_ds_names:
            dependency_warnings.append(
                f"Tag '{tag_data['name']}' references data source '{ds_name}' which is not in this file or the database"
            )
    # Tags → labels
    for tag_data in data.get("tags", []):
        for lbl_name in tag_data.get("labels", []):
            if lbl_name not in import_label_names and lbl_name not in all_db_label_names:
                dependency_warnings.append(
                    f"Tag '{tag_data['name']}' references label '{lbl_name}' which is not in this file or the database"
                )
    # Screens → tags
    available_tags = import_tag_names | all_db_tag_names
    for scr_data in data.get("screens", []):
        layout = scr_data.get("layout", [])
        if isinstance(layout, list):
            ref_tags = _extract_tag_names_from_layout(layout)
            missing = ref_tags - available_tags
            if missing:
                dependency_warnings.append(
                    f"Screen '{scr_data.get('name', scr_data['slug'])}' references {len(missing)} tag(s) not found: {', '.join(sorted(missing)[:5])}{'...' if len(missing) > 5 else ''}"
                )
    # Jobs → tags
    for job_data in data.get("jobs", []):
        sp = job_data.get("setpoints", {})
        if isinstance(sp, dict):
            missing = set(sp.keys()) - available_tags
            if missing:
                dependency_warnings.append(
                    f"Job '{job_data['name']}' references {len(missing)} tag(s) not found: {', '.join(sorted(missing)[:5])}{'...' if len(missing) > 5 else ''}"
                )

    # Deduplicate warnings
    dependency_warnings = list(dict.fromkeys(dependency_warnings))

    return ImportPreviewResponse(
        format_version=fmt,
        project_name=project_data.get("name", "Unknown"),
        project_version=project_data.get("version", "?"),
        target_project_name=target_project_name,
        sections=sections,
        dependency_warnings=dependency_warnings,
    )


@router.post("/import", status_code=status.HTTP_201_CREATED)
async def import_project(
    body: dict,
    session: AsyncSession = Depends(get_db),
    _user: User = Depends(require_role(UserRole.ENGINEER, UserRole.DESIGNER)),
):
    """Import a project from an exported JSON payload with selective section import."""
    # Support both old format (body IS the export data) and new format (body.data has export data)
    if "data" in body and isinstance(body["data"], dict) and body["data"].get("format_version"):
        data = body["data"]
        target_pid = body.get("target_project_id")
        selected_sections = body.get("sections")  # None = all
        conflict_res = body.get("conflict_resolution", {})
        default_conflict = body.get("default_conflict_resolution", "skip")
        name_override = body.get("name_override")
    else:
        # Legacy format: body IS the export data
        data = body
        target_pid = None
        selected_sections = None
        conflict_res = {}
        default_conflict = body.get("on_conflict", "skip")
        name_override = body.get("name_override")

    fmt = data.get("format_version")
    if not fmt:
        raise HTTPException(status_code=400, detail="Missing format_version — not a valid HMI project file")

    project_data = data.get("project", {})
    warnings: list[str] = []
    results: list[ImportSectionResult] = []

    # Determine which sections to import
    sections_to_import = set(selected_sections) if selected_sections else set(SECTION_KEYS)

    def get_conflict_mode(section: str) -> str:
        return conflict_res.get(section, default_conflict)

    # Determine target project
    if target_pid is not None:
        project = await session.get(Project, target_pid)
        if not project:
            raise HTTPException(status_code=404, detail="Target project not found")
        pid = project.id
    else:
        # Create new project
        name = name_override or project_data.get("name", "Imported Project")
        existing = await session.execute(select(Project).where(Project.name == name))
        if existing.scalar_one_or_none():
            on_conflict = default_conflict
            if on_conflict == "skip":
                raise HTTPException(status_code=409, detail=f"Project '{name}' already exists")
            old = (await session.execute(select(Project).where(Project.name == name))).scalar_one()
            for model in [Tag, Screen, DataSource, Job, TagLabel, TagTemplate, ScreenTemplate]:
                await session.execute(
                    update(model).where(model.project_id == old.id).values(project_id=None)
                )
            await session.delete(old)
            await session.flush()

        project = Project(
            name=name,
            description=project_data.get("description"),
            version=project_data.get("version", "1.0.0"),
        )
        session.add(project)
        await session.flush()
        pid = project.id

    # When creating a new project, skip live DB inserts — just save the snapshot.
    # Resources go live when the user clicks "Load" (which wipes + restores).
    # This avoids false conflicts with the currently-loaded project's resources.
    if target_pid is None:
        for key in SECTION_KEYS:
            items = data.get(key, [])
            if key in sections_to_import and items:
                results.append(ImportSectionResult(
                    section=key, created=len(items),
                ))
    else:
        # Importing into an existing project — insert into live DB with conflict handling
        ds_items = data.get("data_sources", []) if "data_sources" in sections_to_import else []
        label_items = data.get("tag_labels", []) if "tag_labels" in sections_to_import else []
        tag_items = data.get("tags", []) if "tags" in sections_to_import else []
        tt_items = data.get("tag_templates", []) if "tag_templates" in sections_to_import else []
        scr_items = data.get("screens", []) if "screens" in sections_to_import else []
        st_items = data.get("screen_templates", []) if "screen_templates" in sections_to_import else []
        job_items = data.get("jobs", []) if "jobs" in sections_to_import else []

        # Query existing for each section
        existing_ds = await _get_existing_names_simple(session, DataSource, {d["name"] for d in ds_items}) if ds_items else {}
        existing_labels = await _get_existing_names_simple(session, TagLabel, {l["name"] for l in label_items}) if label_items else {}
        existing_tags = await _get_existing_names_simple(session, Tag, {t["name"] for t in tag_items}) if tag_items else {}
        existing_tt = await _get_existing_names_simple(session, TagTemplate, {t["name"] for t in tt_items}) if tt_items else {}
        existing_screens = await _get_existing_screen_slugs(session, {s["slug"] for s in scr_items}) if scr_items else {}
        existing_st = await _get_existing_names_simple(session, ScreenTemplate, {s["name"] for s in st_items}) if st_items else {}
        existing_jobs = await _get_existing_job_names(session, {j["name"] for j in job_items}, pid) if job_items else {}

        # Import in dependency order
        ds_name_map: dict[str, int] = {}
        label_name_map: dict[str, int] = {}

        if ds_items:
            ds_name_map, ds_result = await _import_data_sources(
                ds_items, pid, session, get_conflict_mode("data_sources"), existing_ds,
            )
            results.append(ds_result)

        if label_items:
            label_name_map, label_result = await _import_tag_labels(
                label_items, pid, session, get_conflict_mode("tag_labels"), existing_labels,
            )
            results.append(label_result)

        if tag_items:
            tag_result = await _import_tags(
                tag_items, pid, session, get_conflict_mode("tags"), existing_tags,
                ds_name_map, label_name_map,
            )
            results.append(tag_result)

        if tt_items:
            tt_result = await _import_tag_templates(
                tt_items, pid, session, get_conflict_mode("tag_templates"), existing_tt,
            )
            results.append(tt_result)

        if scr_items:
            scr_result = await _import_screens(
                scr_items, pid, session, get_conflict_mode("screens"), existing_screens,
            )
            results.append(scr_result)

        if st_items:
            st_result = await _import_screen_templates(
                st_items, pid, session, get_conflict_mode("screen_templates"), existing_st,
            )
            results.append(st_result)

        if job_items:
            job_result = await _import_jobs(
                job_items, pid, session, get_conflict_mode("jobs"), existing_jobs,
            )
            results.append(job_result)

        # Restore branding settings if present
        branding = data.get("branding", {})
        if branding:
            await session.execute(delete(AppSetting).where(AppSetting.key.in_(BRANDING_KEYS)))
            await session.flush()
            for key in BRANDING_KEYS:
                val = branding.get(key)
                if val is not None:
                    if key == "custom_themes" and isinstance(val, dict):
                        session.add(AppSetting(key=key, value=json.dumps(val)))
                    else:
                        session.add(AppSetting(key=key, value=str(val)))

        # Restore service config if present
        service_config = data.get("service_config")
        if service_config is not None:
            await session.execute(delete(AppSetting).where(AppSetting.key == "service.config"))
            await session.flush()
            session.add(AppSetting(key="service.config", value=json.dumps(service_config)))

        # Restore production settings (includes plc_version_tag, with backward compat
        # for old snapshots that stored it under system_settings) and preferences
        if data.get("production_settings") or data.get("system_settings"):
            await _restore_production_settings(session, data)
        if data.get("preferences"):
            await _restore_preferences(session, data)

    await session.flush()
    await session.refresh(project)

    # Save the import file data as the snapshot (not _build_snapshot which
    # queries ALL resources in the DB and would include other projects' data)
    project.snapshot = json.dumps(data)
    project.snapshot_saved_at = datetime.now(timezone.utc)
    await session.flush()
    _save_snapshot_to_disk(project.name, data)

    return ImportResultResponse(
        project_id=project.id,
        project_name=project.name,
        results=results,
        warnings=warnings,
    )


# ─── File-based project operations (File > Save / Open / Save As) ───


class OpenFileBody(BaseModel):
    filename: str


class SaveAsBody(BaseModel):
    name: str


@router.post("/open-file")
async def open_project_file(
    body: OpenFileBody,
    request: Request,
    session: AsyncSession = Depends(get_db),
    _user: User = Depends(require_role(UserRole.ENGINEER, UserRole.DESIGNER)),
):
    """Open a .hmi.json file from the projects directory, loading it as the active project."""
    from app.services.tag_engine import tag_engine

    projects_dir = _get_projects_dir()
    file_path = projects_dir / body.filename
    # Prevent path traversal
    if not file_path.resolve().parent == projects_dir.resolve():
        raise HTTPException(status_code=400, detail="Invalid filename")
    if not file_path.is_file():
        raise HTTPException(status_code=404, detail="File not found")

    try:
        data = json.loads(file_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise HTTPException(status_code=400, detail=f"Invalid JSON: {exc}")

    if not isinstance(data, dict) or "format_version" not in data:
        raise HTTPException(status_code=400, detail="Not a valid .hmi.json project file")

    project_meta = data.get("project", {})
    project_name = project_meta.get("name", file_path.stem)

    # Find or create a Project record for this file
    result = await session.execute(select(Project).where(Project.name == project_name))
    project = result.scalar_one_or_none()
    if not project:
        project = Project(
            name=project_name,
            description=project_meta.get("description"),
            version=project_meta.get("version", "1.0.0"),
        )
        session.add(project)
        await session.flush()

    # Store snapshot and load it
    project.snapshot = json.dumps(data)
    project.snapshot_saved_at = datetime.now(timezone.utc)
    project.version = project_meta.get("version", project.version)
    project.description = project_meta.get("description", project.description)
    project.source_filename = body.filename
    await session.flush()

    # Wipe and restore
    await _wipe_all_resources(session)

    pid = project.id
    ds_name_map: dict[str, int] = {}
    label_name_map: dict[str, int] = {}

    ds_items = data.get("data_sources", [])
    if ds_items:
        ds_name_map, _ = await _import_data_sources(ds_items, pid, session, "overwrite", {})

    label_items = data.get("tag_labels", [])
    if label_items:
        label_name_map, _ = await _import_tag_labels(label_items, pid, session, "overwrite", {})

    tag_items = data.get("tags", [])
    if tag_items:
        await _import_tags(tag_items, pid, session, "overwrite", {}, ds_name_map, label_name_map)

    tt_items = data.get("tag_templates", [])
    if tt_items:
        await _import_tag_templates(tt_items, pid, session, "overwrite", {})

    scr_items = data.get("screens", [])
    if scr_items:
        await _import_screens(scr_items, pid, session, "overwrite", {})

    st_items = data.get("screen_templates", [])
    if st_items:
        await _import_screen_templates(st_items, pid, session, "overwrite", {})

    job_items = data.get("jobs", [])
    if job_items:
        await _import_jobs(job_items, pid, session, "overwrite", {})

    reason_items = data.get("reason_codes", [])
    if reason_items:
        for rc_data in reason_items:
            existing = await session.execute(
                select(ReasonCode).where(ReasonCode.code == rc_data["code"])
            )
            if not existing.scalar_one_or_none():
                session.add(ReasonCode(**rc_data))

    # Restore branding
    branding = data.get("branding", {})
    if branding:
        await session.execute(delete(AppSetting).where(AppSetting.key.in_(BRANDING_KEYS)))
        await session.flush()
        for key in BRANDING_KEYS:
            val = branding.get(key)
            if val is not None:
                if key == "custom_themes" and isinstance(val, dict):
                    session.add(AppSetting(key=key, value=json.dumps(val)))
                else:
                    session.add(AppSetting(key=key, value=str(val)))

    # Restore service config
    service_config = data.get("service_config")
    if service_config is not None:
        await session.execute(delete(AppSetting).where(AppSetting.key == "service.config"))
        await session.flush()
        session.add(AppSetting(key="service.config", value=json.dumps(service_config)))

    # Restore production settings (includes plc_version_tag) and preferences
    await _restore_production_settings(session, data)
    await _restore_preferences(session, data)
    await _restore_users(session, data)

    await session.flush()
    await _set_active_project(session, project.id)

    # Reload services
    await tag_engine.reload(session)
    await request.app.state.alarm_service.load_alarm_configs(session)
    request.app.state.alarm_service.broadcast_alarms_snapshot()
    await request.app.state.trend_service.load_trending_tags(session)

    return {"status": "loaded", "project_id": project.id, "project_name": project.name}


@router.post("/{project_id}/save-as")
async def save_project_as(
    project_id: int,
    body: SaveAsBody,
    session: AsyncSession = Depends(get_db),
    _user: User = Depends(require_role(UserRole.ENGINEER, UserRole.DESIGNER)),
):
    """Save the current HMI state as a new project with a different name."""
    source = await session.get(Project, project_id)
    if not source:
        raise HTTPException(status_code=404, detail="Source project not found")

    # Check name uniqueness
    existing = await session.execute(select(Project).where(Project.name == body.name))
    if existing.scalar_one_or_none():
        raise HTTPException(status_code=409, detail="Project name already exists")

    # Create the new project
    new_project = Project(
        name=body.name,
        description=source.description,
        version=source.version,
        source_filename=_project_name_to_filename(body.name),
    )
    session.add(new_project)
    await session.flush()

    # Build snapshot from current state, override project metadata
    snapshot_data = await _build_snapshot(session, new_project)
    snapshot_data["project"]["name"] = body.name
    new_project.snapshot = json.dumps(snapshot_data)
    new_project.snapshot_saved_at = datetime.now(timezone.utc)
    await session.flush()
    _save_snapshot_to_disk(body.name, snapshot_data)

    # Set the new project as active
    await _set_active_project(session, new_project.id)

    return {
        "status": "saved",
        "project_id": new_project.id,
        "project_name": new_project.name,
        "snapshot_saved_at": new_project.snapshot_saved_at.isoformat(),
    }
