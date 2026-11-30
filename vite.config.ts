import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  // الـ Core بيكتب في .env كل ما تحفظ إعداد. Vite بيعمل Full Reload لو غيّر ملف البيئة،
  // فبنفصل بيئة العميل عن بيئة الـ backend عشان الواجهة ما تختفيش بعد الحفظ.
  envDir: false,
  server: {
    host: "127.0.0.1",
    port: 5173,
    watch: { ignored: ["**/.env", "**/.env.*", "**/.env.tmp"] },
  },
});
