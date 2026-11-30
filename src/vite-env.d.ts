/// <reference types="vite/client" />
interface Window {
  waha?: { appVersion: () => Promise<string> };
}
