"""
Demo project: a packaging line built when someone picks the Demo template in
the file menu's New Project... dialog.

The demo doubles as a feature tour. Everything runs on the built-in Simulation
data source, so it works with no PLC, and each screen shows a group of HMI
features with labels that say what they are:

  Overview         status, gauges, counters, OEE, trend, alarm summary, system tags
  Controls         setpoints, buttons (tag writes and scripts), toggle, dropdown,
                   control group, light indicator with write, role/tag enabling
  Stations         collapsible and carousel containers, container tag prefix,
                   screen template instances (Conveyor Faceplate)
  Quality & Labels Cognex and Zebra widgets on simulated tags, ZPL preview,
                   QR code, auto fill by tag label
  Display Options  gauge styles, widget chrome, text styles, visibility by role
                   and tag, tag visibility conditions, info buttons
  Grid Layout      the same widgets on a responsive grid screen

Around the screens it sets up jobs (with download conditions and history),
alarms of every severity with fault help text, production and top bar
settings, a Service page override, Factory Config tags, example (disabled)
data sources for each protocol, and a week of trend, alarm and downtime
history with reason codes for the Trends and Reports pages.

There is no seed step. A new install starts with a blank project (see
ensure_starting_project in app/api/projects.py), and the demo is only created
when someone asks for it.
"""

import json
import random
from datetime import datetime, timedelta, timezone

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.alarm import AlarmHistory, AlarmSeverity
from app.models.app_setting import AppSetting
from app.models.datasource import DataSource, ProtocolType
from app.models.downtime_annotation import DowntimeAnnotation
from app.models.job import Job, JobHistory
from app.models.screen import Screen, ScreenTemplate
from app.models.tag import SimulationBehavior, Tag, TagAccessMode, TagDataType, TagLabel
from app.models.trend import TrendData

# Absolute screens use the 1920 x 1080 canvas (screen size minus header and sidebar).
DEMO_RESOLUTION = {"width": 1840, "height": 1024}
DEMO_RESOLUTION_KEY = "1920x1080"

STATE_MAPPING = {
    "0": {"label": "Stopped", "color": "#6b7280"},
    "1": {"label": "Running", "color": "#22c55e"},
    "2": {"label": "Faulted", "color": "#ef4444"},
    "3": {"label": "Idle", "color": "#f59e0b"},
}

PRODUCT_OPTIONS = [
    {"label": "Small bag", "value": 1},
    {"label": "Medium bag", "value": 2},
    {"label": "Large bag", "value": 3},
]

PRODUCT_MAPPING = {
    "1": {"label": "Small bag", "color": "#38bdf8"},
    "2": {"label": "Medium bag", "color": "#818cf8"},
    "3": {"label": "Large bag", "color": "#c084fc"},
}

MODE_OPTIONS = [
    {"label": "Auto", "value": 0},
    {"label": "Manual", "value": 1},
    {"label": "Maintenance", "value": 2},
]

SUPERVISOR_AND_UP = ["supervisor", "engineer", "designer"]
ENGINEER_AND_UP = ["engineer", "designer"]

# A small shipping label for the ZPL preview widget.
DEMO_LABEL_ZPL = (
    "^XA"
    "^CF0,40^FO40,40^FDDemo Packaging Line 1^FS"
    "^CF0,30^FO40,100^FDProduct: Medium bag, PE film^FS"
    "^FO40,145^FDLot: L2612-A001^FS"
    "^FO40,190^FDBest before: 2027-06-30^FS"
    "^BY3,2,100^FO40,250^BCN,100,Y,N,N^FD0012345678905^FS"
    "^FO560,40^BQN,2,6^FDQA,L2612-A001^FS"
    "^XZ"
)


# ─── Tags ───
#
# Each entry is turned into a Tag by _make_tag. "sim" is (behavior, config) for a
# simulated tag on the Simulation data source; no "sim" and "internal": True makes
# an internal (nonvolatile) tag with no data source. Writable setpoints use STATIC
# with only an "initial" value, so a write sticks instead of being put back by
# the simulation on the next cycle.

def _static(initial):
    return (SimulationBehavior.STATIC, {"initial": initial})


def _mostly_false(period: float, every: int):
    """A bool that is true for one period out of every `every` periods."""
    return (SimulationBehavior.ENUM_CYCLE, {"values": [False] * (every - 1) + [True], "period": period})


def _mostly_true(period: float, every: int):
    """A bool that is false for one period out of every `every` periods."""
    return (SimulationBehavior.ENUM_CYCLE, {"values": [True] * (every - 1) + [False], "period": period})


B, I, F, S = TagDataType.BOOL, TagDataType.INT, TagDataType.FLOAT, TagDataType.STRING
R, W, RW = TagAccessMode.READ, TagAccessMode.WRITE, TagAccessMode.READ_WRITE

LABELS = [
    {"name": "Job Setpoint", "color": "#3b82f6", "description": "Tags included by default when creating a new job"},
    {"name": "Machine", "color": "#22c55e", "description": "Machine status and sensor tags"},
    {"name": "Input", "color": "#8b5cf6", "description": "Machine digital/analog inputs (Service page and Auto Fill widget)"},
    {"name": "Output", "color": "#f97316", "description": "Machine digital/analog outputs (Service page)"},
    {"name": "Service", "color": "#ef4444", "description": "Tags available for manual actuation in Service mode"},
    {"name": "Seal Flattener", "color": "#06b6d4", "description": "Seal flattener station actuators"},
    {"name": "Bag Open", "color": "#84cc16", "description": "Bag opening station actuators"},
    {"name": "Conveyor", "color": "#eab308", "description": "Conveyor system actuators"},
    {"name": "Factory Config", "color": "#a855f7", "description": "Machine options shown on the Factory Config page"},
]

