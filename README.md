# WAHA AI EYE — Windows Desktop

**Product:** local-first AI camera companion for EZVIZ RTSP, hybrid AI, and an existing Hermes Agent installation.

This repository is a functional foundation with real camera streaming, local/cloud text chat routing, OpenAI-compatible image analysis, local event storage, a Hermes API bridge, and an MCP server exposing selected WAHA tools. Voice (STT/TTS/wake word), automatic object detection, and production installer packaging remain clearly marked follow-on implementation work; they are not represented as completed features.

## Requirements

- Windows 10/11 x64
- Node.js 20+
- Python 3.10–3.12 (recommended)
- EZVIZ camera with RTSP enabled and reachable on the same LAN
- Optional: LM Studio or Ollama
- Optional: existing Hermes Agent API Server

## 1. Install

```powershell
npm install
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r backend\requirements.txt
Copy-Item .env.example .env
```

Edit `.env`:

- `LOCAL_PROVIDER=lmstudio` or `ollama`
- `LOCAL_MODEL` must match the model identifier served by your local runtime.
- `AI_PROVIDER=hybrid` tries local first and cloud only if local fails and a cloud key is configured.
- `VISION_MODEL` must be an image-capable model served by `VISION_BASE_URL`.
- Set `HERMES_BASE_URL` to the actual API Server address for your existing Hermes installation. The default is only a probe default, not a claim about your installed port.

## 2. Start Backend

PowerShell window 1:

```powershell
.\.venv\Scripts\Activate.ps1
python -m uvicorn backend.app:app --host 127.0.0.1 --port 8765
```

Health: `http://127.0.0.1:8765/api/health`
API docs: `http://127.0.0.1:8765/docs`

## 3. Start Desktop

PowerShell window 2:

```powershell
npm run dev
```

## 4. Camera

1. Enable RTSP/local streaming for your EZVIZ model in its supported settings.
2. Use the exact RTSP URL already verified in VLC.
3. Paste it into the password-style field in WAHA AI EYE and select Start Stream.
4. The RTSP URL remains in backend process memory only; it is not persisted to SQLite or `.env`.

Do not expose RTSP to the public internet or share the URL/verification code. RTSP paths and ports vary by camera model and firmware.

## 5. Hermes Agent integration

Hermes is treated as an **existing external process**. WAHA does not install, upgrade, or modify it.

1. Ensure Hermes API Server is enabled according to the documentation for your installed Hermes version.
2. Set `HERMES_BASE_URL` and, if configured, `HERMES_API_KEY` in `.env`.
3. Restart WAHA Core.
4. Check `GET /api/hermes/status` or the Hermes status in the app. The probe checks `/health` and `/v1/capabilities`; availability and paths can differ by Hermes version/configuration.
5. Test a message with `POST /api/hermes/chat`.

Example:

```powershell
Invoke-RestMethod http://127.0.0.1:8765/api/hermes/status
Invoke-RestMethod -Method Post http://127.0.0.1:8765/api/hermes/chat `
  -ContentType 'application/json' `
  -Body '{"message":"Reply briefly in Arabic: connection test"}'
```

### MCP tools

WAHA includes an MCP server (`mcp_server/server.py`) with limited tools: `camera_status`, `camera_snapshot`, `events_search`, and `events_add`. Start it from the project root:

```powershell
.\.venv\Scripts\Activate.ps1
$env:WAHA_CORE_URL='http://127.0.0.1:8765'
python -m mcp_server.server
```

The MCP server uses stdio by default. Register it in Hermes using the MCP configuration mechanism documented for your installed Hermes version. Do not copy a config snippet blindly across Hermes versions; config schemas and CLI commands may change. See `docs/HERMES-INTEGRATION.md`.

## 6. API overview

Robot endpoints live under `/api/robot/*` — see [`docs/ROBOT.md`](docs/ROBOT.md) for the full list and `.env` options.

