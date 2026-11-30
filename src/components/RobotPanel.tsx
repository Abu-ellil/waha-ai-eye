import { useEffect, useState } from "react";
import { Eye, Mic, Power, ScanFace } from "lucide-react";

const API = import.meta.env.VITE_API_BASE || "http://127.0.0.1:8765";

type RobotStatus = {
  running: boolean; engine_ready: boolean; known_faces: number; names: string[];
  ptz: boolean; wake: boolean; talker: boolean; talker_busy: boolean;
  partner: string; director: boolean; command: string;
  follower: string; last_say: string; error: string; logs: string[];
};
type RobotConfig = { ptz: boolean; wake: boolean; sound_scan: boolean; speaker: string; llm: boolean; fps: number; known_faces: string[] };

export default function RobotPanel() {
  const [status, setStatus] = useState<RobotStatus | null>(null);
  const [config, setConfig] = useState<RobotConfig | null>(null);
  const [busy, setBusy] = useState(false);
  const [text, setText] = useState("أهلاً يا محمود");
  const [cmd, setCmd] = useState("");
  const [name, setName] = useState("");
  const [msg, setMsg] = useState("");

  async function refresh() {
    try { const r = await fetch(`${API}/api/robot/status`); if (r.ok) setStatus(await r.json()); } catch { /* Core offline */ }
  }
  useEffect(() => {
    fetch(`${API}/api/robot/config`).then(r => r.ok ? r.json() : null).then(setConfig).catch(() => {});
    refresh(); const t = setInterval(refresh, 2000); return () => clearInterval(t);
  }, []);

  async function post(path: string, body: unknown) {
    setBusy(true); setMsg("");
    try {
      const r = await fetch(`${API}${path}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      const data = await r.json().catch(() => ({}));
      setMsg(r.ok ? (data.handled === false ? "مش أمر توجيه — الجملة دي بتروح للدماغ." : (data.said ? `قال: ${data.said}` : "تم.")) : (data.detail || "فشل الطلب."));
      await refresh();
    } catch { setMsg("تعذر الاتصال بـ Core."); }
    finally { setBusy(false); }
  }

  async function direct() {
    if (!cmd.trim()) return;
    const line = cmd.trim();
    setCmd("");
    await post("/api/robot/direct", { text: line });
  }

  const running = status?.running;
  return (
    <section className="panel robot-panel">
      <div className="panel-head">
        <div><h3><ScanFace size={18}/> روبوت WAHA</h3><p>التعرف والتتبع والصوت وكلمة «بر» — منقول من WAHA_ROBOT</p></div>
        <span className={`tag ${running ? "" : "muted"}`}>{running ? "RUNNING" : "STOPPED"}</span>
      </div>

      <div className="camera-actions">
        <button className="primary" disabled={busy || !!running} onClick={() => post("/api/robot/start", { ptz: true })}>
          <Power size={15}/> تشغيل الروبوت
        </button>
        <button className="stop-button" disabled={busy || !running} onClick={() => post("/api/robot/stop", {})}>
          إيقاف
        </button>
        <button className={`secondary ${status?.wake ? "wake-on" : ""}`} disabled={busy || !running} onClick={() => post("/api/robot/wake", { enabled: !status?.wake })}>
          <Mic size={15}/> «بر» {status?.wake ? "شغالة" : "مطفية"}
        </button>
      </div>

      <div className="status-line">
        <span className={`dot ${running ? "green" : "amber"}`}></span>
        {running ? (status?.names?.length ? `شايف: ${status.names.join("، ")}` : "بيبحث عن وجه...") : "الروبوت مطفي"}
      </div>
      {running && status?.director && (
        <div className="status-line">
          <span className={`dot ${status.talker_busy ? "blue" : "muted"}`}></span>
          {status.talker_busy ? `بيكلم: ${status.partner || "—"}` : "بيسمع الكاميرا"}{status.command ? ` — آخر أمر: ${status.command}` : ""}
        </div>
      )}

      <div className="robot-stats">
        <div><small>الوجوه المسجلة</small><b>{status?.known_faces ?? 0}</b></div>
        <div><small>التتبع PTZ</small><b className={status?.ptz ? "ok" : "pending"}>{status?.ptz ? "شغال" : "مطفي"}</b></div>
        <div><small>الحوار</small><b className={status?.talker ? "ok" : "pending"}>{status?.talker ? "جاهز" : "غير جاهز"}</b></div>
        <div><small>التوجيه بالصوت</small><b className={status?.director ? "ok" : "pending"}>{status?.director ? "جاهز" : "مطفي"}</b></div>
        <div><small>الرسالة الأخيرة</small><b className="small">{status?.last_say || "—"}</b></div>
      </div>

      <div className="hint">
        <label>أمر توجيه (زي الصوت): بص يمين · بص شمال · ارجع في النص · بصلي · دا وحيد · كلم وحيد · عايز محمود</label>
        <div className="camera-actions">
          <input value={cmd} onChange={e => setCmd(e.target.value)} onKeyDown={e => { if (e.key === "Enter") direct(); }} placeholder="اكتب أمر..." />
          <button className="secondary" disabled={busy || !cmd.trim() || !running || !status?.director} onClick={direct}>نفّذ</button>
        </div>
      </div>

      <div className="hint">
        <label>نطق نص</label>
        <div className="camera-actions">
          <input value={text} onChange={e => setText(e.target.value)} placeholder="اكتب جملة..." />
          <button className="secondary" disabled={busy || !text.trim()} onClick={() => post("/api/robot/speak", { text })}>انطق</button>
        </div>
      </div>

      <div className="hint">
        <label>تسجيل وجه بالكاميرا</label>
        <div className="camera-actions">
          <input value={name} onChange={e => setName(e.target.value)} placeholder="الاسم..." />
          <button className="secondary" disabled={busy || !name.trim() || !running} onClick={() => post("/api/robot/register", { name, seconds: 6 })}>
            <Eye size={15}/> سجّل
          </button>
        </div>
      </div>

      {msg && <div className="status-line">{msg}</div>}
      {status?.error && <div className="status-line error">{status.error}</div>}
      {status?.logs && status.logs.length > 0 && (
        <div className="robot-log">
          {status.logs.slice(-6).map((l, i) => <div key={i}>{l}</div>)}
        </div>
      )}
    </section>
  );
}
