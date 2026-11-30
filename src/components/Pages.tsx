import { useEffect, useState } from "react";
import { Activity, AudioLines, Bot, Camera, CircleUserRound, Eye, Mic, Power, RefreshCw, ScanFace, Send, Settings, Trash2 } from "lucide-react";

const API = import.meta.env.VITE_API_BASE || "http://127.0.0.1:8765";
type RobotStatus = {
  running: boolean; engine_ready: boolean; known_faces: number; names: string[];
  ptz: boolean; wake: boolean; talker: boolean; talker_busy: boolean;
  follower: string; last_say: string; error: string; logs: string[];
};
type Face = { name: string; samples: number; image_base64: string };

function usePoll<T>(path: string, ms: number, fallback: T): T {
  const [data, setData] = useState<T>(fallback);
  useEffect(() => {
    let alive = true;
    const load = async () => {
      try { const r = await fetch(`${API}${path}`); if (r.ok && alive) setData(await r.json()); } catch { /* offline */ }
    };
    load(); const t = setInterval(load, ms);
    return () => { alive = false; clearInterval(t); };
  }, [path, ms]);
  return data;
}

function useCamera() {
  const [running, setRunning] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    let alive = true;
    const load = async () => {
      try { const r = await fetch(`${API}/api/camera/status`); const d = await r.json(); if (alive) { setRunning(!!d.running); setError(d.error || ""); } }
      catch { if (alive) setRunning(false); }
    };
    load(); const t = setInterval(load, 2000);
    return () => { alive = false; clearInterval(t); };
  }, []);
  return { running, error };
}

function LiveView({ height = 300 }: { height?: number }) {
  const { running, error } = useCamera();
  return (
    <div className="live-view" style={{ height }}>
      {running
        ? <img src={`${API}/api/camera/stream?t=${Date.now()}`} alt="بث الكاميرا" />
        : <div className="live-placeholder"><Camera size={34}/><b>معاينة البث المباشر</b><span>شغّل الكاميرا من لوحة التحكم</span></div>}
      <span className={`live-badge ${running ? "on" : ""}`}><i/> {running ? "LIVE" : "OFFLINE"}</span>
      {error && <span className="live-error">{error}</span>}
    </div>
  );
}

export function CameraPage() {
  const { running } = useCamera();
  const robot = usePoll<RobotStatus>("/api/robot/status", 2000, {} as RobotStatus);
  const [reply, setReply] = useState("");
  const [busy, setBusy] = useState(false);

  async function analyze() {
    setBusy(true); setReply("");
    try {
      const r = await fetch(`${API}/api/robot/analyze`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ question: "إيه اللي قدام الكاميرا؟" }) });
      const d = await r.json(); setReply(r.ok ? d.reply : (d.detail || "فشل التحليل"));
    } catch { setReply("تعذر الاتصال بالـ Core."); }
    finally { setBusy(false); }
  }

  async function saveSnapshot() {
    try {
      const r = await fetch(`${API}/api/robot/snapshot`); const d = await r.json();
      if (!r.ok) return;
      const a = document.createElement("a");
      a.href = `data:image/jpeg;base64,${d.image_base64}`;
      a.download = `waha-${new Date().toISOString().slice(0,19).replace(/[:T]/g,"-")}.jpg`;
      a.click();
    } catch { /* offline */ }
  }

  return (
    <div className="page-grid">
      <section className="panel span2">
        <div className="panel-head"><div><h3><Camera size={18}/> البث المباشر</h3><p>نفس إطار الكاميرا اللي بيتعامل معاه الروبوت</p></div><span className={`tag ${running ? "" : "muted"}`}>{running ? "LIVE" : "OFFLINE"}</span></div>
        <LiveView height={430} />
        <div className="status-line"><span className={`dot ${robot.running ? "green" : "amber"}`}></span>
          {robot.running ? (robot.names?.length ? `الروبوت شايف: ${robot.names.join("، ")}` : "الروبوت شغال — بيبحث عن وجه") : "الروبوت مطفي — شغّله من لوحة التحكم"}
        </div>
      </section>

      <section className="panel">
        <div className="panel-head"><div><h3><ScanFace size={18}/> عين الروبوت</h3><p>تحليل المشهد بموديل الرؤية</p></div></div>
        <button className="primary full" disabled={busy || !robot.talker} onClick={analyze}><Eye size={16}/> {busy ? "بيحلّل..." : "حلّل اللي قدام الكاميرا"}</button>
        <button className="secondary full" style={{ marginTop: 8 }} onClick={saveSnapshot}><Camera size={16}/> حفظ لقطة</button>
        {reply && <div className="analysis-box">{reply}</div>}
        <div className="robot-stats" style={{ gridTemplateColumns: "1fr 1fr" }}>
          <div><small>التعرف</small><b className={robot.engine_ready ? "ok" : "pending"}>{robot.engine_ready ? "جاهز" : "مطفي"}</b></div>
          <div><small>التتبع PTZ</small><b className={robot.ptz ? "ok" : "pending"}>{robot.ptz ? "شغال" : "مطفي"}</b></div>
          <div><small>«بر»</small><b className={robot.wake ? "ok" : "pending"}>{robot.wake ? "شغالة" : "مطفاة"}</b></div>
          <div><small>الحوار</small><b className={robot.talker ? "ok" : "pending"}>{robot.talker ? "جاهز" : "مش جاهز"}</b></div>
        </div>
        {robot.error && <div className="status-line error">{robot.error}</div>}
        <div className="robot-log">{(robot.logs || []).slice(-5).map((l, i) => <div key={i}>{l}</div>)}</div>
      </section>
    </div>
  );
}