TAGS: list[dict] = [
    # Machine status and process values
    dict(
        name="Machine.State", display_name="Machine operating state", data_type=I, access_mode=R,
        description="Current operating state of the packaging machine. States: 0=Stopped (machine is idle and safe to access), 1=Running (automatic production), 2=Faulted (stopped on an error, check the alarm log), 3=Idle (powered on and waiting for a start command).",
        sim=(SimulationBehavior.ENUM_CYCLE, {"values": [1, 1, 1, 1, 3, 2, 0], "period": 20}),
        enum_mapping={"0": "Stopped", "1": "Running", "2": "Faulted", "3": "Idle"},
        labels=["Machine"],
    ),
    dict(
        name="Machine.StatusText", display_name="Machine status message", data_type=S, access_mode=R,
        description="Text message from the PLC describing what the machine is doing.",
        sim=(SimulationBehavior.ENUM_CYCLE, {"values": [
            "Producing medium bags", "Producing medium bags", "Waiting for product at infeed",
            "Film splice in progress", "Producing medium bags",
        ], "period": 12}),
        labels=["Machine"],
    ),
    dict(
        name="Machine.Speed", display_name="Machine speed", data_type=F, access_mode=R,
        description="Actual speed of the packaging machine measured by the main drive encoder. Normal range is 80-150 units/min; above 160 may indicate a control issue.",
        engineering_units="units/min", display_format="0.0", min_value=0, max_value=200, deadband=0.5,
        sim=(SimulationBehavior.SINE, {"min": 80, "max": 150, "period": 60}),
        trending_enabled=True, trending_sample_rate_ms=1000, labels=["Machine"],
    ),
    dict(
        name="Machine.Temperature", display_name="Sealing bar temperature", data_type=F, access_mode=R,
        description="Temperature of the main sealing bar measured by an embedded thermocouple. It must stay within 100-180 \u00b0C for a good seal.",
        engineering_units="\u00b0C", display_format="0.0", min_value=0, max_value=300, deadband=0.2,
        sim=(SimulationBehavior.SINE, {"min": 140, "max": 160, "period": 120}),
        trending_enabled=True, trending_sample_rate_ms=2000, labels=["Machine"],
    ),
    dict(
        name="Machine.Pressure", display_name="System pressure", data_type=F, access_mode=R,
        description="Pneumatic supply pressure feeding the actuators, clamps and sealing cylinders. Normal is 4.5-6.5 bar.",
        engineering_units="bar", display_format="0.00", min_value=0, max_value=10, deadband=0.05,
        sim=(SimulationBehavior.RANDOM, {"min": 4.5, "max": 6.5}),
        trending_enabled=True, trending_sample_rate_ms=2000, labels=["Machine"],
    ),
    dict(
        name="Machine.GoodCount", display_name="Good product count", data_type=I, access_mode=RW,
        description="Bags produced without a reject. Reset with the Reset Counts button on the Controls screen.",
        sim=(SimulationBehavior.ACCUMULATOR, {"rate": 2.0}),
        trending_enabled=True, trending_sample_rate_ms=5000, labels=["Machine"],
    ),
    dict(
        name="Machine.RejectCount", display_name="Rejected product count", data_type=I, access_mode=RW,
        sim=(SimulationBehavior.RAMP, {"min": 0, "max": 50, "period": 600}), labels=["Machine"],
    ),
    dict(
        name="Machine.Running", display_name="Machine running status", data_type=B, access_mode=RW,
        description="True while the machine is cycling. Reports use it to tell running time from idle time.",
        sim=(SimulationBehavior.TOGGLE, {"period": 60}),
        trending_enabled=True, trending_sample_rate_ms=2000, labels=["Machine"],
    ),
    # Alarm flags (the PLC compares analog values to limits and sets a bool)
    dict(
        name="Machine.TempAlarm", display_name="Temperature alarm flag", data_type=B, access_mode=R,
        description="Set by the PLC when the sealing bar temperature is outside 100-180 \u00b0C. Counted as a reject in reports.",
        sim=_mostly_false(30, 4),
        alarm_config={
            "type": "boolean", "trigger_on": True, "severity": "warning",
            "message": "Sealing bar temperature out of range",
            "help_enabled": True,
            "help_text": "Check the seal temperature setpoint on the Controls screen and the heater output on the Service page. A failed thermocouple reads very low or very high.",
        },
        labels=["Machine"],
    ),
    dict(
        name="Machine.PressureAlarm", display_name="Pressure alarm flag", data_type=B, access_mode=R,
        description="Set by the PLC when pneumatic pressure is below 3 bar or above 7 bar. A critical alarm, so it counts as downtime in reports.",
        sim=_mostly_false(30, 6),
        alarm_config={
            "type": "boolean", "trigger_on": True, "severity": "critical",
            "message": "System pressure out of safe range",
            "help_enabled": True,
            "help_text": "Check the main air supply valve and the regulator at the back of the machine. Normal pressure is 4.5-6.5 bar.",
        },
        labels=["Machine"],
    ),
    dict(
        name="Machine.FilmChangeFault", display_name="Film roll change", data_type=B, access_mode=R,
        description="Set while the film roll is being changed. It is a downtime exception: only the first 5 minutes count as downtime in reports.",
        sim=_mostly_false(30, 10),
        alarm_config={
            "type": "boolean", "trigger_on": True, "severity": "critical",
            "message": "Film roll change in progress",
            "help_enabled": True,
            "help_text": "Thread the new roll through the dancer arm and the forming collar, splice it to the old web, then press Reset.",
        },
        labels=["Machine"],
    ),
    # Setpoints (Job Setpoint label: included in new jobs)
    dict(
        name="Machine.TargetSpeed", display_name="Target speed setpoint", data_type=F, access_mode=RW,
        description="Maximum speed in automatic mode. The drive ramps to this speed over about 5 seconds. Jobs set this value when downloaded.",
        engineering_units="units/min", min_value=0, max_value=200,
        sim=_static(120.0), labels=["Job Setpoint", "Machine"],
    ),
    dict(
        name="Machine.FilmWidth", display_name="Film width setting", data_type=F, access_mode=RW,
        description="Film web width for the current product. Must match the film roll in use. Valid range 50-500 mm.",
        engineering_units="mm", min_value=50, max_value=500,
        sim=_static(250.0), labels=["Job Setpoint", "Machine"],
    ),
    dict(
        name="Machine.SealTemp", display_name="Seal temperature setpoint", data_type=F, access_mode=RW,
        description="Target temperature for the sealing bar heater. Typically 140-160 \u00b0C for PE film and 170-190 \u00b0C for laminates.",
        engineering_units="\u00b0C", min_value=50, max_value=250,
        sim=_static(150.0), labels=["Job Setpoint", "Machine"],
    ),
    dict(
        name="Machine.BagLength", display_name="Bag length setting", data_type=F, access_mode=RW,
        description="Length of each bag. The film advance motor indexes this distance every cycle.",
        engineering_units="mm", min_value=100, max_value=600,
        sim=_static(300.0), labels=["Job Setpoint", "Machine"],
    ),
    dict(
        name="Machine.ProductCode", display_name="Product", data_type=I, access_mode=RW,
        description="Product being made. Picks the bag format in the PLC.",
        min_value=1, max_value=3, enum_mapping={"1": "Small bag", "2": "Medium bag", "3": "Large bag"},
        sim=_static(2), labels=["Job Setpoint", "Machine"],
    ),
    dict(
        name="Machine.Mode", display_name="Machine mode", data_type=I, access_mode=RW,
        description="Operating mode: 0=Auto, 1=Manual, 2=Maintenance.",
        enum_mapping={"0": "Auto", "1": "Manual", "2": "Maintenance"},
        sim=_static(0), labels=["Machine"],
    ),
    # Commands (write-only, the PLC clears them after it acts on them)
    dict(
        name="Machine.CycleStartCmd", display_name="Cycle start command", data_type=B, access_mode=W,
        description="Starts automatic production. Written by the Cycle Start button in the top bar and on the Controls screen.",
        sim=_static(False), labels=["Machine"],
    ),
    dict(
        name="Machine.ResetCmd", display_name="Fault reset command", data_type=B, access_mode=W,
        description="Clears latched faults after the cause is fixed. Written by the Reset button in the top bar.",
        sim=_static(False), labels=["Machine"],
    ),
    dict(
        name="Machine.JogEnable", display_name="Jog mode", data_type=B, access_mode=RW,
        description="Lets the operator jog the film advance one step at a time.",
        sim=_static(False), labels=["Machine"],
    ),
    dict(
        name="Machine.StackLightTest", display_name="Stack light test", data_type=B, access_mode=RW,
        description="Turns on every stack light lamp so the operator can check for burnt-out bulbs. Tap the light to switch it.",
        sim=_static(False), labels=["Machine"],
    ),
    dict(
        name="PLC.Version", display_name="PLC program version", data_type=S, access_mode=R,
        description="Program version reported by the PLC. Shown at the bottom of the sidebar and on the Settings System tab.",
        sim=(SimulationBehavior.STATIC, {"value": "2.4.1 (simulated)"}),
    ),
    # OEE inputs (percent)
    dict(
        name="OEE.Availability", display_name="Availability", data_type=F, access_mode=R,
        engineering_units="%", min_value=0, max_value=100,
        sim=(SimulationBehavior.SINE, {"min": 86, "max": 96, "period": 300}), labels=["Machine"],
    ),
    dict(
        name="OEE.Performance", display_name="Performance", data_type=F, access_mode=R,
        engineering_units="%", min_value=0, max_value=100,
        sim=(SimulationBehavior.SINE, {"min": 80, "max": 94, "period": 240}), labels=["Machine"],
    ),
    dict(
        name="OEE.Quality", display_name="Quality", data_type=F, access_mode=R,
        engineering_units="%", min_value=0, max_value=100,
        sim=(SimulationBehavior.SINE, {"min": 97, "max": 99.8, "period": 400}), labels=["Machine"],
    ),
    # Digital inputs
    dict(
        name="IO.BagDetectSensor", display_name="Bag detect sensor", data_type=B, access_mode=R,
        description="Detects presence of a bag at the filling station.",
        sim=(SimulationBehavior.TOGGLE, {"period": 4}), labels=["Input"],
    ),
    dict(
        name="IO.SealTempOK", display_name="Seal temp OK", data_type=B, access_mode=R,
        description="Sealing bar temperature within operating range.",
        sim=_mostly_true(30, 4), labels=["Input"],
    ),
    dict(
        name="IO.AirPressureOK", display_name="Air pressure OK", data_type=B, access_mode=R,
        description="Pneumatic supply pressure above the minimum.",
        sim=_mostly_true(30, 6), labels=["Input"],
    ),
    dict(
        name="IO.GuardDoorClosed", display_name="Guard door closed", data_type=B, access_mode=R,
        description="Safety guard door interlock switch. The Cycle Start button on the Controls screen is only enabled while the door is closed.",
        sim=_mostly_true(10, 6),
        alarm_config={
            "type": "boolean", "trigger_on": False, "severity": "warning",
            "message": "Guard door open",
            "help_enabled": True,
            "help_text": "Close and latch the guard door. The machine will not start while it is open.",
        },
        labels=["Input"],
    ),
    dict(
        name="IO.FilmLowSensor", display_name="Film low sensor", data_type=B, access_mode=R,
        description="Film roll diameter below the minimum. Prepare a new roll.",
        sim=_mostly_false(30, 4),
        alarm_config={
            "type": "boolean", "trigger_on": True, "severity": "info",
            "message": "Film roll running low",
            "help_enabled": True,
            "help_text": "Bring a new film roll to the machine. The roll will run out in about 10 minutes.",
        },
        labels=["Input"],
    ),
    dict(
        name="IO.InfeedConveyorSpeed", display_name="Infeed conveyor speed", data_type=F, access_mode=R,
        description="Measured speed of the infeed conveyor belt.",
        engineering_units="m/min", min_value=0, max_value=30,
        sim=(SimulationBehavior.SINE, {"min": 8, "max": 15, "period": 40}), labels=["Input"],
    ),
    # Digital outputs
    dict(
        name="IO.SealBarHeater", display_name="Seal bar heater", data_type=B, access_mode=RW,
        description="Main sealing bar heater element.",
        sim=(SimulationBehavior.TOGGLE, {"period": 20}), labels=["Output"],
    ),
    dict(
        name="IO.FilmAdvanceMotor", display_name="Film advance motor", data_type=B, access_mode=RW,
        description="Film feed motor run output.",
        sim=(SimulationBehavior.TOGGLE, {"period": 10}), labels=["Output"],
    ),
    dict(
        name="IO.DischargeConveyor", display_name="Discharge conveyor", data_type=B, access_mode=RW,
        description="Discharge conveyor belt run output.",
        sim=(SimulationBehavior.TOGGLE, {"period": 15}), labels=["Output"],
    ),
    dict(
        name="IO.StackerPusher", display_name="Stacker pusher", data_type=B, access_mode=RW,
        description="Stacker pusher cylinder output.",
        sim=(SimulationBehavior.TOGGLE, {"period": 12}), labels=["Output"],
    ),
    # Service page tags, grouped by station label
    dict(
        name="Service.SealFlattener.Extend", display_name="Flattener extend", data_type=B, access_mode=RW,
        description="Extend seal flattener cylinder (momentary: on while held).",
        sim=_static(False), labels=["Service", "Seal Flattener"],
    ),
    dict(
        name="Service.SealFlattener.Retract", display_name="Flattener retract", data_type=B, access_mode=RW,
        description="Retract seal flattener cylinder (momentary: on while held).",
        sim=_static(False), labels=["Service", "Seal Flattener"],
    ),
    dict(
        name="Service.SealFlattener.HeaterEnable", display_name="Flattener heater", data_type=B, access_mode=RW,
        description="Enable seal flattener heater element. Set to toggle mode in the Service page settings, so it stays on until pressed again.",
        sim=_static(False), labels=["Service", "Seal Flattener"],
    ),
    dict(
        name="Service.BagOpen.Gripper", display_name="Bag gripper", data_type=B, access_mode=RW,
        description="Actuate bag opening gripper jaws.",
        sim=_static(False), labels=["Service", "Bag Open"],
    ),
    dict(
        name="Service.BagOpen.Vacuum", display_name="Bag vacuum", data_type=B, access_mode=RW,
        description="Activate vacuum cups for bag opening.",
        sim=_static(False), labels=["Service", "Bag Open"],
    ),
    dict(
        name="Service.BagOpen.BlowOff", display_name="Bag blow-off", data_type=B, access_mode=RW,
        description="Activate air blow-off to open the bag mouth.",
        sim=_static(False), labels=["Service", "Bag Open"],
    ),
    dict(
        name="Service.Conveyor.InfeedRun", display_name="Infeed conveyor", data_type=B, access_mode=RW,
        description="Run infeed conveyor in service mode.",
        sim=_static(False), labels=["Service", "Conveyor"],
    ),
    dict(
        name="Service.Conveyor.DischargeRun", display_name="Discharge conveyor", data_type=B, access_mode=RW,
        description="Run discharge conveyor in service mode.",
        sim=_static(False), labels=["Service", "Conveyor"],
    ),
    dict(
        name="Service.Conveyor.Speed", display_name="Conveyor speed", data_type=F, access_mode=RW,
        description="Manual speed setpoint for conveyors in service mode.",
        engineering_units="m/min", min_value=0, max_value=30,
        sim=_static(5.0), labels=["Service", "Conveyor"],
    ),
    # Sealer station (Stations screen: container with tag prefix "Sealer")
    dict(
        name="Sealer.FrontJawTemp", display_name="Front jaw temperature", data_type=F, access_mode=R,
        engineering_units="\u00b0C", min_value=0, max_value=250,
        sim=(SimulationBehavior.SINE, {"min": 145, "max": 155, "period": 90}),
    ),
    dict(
        name="Sealer.RearJawTemp", display_name="Rear jaw temperature", data_type=F, access_mode=R,
        engineering_units="\u00b0C", min_value=0, max_value=250,
        sim=(SimulationBehavior.SINE, {"min": 143, "max": 157, "period": 70}),
    ),
    dict(
        name="Sealer.DwellTime", display_name="Seal dwell time", data_type=I, access_mode=RW,
        description="How long the jaws stay closed on each seal.",
        engineering_units="ms", min_value=100, max_value=1000,
        sim=_static(350),
    ),
    dict(
        name="Sealer.CycleCount", display_name="Jaw cycles", data_type=I, access_mode=R,
        description="Total jaw cycles since the last jaw service.",
        sim=(SimulationBehavior.ACCUMULATOR, {"rate": 2.0}),
    ),
    dict(
        name="Sealer.JawsClosed", display_name="Jaws closed", data_type=B, access_mode=R,
        sim=(SimulationBehavior.TOGGLE, {"period": 1}),
    ),
    # Conveyors (Stations screen: two instances of the Conveyor Faceplate template)
    dict(
        name="Conveyor.Infeed.Running", display_name="Infeed conveyor running", data_type=B, access_mode=R,
        sim=_mostly_true(15, 8),
    ),
    dict(
        name="Conveyor.Infeed.Speed", display_name="Infeed conveyor speed", data_type=F, access_mode=R,
        engineering_units="m/min", min_value=0, max_value=30,
        sim=(SimulationBehavior.SINE, {"min": 10, "max": 14, "period": 45}),
    ),
    dict(
        name="Conveyor.Infeed.SpeedSetpoint", display_name="Infeed conveyor speed setpoint", data_type=F, access_mode=RW,
        engineering_units="m/min", min_value=0, max_value=30, sim=_static(12.0),
    ),
    dict(
        name="Conveyor.Infeed.Fault", display_name="Infeed conveyor jam", data_type=B, access_mode=R,
        description="Photo eye at the infeed transfer is blocked for more than 3 seconds.",
        sim=_mostly_false(15, 12),
        alarm_config={
            "type": "boolean", "trigger_on": True, "severity": "warning",
            "message": "Infeed conveyor jam",
            "help_enabled": True,
            "help_text": "Clear the product from the infeed transfer plate and check that the photo eye lens is clean.",
        },
    ),
    dict(
        name="Conveyor.Discharge.Running", display_name="Discharge conveyor running", data_type=B, access_mode=R,
        sim=_mostly_true(20, 10),
    ),
    dict(
        name="Conveyor.Discharge.Speed", display_name="Discharge conveyor speed", data_type=F, access_mode=R,
        engineering_units="m/min", min_value=0, max_value=30,
        sim=(SimulationBehavior.SINE, {"min": 16, "max": 20, "period": 50}),
    ),
    dict(
        name="Conveyor.Discharge.SpeedSetpoint", display_name="Discharge conveyor speed setpoint", data_type=F, access_mode=RW,
        engineering_units="m/min", min_value=0, max_value=30, sim=_static(18.0),
    ),
    dict(
        name="Conveyor.Discharge.Fault", display_name="Discharge conveyor jam", data_type=B, access_mode=R,
        sim=_mostly_false(20, 15),
        alarm_config={
            "type": "boolean", "trigger_on": True, "severity": "warning",
            "message": "Discharge conveyor jam",
        },
    ),
    # Barcode scanner (Cognex Viewer widget reads <prefix>.status, .last_result, .total_reads)
    dict(
        name="Scanner.status", display_name="Scanner status", data_type=S, access_mode=R,
        description="Simulated Cognex DataMan status. With a real camera, the Cognex integration writes these tags.",
        sim=(SimulationBehavior.STATIC, {"value": "Connected"}),
    ),
    dict(
        name="Scanner.last_result", display_name="Last barcode", data_type=S, access_mode=R,
        sim=(SimulationBehavior.ENUM_CYCLE, {"values": ["0012345678905", "0012345678912", "0012345678929", "NO READ"], "period": 5}),
    ),
    dict(
        name="Scanner.total_reads", display_name="Barcode reads", data_type=I, access_mode=R,
        description="Shown only while the scanner option is turned on (tag visibility condition on Options.ScannerInstalled).",
        sim=(SimulationBehavior.ACCUMULATOR, {"rate": 2.0}),
        visibility_conditions=[{"tag": "Options.ScannerInstalled", "operator": "==", "value": True}],
    ),
    # Label printer (Zebra Printer widget reads <prefix>.status, .labels_in_queue, ...)
    dict(
        name="Labeler.status", display_name="Printer status", data_type=S, access_mode=R,
        description="Simulated Zebra printer status. With a real printer, the Zebra integration writes these tags.",
        sim=(SimulationBehavior.ENUM_CYCLE, {"values": ["Ready", "Ready", "Printing"], "period": 3}),
    ),
    dict(
        name="Labeler.labels_in_queue", display_name="Labels in queue", data_type=I, access_mode=R,
        sim=(SimulationBehavior.ENUM_CYCLE, {"values": [0, 1, 2, 1], "period": 3}),
    ),
    dict(name="Labeler.print_speed", display_name="Print speed", data_type=I, access_mode=R,
         engineering_units="in/s", sim=(SimulationBehavior.STATIC, {"value": 6})),
    dict(name="Labeler.darkness", display_name="Print darkness", data_type=I, access_mode=R,
         sim=(SimulationBehavior.STATIC, {"value": 18})),
    dict(name="Labeler.head_open", display_name="Print head open", data_type=B, access_mode=R,
         sim=(SimulationBehavior.STATIC, {"value": False})),
    dict(name="Labeler.paper_out", display_name="Labels out", data_type=B, access_mode=R,
         sim=(SimulationBehavior.STATIC, {"value": False})),
    dict(name="Labeler.ribbon_out", display_name="Ribbon out", data_type=B, access_mode=R,
         sim=_mostly_false(20, 12)),
    dict(name="Labeler.paused", display_name="Printer paused", data_type=B, access_mode=R,
         sim=(SimulationBehavior.STATIC, {"value": False})),
    dict(
        name="Labeler.LabelZpl", display_name="Current label (ZPL)", data_type=S, access_mode=RW,
        description="ZPL code of the label being printed. Shown only while the labeler option is turned on (tag visibility condition on Options.LabelerInstalled).",
        sim=_static(DEMO_LABEL_ZPL),
        visibility_conditions=[{"tag": "Options.LabelerInstalled", "operator": "==", "value": True}],
    ),
    dict(
        name="Product.LotCode", display_name="Lot code", data_type=S, access_mode=R,
        description="Lot code printed on each bag and encoded in the QR code.",
        sim=(SimulationBehavior.ENUM_CYCLE, {"values": ["L2612-A001", "L2612-A002", "L2612-A003"], "period": 60}),
    ),
    # Factory Config page (machine options set at commissioning)
    dict(
        name="Options.LabelerInstalled", display_name="Labeler installed", data_type=B, access_mode=RW,
        description="Turn off to hide the label printer widgets (widget visibility tag) and the label preview (tag visibility condition).",
        sim=_static(True), labels=["Factory Config"],
    ),
    dict(
        name="Options.ScannerInstalled", display_name="Scanner installed", data_type=B, access_mode=RW,
        description="Turn off to hide the barcode scanner widget and the barcode read count.",
        sim=_static(True), labels=["Factory Config"],
    ),
    dict(
        name="Options.MaxSpeed", display_name="Maximum allowed speed", data_type=F, access_mode=RW,
        description="Speed limit set at commissioning for this machine's mechanics.",
        engineering_units="units/min", min_value=50, max_value=200,
        sim=_static(150.0), labels=["Factory Config"],
    ),
    dict(
        name="Options.MachineSerial", display_name="Machine serial number", data_type=S, access_mode=RW,
        description="Internal tag: it has no data source, and the HMI keeps its value through restarts.",
        internal=True, persisted_value="PKG-1042", labels=["Factory Config"],
    ),
    dict(
        name="Options.CommissionedOn", display_name="Commissioned on", data_type=S, access_mode=RW,
        description="Internal tag: it has no data source, and the HMI keeps its value through restarts.",
        internal=True, persisted_value="2026-11-02", labels=["Factory Config"],
    ),
]

