# User Guide

This guide covers day-to-day operation and configuration of the HMI from the web browser interface. It is written for operators, supervisors, and engineers — no web development knowledge is needed.

---

## Logging In

You don't need to sign in to view screens, trends, alarms, jobs and reports. Sign in to make changes or use controls that need a role: press **Login** at the bottom of the sidebar, or sign in when the HMI asks ("Sign in to perform this action").

The HMI supports two login modes:

1. **Username / Password** — For engineers and designers. Enter your username and password, then click **Sign In**.
2. **PIN** — For operators and supervisors. Switch to the **PIN** tab, enter your PIN on the numeric keypad, and click **Sign In with PIN**.

![Login page with the PIN keypad](images/login.png)

After login, the bottom of the sidebar shows your name, role, and a **Logout** button. Sessions expire after 8 hours (configurable) or 30 minutes of inactivity.

## Navigating the Application

The sidebar provides access to all pages. Pages are filtered by role — operators see a streamlined sidebar, while engineers and designers see configuration tools.

| Page | Purpose | Who sees it |
|------|---------|--------------|
| **Dashboard** | Live process screens with real-time widgets | Everyone (no sign-in needed) |
| **Trends** | Historical data charting with saved views | Everyone |
| **Alarms** | Active alarms, acknowledgment, and history | Everyone |
| **Jobs** | Recipe/job management and download | Everyone (view) / Supervisor (manage) |
| **Reports** | OEE and production reports with charts | Everyone |
| **Projects** | Configuration bundles — export, import, switch | Engineer |
| **Settings** | Preferences and branding, tags, data sources, integrations, reporting, users, audit trail, system | Engineer |
| **Factory Config** | Touch-friendly parameter editing for commissioning | Engineer |
| **Service** | Manual I/O monitoring and equipment actuation | Engineer |
| **Support** | Support screen, system info, application logs, software update, ZPL label preview | Everyone |

"Engineer" here means Engineer or Designer. If the browser loses its live connection to the server, a red **Connection Lost — Attempting to reconnect...** bar appears under the header. This could mean the backend service has stopped, a network cable was disconnected, or the server is restarting after an update. The browser reconnects by itself when the server is available again, and the bar goes away. The alarm banner at the top scrolls active alarms with color-coded severity and an "Acknowledge All" button. When no alarms are active, the top bar can show a **machine status indicator** and **Cycle Start / Reset buttons** (configured in Settings > Reporting > Top Bar Controls).

