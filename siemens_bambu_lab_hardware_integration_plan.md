# Cosmochute Agentic OS: Siemens 3D CAD/PLM & Bambu Lab Integration Plan

## 1. Executive Summary

This document defines the production integration blueprint for connecting **Siemens 3D CAD/PLM** (Siemens NX, Solid Edge, Teamcenter, Simcenter) and **Bambu Lab 3D Printers** (via Local LAN MQTT/FTPS or Bambu Cloud) into **Cosmochute Agentic OS** as governed **Model Context Protocol (MCP)** tool layers.

### Core Architectural Principles
* **Deterministic Execution Over Generative Guessing:** The LLM never generates raw 3D triangles or unverified machine G-code directly. Instead, the LLM reads requirements, proposes structured parameters, and invokes typed MCP tools backed by **NX Open / Solid Edge APIs**, **Simcenter solvers**, and **Bambu Lab status/control interfaces**.
* **Silent Policy Enforcement:** Backend Python enforces `READ`, `DRAFT`, and `WRITE` boundaries without exposing internal policy jargon in the user interface.
* **Two-Step Human Approval for Physical & PLM Mutations:** Any action that checks in/releases a CAD revision in Teamcenter or starts/stops/controls a physical 3D printer pauses for human inspection (`Inspect Diff -> Approve & Commit`) with an idempotency key.
* **Data Classification & Local Routing (`model.md` Alignment):** Proprietary CAD geometry, STEP/3MF files, and restricted engineering specifications route exclusively to the local/on-premise open-weight model path (`IBM Granite 4.2` / `Mistral Ministral 3`), preventing cloud leakage.

---

## 2. End-to-End Digital-to-Physical Workflow

```text
[Requirements: WayPoint / Teamcenter]
                 │  (READ: Load limits, mass budget, envelope)
                 ▼
[Cosmo Agentic OS Reasoning Loop]
                 │  (DRAFT: Propose CAD parameters & run NX Open / Solid Edge)
                 ▼
[Deterministic Solver & Rule Check: Simcenter / NX Check-Mate]
                 │  (Auto-iterate until mass, stress & tolerance rules pass)
                 ▼
[Human Engineering Sign-Off: Inspect Diff -> Approve & Commit]
        ┌────────┴────────┐
        ▼                 ▼
[Teamcenter PLM]   [Bambu Lab MCP Bridge]
(Release Revision)  (Stage .3mf / Approve Print)
```

1. **Requirement Extraction (`READ`):** Engineer selects a requirement in WayPoint or Teamcenter (e.g., *Optical Sensor Bracket: mass $\le 180\text{ g}$, mounting pitch $40\text{ mm}$, safety factor $\ge 2.0$*).
2. **Parametric CAD Variant Generation (`DRAFT`):** The agent invokes the Siemens MCP server to update parametric expressions in an isolated draft workspace via **NX Open (Python)** or **Solid Edge API**, then exports mass properties and bounding box metrics.
3. **Physics & Tolerance Verification (`DRAFT`):** The OS triggers **NX Check-Mate** (edge distance, wall thickness, manufacturability) and **Simcenter** FEA checks. Failed candidates loop back automatically to the agent with solver diagnostics until constraints pass.
4. **PLM Check-In (`WRITE` — Human Approved):** The engineer reviews the CAD preview, simulation pass/fail report, and diff summary, then approves the Teamcenter check-in.
5. **Rapid Prototyping on Bambu Lab (`READ` -> `DRAFT` -> `WRITE`):**
   * The OS checks printer readiness (`READ`: nozzle/bed temperature, AMS filament material/color, chamber state) via the Bambu Lab MCP connector.
   * Slices/stages the `.3mf` job (`DRAFT`) and presents a hardware confirmation card showing filament type, estimated print time, and target printer serial.
   * Physical printing begins **only** after explicit human approval (`Approve & Commit`).

---

## 3. Siemens 3D CAD / PLM Integration Architecture