# Tags shown in the Overview trend and given a week of history
HISTORY_TAGS = ("Machine.Speed", "Machine.Temperature", "Machine.Pressure")


def _make_tag(spec: dict, sim_ds_id: int) -> Tag:
    spec = dict(spec)
    spec.pop("labels", None)
    sim = spec.pop("sim", None)
    internal = spec.pop("internal", False)
    alarm_config = spec.pop("alarm_config", None)
    enum_mapping = spec.pop("enum_mapping", None)
    visibility = spec.pop("visibility_conditions", None)
    persisted = spec.pop("persisted_value", None)
    tag = Tag(**spec)
    if not internal:
        tag.data_source_id = sim_ds_id
    if sim:
        behavior, config = sim
        tag.simulation_enabled = True
        tag.simulation_behavior = behavior
        tag.simulation_config = json.dumps(config)
    if alarm_config:
        tag.alarm_enabled = True
        tag.alarm_config = json.dumps(alarm_config)
    if enum_mapping:
        tag.enum_mapping = json.dumps(enum_mapping)
    if visibility:
        tag.visibility_enabled = True
        tag.visibility_conditions = json.dumps(visibility)
    if persisted is not None:
        tag.persisted_value = json.dumps(persisted)
    return tag


# ─── Screens ───

def _w(wid: str, wtype: str, x: int, y: int, w: int, h: int, props: dict, **extra) -> dict:
    """One widget. Extra keyword args are widget-level settings (parentId,
    visibleTag, visibleRoles, enabledTag, enabledRoles, chrome, showInfo)."""
    return {"id": wid, "type": wtype, "x": x, "y": y, "w": w, "h": h, "props": props, **extra}


