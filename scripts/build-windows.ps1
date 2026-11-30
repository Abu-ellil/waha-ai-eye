$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

if (!(Test-Path '.venv\Scripts\python.exe')) { throw 'Create .venv and install backend requirements first.' }
& '.venv\Scripts\python.exe' -m pip install pyinstaller
& '.venv\Scripts\pyinstaller.exe' --noconfirm --clean --onefile --name waha-core --collect-all cv2 --hidden-import backend.app backend\launcher.py
& '.venv\Scripts\pyinstaller.exe' --noconfirm --clean --onefile --console --name waha-mcp --collect-all mcp --hidden-import mcp.server.fastmcp mcp_server\server.py
if (!(Test-Path 'dist\waha-core.exe')) { throw 'PyInstaller did not create dist\waha-core.exe' }
if (!(Test-Path 'dist\waha-mcp.exe')) { throw 'PyInstaller did not create dist\waha-mcp.exe' }
New-Item -ItemType Directory -Force -Path 'backend-dist' | Out-Null
Copy-Item 'dist\waha-core.exe' 'backend-dist\waha-core.exe' -Force
Copy-Item 'dist\waha-mcp.exe' 'backend-dist\waha-mcp.exe' -Force
npm install
npm run build
npx electron-builder --win nsis