### 3.1 Supported Siemens Stack
* **CAD Authoring:** Siemens NX (`NX Open` Python/.NET API) & Solid Edge (`Solid Edge COM/.NET API`).
* **Simulation & Rule Checking:** Simcenter 3D / Nastran (FEA/thermal) & NX Check-Mate.
* **PLM & Requirements:** Siemens Teamcenter (REST / SOA APIs) & Polarion ALM (paired with WayPoint).

### 3.2 MCP Tool Schema (`siemens_cad_mcp`)

| Tool Name | Access Tier | Purpose & Inputs | Deterministic Output |
| :--- | :--- | :--- | :--- |
| `siemens.get_part_parameters` | `READ` | Reads active expressions, dimensions, material assignment, and mass properties from a template `.prt` / `.par` file. | Parameter dictionary, current mass ($\text{g}$), bounding box ($\text{mm}$). |
| `siemens.list_requirements` | `READ` | Fetches linked engineering constraints from Teamcenter / Polarion / WayPoint. | Structured constraint table (target values, tolerances, units). |
| `siemens.update_draft_variant` | `DRAFT` | Clones template into an isolated sandbox directory and applies updated parametric expressions via NX Open / Solid Edge. | Draft file path, updated mass, geometry rebuild status (`OK` / `FAILED`). |
| `siemens.run_validation` | `DRAFT` | Runs NX Check-Mate manufacturability rules and Simcenter stress/thermal checks on the draft part. | Pass/fail per rule, max Von Mises stress ($\text{MPa}$), safety factor. |
| `siemens.export_preview` | `DRAFT` | Generates a neutral `.step` file, `.3mf` mesh for 3D printing, and orthographic PNG renders for review. | Paths to `.step`, `.3mf`, and preview images. |
| `siemens.commit_plm_revision` | `WRITE` | Checks in the validated draft part and simulation report as a new revision in Teamcenter. | Revision ID, audit log hash, timestamp *(Requires Human Approval)*. |

### 3.3 Workstation Bridge & Security Rules
* **Workstation Agent Daemon:** Because Siemens NX and Solid Edge run on Windows/Linux engineering workstations, a lightweight local MCP bridge runs on the CAD workstation and communicates over mutual TLS (`mTLS`) with `backend/aios`.
* **Zero Cloud Leakage for CAD IP:** All CAD files and STEP exports carry `classification: Restricted`, forcing inference onto the local self-hosted model endpoint defined in `model.md`.
* **No Unverified Claims:** The assistant may only report a design as "verified" when `siemens.run_validation` returns `passed: true` across every constraint.

---

## 4. Bambu Lab 3D Printer Integration Architecture

### 4.1 Connection Modes
1. **Local LAN Mode (Recommended for Engineering Labs):**
   * Connects directly over the local network using **MQTT over TLS (port `8883`)** for telemetry/commands and **FTPS (port `990`)** for `.3mf` / `.gcode` file transfer.
   * Authenticates using the printer's **Local IP**, **Serial Number**, and **8-digit LAN Access Code** stored in the user's encrypted credential vault (never hardcoded).
   * Works completely offline without external cloud dependency.
2. **Bambu Cloud Mode (Optional Remote Monitoring):**
   * Connects via Bambu Cloud MQTT broker using per-user authenticated session tokens for remote fleet status checks.

### 4.2 MCP Tool Schema (`bambulab_mcp`)

