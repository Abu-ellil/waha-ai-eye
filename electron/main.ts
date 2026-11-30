import { app, BrowserWindow, ipcMain, shell } from "electron";
import path from "node:path";
import { spawn, ChildProcess } from "node:child_process";
import fs from "node:fs";

const isDev = !app.isPackaged;
let mainWindow: BrowserWindow | null = null;
let backendProcess: ChildProcess | null = null;

function startPackagedBackend() {
  if (!app.isPackaged) return;
  const exe = path.join(process.resourcesPath, "backend", "waha-core.exe");
  if (!fs.existsSync(exe)) { console.error("WAHA Core executable missing:", exe); return; }
  const userData = app.getPath("userData");
  const dataDir = path.join(userData, "data");
  fs.mkdirSync(dataDir, { recursive: true });
  const configFile = path.join(userData, ".env");
  const bundledExample = path.join(process.resourcesPath, ".env.example");
  if (!fs.existsSync(configFile) && fs.existsSync(bundledExample)) fs.copyFileSync(bundledExample, configFile);
  backendProcess = spawn(exe, [], { windowsHide: true, cwd: userData, env: { ...process.env, WAHA_CONFIG_DIR: userData, WAHA_DATA_DIR: dataDir, WAHA_PORT: "8765" }, stdio: "ignore" });
  backendProcess.on("exit", (code) => { console.error("WAHA Core exited:", code); backendProcess = null; });
}

function createWindow() {
  mainWindow = new BrowserWindow({
    width: 1440, height: 920, minWidth: 1100, minHeight: 720,
    backgroundColor: "#0b1110",
    title: "WAHA AI EYE",
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true
    }
  });
  if (isDev) mainWindow.loadURL("http://127.0.0.1:5173");
  else mainWindow.loadFile(path.join(__dirname, "../dist/index.html"));
  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    if (url.startsWith("https://")) shell.openExternal(url);
    return { action: "deny" };
  });
}

ipcMain.handle("app:version", () => app.getVersion());
app.whenReady().then(() => {
  startPackagedBackend();
  createWindow();
  app.on("activate", () => { if (BrowserWindow.getAllWindows().length === 0) createWindow(); });
});
app.on("before-quit", () => { if (backendProcess && !backendProcess.killed) backendProcess.kill(); });
app.on("window-all-closed", () => { if (process.platform !== "darwin") app.quit(); });
