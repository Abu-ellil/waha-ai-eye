# Architecture

## Runtime boundaries

- Electron renderer: presentation only; no direct RTSP credentials or provider keys.
- Electron main/preload: desktop lifecycle and narrowly exposed IPC surface.
- FastAPI Core: local API, camera lifecycle, provider calls, SQLite persistence.
- Camera reader: one shared OpenCV capture thread. HTTP clients consume the latest JPEG frame; they do not open independent RTSP sessions.
- Hermes: external process owned by the user. WAHA probes and calls its configured API; it does not manage or upgrade Hermes.
- MCP server: separate stdio process that exposes a small allow-listed set of WAHA Core tools.

## Data flow

1. Renderer posts RTSP URL to Core over loopback.
2. Core opens RTSP and keeps the URL only in process memory.
3. OpenCV reads frames and encodes JPEG; `/api/camera/stream` yields multipart MJPEG.
4. Snapshot endpoint returns the latest frame as base64.
5. Vision endpoint forwards an explicitly supplied frame to a configured OpenAI-compatible vision model.
6. Hermes can call the MCP tools to inspect camera state, request a snapshot, and search/add event records.

## Reliability principles

- Camera and Hermes are independent. Hermes downtime must not stop the camera stream.
- Local AI is attempted first in hybrid mode; cloud fallback is attempted only if configured.
- A model is not assumed to support image input merely because it supports chat.
- Any future continuous detector must have bounded FPS, queue size, and CPU/GPU use.