| Endpoint | Purpose |
|---|---|
| `GET /api/health` | Core status |
| `POST /api/camera/test` | Test RTSP credentials/stream |
| `POST /api/camera/start` | Start shared camera capture |
| `POST /api/camera/stop` | Stop capture |
| `GET /api/camera/status` | Camera status |
| `GET /api/camera/stream` | MJPEG stream |
| `GET /api/camera/snapshot` | Current frame as base64 |
| `POST /api/vision/analyze` | Analyze base64 JPEG via compatible VLM |
| `POST /api/chat` | Hybrid local/cloud chat |
| `GET /api/hermes/status` | Probe Hermes API Server |
| `POST /api/hermes/chat` | Send a message to Hermes |
| `GET /api/events` | List events |
| `POST /api/events` | Save event |
| `DELETE /api/events/{id}` | Delete event |
| `POST /api/docs/upload` | Upload a PDF, Word, image, or text file for grounded Q&A |
| `GET /api/docs` | List saved documents |
| `POST /api/docs/ask` | Ask a question answered strictly from the file(s) |
| `DELETE /api/docs/{id}` | Delete a document and its chunks |

Document Q&A is documented in [`docs/DOCUMENTS.md`](docs/DOCUMENTS.md). It stores originals under `data/documents/`, extracts text locally for PDF/Word/text, uses the configured Vision provider for images/scanned pages, and refuses to invent information that is not in the file.

## 7. Current implementation status

- [x] Electron + React + TypeScript desktop shell
- [x] FastAPI local backend
- [x] RTSP test, shared capture, MJPEG live view, snapshot, stop
- [x] Hybrid local-first/cloud-fallback text chat
- [x] OpenAI-compatible image/Vision request endpoint
- [x] SQLite events and conversation history
- [x] Hermes API status probe and chat bridge
- [x] MCP server with bounded camera/event tools
- [x] Grounded document Q&A: PDF / Word / image / text upload, local storage, source-only answers
- [ ] Frontend screens for event timeline, model configuration, and Hermes tool management
- [ ] Object detector (YOLO/ONNX) and motion/event pipeline
- [ ] Speech-to-text, ElevenLabs TTS, local TTS, wake word
- [ ] Background service lifecycle manager and crash recovery
- [ ] Signed Windows installer and auto-update
- [ ] Full automated test suite on target Windows hardware

## Security notes

- Bind the backend to loopback only (`127.0.0.1`). Do not expose port 8765 to a LAN or the internet without adding authentication and CSRF protections.
- Treat Hermes tools as privileged. Only register the tools you intend to allow.
- The current MCP `events_add` tool writes an event record; it cannot execute arbitrary shell commands.
- Camera images are only sent to the configured Vision provider when `/api/vision/analyze` is explicitly called.
- Cloud fallback requires a configured cloud key and sends text prompts to that provider. Avoid putting secrets or private camera imagery in prompts unless intended.
- Local SQLite data is stored under `data/` by default. Back it up and restrict Windows account access.

## Development

```powershell
npm run build
python -m compileall backend mcp_server
```

See `docs/` for architecture, roadmap, testing, and Hermes setup.

## Build a Windows installer (run on Windows)

The build script creates standalone Python executables for WAHA Core and the MCP stdio server, then packages them with Electron:

```powershell
.\.venv\Scripts\Activate.ps1
pip install -r backend\requirements.txt
npm install
.\scripts\build-windows.ps1
```

The installer output is written to `release/`. The packaged desktop app starts/stops the Core process with the app lifecycle. On first launch it copies `.env.example` to the app's user-data folder; edit that `.env` file to configure providers and Hermes. The exact folder can be opened from Windows using `%APPDATA%\WAHA AI EYE` (Electron's app-data folder name may be adjusted by installer metadata).

The MCP executable is packaged at `resources\backend\waha-mcp.exe`; configure Hermes to launch that executable with stdio and set `WAHA_CORE_URL=http://127.0.0.1:8765`. If you use the source project instead, launch `python -m mcp_server.server` from the project root.
