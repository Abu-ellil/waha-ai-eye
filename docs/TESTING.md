# Testing checklist

## Automated/static checks

```powershell
python -m compileall backend mcp_server
npm run build
```

## Manual Windows acceptance

- [ ] Backend starts and `/api/health` returns status `ok`.
- [ ] Desktop app loads and can reach Core.
- [ ] RTSP test succeeds using the VLC-verified URL.
- [ ] Live MJPEG view remains active for 30 minutes.
- [ ] Stop releases the camera and status changes to stopped.
- [ ] Disconnect/reconnect camera and confirm errors are visible.
- [ ] Local chat works with the actual loaded model ID.
- [ ] Hybrid mode uses cloud only when local fails and cloud key exists.
- [ ] Vision endpoint works with an image-capable model; text-only models fail clearly.
- [ ] Hermes status probe matches the actual API Server state.
- [ ] Hermes chat succeeds with the installed version's supported API.
- [ ] MCP tools return camera status and event records.
- [ ] No RTSP password or API key appears in logs, renderer state, or SQLite.
- [ ] Core remains bound to loopback.