export function FacesPage() {
  const [faces, setFaces] = useState<Face[]>([]);
  const [name, setName] = useState("");
  const [msg, setMsg] = useState("");
  const robot = usePoll<RobotStatus>("/api/robot/status", 2500, {} as RobotStatus);

  async function load() {
    try { const r = await fetch(`${API}/api/robot/faces`); if (r.ok) setFaces((await r.json()).items || []); } catch { /* offline */ }
  }
  useEffect(() => { load(); const t = setInterval(load, 4000); return () => clearInterval(t); }, []);

  async function register() {
    setMsg(""); const r = await fetch(`${API}/api/robot/register`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name, seconds: 6 }) });
    const d = await r.json(); setMsg(r.ok && d.ok ? `اتسجّل ${name} (${d.saved} بصمة)` : (d.detail || "فشل التسجيل — شغّل الروبوت أولًا")); if (d.ok) { setName(""); load(); }
  }
  async function remove(face: string) {
    if (!confirm(`تمسح ${face}؟`)) return;
    await fetch(`${API}/api/robot/faces/${encodeURIComponent(face)}`, { method: "DELETE" });
    load();
  }

  return (
    <div className="page-grid">
      <section className="panel span2">
        <div className="panel-head"><div><h3><CircleUserRound size={18}/> الوجوه المسجلة</h3><p>البصمات محفوظة محليًا في data/robot/known_faces</p></div><span className="tag">{faces.length} شخص <button className="face-refresh" onClick={load} title="تحديث"><RefreshCw size={13}/></button></span></div>
        <div className="face-grid">
          {faces.map(f => (
            <div className="face-card" key={f.name}>
              <img src={`data:image/jpeg;base64,${f.image_base64}`} alt={f.name} />
              <b>{f.name}</b><small>{f.samples} بصمة</small>
              <button className="face-del" onClick={() => remove(f.name)}><Trash2 size={14}/> مسح</button>
            </div>
          ))}
          {!faces.length && <div className="empty">لسه مفيش وجوه مسجلة — سجّل أول وجه من البانل اللي جنب.</div>}
        </div>
      </section>
      <section className="panel">
        <div className="panel-head"><div><h3><ScanFace size={18}/> تسجيل وجه</h3><p>اقف قدام الكاميرا واكتب الاسم</p></div></div>
        <label>الاسم</label>
        <input value={name} onChange={e => setName(e.target.value)} placeholder="مثال: محمود" />
        <button className="primary full" style={{ marginTop: 12 }} disabled={!name.trim() || !robot.running} onClick={register}><CircleUserRound size={16}/> سجّل الوجه</button>
        {!robot.running && <div className="hint">شغّل الروبوت من لوحة التحكم الأول.</div>}
        {msg && <div className="status-line">{msg}</div>}
        <LiveView height={190} />
      </section>
    </div>
  );
}