![The demo project's Overview screen, with the sidebar collapsed](images/demo-overview.png)

---

## Creating and Editing Screens

Screens are the main way to visualize and interact with your process — similar to screens in FactoryTalk View, CODESYS WebVisu, or WinCC. Only users with the **Designer** role can create and edit screens.

### Creating a New Screen

1. Navigate to the **Dashboard** page.
2. Click the **+** button in the top-right corner of the screen tab bar.
3. Enter a **screen name** (e.g., "Motor Overview"). A URL-friendly slug is generated automatically.
4. Choose a **layout mode**:
   - **Absolute** (default) — Pixel-perfect fixed layout with a target resolution (e.g., 1920x1080). Best for dedicated panel PCs and touchscreens. At runtime the screen is scaled to fit the display, keeping its proportions.
   - **Grid** — Responsive 12-column layout that adapts to browser width. Best for desktop dashboards.

   New screens start in the mode set under **Settings → Preferences → Default Screen Layout** (Absolute unless changed).
5. Click **Create**. The new screen appears as a tab and you can start editing immediately.

### Entering Design Mode

- Press **Ctrl+E** or click the **Edit** button (pencil icon) in the screen tab bar.
- The screen designer activates with three panels:
  - **Widget Palette** (left) — Available widget types organized by category.
  - **Canvas** (center) — Your screen layout. Drag to move widgets, drag corners/edges to resize.
  - **Property Panel** (right) — Configure the selected widget's tag binding, appearance, and behavior.
  - **Toolbar** (top) — Undo/redo, save, grid controls, zoom.

![Design mode: widget palette, canvas with a selected gauge, and the property panel](images/designer.png)

### Adding Widgets

1. In design mode, click a widget type in the **Widget Palette** on the left, or drag it onto the canvas (or into a container) and let go where you want it.
2. The widget appears on the canvas and is immediately selected.
3. Use the **Property Panel** on the right to:
   - **Bind a tag** — Click the tag picker dropdown and search for a tag name. The widget will display that tag's live value.
   - **Set titles, units, and ranges** — Configure display text, engineering units, min/max values.
   - **Set colors and thresholds** — Define normal, warning, and critical color ranges.
   - **Configure visibility** — Control when the widget appears based on tag values and/or user roles.
   - **Configure enabled state** — Control when the widget is interactive.

### Available Widget Types

| Category | Widget | Description |
|----------|--------|-------------|
| **Display** | Status Indicator | Shows a tag's current state with color-coded labels (e.g., Running/Stopped/Faulted) |
| **Display** | Light Indicator | A colored lamp for a boolean tag, with on and off colors |
| **Display** | Gauge | Shows a value against its min/max range, as a bar, dial, ring, vertical bar or number |
| **Display** | Counter | Large numeric display for counts (good parts, rejects, etc.) |
| **Display** | Text Value | Displays a tag's value with units and optional "Change value" link |
| **Display** | Alarm Summary | Embedded list of active alarms |
| **Display** | OEE Display | Overall Equipment Effectiveness display with availability, performance, quality |
| **Display** | Auto Fill | Lists every tag that has a chosen label, as lamps and values |
| **Display** | Trend Chart | Embedded historical trend for selected tags with configurable time range and refresh |
| **Display** | QR Code | Shows a QR code for a tag's value or fixed text |
| **Display** | ZPL Preview | Renders a ZPL label template (from a tag or static text) as a live image preview |
| **Display** | Cognex Viewer | Shows a Cognex DataMan reader's status, last read and image (needs the Cognex integration) |
| **Display** | Zebra Printer | Shows a Zebra printer's status and faults, with optional controls (needs the Zebra integration) |
| **Input** | Toggle | ON/OFF switch bound to a boolean tag |
| **Input** | Button | Writes a set value to a tag, or runs a Python script (e.g., start/stop machine, reset counters) |
| **Input** | Parameter Input | Numeric or text input with validation and range limits |
| **Input** | Dropdown Select | Select from predefined values to write to a tag |
| **Input** | Control Group | A panel of several toggles, buttons, values, inputs and dropdowns in columns |
| **Layout** | Text Label | Fixed text, such as a heading or a note |
| **Layout** | Container | Groups child widgets; can also collapse, or show its widgets as carousel pages |
| **Layout** | Template | An instance of a saved screen template, with its own tag prefix |

Screens made with earlier versions may also contain a **Multi-Value** widget (several tag values in one card). It still works but is no longer in the palette.

**Writes to the machine.** Input widgets and command-button scripts write through the same checked path. A write to a tag read from a PLC only counts once the PLC confirms it. If the data source is disconnected or the PLC refuses the value, a red message at the bottom of the screen says which tag wasn't written and why, and the widget keeps showing the machine's real value.

In a command-button script, `write_tag(name, value)` writes to the PLC for a PLC tag and returns `True` or `False`, so a script can check it: `if not write_tag('Oven.SP', 150): log('setpoint not written')`. Each write waits for the PLC's answer, within the script's time limit. Writing to a PLC tag needs a signed-in user (Operator or higher); internal tags can still be written by anyone, as before.

### Moving, Resizing, and Arranging Widgets

- **Move**: Click and drag a widget to reposition it. Snap-to-grid keeps things aligned; on absolute screens hold **Alt** while dragging to place it freely. Widgets stay inside the canvas. A small label shows the position and size while you drag. Each drag is one undo step.
- **Move a group** (absolute screens): Select several widgets, then drag any one of them to move them all together. A container's widgets always move with it.
- **Nudge**: Arrow keys move the selection. On absolute screens: 1 px, or one grid step with **Shift**. On grid screens: one cell.
- **Move into or out of a container**: Drag a widget over a container until the container's outline turns green and dashed, then let go to put the widget inside it, where you dropped it. On a carousel container it goes on the page that is showing. Drag a widget out of its container and drop it on the canvas to take it out. Containers can't go inside other containers.
- **Resize**: On absolute screens, drag any edge or corner handle; the opposite edge stays put. Hold **Alt** to resize without snapping. On grid screens, drag the corner handle.
- **Fit**: On absolute screens, the **Fit** button next to the zoom controls zooms so the whole canvas is in view.
- **Carousel containers**: Use the page arrows on the container to show and edit one page at a time.
- **Touch and pen**: Moving, resizing and dragging from the palette also work with a finger or a pen. On empty canvas, a finger scrolls instead of drawing a selection box.
- **Multi-select**: Click empty canvas space and drag a marquee, or hold **Shift** and click multiple widgets.
- **Align**: Select multiple widgets, right-click, and choose alignment options (left, right, top, bottom, center).
- **Distribute**: Select 3+ widgets and make the gaps between them equal (horizontal or vertical). The outermost widgets stay where they are.
- **Copy, paste, duplicate**: Copying or duplicating a container brings its widgets along. Pasting again places each copy a little further along.
- **Z-Order**: Use **Ctrl+]** / **Ctrl+[** to bring forward or send backward. **Ctrl+Shift+]** / **Ctrl+Shift+[** for front/back.
- **Lock**: Lock a widget to prevent accidental moves or deletes. Locked widgets show a lock icon.

### Saving Screens

- Press **Ctrl+S** or click **Save** in the toolbar. A yellow dot on the screen name indicates unsaved changes.
- Click **Save & Exit** to save and return to runtime mode.
- Every save automatically creates a **version snapshot**. The version history can be read through the API (`GET /api/screens/{id}/versions`); there is no restore button yet.
- To discard changes, press **Ctrl+E** or **Escape** while in design mode and confirm.

### Deleting a Screen

1. Select the screen tab you want to delete.
2. Click the **trash** icon in the screen tab bar.
3. Confirm the deletion.

### Keyboard Shortcuts (Design Mode)

| Shortcut | Action |
|----------|--------|
| `Ctrl+E` | Toggle design mode |
| `Ctrl+S` | Save |
| `Ctrl+Z` | Undo |
| `Ctrl+Shift+Z` | Redo |
| `Ctrl+C` / `Ctrl+X` / `Ctrl+V` | Copy / Cut / Paste |
| `Ctrl+D` | Duplicate selected |
| `Ctrl+A` | Select all |
| `Ctrl+]` / `Ctrl+[` | Bring forward / Send backward |
| `Ctrl+Shift+]` / `Ctrl+Shift+[` | Bring to front / Send to back |
| `Delete` | Delete selected (with confirmation) |
| `Shift+Delete` | Delete selected (skip confirmation) |
| `Escape` | Clear selection |
| Arrow keys | Nudge selected (absolute: 1 px; grid: one cell) |
| `Shift` + arrow keys | Nudge by one grid step (absolute screens) |
| `Alt` while dragging | Move or resize without snapping (absolute screens) |
| `Shift`/`Ctrl` + click | Add or remove a widget from the selection |

---

## Connecting to a PLC (Data Sources)

Data sources define how the HMI communicates with your PLCs and controllers — similar to how you configure a communication channel in FactoryTalk Linx or a CODESYS gateway connection. Each data source represents one PLC or controller. Requires the **Engineer** or **Designer** role.

![Settings > Data Sources with the demo's example sources](images/settings-datasources.png)

### Adding a Data Source

1. Go to **Settings** > **Data Sources** tab.
2. Click **New Data Source**.
3. Fill in the configuration:
   - **Name** — A descriptive label (e.g., "Packaging Line PLC").
   - **Protocol** — Choose from:
     - **OPC-UA** — PLC address (e.g., `192.168.1.10`; you don't need to type `opc.tcp://`), port (leave blank for the standard 4840), optional security policy and credentials. If the address also includes a port, the **Port** field wins.
     - **Modbus TCP** — Host IP, port (default 502), unit ID.
     - **EtherNet/IP** — Host IP, slot number.
     - **MQTT** — Broker address, port, optional credentials, topic prefix.
     - **Simulation** — No configuration needed; generates demo values.
4. Click **Create**.

### Testing the Connection

1. After saving, click **Connect** (or **Reconnect**) on the data source row.
2. The system attempts to connect and reports success or failure.
3. For OPC-UA, the connection also auto-detects the CODESYS address prefix for tag import.

### Browsing and Importing Tags from an OPC-UA Server

The most direct way to populate tags is to browse them live from an OPC-UA server. This discovers every variable the PLC exposes and lets you import them in bulk — no CSV files or manual entry required.

1. Click the **Browse tags** button on a connected OPC-UA data source.
2. A browse dialog opens and loads the server's **root-level nodes** (folders and objects).
3. **Navigate the tree** — click the arrow icon on any folder to expand it and load its children on demand (lazy loading keeps things fast even on servers with thousands of nodes).
4. **Search** — type in the filter box to find tags by name or address. The filter searches across all loaded nodes. If you need deeper results, click **Full Scan** to load the entire server tree at once.
5. **Review tags** — each variable node shows its OPC-UA display name, relative address, and data type. Tags that already exist in the HMI are marked **Exists**.
6. **Import individual tags** — click **Create** next to any tag to import it immediately.
7. **Import all visible tags** — click **Create All** to import every tag in the current filtered view at once.

Imported tags are automatically configured with:
- **Name** derived from the OPC-UA display name
- **Address** set to the relative address (with the CODESYS prefix stripped when detected)
- **Data source** linked to the OPC-UA connection
- **Data type** mapped from the OPC-UA variant type (Boolean → `bool`, Int16/32/64 → `int`, Float/Double → `float`, String → `string`)
- **Access mode** set to `read` (adjustable later in the tag editor)

> **CODESYS servers:** When connecting to a CODESYS runtime, the HMI automatically detects the address prefix (e.g., `ns=4;s=|var|CODESYS_Control.Application.`) so that tag addresses are displayed as clean relative paths like `GVL.Motor_Speed` instead of full OPC-UA node IDs.

> **Tip:** After importing, go to **Settings > Tags** to enable trending, configure alarms, assign labels, or adjust access modes on the imported tags.

### How OPC-UA Values Reach the Screen (Subscriptions)

The HMI does not poll an OPC-UA PLC. When an OPC-UA data source connects, the HMI subscribes to every tag on it that has an address. The PLC then checks each value and sends only the values that changed. This keeps the load on the PLC and on the HMI host (a Raspberry Pi, for example) low, and it brings changes to the screen faster than polling did.

- **How fast:** at the default settings, a change in the PLC reaches the screen in about 150 ms, and at most about 300 ms.
- **Alarms** are checked as each change arrives, so a short alarm pulse is still caught.
- **Deadband:** a tag's deadband is sent to the PLC, so the PLC stops sending small changes below it. This matters most for noisy analog values.
- **Timestamps** come from the HMI's own clock, not the PLC's, because some PLCs have no real-time clock.
- **Job downloads and Capture from Machine** read their values from the PLC once, at the moment you press the button. If a download condition or a value can't be read, the HMI stops and tells you which tag, rather than guessing.
- **Reconnects:** if the connection drops, the HMI reconnects by itself and subscribes again. Tags show `bad` quality while the PLC is unreachable.

#### Advanced settings

Open a data source's editor and expand **Advanced** to change two intervals. Leave them blank to use the defaults.

| Setting | Default | What it does |
|---|---|---|
| **Publishing interval (ms)** | 100 | How often the PLC sends the changes it has collected. |
| **Sampling interval (ms)** | 100 | How often the PLC checks each value. |

The editor shows the screen time the two intervals give. Raise the publishing interval to 200 if a Raspberry Pi host or a slow touch panel can't keep up with a busy machine. After saving, press **Reconnect** on the data source for new values to take effect.

The PLC may raise either interval to its own minimum. CODESYS, for example, samples no faster than 100 ms by default. The PLC task that updates the OPC-UA variables also needs to run faster than the publishing interval, or values arrive only as fast as that task.

#### The status line

Under a connected OPC-UA data source, the list shows:

- **Subscribed to N tags**, and how many were refused.
- **Why tags were refused**, with the first few refused addresses.
- **Updates every … ms**, and whether the PLC changed the interval you asked for.
- **PLC limits** the PLC reported when the HMI connected, such as the number of items per call.

The status refreshes every few seconds while the page is open.

#### When a tag is refused

A refused tag shows `bad` quality on every screen, and the HMI does not poll it as a fallback. The status line and the application log say how many were refused and why. Common reasons and fixes:

| Reason shown | What it means | How to fix it |
|---|---|---|
| **no such node on the server (BadNodeIdUnknown)** | The address doesn't exist in the PLC. Often a typo, a renamed variable, or a variable not added to the PLC's symbol configuration. | Correct the tag's address in **Settings > Tags**, or add the variable to the PLC's symbol configuration (in CODESYS, the Symbol Configuration object) and download the PLC program. |
| **not a valid node id (BadNodeIdInvalid)** | The address isn't written as a valid OPC-UA node ID. | Correct the address, or browse the server and import the tag again. |
| **not a variable (BadAttributeIdInvalid)** | The address points to a folder or object, not a value. | Point the tag at the variable itself; browsing the server shows which nodes are variables. |
| **server monitored-item limit (BadTooManyMonitoredItems)** | The PLC accepts fewer subscribed values than the HMI has tags. | Raise the limit in the PLC's OPC-UA server settings, or remove tags you don't need. |
| **the server does not allow reading it (BadNotReadable)** or **access denied for this user (BadUserAccessDenied)** | The PLC doesn't allow this value to be read, or not by the user the HMI connects as. | Give the variable read access in the PLC, or connect with a user that has it. |

The HMI tries refused tags again every time the data source reconnects and whenever the tag list changes, so a fix in the PLC or in the tag list takes effect without restarting the HMI. Press **Reconnect** after a PLC change.

If the PLC refuses subscriptions entirely, the status line shows **Server refused subscriptions** with the PLC's reason, and every tag on that data source shows `bad`. Check the PLC's OPC-UA server settings for the number of subscriptions or sessions it allows.

---

## Importing Tags from Files

Tags represent data points in your system — sensor readings, setpoints, machine states, counters, fault flags, etc. Each tag maps to a variable in a PLC or controller. In addition to [browsing tags live from a PLC](#browsing-and-importing-tags-from-an-opc-ua-server), the HMI supports three file-based import formats for bulk tag creation.

### Method 1: HMI CSV Import

Best for manually maintained tag lists or exporting/importing between HMI instances.

1. Go to **Settings** > **Tags** tab.
2. Click **Import Tags**.
3. Select the **HMI CSV** format.
4. Upload a CSV file. The easiest start is the file from **Export CSV** on the Tags tab, which has a column for every tag setting (display name, help text, data type, address, limits, trending, alarms, simulation, enum mapping, visibility rules and labels). Only `name` is required; a short file works too:

   ```
   name,display_name,data_type,access_mode,engineering_units,min_value,max_value,address
   Machine.Speed,Line speed,float,read_write,units/min,0,200,
   Machine.Running,Motor running,bool,read_write,,,
   Machine.Temperature,Seal temp,float,read,°C,0,300,
   ```

   A blank cell leaves an existing tag's setting as it is. Labels are separated by `;`, and labels that don't exist yet are created. Built-in system tags (names starting with `$`) are not exported or imported.

5. Review the preview table. Check/uncheck individual tags.
6. Optionally assign a **data source**.
7. If tags already exist, choose a **conflict resolution** strategy:
   - **Skip conflicts** — Keep existing tags unchanged.
   - **Update conflicts** — Overwrite the settings you tick under **Fields to update** (display name, data type, address, limits, alarms, visibility, labels and so on). All are ticked to start.
8. Click **Import**. A summary shows how many tags were imported, updated, or skipped.

### Method 2: CODESYS XML Import

For importing tag structures directly from a CODESYS PLC project.

1. Click **Import Tags** and select **CODESYS XML**.
2. Upload the CODESYS symbol configuration XML file (exported from the CODESYS IDE).
3. The system parses the XML, expanding structs, function blocks, arrays, and enums into flat tag paths.
4. A grouped preview appears — tags are organized by their top-level program/struct.
5. Select/deselect entire groups or individual tags using checkboxes.
6. Optionally add a **tag name prefix** to namespace the imported tags.
7. Configure conflict resolution and click **Import**.

Enum types are automatically detected and their string mappings (e.g., `0: Stopped, 1: Running, 2: Faulted`) are preserved.

### Method 3: RSLogix 500 CSV Import

For Allen-Bradley SLC 500 / MicroLogix PLCs.

1. Click **Import Tags** and select **RSLogix 500**.
2. Upload the RSLogix 500 database CSV export.
3. Tags are grouped by file type (Bits, Integers, Floats, Timers, Counters, Strings, etc.).
4. Select the tags you need, configure conflict resolution, and click **Import**.

### Editing Tags After Import

- Click any tag row in the **Settings > Tags** table to edit its properties.
- Configure **display name**, **engineering units**, **data type**, and **address**.
- Enable **trending** to start recording historical data.
- Enable **alarms** and set severity, trigger condition, and message.
- Enable **simulation** for testing without a real PLC (sine, ramp, random, toggle, enum cycle).
- Tags without a data source or simulation are treated as **internal nonvolatile tags** — their values persist across application restarts (like retain variables in a PLC) and can be used as operator-settable flags, counters, or configuration parameters that don't need a PLC.
- Use **bulk operations** to update, label, or delete multiple tags at once.

![Settings > Tags, grouped by tag name prefix](images/settings-tags.png)

---

## Working with Alarms

### Viewing Active Alarms

1. Navigate to the **Alarms** page.
2. The **Active** tab shows all current alarms (uncleared).
3. Filter by severity using the dropdown (Critical, Warning, Info).
4. Search by alarm message, tag name, or display name.
5. Sort by clicking column headers (Severity, Time, Source, Message).

![Alarms page, Active tab](images/alarms.png)

### Acknowledging Alarms

- Click the **Acknowledge** button on an individual alarm row.
- Or click **Acknowledge All** to acknowledge all unacknowledged alarms at once.
- Alarms transition through four states:
  1. **Active / Unacknowledged** — Alarm condition is true, not yet acknowledged.
  2. **Active / Acknowledged** — Alarm condition is true, operator has acknowledged.
  3. **Inactive / Unacknowledged** — Alarm cleared before being acknowledged.
  4. **Inactive** — Alarm cleared and acknowledged (moves to history).

### Alarm History

- Switch to the **History** tab to view past alarms.
- History includes triggered time, acknowledged time/user, cleared time.
- Click **Export CSV** to download alarm records for reporting.

![Alarms page, History tab](images/alarms-history.png)

### Configuring Alarms on Tags

1. Go to **Settings** > **Tags** and click on a tag.
2. Enable alarms and configure:
   - **Type**: Boolean (triggers when the tag value matches the `trigger_on` value).
   - **Trigger On**: The value that activates the alarm (default: `true` — meaning the alarm fires when the tag becomes true).
   - **Severity**: Critical, Warning, or Info.
   - **Message**: Custom alarm text displayed to operators (e.g., "Conveyor Motor Overload").

> **Note**: This HMI uses boolean alarm triggers — the PLC sets a fault bit, and the HMI monitors it. Analog threshold alarming (high temperature, low pressure, etc.) should be handled in the PLC program and reported to the HMI as boolean fault flags. This is the standard practice in industrial automation because the PLC can react in real time, while the HMI is only for monitoring and acknowledgment.

### Fault Help Dialog

When configured, a help dialog automatically pops up when an alarm triggers, showing an image or animated GIF with troubleshooting instructions to guide the operator.

1. Go to **Settings** > **Tags** and click on a boolean tag with alarms enabled.
2. In the alarm configuration section, check **Show help dialog on fault**.
3. Click **Upload Image** to attach a help image (PNG, JPG, GIF, or WEBP, max 10 MB). Animated GIFs are supported for step-by-step visual guides.
4. Optionally enter **Help Instructions** with text-based troubleshooting steps.
5. Save the tag.

When the alarm triggers, operators see a dialog with:
- The alarm severity and message
- The uploaded help image/GIF
- The troubleshooting instructions
- **Acknowledge** and **Dismiss** buttons

The dialog shows once per alarm instance. If multiple alarms trigger simultaneously, the highest-severity alarm is shown first. Dismissing the dialog does not acknowledge the alarm — use the **Acknowledge** button or the Alarms page to acknowledge.

---

## Viewing Trends

1. Navigate to the **Trends** page.
2. Select up to **8 tags** from the tag list on the left.
3. Choose a time range: **1h**, **8h**, **24h**, **7d**, **30d**, or **Custom** date range.
4. The chart updates with historical data for the selected tags.

![Trends page showing a week of speed, temperature and pressure](images/trends.png)

### Saving and Loading Trend Views

- Click **Save View** to save the current tag selection and time range as a named view.
- Click **Load View** to recall a previously saved view.
- Views persist across sessions, making it easy to return to frequently monitored tag sets.

### Exporting Trend Data

- Click **Export CSV** to download the currently displayed trend data.
- The export includes timestamps, tag names, and values for the selected time range.

> **Tip**: Only tags with **trending enabled** in Settings > Tags will record historical data.

---

## Managing Jobs and Recipes

Jobs (also called recipes in some HMI systems) define sets of machine setpoints that can be downloaded to a PLC in one operation — like a recipe manager in FactoryTalk or a parameter set in a CODESYS recipe system. Requires **Supervisor** role or higher.

![Jobs page with a job's setpoints and download condition](images/jobs.png)

### Creating a Job

1. Navigate to the **Jobs** page.
2. Click **+ New Job**.
3. Enter a **name** and optional description.
4. Add **setpoints** — select writable tags and enter target values:
   - Tags are organized by label groups for easy navigation.
   - Use the search field to find specific tags.
   - Boolean tags show a toggle switch; numeric tags accept typed values.
5. Optionally add **download conditions** (guards):
   - Example: Machine must be in "idle" state and safety door must be "closed" before download.
   - Guards are checked before any setpoints are written.
6. Click **Save**.

### Downloading a Job to the Machine

1. Open a job from the list.
2. Review the setpoints displayed in the detail view.
3. Click **Download**.
4. The system checks all download conditions:
   - If any guard fails, the download is rejected with a descriptive error.
   - If all guards pass, the setpoints are written to the PLC one at a time.
5. A setting only counts as written once the PLC confirms it. If the data source is disconnected or the PLC refuses a value, the download reports **Job not fully downloaded** and lists each setting that didn't reach the machine and why. Settings written before the failure stay on the machine, so check them before running. The screen keeps showing the machine's real values.
6. When every setting is written, the `$ACTIVE_JOB` system tag is updated with the job name. A partial download doesn't change it.
7. The action is recorded in the audit trail, including partial downloads.

### Capturing Current Values as a New Job

- Click **Capture from Machine** to capture the current values of all writable tags and save them as a new job. This is useful for creating a baseline or saving a known-good configuration.

### Job Version History

- Each time a job is edited and saved, a new version is created automatically.
- View the version history to see what changed and who made the change.

![A job's version history](images/jobs-history.png)

---

## Production Reports

The Reports page computes production metrics on demand from the trend history and alarm history the HMI already records. There are no production runs to start or stop: pick a time range and the page works out the numbers for it.

### Viewing Reports

1. Navigate to the **Reports** page.
2. Choose a tab:
   - **Live (Last 8 Hours)** — the last 8 hours, refreshed automatically.
   - **Historical** — any time range. Use the presets (**Today**, **Yesterday**, **Last 7 Days**, **This Week**, **This Month**) or set a start and end date and time. **Granularity** (**Day / Week / Month**) sets the bucket size of the charts.
3. Both tabs show:
   - **Summary cards** — Count, Rate (against the target rate), Uptime, Downtime, Idle, and OEE.
   - **OEE Breakdown** — Availability × Performance × Quality = OEE.
   - **Time breakdown bar** — uptime (green), downtime (red) and idle (gray) as shares of the time range.
   - **Downtime periods table** — each downtime period with its faults, start, end, duration and reason code. Exception faults are marked, and their time is capped at 5 minutes.
4. The **Historical** tab also shows charts: OEE trend, production volume (good and reject counts), machine state over time, and a downtime Pareto by reason code.
5. Click **Export CSV** to download the report data.

![Reports page, Historical tab, for yesterday](images/reports.png)

### How the Numbers Are Worked Out

- **Count** — how much the **Good Count Tag** (a running counter in the PLC) went up during the time range. Every rise between trend samples is added up. When the counter drops (the PLC reset it, at shift or day change for example), the new value is counted up from 0, so ranges that span resets still count every part. Parts made between the last sample before a reset and the reset itself are not seen, so a faster trend sample rate on this tag loses fewer.
- **Rejects** — how many times the **Reject Fault Tags** alarmed during the time range.
- **Downtime** — time when any **critical**-severity alarm was active. A **Downtime Exception Tag** counts as downtime for at most 5 minutes per occurrence; the rest counts as idle.
- **Uptime** — time when the **Cycling Tag** was true and the machine was not down. With no cycling tag set, all time that isn't downtime counts as uptime.
- **Idle** — time that is neither uptime nor downtime.
- **OEE** — Availability (uptime ÷ (uptime + downtime)) × Performance (rate ÷ target rate, at most 100%) × Quality (count ÷ (count + rejects)).

Only tags with **trending enabled** have the history these numbers need.

### Assigning Reason Codes to Downtime

1. In the downtime periods table, click **Tag** on a period.
2. Pick a reason code and save.

The downtime Pareto chart groups downtime by these reason codes. Periods without one show as **Unassigned**.

![Machine state and downtime Pareto charts, and the downtime periods table with reason codes](images/reports-downtime.png)

### Configuring Production Settings

1. Go to **Settings** > **Reporting** tab, **Production Tracking** section.
2. **Cycling Tag** — a boolean tag that is true while the machine is cycling.
3. **Good Count Tag** — an integer or float tag that counts good parts in the PLC.
4. **Target Rate** — the rate the machine should run at, used for OEE performance.
5. **Reject Fault Tags** — alarm-enabled tags that mark a rejected product. Each alarm counts as one reject.
6. **Downtime Exception Tags** — alarm-enabled fault tags whose downtime is capped at 5 minutes per occurrence.
7. Click **Save**.

![Settings > Reporting, Production Tracking section](images/settings-reporting.png)

### Configuring Top Bar Controls

When no alarms are active, the top bar can display a machine status indicator and control buttons. To configure:

1. Go to **Settings** > **Reporting** tab, scroll to the **Top Bar Controls** section.
2. **Machine Status Tag** — select a tag whose value represents the machine state (e.g. "Running", "Stopped", "Faulted", "Idle"). The indicator is color-coded: green for running states, red for faulted, yellow for idle, gray for stopped.
3. **Cycle Start Tag** — select a boolean tag. Pressing the Cycle Start button in the top bar writes `true` to this tag.
4. **Reset Tag** — select a boolean tag. Pressing the Reset button writes `true` to this tag.
5. **Alarm Scroll Speed** — how fast active alarms scroll across the top bar.
6. Click **Save**. The controls appear in the top bar immediately (you may need to refresh the page).

If no tags are configured, the top bar remains blank when alarm-free. Each control is independently optional — you can configure just the status indicator, just the buttons, or any combination.

### Managing Reason Codes

Downtime reason codes are predefined categories that you assign to downtime periods on the Reports page. The downtime Pareto chart groups downtime by them.

1. Go to **Settings** > **Reporting** tab, scroll to the **Downtime Reason Codes** section.
2. Reason codes are saved with the project. A new project starts with the default codes: MECHANICAL, ELECTRICAL, MATERIAL, CHANGEOVER, OPERATOR, PLANNED_MAINTENANCE, QUALITY_HOLD, OTHER.
3. Click **Add Code** to create a new code with an optional category.
4. Use a row's buttons to edit, deactivate (or activate) or delete a code.
5. Deactivated codes are preserved for historical Pareto analysis but no longer appear in dropdown menus.

---

## Managing Projects

Projects bundle your HMI configuration (screens, tags, data sources) into a portable package that can be exported, imported, and version-tracked. This is useful for backing up configurations, deploying to multiple machines, or maintaining separate configs for different production lines. Requires **Engineer** role or higher.

![Projects page with the demo project selected](images/projects.png)

### Creating a Project

1. Navigate to the **Projects** page (or use **New Project...** in the header's file menu).
2. Click **New Project**.
3. Enter a **name**, **description**, and optional **version** string.
4. Choose a starting template:
   - **Blank** — Start fresh with an empty project.
   - **Demo** — A packaging line that shows most HMI features, running on simulated tags (see below).
5. Click **Create**.

Either way, the new project starts with a copy of the open project's users, so you stay signed in.

![File menu > New Project... with the Demo template selected](images/file-new-project-demo.png)

### The Demo Project

The Demo template builds a packaging line that doubles as a tour of the HMI. Every tag runs on the built-in **Simulation** data source, so no PLC is needed, and each screen says which features it shows:

| Screen | Shows |
|--------|-------|
| **Overview** (default) | Status indicator, radial/donut/vertical gauges with a target marker, counters, OEE, trend chart, alarm summary, light indicators in a container, system tags (`$ACTIVE_JOB`, `$CURRENT_TIME`) |
| **Controls** | Parameter inputs enabled only for supervisor and up, product dropdown, buttons in every style (tag writes and scripts), circle button, toggle, a light you tap to switch, control group with every control type, Cycle Start enabled only while the guard door is closed |
| **Stations** | Collapsible container and standard container with a tag prefix (relative `.Tag` names), carousel container with three pages, two instances of the **Conveyor Faceplate** screen template |
| **Quality & Labels** | Cognex Viewer and Zebra Printer widgets on simulated scanner and printer tags, ZPL label preview, QR code, Auto Fill (all tags labeled **Input**) |
| **Display Options** | All five gauge styles, widget chrome (full, compact, none), text styles, info button on and off, visibility by role and by tag, enabling by role |
| **Grid Layout** | The same kinds of widgets on the 12-column responsive grid |

| Overview | Controls | Stations |
|:--------:|:--------:|:--------:|
| ![Overview](images/demo-overview.png) | ![Controls](images/demo-controls.png) | ![Stations](images/demo-stations.png) |

| Quality & Labels | Display Options | Grid Layout |
|:----------------:|:---------------:|:-----------:|
| ![Quality & Labels](images/demo-quality-labels.png) | ![Display Options](images/demo-display-options.png) | ![Grid Layout](images/demo-grid-layout.png) |

The rest of the project fills the other pages:

- **Jobs** — three jobs with the **Job Setpoint** tags. *Medium bag* can only be downloaded while the machine is stopped and has two older versions in its history; *Large bag* also needs the guard door closed.
- **Alarms** — info, warning and critical alarms, including one that triggers when its tag goes false (guard door open). Each has fault help text.
- **Trends and Reports** — a week of speed, temperature, pressure, count and running history, reject and downtime alarms, and reason codes on most downtime periods. The film roll change is a downtime exception, so only its first 5 minutes count as downtime.
- **Top bar** — machine status, **Cycle Start** and **Reset** are set in Production Settings, and the PLC version tag shows at the bottom of the sidebar.
- **Service** — station groups from the **Service** labels plus the Inputs and Outputs lists; the flattener heater is set to toggle mode.
- **Factory Config** — options that hide the printer and scanner widgets when turned off (a widget visibility tag and tag visibility conditions), and two internal tags that keep their values through restarts.
- **Data Sources** — disabled example OPC UA, Modbus TCP, EtherNet/IP and MQTT sources to copy settings from.

Setpoints you change on the demo screens stay put until you change them again or download a job. Sign in as **operator** (PIN 0000) or **supervisor** (PIN 1234) to see how the role settings change the screens.

![The Controls screen signed in as operator: the setpoints and the script button are greyed out](images/operator-controls.png)

A new install has no seed step: on first start it makes a blank project called **New Project** with the default users (admin / admin, engineer / engineer, supervisor PIN 1234, operator PIN 0000). Change those passwords before the machine goes into production.

The Projects page lists the project files and shows the selected one's screens, tags, data sources and jobs.

### Exporting a Project

1. Select the active project and click **Export** (or use **Export .hmi.json** in the header's file menu).
2. The system packages all screens, tags, data sources, users, and settings into a `.hmi.json` file.
3. Save the file for backup, transfer to another HMI instance, or version control.

For a project that isn't open, **Download** saves its project file.

### Importing a Project

1. Click **Import** in the page header.
2. Select a `.hmi.json` file previously exported from any HMI instance.
3. Choose the import target: **Create new project** or **Import into existing project**. When importing into an existing project, choose **Skip existing** or **Overwrite existing** for items that are already there.
4. Pick the sections to import, check any dependency warnings, and import.

### Switching Between Projects

- Select a project that isn't open and click **Open** to make it the active configuration. The current state is replaced with the project's saved state. If the open project has unsaved changes, the HMI asks whether to save them first.
- Each project has its own users, and opening a project switches to them. If your username is in the project you open, you stay signed in with the role it gives you; otherwise you go back to the sign-in screen. A project file saved before users were part of projects keeps the current users, and they are written into the file the next time you save it.
- On the active project, click **Save** to write the running configuration back to its project file, **Save As** to save it as a new project, or **Discard Changes** to go back to the last save.
- **Delete** removes a project file that isn't open.

### Sharing Projects with Git

Projects can be shared between engineers via a shared git repository. This allows multiple engineers to collaborate on machine line configurations, maintain version history, and deploy updates to factory floor machines.

**Setup (one-time per engineer):**

1. Create a shared GitHub repository for your team (e.g., `your-org/hmi-projects`).
2. Clone the repository to your machine: `git clone https://github.com/your-org/hmi-projects.git`
3. Set the `HMI_PROJECTS_DIR` environment variable to the cloned repo path (in your `.env` file or system environment).
4. Restart the HMI server.

**Using Version Control:**

Once configured, a **Version Control** panel appears at the bottom of the Projects page:

- **Branch name** — shows which git branch you are on.
- **Unsaved changes** — indicates when project files have changed since the last commit.
- **Ahead/behind** — shows how many commits you are ahead of or behind the remote.
- **Commit** — saves the current project to disk, then stages and commits all `.hmi.json` files with your message.
- **Push** — sends your commits to the shared remote so other engineers can pull them.
- **Pull** — downloads commits from the remote. Uses rebase for clean linear history. If a merge conflict occurs, the pull is automatically aborted and you are prompted to resolve it manually via the git command line.
- **Recent commits** — expandable list showing the last 10 commits with hash, message, author, and time.

**Typical workflow:**

1. Make changes to your project (edit screens, add tags, etc.).
2. Click **Save** on the active project to write the `.hmi.json` file to disk.
3. Click **Commit** and enter a message describing what changed.
4. Click **Push** to share with your team.
5. Other engineers click **Pull** to get the latest changes, then **Open** the project.

**Factory deployment:** Clone the projects repo on the factory machine, set `HMI_PROJECTS_DIR`, and pull to get the latest released project. No git UI is needed on the factory machine — a simple `git pull` via script or command line is sufficient.

---

## Factory Configuration

The Factory Config page provides a simplified, touch-friendly interface for viewing and editing machine parameters. It is designed for commissioning, setup, and maintenance tasks where operators need to adjust parameters without navigating the full tag editor in Settings.

### How It Works

1. Navigate to **Factory Config** in the sidebar.
2. Parameters are displayed grouped by their tag labels (categories), with collapsible sections.
3. Each parameter shows its display name, current value, and engineering units.

![Factory Config page](images/factory-config.png)

### Editing Parameters

1. Click **Edit** in the header bar (requires Engineer role or higher).
2. The page enters edit mode — input controls appear next to each parameter:
   - **Boolean** tags show a toggle switch.
   - **Numeric** tags open a touch-friendly numeric keypad.
   - **Enum** tags show a dropdown with the mapped values (e.g., "Off", "On", "Auto").
   - **Text** tags open an alpha keyboard.
3. Modify the values you need to change.
4. Click **Save** to write all changes to the PLC in one batch, or **Cancel** to discard.

> **Note:** Only tags that have been assigned the "Factory Config" label in Settings > Tags appear on this page. To add parameters, go to Settings > Tags and apply the "Factory Config" label to the relevant tags.

---

## Service Page

The Service page provides manual I/O monitoring and equipment actuation for commissioning and maintenance. Requires **Engineer** or **Designer** role.

![Service page with station groups and the I/O monitor open](images/service.png)

### I/O Monitor

The **I/O** button in the page header opens and closes a side panel that shows all tags labeled "Input" or "Output" in a live read-only view, split into Input and Output lists. Values update in real time via WebSocket, showing engineering units and enum mappings.

### Service Controls

The main area lists all tags labeled "Service" are grouped by their additional labels and presented as interactive controls:

- **Momentary** (default) — Press and hold to send `true`, release to send `false`. Used for solenoids, valves, and cylinders.
- **Toggle** — Click to alternate between `true` and `false`. Used for pumps and motors.
- **Numeric/String/Enum** — Text or numeric input with on-screen keypads for touchscreen use.

### Configure Mode

Engineers can click **Configure** to enter edit mode, where they can:
- Override the default control mode for individual tags (momentary vs toggle).
- Reorder controls within groups, and the I/O lists, using arrow buttons.
- Settings are persisted server-side.

> **Note:** Only tags with the "Service", "Input", or "Output" labels appear on this page. Assign labels in Settings > Tags.

---

## Support and Diagnostics

The Support page provides system monitoring, log viewing, and software update management.

### Support Dashboard

The first tab shows a customizable support dashboard screen. Designers can add widgets (status indicators, gauges, alarm summaries) to display system health metrics. This screen works like any other HMI screen — enter design mode with Ctrl+E to add and configure widgets.

### System Info

The **System Info** tab shows details that help with remote support: the hostname, network adapters and their IP addresses, disk space, removable drives, and whether TeamViewer is installed and running.

### Application Logs

1. Switch to the **Application Logs** tab.
2. View real-time application log entries from the backend.
3. Filter by log level: **DEBUG**, **INFO**, **WARNING**, **ERROR**, **CRITICAL**.
4. Search logs by keyword.
5. Enable **Auto-refresh** to stream new log entries as they arrive.

### ZPL Label Preview

1. Switch to the **ZPL Preview** tab.
2. Enter ZPL code in the text editor or upload a `.zpl` file (drag-and-drop supported).
3. Select a **DPI** (152, 203, 300, or 600) to match your target printer.
4. The label is rendered as a PNG image in the preview pane using the backend's offline renderer (Pillow-based, no internet required).
5. Click **Download PNG** to save the rendered image.

![ZPL Preview rendering the demo's shipping label](images/support-zpl-preview.png)

The renderer supports text (`^FD`, `^A`, `^FB`), barcodes (Code 128, Code 39), QR codes (`^BQ`), graphics (`^GB`, `^GC`, `^GD`, `^GF`), rotation (`^FW`), reverse fields (`^FR`, `^LR`), hex escapes (`^FH`), and compressed graphic fields (`:Z64:`, `:B64:`).

### Software Update

Supervisors, engineers and designers can apply updates.

1. Switch to the **Software Update** tab.
2. The page displays current system information: version, platform, Python version, install type, install path, and uptime.
3. To apply an update:
   - Click **Select Update Package** and browse to a deployment archive (`.tar.gz` or `.zip`). The file browser shows the folders and drives of the machine the HMI server runs on (for example, a USB stick in the panel PC), not the computer your browser is on.
   - The package is validated — the UI shows what's included (backend, frontend, wheels).
   - Click **Apply Update** and confirm.
   - The system applies the update and restarts automatically.
4. The update is recorded in the audit trail.

> See the [Deployment Guide](deployment.md#updating-an-existing-installation) for full details on the update process and what is preserved.

---

## Configuring Integrations

Integrations connect the HMI to third-party equipment like Zebra label printers, Cognex barcode readers, and an FTP hot folder (an FTP server that sends uploaded label files to a Zebra printer). Each integration runs as a background service that creates "virtual tags" — these appear alongside PLC tags everywhere in the HMI (dashboards, alarms, trends) and update in real time. For example, a Zebra printer integration creates tags like `zebra.status`, `zebra.paper_out`, and `zebra.labels_in_queue`.

### Adding an Integration

1. Go to **Settings** > **Integrations** tab.
2. Click **+ Add Integration**.
3. Choose an integration type from the available list (e.g., Zebra Printer, Cognex DataMan, FTP Hot Folder).
4. Enter a **name** and configure the type-specific settings (IP address, port, poll interval, tag prefix).
5. Click **Save**.

### Enabling and Disabling

- Toggle the **Enabled** switch on an integration row to start or stop it.
- Enabled integrations connect automatically on HMI startup.
- The status column shows **Running**, **Stopped**, or **Error** with a message.

### Using Integration Tags

Once an integration is running, its virtual tags appear in the tag list alongside PLC tags. You can:
- Bind them to dashboard widgets (e.g., show printer status on a status indicator).
- Enable trending to record historical data.
- Configure alarms on integration tags (e.g., alert when a printer reports "Paper Out").

For example, a Zebra Printer integration with prefix `zebra` provides tags like `zebra.status`, `zebra.paper_out`, `zebra.labels_in_queue` — all updated in real time.

---

## Settings Page Overview

The Settings page is the central configuration hub, organized into tabs:

| Tab | Purpose |
|-----|---------|
| **Preferences** | Themes (light and dark, plus custom themes), branding (site title, navigation title, favicon, accent color), and defaults for new screens (layout mode and target resolution) |
| **Tags** | Create, edit, delete, and bulk-manage data points. Configure data types, addresses, alarms, trending, simulation, and enum mappings |
| **Data Sources** | Add and configure PLC connections (OPC-UA, Modbus, EtherNet/IP, MQTT, Simulation) with test and browse capabilities |
| **Integrations** | Manage third-party equipment connections (printers, barcode readers, FTP hot folder) |
| **Reporting** | Tag bindings for production tracking, top bar machine controls and alarm scroll speed, and downtime reason codes |
| **Users** | Create and delete user accounts |
| **Audit Trail** | Browse all configuration changes with timestamps, usernames, actions, and source IPs. Filter and export to CSV |
| **System** | System information (HMI and PLC program version, platform, install type and path, database, uptime) and the PLC version tag setting |

---

## Managing Users

User management in the app requires the **Engineer** or **Designer** role. Go to **Settings** > **Users**. (Through the API, supervisors can also list, create and edit users.)

Users belong to the open project and are saved in its `.hmi.json` file with their password hashes (one-way scrambles of the passwords, not the passwords themselves). Adding, editing or deleting a user counts as an unsaved project change, like editing a tag: **Save** the project to keep it in the file. Anyone who has the project file, or its git history, has those hashes, so use real passwords on production machines.

### Adding a User

1. Fill in the **Create User** form at the top of the page.
2. Enter **username**, **display name**, and **password / PIN**.
3. Select a **login mode**: **Password** or **PIN**.
4. Select a **role**:
   - **Operator** — View dashboards, acknowledge alarms, view trends/reports.
   - **Supervisor** — All operator abilities + manage jobs, view users.
   - **Engineer** — All supervisor abilities + configure tags, data sources, alarms.
   - **Designer** — All engineer abilities + create and edit screens.
5. Click **Create**.

### Deleting a User

- The user list shows each account's username, display name, role and whether it is active.
- Click a user's trash icon to delete the account permanently. You can't delete yourself.
- Editing an existing user (display name, password, role or active flag) isn't available in the Settings page yet; it can be done through the API (`PUT /api/users/{id}`).

![Settings > Users with the default users](images/settings-users.png)

---

## Audit Trail

All configuration changes are logged with timestamps, usernames, actions, and source IPs.

1. Go to **Settings** > **Audit Trail** tab.
2. Browse logged actions: logins, tag changes, screen saves, user edits, job downloads, etc.
3. Filter by **action type** using the dropdown.
4. **Search** by keyword across all audit fields.
5. Click **Export CSV** to download the full audit log.

![Settings > Audit Trail](images/settings-audit.png)
