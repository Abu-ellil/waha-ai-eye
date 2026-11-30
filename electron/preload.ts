import { contextBridge, ipcRenderer } from "electron";
contextBridge.exposeInMainWorld("waha", {
  appVersion: () => ipcRenderer.invoke("app:version")
});