| Tool Name | Access Tier | Purpose & Inputs | Safety & Governance Guardrails |
| :--- | :--- | :--- | :--- |
| `bambu.get_printer_status` | `READ` | Reads live state (`IDLE`, `RUNNING`, `PAUSED`, `FAILED`), print progress (`%`), remaining time, and active file name. | Safe read-only telemetry. |
| `bambu.get_temperatures_and_ams` | `READ` | Reads nozzle/bed/chamber temperatures ($^\circ\text{C}$) and AMS tray filament types, colors, and remaining estimates. | Safe read-only telemetry. |
| `bambu.get_camera_snapshot` | `READ` | Captures current chamber camera frame for visual inspection or spaghetti/defect verification. | Returns image attachment in chat; no document Sources badge. |
| `bambu.stage_print_job` | `DRAFT` | Validates filament compatibility (e.g., PETG/PAHT-CF vs. requirement), uploads `.3mf` via FTPS to `/cache`, and prepares print parameters. | Does **not** heat bed or move axes; prepares approval payload. |
| `bambu.start_print` | `WRITE` | Triggers `project_file` MQTT print start command for a staged `.3mf` file. | **Requires Two-Step Human Approval** + physical bed-clear checklist confirmation. |
| `bambu.control_job` | `WRITE` | Pauses, resumes, or cancels an active print job. | **Requires Human Approval** with idempotency key. |

### 4.3 Hardware Safety Interlocks
* **Temperature & G-Code Bounds:** Raw arbitrary G-code injection is disabled by default; only validated `.3mf` slices exported through approved profiles are permitted.
* **Material Verification:** Before staging a print, `bambu.stage_print_job` cross-checks the loaded AMS filament material against the thermal/mechanical requirement from WayPoint or Siemens PLM (flagging a mismatch if PLA is loaded for a high-temperature bracket).
* **Mandatory Bed-Clear Confirmation:** The `Inspect Diff -> Approve & Commit` card explicitly displays target printer serial, loaded filament, estimated duration, and a confirmation check that the build plate is clear.

---

## 5. Phased Implementation Roadmap

### Phase 1: Read-Only Telemetry & Parameter Inspection (Week 1)
* Stand up `siemens_cad_mcp` with `get_part_parameters` and `list_requirements` (connected to WayPoint/Teamcenter).
* Stand up `bambulab_mcp` in Local LAN mode with `get_printer_status`, `get_temperatures_and_ams`, and `get_camera_snapshot`.
* Verify live tool routing in `backend/aios` without mock data or hardcoded IDs.

### Phase 2: Sandboxed CAD Variants & Validation Loop (Week 2)
* Implement `siemens.update_draft_variant`, `siemens.run_validation` (NX Check-Mate / Simcenter), and `siemens.export_preview`.
* Connect iterative self-correction loop in `backend/aios` so failed stress/mass runs automatically adjust parameters up to a configurable iteration cap (e.g., max 5 solver loops).
* Route all `Restricted` CAD payloads to the local open-weight model (`IBM Granite 4.2` / `Mistral Ministral 3`).

### Phase 3: Governed PLM Commit & Staged 3D Printing (Week 3)
* Wire `siemens.commit_plm_revision` and `bambu.stage_print_job` -> `bambu.start_print` into the two-step approval UI (`Inspect Diff -> Approve & Commit`) and Microsoft Teams Adaptive Cards.
* Enforce idempotency keys on all `WRITE` actions so network retries never trigger duplicate Teamcenter revisions or duplicate print commands.

### Phase 4: Closed-Loop Digital Thread & Proactive Alerts (Week 4)
* Publish printer completion, filament runout, and Simcenter validation events into the live notification feed and Teams proactive cards.
* Link physical print serial numbers and sensor/camera inspection snapshots back to the Teamcenter part revision for full aerospace/defense traceability.

---

## 6. Verification & Acceptance Checklist

- [ ] **Zero Hardcoded Secrets:** All Siemens PLM URLs, workstation mTLS certs, and Bambu Lab IP/Serial/LAN codes are loaded per-user from encrypted secrets/environment config.
- [ ] **Classification Routing:** `Restricted` CAD geometry never leaves local/on-premise infrastructure.
- [ ] **Deterministic Truthfulness:** Assistant reports CAD pass/fail metrics strictly from solver outputs and printer state strictly from live MQTT telemetry.
- [ ] **Clean UI Compliance:** Zero internal policy/gate terminology in UI or responses; document Sources shown *only* for retrieved documents; mic-only voice with zero TTS playback.
- [ ] **Safe Write Boundary:** Neither Teamcenter check-in nor Bambu Lab print start can execute without explicit user approval and idempotency verification.