export function VoicePage() {
  const [messages, setMessages] = useState([{ role: "assistant", content: "أهلاً! قول «بر» أو اكتب رسالة." }]);
  const [text, setText] = useState("");
  const [speaking, setSpeaking] = useState("");
  const [mode, setMode] = useState("hybrid");
  const [sessionId] = useState(() => crypto.randomUUID());
  const robot = usePoll<RobotStatus>("/api/robot/status", 2000, {} as RobotStatus);

  async function send() {
    if (!text.trim()) return;
    const m = [...messages, { role: "user", content: text }]; setMessages(m); setText("");
    try {
      const path = mode === "hermes" ? "/api/hermes/chat" : "/api/chat";
      const r = await fetch(`${API}${path}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ message: m[m.length - 1].content, session_id: sessionId }) });
      const d = await r.json(); setMessages([...m, { role: "assistant", content: d.reply || d.detail || "مفيش رد" }]);
    } catch { setMessages([...m, { role: "assistant", content: "تعذر الاتصال بالمحرك." }]); }
  }
  async function speak() {
    if (!speaking.trim()) return;
    await fetch(`${API}/api/robot/speak`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text: speaking }) });
  }
  async function toggleWake() {
    await fetch(`${API}/api/robot/wake`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ enabled: !robot.wake }) });
  }

  return (
    <div className="page-grid">
      <section className="panel span2">
        <div className="panel-head"><div><h3><Bot size={18}/> محادثة WAHA</h3><p>محرك محلي أو Hermes — والرد يتقال بالصوت</p></div><span className="tag"><span className="dot green"></span> AI CHAT</span></div>
        <div className="hint"><label>CHAT ENGINE</label>
          <select value={mode} onChange={e => setMode(e.target.value)}><option value="hybrid">Hybrid AI</option><option value="hermes">Hermes Agent</option></select>
        </div>
        <div className="messages">{messages.map((m, i) => <div className={`bubble ${m.role}`} key={i}><div className="bubble-label">{m.role === "assistant" ? "WAHA AI" : "أنت"}</div>{m.content}</div>)}</div>
        <form className="chat-input" onSubmit={e => { e.preventDefault(); send(); }}>
          <input value={text} onChange={e => setText(e.target.value)} placeholder="اكتب رسالة..." />
          <button className="primary" disabled={!text.trim()}><Send size={15}/> إرسال</button>
        </form>
      </section>
      <section className="panel">
        <div className="panel-head"><div><h3><Mic size={18}/> الصوت</h3><p>نطق مباشر + كلمة النداء</p></div></div>
        <button className={`secondary full ${robot.wake ? "wake-on" : ""}`} onClick={toggleWake}><Mic size={16}/> «بر» {robot.wake ? "شغالة" : "مطفية"}</button>
        <div className="hint" style={{ marginTop: 14 }}><label>نطق نص</label>
          <input value={speaking} onChange={e => setSpeaking(e.target.value)} placeholder="اكتب جملة..." />
          <button className="secondary full" style={{ marginTop: 8 }} disabled={!speaking.trim()} onClick={speak}><AudioLines size={16}/> انطق</button>
        </div>
        <div className="status-line"><span className={`dot ${robot.talker_busy ? "amber" : "green"}`}></span>{robot.talker_busy ? "الروبوت بيتكلم..." : "الروبوت سامع"}</div>
        <div className="robot-log">{(robot.logs || []).slice(-6).map((l, i) => <div key={i}>{l}</div>)}</div>
      </section>
    </div>
  );
}

export function RobotStatusBadge() {
  const robot = usePoll<RobotStatus>("/api/robot/status", 2000, {} as RobotStatus);
  return <span className={`tag ${robot.running ? "" : "muted"}`}>{robot.running ? "ROBOT RUNNING" : "ROBOT OFF"}</span>;
}
