"""Every tag setting must be carried by the native tag export and import.

These tests read the Tag table itself. When a column or relationship is added
to Tag (or TagLabel) without deciding how export and import handle it, a test
here fails and names the column. Add the new setting to TAG_FIELDS in
app/services/tag_io.py (or, if it must not be exported, to
TAG_COLUMNS_NOT_EXPORTED with the reason), and the CSV export/import and the
project file save/load/export/import all pick it up.
"""

import re
from pathlib import Path

from sqlalchemy import inspect as sa_inspect

from app.models.tag import Tag, TagLabel
from app.services.tag_io import (
    CSV_COLUMNS,
    CSV_UPDATE_GROUPS,
    TAG_COLUMNS_HANDLED_SEPARATELY,
    TAG_COLUMNS_NOT_EXPORTED,
    TAG_FIELDS,
    TAG_LABEL_COLUMNS_NOT_EXPORTED,
    TAG_LABEL_FIELDS,
    TAG_RELATIONSHIPS_HANDLED,
    csv_row_to_fields,
    snapshot_fields_to_columns,
    tag_to_csv_row,
    tag_to_snapshot_fields,
)

FIELD_NAMES = {f.name for f in TAG_FIELDS}
REPO_ROOT = Path(__file__).resolve().parents[3]


def _tag_columns() -> set[str]:
    return {c.key for c in sa_inspect(Tag).column_attrs}


def test_every_tag_column_is_exported_or_left_out_on_purpose():
    accounted = FIELD_NAMES | set(TAG_COLUMNS_HANDLED_SEPARATELY) | set(TAG_COLUMNS_NOT_EXPORTED)
    missing = _tag_columns() - accounted
    assert not missing, (
        f"Tag columns {sorted(missing)} are not in tag export/import. Add them to "
        "TAG_FIELDS in app/services/tag_io.py, or to TAG_COLUMNS_NOT_EXPORTED with the reason."
    )


def test_tag_io_lists_only_real_columns():
    listed = FIELD_NAMES | set(TAG_COLUMNS_HANDLED_SEPARATELY) | set(TAG_COLUMNS_NOT_EXPORTED)
    stale = listed - _tag_columns()
    assert not stale, f"tag_io lists {sorted(stale)}, which are not Tag columns"


def test_no_column_is_listed_twice():
    groups = [FIELD_NAMES, set(TAG_COLUMNS_HANDLED_SEPARATELY), set(TAG_COLUMNS_NOT_EXPORTED)]
    for i, a in enumerate(groups):
        for b in groups[i + 1:]:
            assert not (a & b), f"{sorted(a & b)} is listed as both exported and not exported"


def test_every_tag_relationship_is_handled():
    relationships = {r.key for r in sa_inspect(Tag).relationships}
    missing = relationships - set(TAG_RELATIONSHIPS_HANDLED)
    assert not missing, (
        f"Tag relationships {sorted(missing)} are not in tag export/import. "
        "Handle them in the CSV and project export/import, then add them to TAG_RELATIONSHIPS_HANDLED."
    )


def test_every_tag_label_column_is_exported_or_left_out_on_purpose():
    columns = {c.key for c in sa_inspect(TagLabel).column_attrs}
    missing = columns - set(TAG_LABEL_FIELDS) - set(TAG_LABEL_COLUMNS_NOT_EXPORTED)
    assert not missing, f"TagLabel columns {sorted(missing)} are not in project export/import"


def test_csv_has_a_column_for_every_field():
    missing = FIELD_NAMES - set(CSV_COLUMNS)
    assert not missing, f"CSV_COLUMNS is missing {sorted(missing)}"
    for col in TAG_COLUMNS_HANDLED_SEPARATELY:
        assert col in CSV_COLUMNS
    for rel in TAG_RELATIONSHIPS_HANDLED:
        assert rel in CSV_COLUMNS
    assert len(CSV_COLUMNS) == len(set(CSV_COLUMNS)), "CSV_COLUMNS has a duplicate"


def test_every_field_can_be_chosen_in_update_existing():
    covered = {name for names in CSV_UPDATE_GROUPS.values() for name in names} | set(CSV_UPDATE_GROUPS)
    missing = FIELD_NAMES - covered
    assert not missing, f"No 'Fields to update' choice updates {sorted(missing)}. Add it to CSV_UPDATE_GROUPS."
    assert "labels" in CSV_UPDATE_GROUPS


def test_frontend_update_choices_match_backend():
    """The import dialog's "Fields to update" choices are the backend's keys."""
    ts = (REPO_ROOT / "frontend" / "src" / "lib" / "tagImportFields.ts").read_text(encoding="utf-8")
    block = ts.split("HMI_CSV_UPDATE_FIELDS", 1)[1].split("];", 1)[0]
    keys = re.findall(r"key:\s*'([^']+)'", block)
    assert keys == list(CSV_UPDATE_GROUPS), (
        "frontend/src/lib/tagImportFields.ts HMI_CSV_UPDATE_FIELDS must list the keys of "
        f"CSV_UPDATE_GROUPS in the same order: {list(CSV_UPDATE_GROUPS)}"
    )


def _tag_with_every_field_set() -> Tag:
    """A Tag where every exported setting has a value that is not its default."""
    from tests.unit.tag_io_samples import SAMPLE_COLUMNS

    assert set(SAMPLE_COLUMNS) == FIELD_NAMES, (
        "tests/unit/tag_io_samples.py needs a sample value for every field in TAG_FIELDS; "
        f"missing {sorted(FIELD_NAMES - set(SAMPLE_COLUMNS))}"
    )
    tag = Tag(name="Sample.Tag", data_source_id=None, **SAMPLE_COLUMNS)
    tag.labels = []
    return tag


def test_csv_row_round_trip_keeps_every_field():
    from tests.unit.tag_io_samples import SAMPLE_COLUMNS

    tag = _tag_with_every_field_set()
    row = dict(zip(CSV_COLUMNS, (str(v) for v in tag_to_csv_row(tag))))
    fields = csv_row_to_fields(row)
    assert set(fields) == FIELD_NAMES
    for name, value in SAMPLE_COLUMNS.items():
        assert fields[name] == value, f"CSV round trip changed {name}: {value!r} -> {fields[name]!r}"


def test_snapshot_round_trip_keeps_every_field():
    import json

    from tests.unit.tag_io_samples import SAMPLE_COLUMNS

    tag = _tag_with_every_field_set()
    # Through JSON text, as a project file is
    snap = json.loads(json.dumps(tag_to_snapshot_fields(tag)))
    assert set(snap) == FIELD_NAMES
    columns = snapshot_fields_to_columns(snap)
    for name, value in SAMPLE_COLUMNS.items():
        got = columns[name]
        if isinstance(value, str) and name in {"alarm_config", "simulation_config", "enum_mapping", "visibility_conditions"}:
            assert json.loads(got) == json.loads(value), f"project round trip changed {name}"
        else:
            assert got == value, f"project round trip changed {name}: {value!r} -> {got!r}"


def test_snapshot_from_older_file_gets_defaults():
    columns = snapshot_fields_to_columns({"name": "Old.Tag", "display_name": "Old"})
    assert set(columns) == FIELD_NAMES
    assert columns["visibility_enabled"] is False
    assert columns["visibility_conditions"] is None
