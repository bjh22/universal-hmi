"""
Tag export/import fields: the one list of tag settings that every native
export and import carries.

Tags leave the HMI and come back in two native formats:
  - the tag CSV (Settings > Tags > Export / Import), and
  - the project snapshot (project save, load, export, import and open file).

Both formats build their rows from TAG_FIELDS below. Every column of the Tag
table must be either in TAG_FIELDS, handled by each format on its own
(TAG_COLUMNS_HANDLED_SEPARATELY), or left out on purpose (TAG_COLUMNS_NOT_EXPORTED).
tests/unit/test_tag_io_fields.py fails when a new column is in none of them,
so a new tag setting can't be silently dropped by export or import again.
"""

from __future__ import annotations

import enum
import json
from dataclasses import dataclass
from typing import Any

from app.models.tag import SimulationBehavior, Tag, TagAccessMode, TagDataType


class TagFieldError(ValueError):
    """A value in an imported row can't be used for this field."""


@dataclass(frozen=True)
class TagField:
    name: str
    # "str", "int", "float", "bool", "json" (stored as JSON text) or "enum"
    kind: str
    enum_type: type[enum.Enum] | None = None
    # Value for a new tag when the row leaves the field out
    default: Any = None


# Tag settings carried by every native export and import, in CSV column order.
TAG_FIELDS: tuple[TagField, ...] = (
    TagField("display_name", "str"),
    TagField("description", "str"),
    TagField("data_type", "enum", TagDataType, TagDataType.FLOAT),
    TagField("access_mode", "enum", TagAccessMode, TagAccessMode.READ),
    TagField("engineering_units", "str"),
    TagField("display_format", "str"),
    TagField("min_value", "float"),
    TagField("max_value", "float"),
    TagField("deadband", "float"),
    TagField("address", "str"),
    TagField("trending_enabled", "bool", default=False),
    TagField("trending_sample_rate_ms", "int"),
    TagField("alarm_enabled", "bool", default=False),
    TagField("alarm_config", "json"),
    TagField("simulation_enabled", "bool", default=False),
    TagField("simulation_behavior", "enum", SimulationBehavior),
    TagField("simulation_config", "json"),
    TagField("enum_mapping", "json"),
    TagField("visibility_enabled", "bool", default=False),
    TagField("visibility_conditions", "json"),
)

TAG_FIELDS_BY_NAME = {f.name: f for f in TAG_FIELDS}

# Columns each format writes in its own way.
TAG_COLUMNS_HANDLED_SEPARATELY: dict[str, str] = {
    "name": "the key that matches tags on import",
    "data_source_id": "CSV writes the data source id, projects write the data source name",
}

# Columns that are left out of export on purpose.
TAG_COLUMNS_NOT_EXPORTED: dict[str, str] = {
    "id": "database key, different in every database",
    "group_name": "only set on built-in system tags, which are not exported",
    "is_system": "built-in system tags are created by the app, not exported",
    "template_id": "not set anywhere in the app",
    "project_id": "set to the project the tags are imported into",
    "persisted_value": "the live value of an internal tag, not a setting",
    "created_at": "set by the database",
    "updated_at": "set by the database",
}

# Relationships of Tag and how they are exported
TAG_RELATIONSHIPS_HANDLED: dict[str, str] = {
    "labels": "written as label names (CSV: separated by ';', projects: a list)",
}

# Label columns written to project files (CSV carries label names only)
TAG_LABEL_FIELDS: tuple[str, ...] = ("name", "color", "description")
TAG_LABEL_COLUMNS_NOT_EXPORTED: dict[str, str] = {
    "id": "database key, different in every database",
    "project_id": "set to the project the labels are imported into",
}

# ─── CSV ───

CSV_COLUMNS: tuple[str, ...] = (
    "name",
    "display_name", "description", "data_type", "access_mode",
    "engineering_units", "display_format", "min_value", "max_value",
    "deadband", "address", "data_source_id",
    "trending_enabled", "trending_sample_rate_ms",
    "alarm_enabled", "alarm_config",
    "simulation_enabled", "simulation_behavior", "simulation_config",
    "enum_mapping", "labels",
    "visibility_enabled", "visibility_conditions",
)

# "Update existing" choices on CSV import. Each key updates these fields.
# frontend/src/lib/tagImportFields.ts lists the same keys for the import dialog.
CSV_UPDATE_GROUPS: dict[str, tuple[str, ...]] = {
    "display_name": ("display_name",),
    "description": ("description",),
    "data_type": ("data_type",),
    "access_mode": ("access_mode",),
    "address": ("address",),
    "engineering_units": ("engineering_units",),
    "limits": ("display_format", "min_value", "max_value", "deadband"),
    "trending": ("trending_enabled", "trending_sample_rate_ms"),
    "alarms": ("alarm_enabled", "alarm_config"),
    "simulation": ("simulation_enabled", "simulation_behavior", "simulation_config"),
    "enum_mapping": ("enum_mapping",),
    "visibility": ("visibility_enabled", "visibility_conditions"),
    "labels": (),  # labels are a relationship, handled by the CSV import itself
}