def _heading(wid: str, text: str, note: str) -> list[dict]:
    """Screen title plus a one-line note on what the screen shows. Two labels,
    because a label without chrome hides its title when it also has text."""
    return [
        _w(wid, "text_label", 20, 16, 1100, 40, {
            "title": text, "titleStyle": {"fontSize": 24, "fontWeight": "bold"},
        }, chrome="none"),
        _w(f"{wid}_note", "text_label", 20, 60, 1100, 28, {
            "title": note, "titleStyle": {"fontSize": 14, "color": "#94a3b8"},
        }, chrome="none"),
    ]


def _overview_layout() -> list[dict]:
    return [
        *_heading("ov_title", "Packaging Line 1",
                  "Overview: status indicator, gauges, counters, OEE, trend chart, alarm summary and system tags."),
        _w("ov_job", "text_value", 1160, 20, 320, 68, {"title": "Active job ($ACTIVE_JOB)", "tag": "$ACTIVE_JOB"}, chrome="compact"),
        _w("ov_time", "text_value", 1500, 20, 320, 68, {"title": "Time ($CURRENT_TIME)", "tag": "$CURRENT_TIME"}, chrome="compact"),
        # Row 1
        _w("ov_state", "status_indicator", 20, 104, 320, 150, {"title": "Machine State", "tag": "Machine.State", "mapping": STATE_MAPPING}),
        _w("ov_msg", "text_value", 20, 270, 320, 90, {"title": "Status message", "tag": "Machine.StatusText", "valueStyle": {"fontSize": 20}}, chrome="compact"),
        _w("ov_speed", "gauge", 356, 104, 300, 256, {
            "title": "Speed", "tag": "Machine.Speed", "min": 0, "max": 200, "units": "units/min",
            "warning": 160, "critical": 180, "targetTag": "Machine.TargetSpeed", "displayMode": "radial", "decimalPlaces": 0,
        }),
        _w("ov_temp", "gauge", 672, 104, 300, 256, {
            "title": "Seal Temperature", "tag": "Machine.Temperature", "min": 0, "max": 300, "units": "\u00b0C",
            "warning": 180, "critical": 220, "targetTag": "Machine.SealTemp", "displayMode": "donut", "decimalPlaces": 1,
        }),
        _w("ov_press", "gauge", 988, 104, 200, 256, {
            "title": "Air Pressure", "tag": "Machine.Pressure", "min": 0, "max": 10, "units": "bar",
            "warning": 7, "critical": 8, "displayMode": "vertical", "decimalPlaces": 2,
        }),
        _w("ov_oee", "oee", 1204, 104, 616, 256, {
            "title": "OEE", "availabilityTag": "OEE.Availability", "performanceTag": "OEE.Performance",
            "qualityTag": "OEE.Quality", "oeeTag": "", "decimalPlaces": 1,
        }, chrome="compact"),
        # Row 2
        _w("ov_good", "counter", 20, 376, 300, 140, {"title": "Good Count", "tag": "Machine.GoodCount"}),
        _w("ov_reject", "counter", 20, 532, 300, 140, {"title": "Reject Count", "tag": "Machine.RejectCount"}),
        _w("ov_trend", "trend", 336, 376, 1000, 296, {
            "title": "Speed and Temperature (last hour)",
            "tags": [{"tag": "Machine.Speed", "color": "#3b82f6"}, {"tag": "Machine.Temperature", "color": "#ef4444"}],
            "hours": 1, "refreshSeconds": 15,
        }),
        _w("ov_signals", "container", 1352, 376, 468, 296, {
            "title": "Machine Signals", "description": "Light indicators grouped in a standard container.",
            "tagPrefix": "", "containerMode": "standard",
        }),
        _w("ov_l1", "light_indicator", 1368, 424, 436, 52, {"title": "Running", "tag": "Machine.Running", "onColor": "#22c55e", "offColor": "#6b7280", "size": "small"}, parentId="ov_signals", chrome="none"),
        _w("ov_l2", "light_indicator", 1368, 484, 436, 52, {"title": "Guard door closed", "tag": "IO.GuardDoorClosed", "onColor": "#22c55e", "offColor": "#ef4444", "size": "small"}, parentId="ov_signals", chrome="none"),
        _w("ov_l3", "light_indicator", 1368, 544, 436, 52, {"title": "Seal temp OK", "tag": "IO.SealTempOK", "onColor": "#22c55e", "offColor": "#f59e0b", "size": "small"}, parentId="ov_signals", chrome="none"),
        _w("ov_l4", "light_indicator", 1368, 604, 436, 52, {"title": "Film low", "tag": "IO.FilmLowSensor", "onColor": "#f59e0b", "offColor": "#6b7280", "size": "small"}, parentId="ov_signals", chrome="none"),
        # Row 3
        _w("ov_alarms", "alarm_summary", 20, 688, 1000, 316, {"title": "Active Alarms"}),
        _w("ov_about", "text_label", 1036, 688, 784, 316, {
            "title": "About this demo",
            "text": (
                "Everything here runs on the built-in Simulation data source, so no PLC is needed. "
                "Each screen shows a group of HMI features: Controls (inputs and buttons), Stations "
                "(containers and templates), Quality & Labels (printer, scanner, ZPL, QR code), "
                "Display Options (gauge styles, chrome, visibility) and Grid Layout. Also try the "
                "Jobs, Alarms, Trends, Reports, Service and Factory Config pages, and the Cycle Start "
                "and Reset buttons in the top bar. Sign in as operator (PIN 0000) to see what an "
                "operator can and can't change."
            ),
        }),
    ]


