# Product roadmap and acceptance gates

## Release 1 — Connected camera + agent foundation
- Windows desktop shell and local Core API.
- EZVIZ RTSP test/start/stop/status/MJPEG/snapshot.
- SQLite events and conversation history.
- Local-first hybrid chat and explicit image-analysis endpoint.
- Hermes API probe/chat bridge and MCP tools.

Acceptance: camera video is actually visible; API health works; a real configured provider returns a reply; Hermes status accurately reflects the configured API; MCP tools return real Core data.

## Release 1.1 — Vision automation
- Motion detection with configurable ROI and FPS.
- ONNX/YOLO detector adapter.
- Event pipeline with snapshot persistence and deduplication.
- VLM analysis on selected events, not every frame.
- Event timeline UI and search filters.

Acceptance: controlled test clips produce bounded, timestamped events with measurable false-positive/false-negative notes.

## Release 1.2 — Voice
- Push-to-talk STT first.
- ElevenLabs TTS with local fallback.
- Streaming playback and interruption.
- Wake word only after push-to-talk is stable.

Acceptance: end-to-end Arabic voice round trip; clear indicator when cloud speech services are used.

## Release 1.3 — Production hardening
- Windows service/process supervisor.
- Credential Manager/DPAPI secret storage.
- Authenticated local IPC/API and strict origin/CSRF controls.
- Crash recovery, structured logs, backup/restore.
- Signed installer and update strategy.

Acceptance: clean install on a second Windows machine and multi-hour soak test.

## Explicit non-goals for first release
- Face identity recognition.
- Remote internet exposure of RTSP or Core API.
- Autonomous physical access control or emergency response.
- Unrestricted shell access for Hermes.
