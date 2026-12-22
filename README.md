# Industrial HMI

A web-based Human-Machine Interface (HMI) for industrial automation. Connects to PLCs via OPC UA, Modbus TCP, EtherNet/IP, and MQTT, and provides real-time dashboards, alarming, trending, job/recipe management, and a built-in screen designer.

This HMI runs in a web browser — think of it like a Rockwell FactoryTalk or CODESYS WebVisu, but open-source and protocol-agnostic. It works with any PLC brand that supports one of the protocols above.

## Screenshots

These come from the **Demo** project (File > New Project... > Demo), a packaging line on simulated tags that tours most features. See [The Demo Project](docs/user-guide.md#the-demo-project) in the User Guide.

| Overview | Controls | Stations |
|:--------:|:--------:|:--------:|
| ![Overview](docs/images/demo-overview.png) | ![Controls](docs/images/demo-controls.png) | ![Stations](docs/images/demo-stations.png) |

| Quality & Labels | Display Options | Grid Layout |
|:----------------:|:---------------:|:-----------:|
| ![Quality & Labels](docs/images/demo-quality-labels.png) | ![Display Options](docs/images/demo-display-options.png) | ![Grid Layout](docs/images/demo-grid-layout.png) |

| Screen Designer | Alarms | Trends |
|:---------------:|:------:|:------:|
| ![Screen Designer](docs/images/designer.png) | ![Alarms](docs/images/alarms.png) | ![Trends](docs/images/trends.png) |

| Jobs | Reports | Downtime and Reason Codes |
|:----:|:-------:|:-------------------------:|
| ![Jobs](docs/images/jobs.png) | ![Reports](docs/images/reports.png) | ![Downtime](docs/images/reports-downtime.png) |

| Settings — Tags | Settings — Data Sources | Settings — Reporting |
|:---------------:|:-----------------------:|:--------------------:|
| ![Settings Tags](docs/images/settings-tags.png) | ![Data Sources](docs/images/settings-datasources.png) | ![Reporting](docs/images/settings-reporting.png) |

| Projects | Service | Factory Config |
|:--------:|:-------:|:--------------:|
| ![Projects](docs/images/projects.png) | ![Service](docs/images/service.png) | ![Factory Config](docs/images/factory-config.png) |

| Login | Operator View | ZPL Label Preview |
|:-----:|:-------------:|:-----------------:|
| ![Login](docs/images/login.png) | ![Operator View](docs/images/operator-controls.png) | ![ZPL Preview](docs/images/support-zpl-preview.png) |

## Features

- **Real-time value display** — OPC-UA tags use subscriptions, so the PLC sends only changed values and they reach the browser over WebSocket in about 150 ms (Modbus and EtherNet/IP are still polled)
- **Drag-and-drop screen designer** — build screens visually with a widget palette, property panel, undo/redo, copy/paste, z-order, and grid snapping (like a Rockwell FTView or CODESYS screen editor, but in the browser)
- **Two layout modes** — pixel-perfect absolute positioning (the default for new screens, for dedicated panel PCs with fixed resolution) and a responsive grid (adapts to screen size)
- **Widget library** — status indicators, light indicators, gauges, counters, text values, toggles, buttons, parameter inputs, dropdown selects, control groups, text labels, containers, screen templates, OEE display, alarm summary, auto-fill tag lists, trend charts, QR codes, ZPL label previews, and Cognex and Zebra device panels
- **Per-widget styling** — font family, size, weight, color, italic
- **Conditional visibility and enable** — show/hide or enable/disable widgets based on tag values and/or user roles (e.g., show a "Start" button only when the machine is idle, or only for Engineers)
- **Alarm management** — boolean fault triggers from the PLC, acknowledgment, filtering, sorting, and alarm history (analog thresholds are handled on the PLC side and reported as boolean fault flags)
- **Fault help dialog** — auto-popup with images/animated GIFs and troubleshooting steps when an alarm triggers (great for training and reducing call-outs)
- **Trend charting** — historical data with configurable time ranges, saved views, and CSV export
- **Job/recipe management** — setpoint editing, download guards, version history, and upload-from-machine
- **Production reporting** — OEE, count, rate, uptime, downtime and idle time computed from trend and alarm history for any time range, with time-series charts, downtime Pareto and reason codes on downtime periods
- **Python scripting** — attach short scripts to command buttons for multi-tag writes, conditional logic, and simple automation (writing to a PLC tag from a script needs a signed-in user)
- **Tag import** — bulk import from HMI CSV, CODESYS XML, and RSLogix 500 CSV with preview and conflict resolution
- **Live OPC-UA tag browsing** — browse the PLC's address space and import tags directly (no manual address entry)
- **Data source management** — add PLC connections with built-in connection testing
- **Role-based access** — Operator, Supervisor, Engineer, Designer (similar to traditional HMI user levels)
- **Auto-logout** on inactivity (30 minutes, configurable to match shift length)
- **Audit trail** — logs all configuration changes, control actions, and logins with search and CSV export
- **Internal nonvolatile tags** — persistent values that survive restarts without needing a PLC (useful for operator-settable flags, counters, and HMI-only parameters)
- **Service page** — manual I/O monitoring and equipment actuation with momentary, toggle, and numeric modes (for commissioning and maintenance)
- **ZPL label preview** — offline Zebra label rendering without a printer
- **Multi-protocol PLC drivers** — OPC UA, Modbus TCP, EtherNet/IP, MQTT, and simulation
- **CSV export** on all data pages (alarms, trends, reports, audit)
- **Screen versioning** — automatic snapshot on every save (the history can be read through the API; there is no restore button yet)
- **Git-based project sharing** — share projects between engineers via a shared git repository with built-in commit, push, and pull from the Projects page
- **Runs fully offline** — no internet connection or cloud service required

## Prerequisites

You need two tools installed on your development machine. These are only needed for development — production deployments bundle everything (see the [Deployment Guide](docs/deployment.md)).

| Tool | What it is | Minimum | Windows | macOS | Linux |
|------|-----------|---------|---------|-------|-------|
| **Python** | Runs the backend server (PLC communication, tag engine, alarms, database) | 3.10+ | `winget install Python.Python.3.12` | `brew install python@3.12` | `sudo apt install python3 python3-pip` |
| **Node.js** | Builds the browser-based user interface | 18+ LTS | `winget install OpenJS.NodeJS.LTS` | `brew install node@22` | [nodejs.org](https://nodejs.org/) |

`pip` (Python's package manager) and `npm` (Node.js's package manager) come bundled automatically. No C compiler or special build tools are needed — all dependencies come prebuilt.

> **No admin rights on Windows?** Run `dev.bat install-prereqs` (or `.\dev.ps1 install-prereqs`) to install Python and Node.js entirely under your user profile at `%USERPROFILE%\.universal-hmi\tools\`. The per-user Python installer (`InstallAllUsers=0`) and the Node.js ZIP don't trigger UAC, and the user PATH is updated via `HKCU\Environment` so new terminals pick it up automatically.

> **Offline install:** The `install` command automatically detects a `backend/wheels/` directory and installs Python dependencies from local wheel files without requiring internet access. To pre-download wheels on a machine with internet, run:
> ```bash
> pip download -r backend/requirements.txt -d backend/wheels
> ```
> Then copy the project (including `backend/wheels/`) to the offline machine and run `install` as usual.

Run the `doctor` command to verify your environment:

```bash
./dev.sh doctor        # Linux / macOS
dev.bat doctor         # Windows CMD
.\dev.ps1 doctor       # Windows PowerShell
```

> **Windows note:** If PowerShell blocks script execution, run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` first.

## Quick Start

### Linux / macOS

```bash
git clone <repo-url>
cd universal-hmi
./dev.sh install       # Install pip + npm dependencies
./dev.sh dev           # Start backend (:8080) + frontend (:5173)
```

### Windows (CMD)

```cmd
git clone <repo-url>
cd universal-hmi
dev.bat install-prereqs   :: Optional: only if you don't have admin rights and lack Python/Node.js
dev.bat install
dev.bat dev
```

### Windows (PowerShell)

```powershell
git clone <repo-url>
cd universal-hmi
.\dev.ps1 install-prereqs   # Optional: only if you don't have admin rights and lack Python/Node.js
.\dev.ps1 install
.\dev.ps1 dev
```

Then open [http://localhost:5173](http://localhost:5173) in your browser and log in with one of the default users below. There is no seed step: on first start the server creates the database, the default users and a blank project called "New Project". To try the example packaging machine, use **New Project...** in the file menu with the **Demo** template.

## Default Users

Users belong to the project and are saved in its `.hmi.json` file, so each project has its own users. The first project on a new install starts with these, and a new project starts with a copy of the open project's users:

| Username | Credential | Login mode | Role |
|----------|------------|------------|------|
| admin | admin | Password | Designer |
| engineer | engineer | Password | Engineer |
| supervisor | 1234 | PIN | Supervisor |
| operator | 0000 | PIN | Operator |

## Dev Script Commands

All three scripts have the same commands, except that the `test` commands are only in `dev.sh` (on Windows, run the tests directly as shown under [Running Tests](#running-tests)):

| Command | Description |
|---------|-------------|
| `install-prereqs` | **Windows only.** Install Python and Node.js under `%USERPROFILE%\.universal-hmi\tools\` — no admin required |
| `install` | Download and install all software libraries the project depends on (offline-capable if `backend/wheels/` exists) |
| `dev` | Start both servers for development — the backend (port 8080) and the browser UI (port 5173) |
| `stop` | Stop any running dev servers |
| `build` | Compile the browser UI into production-ready files (checks for errors first) |
| `lint` | Check the frontend code for common mistakes and style issues |
| `check` | Run both `build` and `lint` together |
| `test` | Run all automated tests (backend + frontend). `dev.sh` only |
| `test:backend` | Run backend tests only. `dev.sh` only |
| `test:frontend` | Run frontend tests only. `dev.sh` only |
| `doctor` | Verify that Python, Node.js, and other prerequisites are installed correctly |

```bash
./dev.sh <command>       # Linux / macOS
dev.bat <command>        # Windows CMD
.\dev.ps1 <command>      # Windows PowerShell
```

### Running Tests

The project has about 630 automated tests that verify the alarm state machine, OEE calculations, tag simulation, tag writes, OPC UA reads, authentication, the screen designer, and more. Think of these like a self-check that confirms everything still works correctly after a code change.

```bash
# Run everything (Linux / macOS)
./dev.sh test

# Backend only (about 360 tests)
./dev.sh test:backend

# Frontend only (about 270 tests)
./dev.sh test:frontend

# Windows (CMD or PowerShell): run each half directly
#   in the backend folder:   ..\.venv\Scripts\python -m pytest tests/
#   in the frontend folder:  npx vitest run

# Backend with a coverage report (shows which code paths are tested)
cd backend && python -m pytest --cov=app tests/

# Run a single test file (useful when debugging a specific area)
cd backend && python -m pytest tests/unit/test_alarm_state_machine.py -v
cd frontend && npx vitest run src/hooks/__tests__/useDesignMode.test.ts
```

**Test dependencies:** Backend tests need the libraries in `backend/requirements-dev.txt`, installed into the project's virtual environment (the one `install` creates): `.venv/bin/pip install -r backend/requirements-dev.txt` on Linux / macOS, or `.venv\Scripts\pip install -r backend\requirements-dev.txt` on Windows. Frontend test dependencies are included in the normal `install` step.

### Running Frontend or Backend Independently

You can run just one half of the application if you're only working on one side:

```bash
# Browser UI only (any OS) — runs on port 5173
cd frontend
npm run dev              # Start the development server
npm run build            # Build for production
npm run lint             # Check code for issues

# Backend server only (any OS) — runs on port 8080
cd backend
python run.py            # Start the server (PLC comms, tag engine, API)
```

---

## Documentation

- **[User Guide](docs/user-guide.md)** — Login, navigation, screen designer, data sources, tags, alarms, trends, jobs, reports, projects, factory config, service page, integrations, settings, and user management
- **[Deployment Guide](docs/deployment.md)** — Packaging, installing on Linux/Windows panel PCs, updating, rollback, and production configuration
- **[Developer Guide](DEVELOPER.md)** — Architecture deep-dive, adding widgets, creating plugin integrations, and code conventions

## Architecture

The application has two halves, similar to how a traditional HMI has a runtime (what operators see) and an engineering environment (where you configure it):

- **Backend** (the `backend/` folder) — A Python server that handles PLC communication, the tag engine, alarm processing, trend logging, scripting, and pushing live data to browsers. Think of it as the "runtime" — it talks to your PLCs, evaluates alarms, and stores data. Built with FastAPI (a Python web framework) and SQLite (an embedded database, like a single-file version of SQL Server).
- **Frontend** (the `frontend/` folder) — The browser-based user interface that operators, supervisors, and engineers interact with. It displays live tag values, alarm lists, trends, reports, and includes the drag-and-drop screen designer. Built with React (a UI framework) and TypeScript (JavaScript with type checking).

## Configuration

The backend is configured via environment variables (prefixed with `HMI_`) or a `.env` text file in the `backend/` directory. Environment variables are name=value settings that control how the server behaves — similar to PLC system parameters.

| Variable | Default | Description |
|----------|---------|-------------|
| `HMI_DATABASE_URL` | `sqlite+aiosqlite:///<backend folder>/hmi.db` | Path to the database file (stores tags, screens, alarms, trends, users). Only SQLite is supported |
| `HMI_SECRET_KEY` | `change-me-in-production` | Security key for login tokens — change this on production systems |
| `HMI_ACCESS_TOKEN_EXPIRE_MINUTES` | `480` | How long a login session lasts before requiring re-login (480 = 8 hours) |
| `HMI_AUTO_LOGOUT_MINUTES` | `30` | Minutes of inactivity before the browser auto-logs out the user |
| `HMI_WS_UPDATE_INTERVAL_MS` | `500` | How often simulated tags change and Modbus/EtherNet/IP data sources are read (500 = twice per second). OPC-UA values arrive by subscription instead |
| `HMI_WS_SEND_WINDOW_MS` | `50` | After a value changes, how long the server collects more changes before sending them to the browsers in one message. Raise to 100 on a slow touch panel |
| `HMI_HOST` | `0.0.0.0` | Network address to listen on (`0.0.0.0` = accept connections from any network interface) |
| `HMI_PORT` | `8080` | TCP port the server listens on |
| `HMI_DEBUG` | `false` | Enable verbose logging and auto-reload on code changes (development only) |
| `HMI_TREND_RETENTION_DAYS` | `90` | How many days of trend history to keep before automatic cleanup |
| `HMI_AUDIT_RETENTION_DAYS` | `365` | How many days of audit trail entries to keep |
| `HMI_ALARM_RETENTION_DAYS` | `365` | How many days of alarm history to keep |
| `HMI_SCRIPT_TIMEOUT_SECONDS` | `5` | Maximum execution time for button scripts before they are killed |
| `HMI_PROJECTS_DIR` | `backend/projects/` | Override the projects directory — point at a cloned git repo to share projects between engineers |

## Building for Production

```bash
./dev.sh build           # or: dev.bat build / .\dev.ps1 build
```

This type-checks the code and compiles the browser UI into optimized files in `frontend/dist/`. The backend serves the UI from `backend/static/` when that folder exists, so no separate web server is needed. `deploy.sh` copies `frontend/dist/` there for you; to try a production build locally, copy `frontend/dist` to `backend/static` and open `http://localhost:8080`.

For production deployments, make sure to:
1. Set `HMI_SECRET_KEY` to a strong, unique value (the default is insecure).
2. Set `HMI_DEBUG` to `false`.
3. For internet-facing installations, place behind a reverse proxy with HTTPS.

For **panel PC deployment** (the most common use case — offline installation, auto-start on boot, compiled mode), see the [Deployment Guide](docs/deployment.md).

## Project Structure

```
universal-hmi/
├── dev.sh / dev.bat / dev.ps1   # Cross-platform helper scripts (like a Makefile)
├── backend/                     # SERVER — runs on the machine, talks to PLCs
│   ├── app/
│   │   ├── api/           # HTTP endpoints (what the browser calls to get/send data)
│   │   ├── core/          # Configuration, database setup, login/security
│   │   ├── drivers/       # PLC protocol drivers (OPC-UA, Modbus, EtherNet/IP, MQTT)
│   │   ├── models/        # Database table definitions (tags, screens, alarms, users, etc.)
│   │   ├── integrations/  # Plugin integrations (Zebra printer, Cognex DataMan, FTP hot folder)
│   │   ├── services/      # Core logic: tag engine, alarm service, trend service, script engine, demo project
│   │   └── main.py        # Server startup — ties everything together
│   ├── requirements.txt   # List of Python libraries the backend needs
│   └── run.py             # Entry point to start the server
├── frontend/                    # BROWSER UI — what operators and engineers see
│   ├── src/
│   │   ├── components/
│   │   │   ├── designer/  # Screen editor (palette, canvas, toolbar, property panel)
│   │   │   ├── layout/    # Navigation sidebar and header bar
│   │   │   ├── reports/   # OEE charts, downtime Pareto, production tables
│   │   │   └── widgets/   # Runtime display and control widgets
│   │   ├── hooks/         # Shared logic (login state, WebSocket connection, design mode)
│   │   ├── lib/           # HTTP client for calling the backend API
│   │   ├── pages/         # Full-page views (Dashboard, Alarms, Trends, Settings, etc.)
│   │   └── types/         # Data structure definitions
│   ├── package.json       # List of JavaScript libraries the frontend needs
│   └── vite.config.ts     # Build tool configuration
├── docs/
│   ├── user-guide.md     # End-user documentation
│   ├── deployment.md     # Panel PC deployment guide
│   └── images/           # Screenshots used by the README and guides
├── REQUIREMENTS.md        # Functional and non-functional requirements
└── CLAUDE.md              # Developer reference (for AI-assisted development)
```

## License

See [LICENSE](LICENSE) for details.