def _controls_layout() -> list[dict]:
    copy_speed_script = (
        "speed = read_tag('Machine.Speed')\n"
        "write_tag('Machine.TargetSpeed', round(speed))\n"
        "log('Target speed set to ' + str(round(speed)) + ' by ' + user)"
    )
    return [
        *_heading("ct_title", "Controls",
                  "Parameter inputs, buttons (tag writes and scripts), toggle, dropdown, control group and a light you can tap."),
        # Setpoints (enabled for supervisor and up)
        _w("ct_sp", "container", 20, 104, 600, 600, {
            "title": "Setpoints",
            "description": "Supervisors, engineers and designers can change these. For an operator the inputs are greyed out (enabled roles).",
            "tagPrefix": "", "containerMode": "standard",
        }),
        _w("ct_sp1", "parameter_input", 36, 152, 568, 120, {"title": "Target Speed", "tag": "Machine.TargetSpeed", "min": 0, "max": 200, "step": 5, "units": "units/min", "decimalPlaces": 0}, parentId="ct_sp", enabledRoles=SUPERVISOR_AND_UP, chrome="compact"),
        _w("ct_sp2", "parameter_input", 36, 288, 568, 120, {"title": "Seal Temperature", "tag": "Machine.SealTemp", "min": 50, "max": 250, "step": 5, "units": "\u00b0C", "decimalPlaces": 0}, parentId="ct_sp", enabledRoles=SUPERVISOR_AND_UP, chrome="compact"),
        _w("ct_sp3", "parameter_input", 36, 424, 568, 120, {"title": "Film Width", "tag": "Machine.FilmWidth", "min": 50, "max": 500, "step": 10, "units": "mm", "decimalPlaces": 0}, parentId="ct_sp", enabledRoles=SUPERVISOR_AND_UP, chrome="compact"),
        _w("ct_sp4", "parameter_input", 36, 560, 568, 120, {"title": "Bag Length", "tag": "Machine.BagLength", "min": 100, "max": 600, "step": 10, "units": "mm", "decimalPlaces": 0}, parentId="ct_sp", enabledRoles=SUPERVISOR_AND_UP, chrome="compact"),
        # Product and buttons
        _w("ct_product", "dropdown_select", 636, 104, 548, 120, {"title": "Product", "tag": "Machine.ProductCode", "options": PRODUCT_OPTIONS}),
        _w("ct_start", "command_button", 636, 240, 266, 100, {
            "title": "Cycle Start", "tag": "Machine.CycleStartCmd", "value": True, "color": "green",
            "variant": "filled", "shape": "rectangle", "icon": "Play", "iconPosition": "left", "confirm": True,
        }, enabledTag="IO.GuardDoorClosed"),
        _w("ct_stop", "command_button", 918, 240, 266, 100, {
            "title": "Stop", "tag": "Machine.Running", "value": False, "color": "red",
            "variant": "filled", "shape": "rectangle", "icon": "Square", "iconPosition": "left", "confirm": False,
        }),
        _w("ct_reset", "command_button", 636, 356, 266, 100, {
            "title": "Fault Reset", "tag": "Machine.ResetCmd", "value": True, "color": "yellow",
            "variant": "outline", "shape": "rectangle", "icon": "RotateCcw", "iconPosition": "left",
        }),
        _w("ct_counts", "command_button", 918, 356, 266, 100, {
            "title": "Reset Counts", "tag": "", "value": None, "color": "blue", "variant": "ghost", "shape": "pill",
            "icon": "Eraser", "iconPosition": "right", "confirm": True,
            "script": "write_tag('Machine.GoodCount', 0)\nwrite_tag('Machine.RejectCount', 0)\nlog('Counts reset by ' + user)",
        }),
        _w("ct_copy", "command_button", 636, 472, 548, 100, {
            "title": "Use Actual Speed as Target (script)", "tag": "", "value": None, "color": "blue",
            "variant": "filled", "shape": "rectangle", "icon": "Copy", "iconPosition": "left", "confirm": True,
            "script": copy_speed_script,
        }, enabledRoles=SUPERVISOR_AND_UP),
        _w("ct_run", "command_button", 636, 588, 116, 116, {
            "title": "Run", "tag": "Machine.Running", "value": True, "color": "green", "variant": "filled",
            "shape": "circle", "icon": "Power", "iconPosition": "left",
        }, chrome="none"),
        _w("ct_jog", "toggle", 768, 588, 200, 116, {"title": "Jog Mode", "tag": "Machine.JogEnable"}, chrome="compact"),
        _w("ct_lamp", "light_indicator", 984, 588, 200, 116, {
            "title": "Stack Light Test (tap)", "tag": "Machine.StackLightTest", "writeTag": "Machine.StackLightTest",
            "onColor": "#facc15", "offColor": "#6b7280", "size": "large",
        }),
        # Control group with every control type
        _w("ct_group", "control_group", 1200, 104, 620, 600, {
            "title": "Manual Controls (control group)", "columns": 1,
            "controls": [
                {"type": "dropdown", "tag": "Machine.Mode", "label": "Mode", "options": MODE_OPTIONS},
                {"type": "toggle", "tag": "Machine.JogEnable", "label": "Jog mode"},
                {"type": "value", "tag": "Machine.Speed", "label": "Actual speed", "units": "units/min", "decimalPlaces": 1},
                {"type": "input", "tag": "Sealer.DwellTime", "label": "Seal dwell time", "min": 100, "max": 1000, "step": 10, "units": "ms", "decimalPlaces": 0},
                {"type": "button", "tag": "Machine.ResetCmd", "label": "Fault reset", "value": True, "color": "yellow", "confirm": False},
                {"type": "button", "tag": "", "label": "Write a test log entry (script)", "value": None, "color": "blue", "confirm": False,
                 "script": "log('Test button pressed by ' + user + ' (' + role + ')')"},
            ],
        }),
        _w("ct_note", "text_label", 20, 720, 1800, 120, {
            "title": "Try it",
            "text": (
                "Setpoints you change here stay put, and a job download (Jobs page) overwrites them. Cycle Start is "
                "enabled only while the guard door is closed (enabled by tag). Scripts can read and write tags and log "
                "to the audit trail. Signed in as an operator, the setpoints and the script button are greyed out."
            ),
        }),
    ]


