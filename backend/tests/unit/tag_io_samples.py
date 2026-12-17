"""A value for every exported tag setting, none of them the default.

Used by the tag export/import tests. When a field is added to
app.services.tag_io.TAG_FIELDS, add a sample value for it here.
"""

import json

from app.models.tag import SimulationBehavior, TagAccessMode, TagDataType

SAMPLE_COLUMNS = {
    "display_name": "Sample tag",
    "description": "Help text, with a comma",
    "data_type": TagDataType.INT,
    "access_mode": TagAccessMode.READ_WRITE,
    "engineering_units": "rpm",
    "display_format": "0.00",
    "min_value": -5.5,
    "max_value": 250.0,
    "deadband": 0.25,
    "address": "ns=4;s=|var|PLC.Application.GVL.Sample",
    "trending_enabled": True,
    "trending_sample_rate_ms": 500,
    "alarm_enabled": True,
    "alarm_config": json.dumps({"hi": {"enabled": True, "setpoint": 200, "message": "Too fast"}}),
    "simulation_enabled": True,
    "simulation_behavior": SimulationBehavior.SINE,
    "simulation_config": json.dumps({"min": 0, "max": 100, "period_s": 10}),
    "enum_mapping": json.dumps({"0": "Stopped", "1": "Running"}),
    "visibility_enabled": True,
    "visibility_conditions": json.dumps([{"tag": "Mode.Auto", "operator": "==", "value": 1}]),
}