_TRUE_WORDS = {"true", "1", "yes", "y", "on"}
_FALSE_WORDS = {"false", "0", "no", "n", "off"}


def _csv_cell(field: TagField, value: Any) -> Any:
    if value is None:
        return ""
    if field.kind == "enum":
        return value.value if isinstance(value, enum.Enum) else str(value)
    return value


def tag_to_csv_row(tag: Tag) -> list[Any]:
    """One CSV row for a tag, in CSV_COLUMNS order."""
    row: list[Any] = []
    for col in CSV_COLUMNS:
        if col == "name":
            row.append(tag.name)
        elif col == "data_source_id":
            row.append(tag.data_source_id if tag.data_source_id is not None else "")
        elif col == "labels":
            row.append(";".join(lbl.name for lbl in tag.labels) if tag.labels else "")
        else:
            field = TAG_FIELDS_BY_NAME[col]
            row.append(_csv_cell(field, getattr(tag, col)))
    return row


def _parse_value(field: TagField, raw: Any) -> Any:
    """Turn an imported value (CSV text or JSON value) into what the Tag column stores."""
    try:
        if field.kind == "str":
            return str(raw)
        if field.kind == "float":
            return float(raw)
        if field.kind == "int":
            return int(float(raw))
        if field.kind == "bool":
            if isinstance(raw, bool):
                return raw
            word = str(raw).strip().lower()
            if word in _TRUE_WORDS:
                return True
            if word in _FALSE_WORDS:
                return False
            raise TagFieldError(f"{field.name}: '{raw}' is not true or false")
        if field.kind == "json":
            if isinstance(raw, str):
                json.loads(raw)  # check it is valid JSON
                return raw
            return json.dumps(raw)
        if field.kind == "enum":
            assert field.enum_type is not None
            value = raw.value if isinstance(raw, enum.Enum) else str(raw).strip()
            try:
                return field.enum_type(value)
            except ValueError:
                return field.enum_type(value.lower())
    except TagFieldError:
        raise
    except (ValueError, TypeError) as e:
        raise TagFieldError(f"{field.name}: '{raw}' is not a valid value") from e
    raise TagFieldError(f"{field.name}: unknown field kind {field.kind}")


def csv_row_to_fields(row: dict[str, Any]) -> dict[str, Any]:
    """Tag settings from one imported CSV row (or JSON object).

    Only fields with a value are returned: a blank cell means "not given", so
    importing over an existing tag leaves that setting as it is.
    """
    fields: dict[str, Any] = {}
    for field in TAG_FIELDS:
        if field.name not in row:
            continue
        raw = row[field.name]
        if raw is None or (isinstance(raw, str) and raw.strip() == ""):
            continue
        fields[field.name] = _parse_value(field, raw)
    return fields


def csv_row_labels(row: dict[str, Any]) -> list[str] | None:
    """Label names from an imported row, or None when the row gives none."""
    raw = row.get("labels")
    if raw is None:
        return None
    names = raw if isinstance(raw, list) else str(raw).split(";")
    names = [str(n).strip() for n in names if str(n).strip()]
    return names or None


def csv_update_allows(field_name: str, update_fields: set[str]) -> bool:
    """Whether "Update existing" with these choices may change this field.
    No choices means update everything."""
    if not update_fields:
        return True
    if field_name in update_fields:
        return True
    return any(field_name in CSV_UPDATE_GROUPS.get(key, ()) for key in update_fields)


# ─── Project snapshot ───

def _snapshot_value(field: TagField, value: Any) -> Any:
    if value is None:
        return None
    if field.kind == "enum":
        return value.value if isinstance(value, enum.Enum) else value
    if field.kind == "json":
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            return None
    return value


def tag_to_snapshot_fields(tag: Tag) -> dict[str, Any]:
    """Tag settings for a project snapshot. JSON settings are written as JSON,
    not as text. The caller adds name, data_source_name and labels."""
    return {f.name: _snapshot_value(f, getattr(tag, f.name)) for f in TAG_FIELDS}


def snapshot_fields_to_columns(data: dict[str, Any]) -> dict[str, Any]:
    """Column values for a tag from a project snapshot entry.

    Every field is returned, so loading a project sets each setting. A field
    the file leaves out (an older project file) gets its default.
    """
    columns: dict[str, Any] = {}
    for field in TAG_FIELDS:
        raw = data.get(field.name)
        if field.kind == "json":
            # Empty JSON is stored as no value, as it always has been
            columns[field.name] = json.dumps(raw) if raw else None
        elif raw is None or raw == "":
            columns[field.name] = field.default
        else:
            columns[field.name] = _parse_value(field, raw)
    return columns


def snapshot_tag_defaults() -> dict[str, Any]:
    """What a project snapshot holds for a field its file leaves out."""
    return {f.name: _snapshot_value(f, f.default) for f in TAG_FIELDS}