def _stations_layout() -> list[dict]:
    return [
        *_heading("st_title", "Stations",
                  "Containers (standard, collapsible, carousel), container tag prefixes and screen template instances."),
        # Collapsible container with tag prefix: children use relative tags (".FrontJawTemp")
        _w("st_sealer", "container", 20, 104, 880, 420, {
            "title": "Sealer (collapsible, tag prefix 'Sealer')",
            "description": "Widgets inside use relative tags like .FrontJawTemp, which the container's tag prefix turns into Sealer.FrontJawTemp. Tap the title to collapse it.",
            "tagPrefix": "Sealer", "containerMode": "collapsible", "defaultCollapsed": False,
        }),
        _w("st_s1", "gauge", 36, 152, 270, 160, {"title": "Front Jaw", "tag": ".FrontJawTemp", "min": 0, "max": 250, "units": "\u00b0C", "warning": 170, "critical": 190, "displayMode": "numeric", "decimalPlaces": 1}, parentId="st_sealer"),
        _w("st_s2", "gauge", 322, 152, 270, 160, {"title": "Rear Jaw", "tag": ".RearJawTemp", "min": 0, "max": 250, "units": "\u00b0C", "warning": 170, "critical": 190, "displayMode": "numeric", "decimalPlaces": 1}, parentId="st_sealer"),
        _w("st_s3", "parameter_input", 608, 152, 276, 160, {"title": "Dwell Time", "tag": ".DwellTime", "min": 100, "max": 1000, "step": 10, "units": "ms", "decimalPlaces": 0}, parentId="st_sealer", chrome="compact"),
        _w("st_s4", "counter", 36, 328, 270, 180, {"title": "Jaw Cycles", "tag": ".CycleCount"}, parentId="st_sealer"),
        _w("st_s5", "light_indicator", 322, 328, 270, 180, {"title": "Jaws Closed", "tag": ".JawsClosed", "onColor": "#3b82f6", "offColor": "#6b7280", "size": "large"}, parentId="st_sealer"),
        _w("st_s6", "text_value", 608, 328, 276, 180, {"title": "Seal Temp (absolute tag)", "tag": "Machine.Temperature", "units": "\u00b0C", "format": "decimal:1"}, parentId="st_sealer"),
        # Carousel container: children have a page number
        _w("st_carousel", "container", 916, 104, 904, 420, {
            "title": "Line Summary (carousel)",
            "description": "A carousel shows one page at a time. It turns every 8 seconds, or use the arrows and dots.",
            "tagPrefix": "", "containerMode": "carousel", "autoRotateSeconds": 8, "showDots": True, "showArrows": True,
        }),
        _w("st_c1", "counter", 932, 152, 428, 320, {"title": "Good Count", "tag": "Machine.GoodCount", "page": 0}, parentId="st_carousel"),
        _w("st_c2", "counter", 1376, 152, 428, 320, {"title": "Reject Count", "tag": "Machine.RejectCount", "page": 0}, parentId="st_carousel"),
        _w("st_c3", "gauge", 932, 152, 280, 320, {"title": "Availability", "tag": "OEE.Availability", "min": 0, "max": 100, "units": "%", "displayMode": "bar", "decimalPlaces": 1, "page": 1}, parentId="st_carousel"),
        _w("st_c4", "gauge", 1228, 152, 280, 320, {"title": "Performance", "tag": "OEE.Performance", "min": 0, "max": 100, "units": "%", "displayMode": "bar", "decimalPlaces": 1, "page": 1}, parentId="st_carousel"),
        _w("st_c5", "gauge", 1524, 152, 280, 320, {"title": "Quality", "tag": "OEE.Quality", "min": 0, "max": 100, "units": "%", "displayMode": "bar", "decimalPlaces": 1, "page": 1}, parentId="st_carousel"),
        _w("st_c6", "status_indicator", 932, 152, 428, 320, {"title": "Machine State", "tag": "Machine.State", "mapping": STATE_MAPPING, "page": 2}, parentId="st_carousel"),
        _w("st_c7", "status_indicator", 1376, 152, 428, 320, {"title": "Product", "tag": "Machine.ProductCode", "mapping": PRODUCT_MAPPING, "page": 2}, parentId="st_carousel"),
        # Screen template instances: the same faceplate bound to two conveyors
        _w("st_infeed", "template_instance", 20, 540, 600, 464, {"title": "Infeed Conveyor", "templateName": "Conveyor Faceplate", "tagPrefix": "Conveyor.Infeed"}),
        _w("st_discharge", "template_instance", 636, 540, 600, 464, {"title": "Discharge Conveyor", "templateName": "Conveyor Faceplate", "tagPrefix": "Conveyor.Discharge"}),
        # Standard container with tag prefix
        _w("st_io", "container", 1252, 540, 568, 464, {
            "title": "Safety and Air (tag prefix 'IO')",
            "description": "A standard container. Its tag prefix 'IO' turns .GuardDoorClosed into IO.GuardDoorClosed.",
            "tagPrefix": "IO", "containerMode": "standard",
        }),
        _w("st_i1", "light_indicator", 1268, 588, 536, 64, {"title": "Guard door closed", "tag": ".GuardDoorClosed", "onColor": "#22c55e", "offColor": "#ef4444", "size": "medium"}, parentId="st_io", chrome="none"),
        _w("st_i2", "light_indicator", 1268, 660, 536, 64, {"title": "Air pressure OK", "tag": ".AirPressureOK", "onColor": "#22c55e", "offColor": "#ef4444", "size": "medium"}, parentId="st_io", chrome="none"),
        _w("st_i3", "light_indicator", 1268, 732, 536, 64, {"title": "Bag detected", "tag": ".BagDetectSensor", "onColor": "#3b82f6", "offColor": "#6b7280", "size": "medium"}, parentId="st_io", chrome="none"),
        _w("st_i4", "text_value", 1268, 812, 536, 176, {"title": "Infeed belt speed", "tag": ".InfeedConveyorSpeed", "units": "m/min", "format": "decimal:1"}, parentId="st_io"),
    ]


def _quality_layout() -> list[dict]:
    return [
        *_heading("q_title", "Quality & Labels",
                  "Cognex Viewer and Zebra Printer widgets on simulated tags, ZPL label preview, QR code and Auto Fill."),
        _w("q_scanner", "cognex_viewer", 20, 104, 560, 460, {
            "title": "Barcode Scanner (Cognex Viewer)", "tagPrefix": "Scanner", "showImage": False, "showTrigger": False,
        }, visibleTag="Options.ScannerInstalled"),
        _w("q_printer", "zebra_printer", 596, 104, 560, 460, {
            "title": "Label Printer (Zebra Printer)", "tagPrefix": "Labeler", "showControls": False, "showFaults": True,
        }, visibleTag="Options.LabelerInstalled"),
        _w("q_zpl", "zpl_preview", 1172, 104, 648, 660, {
            "title": "Label Preview (ZPL)", "tag": "Labeler.LabelZpl", "staticZpl": "", "dpi": 203, "refreshOnTagChange": True,
        }),
        _w("q_qr", "qr_code", 20, 580, 360, 424, {
            "title": "Lot Code (QR)", "tag": "Product.LotCode", "staticContent": "", "fgColor": "#ffffff", "bgColor": "transparent",
        }),
        _w("q_lot", "text_value", 396, 580, 380, 120, {"title": "Lot Code", "tag": "Product.LotCode"}),
        _w("q_read", "text_value", 792, 580, 364, 120, {"title": "Barcode Reads", "tag": "Scanner.total_reads"}),
        _w("q_inputs", "auto_fill", 396, 716, 760, 288, {
            "title": "Inputs (Auto Fill: every tag labeled 'Input')", "labelName": "Input", "columns": 3,
            "onColor": "#22c55e", "offColor": "#6b7280", "decimalPlaces": 1,
        }),
        _w("q_note", "text_label", 1172, 780, 648, 224, {
            "title": "Machine options",
            "text": (
                "Turn off Labeler installed or Scanner installed on the Factory Config page. The printer and scanner "
                "widgets hide (widget visibility tag), and the label preview and read count hide too (tag visibility "
                "conditions). With real equipment, the Zebra and Cognex integrations write the same tags."
            ),
        }),
    ]


