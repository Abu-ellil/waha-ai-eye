# Hermes Agent integration on Windows

WAHA AI EYE expects Hermes to be installed and usable separately. The user selected the existing-Hermes option, so WAHA must not reinstall, update, or silently modify it.

## API Server discovery

1. Open the Hermes installation/terminal you already use.
2. Consult the documentation shipped with that exact Hermes version for enabling its API Server and authentication.
3. Set `HERMES_BASE_URL` in WAHA `.env` to the actual local address. `http://127.0.0.1:8642` is a configurable probe default only; it is not guaranteed to match your installation.
4. If API authentication is enabled, set `HERMES_API_KEY`.
5. Restart WAHA Core and call `GET http://127.0.0.1:8765/api/hermes/status`.

The probe attempts `GET /health` and `GET /v1/capabilities`. If the installed version uses a different health path, a failed health probe does not prove Hermes itself is broken; inspect the configured API base and version-specific docs. The bridge currently sends chat requests to `POST /v1/chat/completions`.

## MCP registration

Start WAHA Core first, then test the MCP process from the project root:

```powershell
.\.venv\Scripts\Activate.ps1
$env:WAHA_CORE_URL='http://127.0.0.1:8765'
python -m mcp_server.server
```

It uses stdio by default. Register the command in Hermes using the MCP configuration format supported by the installed Hermes version. The expected command is the absolute path to the project's `.venv\Scripts\python.exe` and arguments `-m mcp_server.server`; set the working directory to the project root and set `WAHA_CORE_URL` in the process environment.

Do not expose the stdio MCP server as a network service. Do not add unrestricted shell, filesystem, or arbitrary URL tools to this integration. Current tools are intentionally narrow.

## Packaged Windows installation

The Windows installer includes `waha-mcp.exe` under the application's `resources\backend` directory. In Hermes' MCP server configuration, use that executable as the command, use `stdio` transport, and set `WAHA_CORE_URL` to `http://127.0.0.1:8765`. The exact configuration file format must follow your installed Hermes version. The app must be running so its Core API is available.