def _display_layout() -> list[dict]:
    gauge = {"tag": "Machine.Speed", "min": 0, "max": 200, "units": "units/min", "warning": 160, "critical": 180,
             "targetTag": "Machine.TargetSpeed", "decimalPlaces": 0}
    modes = ["bar", "radial", "donut", "vertical", "numeric"]
    layout = [
        *_heading("d_title", "Display Options",
                  "Gauge styles, widget chrome, text styles, info buttons and visibility by role or tag."),
    ]
    for i, mode in enumerate(modes):
        layout.append(_w(f"d_g{i + 1}", "gauge", 20 + i * 364, 104, 348, 256, {"title": f"Gauge: {mode}", **gauge, "displayMode": mode}))
    layout += [
        # Chrome levels
        _w("d_ch1", "status_indicator", 20, 376, 348, 150, {"title": "Chrome: full", "tag": "Machine.State", "mapping": STATE_MAPPING}, chrome="full"),
        _w("d_ch2", "status_indicator", 384, 376, 348, 150, {"title": "Chrome: compact", "tag": "Machine.State", "mapping": STATE_MAPPING}, chrome="compact"),
        _w("d_ch3", "status_indicator", 748, 376, 348, 150, {"title": "Chrome: none", "tag": "Machine.State", "mapping": STATE_MAPPING}, chrome="none"),
        # Text styles
        _w("d_style", "text_value", 1112, 376, 708, 150, {
            "title": "Text styles: monospace title, large blue value", "tag": "Machine.Speed", "units": "units/min", "format": "decimal:2",
            "titleStyle": {"fontFamily": "monospace", "fontSize": 14, "italic": True, "color": "#94a3b8"},
            "valueStyle": {"fontSize": 40, "fontWeight": "bold", "color": "#38bdf8"},
        }),
        # Visible only to engineers and designers
        _w("d_eng", "container", 20, 542, 600, 320, {
            "title": "Engineering (visible roles: engineer, designer)",
            "description": "This whole container is hidden for operators and supervisors.",
            "tagPrefix": "", "containerMode": "standard",
        }, visibleRoles=ENGINEER_AND_UP),
        _w("d_eng1", "parameter_input", 36, 590, 568, 120, {"title": "Maximum Speed", "tag": "Options.MaxSpeed", "min": 50, "max": 200, "step": 5, "units": "units/min", "decimalPlaces": 0}, parentId="d_eng", chrome="compact"),
        _w("d_eng2", "text_value", 36, 726, 568, 120, {"title": "Machine Serial (internal tag)", "tag": "Options.MachineSerial"}, parentId="d_eng"),
        # Visible by tag, enabled by role
        _w("d_vis", "text_value", 636, 542, 400, 150, {"title": "Visible only while running (visible tag)", "tag": "Machine.Speed", "units": "units/min", "format": "decimal:0"}, visibleTag="Machine.Running"),
        _w("d_role", "command_button", 636, 708, 400, 154, {
            "title": "Supervisor+ only (enabled roles)", "tag": "Machine.ResetCmd", "value": True, "color": "blue",
            "variant": "outline", "shape": "rectangle", "icon": "ShieldCheck", "iconPosition": "left",
        }, enabledRoles=SUPERVISOR_AND_UP),
        # Info buttons
        _w("d_info", "gauge", 1052, 542, 376, 320, {"title": "With info button (tag description)", "tag": "Machine.Pressure", "min": 0, "max": 10, "units": "bar", "warning": 7, "critical": 8, "displayMode": "radial", "decimalPlaces": 2}),
        _w("d_noinfo", "gauge", 1444, 542, 376, 320, {"title": "Info button turned off", "tag": "Machine.Pressure", "min": 0, "max": 10, "units": "bar", "warning": 7, "critical": 8, "displayMode": "radial", "decimalPlaces": 2}, showInfo=False),
        _w("d_note", "text_label", 20, 878, 1800, 126, {
            "title": "Also on this page",
            "text": (
                "Visibility and enabling combine: a widget can have a visible tag, visible roles, an enabled tag and "
                "enabled roles, and all of them must pass. Tags can also carry visibility conditions (see the label "
                "preview on Quality & Labels). Sign in as operator (PIN 0000) or supervisor (PIN 1234) to compare."
            ),
        }),
    ]
    return layout


def _grid_layout() -> list[dict]:
    """A responsive 12-column grid screen (the older layout mode)."""
    return [
        _w("gr_title", "text_label", 0, 0, 12, 1, {"title": "Grid Layout", "text": "This screen uses the 12-column responsive grid instead of fixed positions. Widgets stretch to fill the window."}, chrome="none"),
        _w("gr_state", "status_indicator", 0, 1, 4, 3, {"title": "Machine State", "tag": "Machine.State", "mapping": STATE_MAPPING}),
        _w("gr_speed", "gauge", 4, 1, 4, 3, {"title": "Speed", "tag": "Machine.Speed", "min": 0, "max": 200, "units": "units/min", "warning": 160, "critical": 180, "displayMode": "radial"}),
        _w("gr_temp", "gauge", 8, 1, 4, 3, {"title": "Temperature", "tag": "Machine.Temperature", "min": 0, "max": 300, "units": "\u00b0C", "warning": 180, "critical": 220}),
        _w("gr_good", "counter", 0, 4, 3, 2, {"title": "Good Count", "tag": "Machine.GoodCount"}),
        _w("gr_reject", "counter", 3, 4, 3, 2, {"title": "Reject Count", "tag": "Machine.RejectCount"}),
        _w("gr_target", "parameter_input", 6, 4, 3, 2, {"title": "Target Speed", "tag": "Machine.TargetSpeed", "min": 0, "max": 200, "step": 5, "units": "units/min"}, enabledRoles=SUPERVISOR_AND_UP),
        _w("gr_run", "toggle", 9, 4, 3, 2, {"title": "Jog Mode", "tag": "Machine.JogEnable"}),
    ]


# Screen template: child positions are relative to the template instance body,
# and tags starting with "." get the instance's tag prefix.
CONVEYOR_TEMPLATE_LAYOUT = [
    _w("cf_run", "light_indicator", 0, 0, 270, 64, {"title": "Running", "tag": ".Running", "onColor": "#22c55e", "offColor": "#6b7280", "size": "small"}, chrome="compact"),
    _w("cf_fault", "light_indicator", 286, 0, 270, 64, {"title": "Jam", "tag": ".Fault", "onColor": "#ef4444", "offColor": "#6b7280", "size": "small"}, chrome="compact"),
    _w("cf_speed", "gauge", 0, 80, 556, 150, {"title": "Belt Speed", "tag": ".Speed", "targetTag": ".SpeedSetpoint", "min": 0, "max": 30, "units": "m/min", "displayMode": "bar", "decimalPlaces": 1}),
    _w("cf_sp", "parameter_input", 0, 246, 556, 120, {"title": "Speed Setpoint", "tag": ".SpeedSetpoint", "min": 0, "max": 30, "step": 0.5, "units": "m/min", "decimalPlaces": 1}, chrome="compact"),
]


def demo_screens() -> list[dict]:
    """The demo's screens, in tab order."""
    absolute = {"layout_mode": "absolute", "target_resolution": DEMO_RESOLUTION}
    return [
        {"name": "Overview", "slug": "overview", "is_default": True, "layout": _overview_layout(), **absolute},
        {"name": "Controls", "slug": "controls", "layout": _controls_layout(), **absolute},
        {"name": "Stations", "slug": "stations", "layout": _stations_layout(), **absolute},
        {"name": "Quality & Labels", "slug": "quality", "layout": _quality_layout(), **absolute},
        {"name": "Display Options", "slug": "display-options", "layout": _display_layout(), **absolute},
        {"name": "Grid Layout", "slug": "grid-layout", "layout": _grid_layout(), "layout_mode": "grid", "target_resolution": None},
    ]


def demo_screen_templates() -> list[dict]:
    return [{
        "name": "Conveyor Faceplate",
        "description": "Running and jam lights, belt speed and speed setpoint for one conveyor. Set the instance's tag prefix to the conveyor (e.g. Conveyor.Infeed).",
        "layout": CONVEYOR_TEMPLATE_LAYOUT,
        "placeholders": [{"key": "tagPrefix", "label": "Conveyor tag prefix"}],
    }]


# ─── Jobs ───

DEMO_JOBS = [
    {
        "name": "Small bag - PE film",
        "description": "Fast run of small bags on 180 mm PE film. No download conditions.",
        "setpoints": {"Machine.ProductCode": 1, "Machine.TargetSpeed": 140, "Machine.FilmWidth": 180, "Machine.SealTemp": 145, "Machine.BagLength": 200},
        "download_conditions": None,
    },
    {
        "name": "Medium bag - PE film",
        "description": "Standard product. Can only be downloaded while the machine is stopped (download condition on Machine.State). Version 3: see its history.",
        "setpoints": {"Machine.ProductCode": 2, "Machine.TargetSpeed": 120, "Machine.FilmWidth": 250, "Machine.SealTemp": 150, "Machine.BagLength": 300},
        "download_conditions": {"guards": [{"tag": "Machine.State", "value": 0}]},
        "history": [
            {"setpoints": {"Machine.ProductCode": 2, "Machine.TargetSpeed": 100, "Machine.FilmWidth": 250, "Machine.SealTemp": 155, "Machine.BagLength": 300}, "changed_by": "engineer", "days_ago": 21},
            {"setpoints": {"Machine.ProductCode": 2, "Machine.TargetSpeed": 110, "Machine.FilmWidth": 250, "Machine.SealTemp": 150, "Machine.BagLength": 300}, "changed_by": "supervisor", "days_ago": 9},
        ],
    },
    {
        "name": "Large bag - laminate",
        "description": "Slow run on laminated film with a hotter seal. Download needs the machine stopped and the guard door closed.",
        "setpoints": {"Machine.ProductCode": 3, "Machine.TargetSpeed": 80, "Machine.FilmWidth": 420, "Machine.SealTemp": 180, "Machine.BagLength": 450, "Sealer.DwellTime": 500},
        "download_conditions": {"guards": [{"tag": "Machine.State", "value": 0}, {"tag": "IO.GuardDoorClosed", "value": True}]},
    },
]


# ─── Example data sources for each protocol (disabled, so nothing connects) ───

EXAMPLE_DATA_SOURCES = [
    {"name": "Example OPC UA PLC", "protocol": ProtocolType.OPCUA,
     "config": {"endpoint": "opc.tcp://192.168.1.10:4840", "description": "Example only. Enable it and set the PLC's address to read real tags."}},
    {"name": "Example Modbus TCP", "protocol": ProtocolType.MODBUS_TCP,
     "config": {"host": "192.168.1.20", "port": 502, "description": "Example only."}},
    {"name": "Example EtherNet/IP", "protocol": ProtocolType.ETHERNET_IP,
     "config": {"ip_address": "192.168.1.30", "slot": 0, "description": "Example only."}},
    {"name": "Example MQTT Broker", "protocol": ProtocolType.MQTT,
     "config": {"hostname": "192.168.1.40", "port": 1883, "topics": ["line1/#"], "description": "Example only."}},
]


async def create_demo_resources(session: AsyncSession):
    """Create the demo packaging line: data sources, tag labels, tags, screens,
    a screen template, jobs, production and Service page settings,
    preferences, and a week of sample history.

    Called by the create-demo project endpoint. It does NOT create users (a new
    project keeps the current project's users) and does NOT commit — the caller
    is responsible for committing.
    """
    # Data sources: Simulation drives every demo tag; the others are disabled examples
    sim_ds = DataSource(
        name="Simulation",
        protocol=ProtocolType.SIMULATION,
        enabled=True,
        config=json.dumps({"description": "Built-in simulation data source"}),
    )
    session.add(sim_ds)
    for ds in EXAMPLE_DATA_SOURCES:
        session.add(DataSource(name=ds["name"], protocol=ds["protocol"], enabled=False, config=json.dumps(ds["config"])))
    await session.flush()

    # Labels and tags
    labels = {spec["name"]: TagLabel(**spec) for spec in LABELS}
    session.add_all(labels.values())
    await session.flush()

    tags: dict[str, Tag] = {}
    for spec in TAGS:
        tag = _make_tag(spec, sim_ds.id)
        tag.labels = [labels[name] for name in spec.get("labels", [])]
        session.add(tag)
        tags[tag.name] = tag
    await session.flush()

    # Screens and the screen template
    for order, screen in enumerate(demo_screens()):
        session.add(Screen(
            name=screen["name"],
            slug=screen["slug"],
            is_default=screen.get("is_default", False),
            sort_order=order,
            layout_mode=screen["layout_mode"],
            target_resolution=json.dumps(screen["target_resolution"]) if screen["target_resolution"] else None,
            layout=json.dumps(screen["layout"]),
        ))
    for template in demo_screen_templates():
        session.add(ScreenTemplate(
            name=template["name"],
            description=template["description"],
            layout=json.dumps(template["layout"]),
            placeholders=json.dumps(template["placeholders"]),
        ))

    # Jobs (one with a version history)
    now = datetime.now(timezone.utc)
    for job_spec in DEMO_JOBS:
        history = job_spec.get("history", [])
        job = Job(
            name=job_spec["name"],
            description=job_spec["description"],
            version=len(history) + 1,
            setpoints=json.dumps(job_spec["setpoints"]),
            download_conditions=json.dumps(job_spec["download_conditions"]) if job_spec["download_conditions"] else None,
            created_by="engineer",
        )
        session.add(job)
        await session.flush()
        for version, entry in enumerate(history, start=1):
            session.add(JobHistory(
                job_id=job.id, job_name=job.name, version=version,
                setpoints=json.dumps(entry["setpoints"]), changed_by=entry["changed_by"],
                changed_at=now - timedelta(days=entry["days_ago"]),
            ))

    # Production settings: reporting tags and the top bar controls
    settings = {
        "production.good_count_tag": "Machine.GoodCount",
        "production.reject_fault_tags": json.dumps(["Machine.TempAlarm"]),
        "production.cycling_tag": "Machine.Running",
        "production.downtime_exception_tags": json.dumps(["Machine.FilmChangeFault"]),
        "production.target_rate": "7200",  # bags/hr, matches 120 units/min
        "production.machine_status_tag": "Machine.State",
        "production.cycle_start_tag": "Machine.CycleStartCmd",
        "production.reset_tag": "Machine.ResetCmd",
        "system.plc_version_tag": "PLC.Version",
        # Service page: the flattener heater stays on until pressed again
        "service.config": json.dumps({
            "overrides": {"Service.SealFlattener.HeaterEnable": {"mode": "toggle"}},
            "order": {},
        }),
        # New screens in this project start in absolute mode at 1920 x 1080
        "default_screen_layout": "absolute",
        "default_screen_resolution": DEMO_RESOLUTION_KEY,
    }
    for key, value in settings.items():
        await session.merge(AppSetting(key=key, value=value))
    await session.flush()

    _add_sample_history(session, tags, now)
    await session.flush()


def _add_sample_history(session: AsyncSession, tags: dict[str, Tag], now: datetime) -> None:
    """A week of 18-hour shifts: trend samples, reject and downtime alarms, and
    reason codes on some downtime periods, so Trends and Reports have data."""
    rng = random.Random()
    for day_offset in range(7, 0, -1):
        day_start = (now - timedelta(days=day_offset)).replace(hour=6, minute=0, second=0, microsecond=0)
        shift_minutes = 18 * 60

        # Trend samples every 5 minutes
        good_count = 0
        for minute in range(0, shift_minutes, 5):
            ts = day_start + timedelta(minutes=minute)
            good_count += rng.randint(520, 600)
            running = 0.0 if rng.random() < 0.1 else 1.0
            samples = {
                "Machine.GoodCount": float(good_count),
                "Machine.Running": running,
                "Machine.Speed": round(rng.uniform(110, 135), 1) if running else 0.0,
                "Machine.Temperature": round(rng.uniform(146, 154), 1),
                "Machine.Pressure": round(rng.uniform(4.8, 6.2), 2),
            }
            for name, value in samples.items():
                session.add(TrendData(tag_id=tags[name].id, timestamp=ts, value=value))

        # Short reject alarms (warning: counted as rejects, not downtime)
        for _ in range(rng.randint(2, 4)):
            triggered = day_start + timedelta(minutes=rng.randint(30, shift_minutes - 30))
            _add_alarm_history(session, tags["Machine.TempAlarm"], triggered,
                               triggered + timedelta(seconds=rng.randint(10, 120)), AlarmSeverity.WARNING)

        # Downtime (critical alarms) in separate hour slots, so periods don't overlap
        slots = rng.sample(range(1, 17), 4)
        downtime = [("Machine.PressureAlarm", s, rng.randint(5, 25)) for s in slots[:rng.randint(1, 2)]]
        downtime.append(("Machine.FilmChangeFault", slots[3], rng.randint(4, 12)))
        for name, slot, minutes in downtime:
            triggered = day_start + timedelta(hours=slot, minutes=rng.randint(0, 30))
            _add_alarm_history(session, tags[name], triggered, triggered + timedelta(minutes=minutes), AlarmSeverity.CRITICAL)
            # Operators gave a reason for most downtime (Reports page)
            if rng.random() < 0.7:
                code, text = (("MATERIAL", "Film roll changed") if name == "Machine.FilmChangeFault"
                              else rng.choice([("MECHANICAL", "Air leak at the jaw cylinder"),
                                               ("ELECTRICAL", "Regulator solenoid replaced"),
                                               ("OTHER", None)]))
                session.add(DowntimeAnnotation(
                    tag_name="", start_time=triggered.replace(tzinfo=None),
                    end_time=(triggered + timedelta(minutes=minutes)).replace(tzinfo=None),
                    reason_code=code, reason_text=text, annotated_by="operator",
                    annotated_at=triggered + timedelta(minutes=minutes + 5),
                ))


def _add_alarm_history(session: AsyncSession, tag: Tag, triggered: datetime, cleared: datetime, severity: AlarmSeverity) -> None:
    config = json.loads(tag.alarm_config)
    trigger_on = config.get("trigger_on", True)
    session.add(AlarmHistory(
        tag_id=tag.id,
        tag_name=tag.name,
        tag_display_name=tag.display_name,
        message=config["message"],
        severity=severity,
        triggered_at=triggered,
        cleared_at=cleared,
        trigger_value=str(trigger_on).lower(),
        clear_value=str(not trigger_on).lower(),
    ))
