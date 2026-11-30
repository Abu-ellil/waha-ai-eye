import { useEffect, useState } from "react";
import { Activity, AudioLines, Bot, Camera, CircleUserRound, Cpu, Eye, FileText, Mic, Power, Settings, ShieldCheck, Sparkles, Wifi, WifiOff } from "lucide-react";
import RobotPanel from "./components/RobotPanel";
import ProviderPanel from "./components/ProviderPanel";
import DocsPanel from "./components/DocsPanel";
import { CameraPage, FacesPage, VoicePage } from "./components/Pages";
import SettingsPage from "./pages/SettingsPage";

const API = import.meta.env.VITE_API_BASE || "http://127.0.0.1:8765";
type Health = { status: string; app: string; camera?: { running: boolean }; ai_provider: string };
type HermesStatus = { reachable: boolean; api_server: boolean; message: string; base_url: string };

const DASH_JUMPS = [
  ["sec-overview", "نظرة عامة", Activity],
  ["sec-ops", "العمليات المباشرة", Camera],
  ["sec-providers", "المزوّد والمفاتيح", Cpu],
  ["sec-docs", "فهم الملفات", FileText],
  ["sec-chat", "الروبوت والمحادثة", Bot],
] as const;

export default function App() {
  const [health, setHealth] = useState<Health | null>(null);
  const [hermes, setHermes] = useState<HermesStatus | null>(null);
  const [cameraUrl, setCameraUrl] = useState("");
  const [cameraStatus, setCameraStatus] = useState("لم يتم اختبار الكاميرا بعد");
  const [testing, setTesting] = useState(false);
  const [cameraRunning, setCameraRunning] = useState(false);
  const [cameraBusy, setCameraBusy] = useState(false);
  const [robotStatus, setRobotStatus] = useState<{ running?: boolean; talker?: boolean; names?: string[]; known_faces?: number; ptz?: boolean; wake?: boolean; director?: boolean } | null>(null);
  const [backendError, setBackendError] = useState("");
  const [chat, setChat] = useState([{ role: "assistant", content: "أهلاً! أنا WAHA AI EYE. خلّينا نبدأ بتوصيل الكاميرا وتجهيز عيني." }]);
  const [message, setMessage] = useState("");
  const [replying, setReplying] = useState(false);
  const [chatMode, setChatMode] = useState("hybrid");
  const [sessionId] = useState(() => crypto.randomUUID());
  const [page, setPage] = useState<"dashboard" | "camera" | "faces" | "voice" | "docs" | "settings">("dashboard");

  async function refresh() {
    try {
      const r = await fetch(`${API}/api/health`);
      if (!r.ok) throw new Error("Backend unavailable");
      setHealth(await r.json()); setBackendError("");
      try { const h = await fetch(`${API}/api/hermes/status`); if (h.ok) setHermes(await h.json()); } catch { setHermes(null); }
    } catch { setHealth(null); setBackendError("محرك Python غير متصل. شغّل أمر backend من دليل المشروع."); }
  }
  useEffect(() => {
    refresh();
    const t = setInterval(refresh, 5000);
    const c = setInterval(async () => {
      try { const r = await fetch(`${API}/api/camera/status`); const d = await r.json(); setCameraRunning(!!d.running); }
      catch { setCameraRunning(false); }
    }, 2000);
    const rb = setInterval(async () => {
      try { const r = await fetch(`${API}/api/robot/status`); if (r.ok) setRobotStatus(await r.json()); }
      catch { setRobotStatus(null); }
    }, 3000);
    return () => { clearInterval(t); clearInterval(c); clearInterval(rb); };
  }, []);
  useEffect(() => {
    if (cameraRunning && cameraStatus === "لم يتم اختبار الكاميرا بعد") setCameraStatus("البث شغال — جاهز للمعاينة");
  }, [cameraRunning, cameraStatus]);

  async function testCamera() {
    setTesting(true); setCameraStatus("جاري اختبار اتصال RTSP...");
    try {
      const r = await fetch(`${API}/api/camera/test`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ rtsp_url: cameraUrl }) });
      const data = await r.json();
      setCameraStatus(data.message || (data.ok ? "تم الاتصال" : "تعذر الاتصال"));
    } catch { setCameraStatus("تعذر الوصول إلى محرك الرؤية."); }
    finally { setTesting(false); }
  }

  async function startCamera() {
    if (!cameraUrl.trim() || cameraBusy) return;
    setCameraBusy(true); setCameraStatus("جاري فتح بث الكاميرا...");
    try {
      const r = await fetch(`${API}/api/camera/start`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ rtsp_url: cameraUrl.trim() }) });
      const data = await r.json();
      setCameraRunning(!!data.running);
      setCameraStatus(data.message || "تم إرسال طلب التشغيل.");
    } catch { setCameraStatus("تعذر الوصول إلى محرك الرؤية."); }
    finally { setCameraBusy(false); }
  }

  async function startConfiguredCamera() {
    setCameraBusy(true); setCameraStatus("جاري تشغيل كاميرا EZVIZ من الإعدادات...");
    try {
      const r = await fetch(`${API}/api/camera/start-configured`, { method: "POST" });
      const data = await r.json();
      setCameraRunning(!!data.running);
      setCameraStatus(r.ok ? (data.message || "البث شغال من الإعدادات المحفوظة.") : (data.detail || "فشل تشغيل الكاميرا."));
    } catch { setCameraStatus("تعذر الوصول إلى محرك الرؤية."); }
    finally { setCameraBusy(false); }
  }

  async function stopCamera() {
    setCameraBusy(true);
    try {
      const r = await fetch(`${API}/api/camera/stop`, { method: "POST" });
      const data = await r.json();
      setCameraRunning(false); setCameraStatus(data.message || "تم إيقاف البث.");
    } catch { setCameraStatus("تعذر إيقاف الكاميرا من محرك الرؤية."); }
    finally { setCameraBusy(false); }
  }

  async function sendMessage() {
    const value = message.trim(); if (!value || replying) return;
    setChat(c => [...c, { role: "user", content: value }]); setMessage(""); setReplying(true);
    try {
      const r = await fetch(`${API}/${chatMode === "hermes" ? "api/hermes/chat" : "api/chat"}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ message: value, session_id: sessionId }) });
      const data = await r.json();
      setChat(c => [...c, { role: "assistant", content: data.reply || data.detail || "لم يصل رد من نموذج الذكاء الاصطناعي." }]);
    } catch { setChat(c => [...c, { role: "assistant", content: "محرك الذكاء الاصطناعي غير متاح حالياً. تأكد من تشغيل LM Studio أو Ollama ومحرك Python." }]); }
    finally { setReplying(false); }
  }

  return <div className="app-shell">
    <aside className="sidebar">
      <div className="brand"><div className="brand-mark"><Eye size={23}/></div><div><b>WAHA <span>AI EYE</span></b><small>PERSONAL AI COMPANION</small></div></div>
      <div className="side-label">WORKSPACE</div>
      <nav className="side-nav" aria-label="القائمة الرئيسية">
        {([["dashboard","لوحة التحكم",Activity],["camera","الكاميرا والرؤية",Camera],["faces","الأشخاص والوجوه",CircleUserRound],["voice","الصوت والمحادثة",AudioLines],["docs","فهم الملفات",FileText],["settings","الإعدادات",Settings]] as const).map(([key,label,Icon]) => (
          <button type="button" className={`nav ${page === key ? "active" : ""}`} key={key} onClick={() => setPage(key)}><Icon size={18}/> {label}</button>
        ))}
      </nav>
      <div className="sidebar-bottom"><div className="privacy"><ShieldCheck size={17}/><span>Local-first privacy</span></div><small>WAHA LABS · 1.0.0</small></div>
    </aside>

    <main className="main">
      <header className="topbar">
        <div><div className="eyebrow"><span className="eyebrow-line"/> WAHA LABS / INTELLIGENCE</div><h1>{page === "dashboard" ? "لوحة التحكم" : page === "camera" ? "الكاميرا والرؤية" : page === "faces" ? "الأشخاص والوجوه" : page === "voice" ? "الصوت والمحادثة" : page === "docs" ? "فهم الملفات" : "الإعدادات"}</h1><p>مساحة تشغيل مساعدك البصري والصوتي</p></div>
        <div className={`top-status ${health ? "online" : "offline"}`}><span className={`dot ${health ? "green" : "red"}`}></span>{health ? "محرك الرؤية متصل" : "بانتظار المحرك"}</div>
      </header>
      {backendError && <div className="notice"><WifiOff size={17}/>{backendError}</div>}
      {page === "camera" && <CameraPage />}
      {page === "faces" && <FacesPage />}
      {page === "voice" && <VoicePage />}
      {page === "docs" && <DocsPanel />}
      {page === "settings" && <SettingsPage />}
      {page === "dashboard" && <>
      <nav className="jump-bar" aria-label="انتقال سريع بين أقسام لوحة التحكم">
        {DASH_JUMPS.map(([id, label, Icon]) => (
          <button type="button" key={id} onClick={() => document.getElementById(id)?.scrollIntoView({ behavior: "smooth", block: "start" })}><Icon size={15}/>{label}</button>
        ))}
      </nav>
      <section className="overview" id="sec-overview">
        <div className="hero">
          <div className="hero-grid" aria-hidden="true"/>
          <div className="hero-copy">
            <div className="pill"><Sparkles size={14}/> YOUR AI COMPANION</div>
            <h2>عين ذكية.<br/><em>حوار حقيقي.</em></h2>
            <p>نحوّل كاميرتك إلى مساعد يفهم المشهد، يتعرف على الأشخاص بموافقتهم، ويتحدث معك.</p>
            <div className="hero-actions">
              <button className="primary" onClick={refresh}><Power size={16}/> فحص النظام</button>
              <button className="ghost-light" onClick={() => setPage("settings")}>إعدادات المحرك</button>
              <span className="muted">Hybrid AI · Arabic ready</span>
            </div>
          </div>
          <div className="orb-wrap" aria-hidden="true">
            <div className="orb-ring ring1"></div><div className="orb-ring ring2"></div><div className="orb-ring ring3"></div>
            <div className="orb"><Eye size={52}/><span></span></div>
            <div className="orb-caption">VISION CORE <b>{cameraRunning ? "LIVE" : "STANDBY"}</b></div>
          </div>
        </div>
        <section className="metrics" aria-label="مؤشرات النظام">
          <div className="metric"><div className="metric-icon"><Cpu/></div><div><small>AI ENGINE</small><b>{health?.ai_provider || "غير متصل"}</b><span>Local / Cloud</span></div></div>
          <div className="metric"><div className="metric-icon"><Camera/></div><div><small>CAMERA</small><b>{health?.camera?.running ? "تعمل" : "بانتظار التشغيل"}</b><span>EZVIZ · RTSP</span></div></div>
          <div className="metric"><div className="metric-icon"><AudioLines/></div><div><small>VOICE</small><b>Dual Engine</b><span>Local TTS / ElevenLabs</span></div></div>
          <div className="metric"><div className="metric-icon"><ShieldCheck/></div><div><small>PRIVACY</small><b>Local-first</b><span>Face data stays local</span></div></div>
        </section>
      </section>

      <div className="section-head" id="sec-ops"><span className="section-bar"/><h2>العمليات المباشرة</h2><p>الكاميرا والخدمات وحالة الروبوت في مكان واحد</p></div>

      <div className="ops-grid">
        <section className="panel camera-panel"><div className="panel-head"><div><h3><Camera size={18}/> اتصال الكاميرا</h3><p>أدخل رابط RTSP لاختبار البث المحلي</p></div><span className="tag">EZVIZ</span></div>
          <label>RTSP STREAM URL</label>
          <div className="input-wrap"><input type="password" dir="ltr" placeholder="rtsp://admin:••••••@192.168.1.x:554/..." value={cameraUrl} onChange={e=>setCameraUrl(e.target.value)}/></div>
          <div className="hint">لا تشارك الرابط أو Verification Code. يُستخدم الرابط للاختبار المحلي فقط.</div>
          <div className="camera-actions">
            <button className="secondary" disabled={!cameraUrl.trim() || testing || cameraBusy || cameraRunning} onClick={testCamera}>{testing ? "جاري الاختبار..." : "اختبار الاتصال"}</button>
            <button className="primary" disabled={!cameraUrl.trim() || cameraBusy || cameraRunning} onClick={startCamera}>{cameraBusy && !cameraRunning ? "جاري التشغيل..." : "تشغيل البث"}</button>
            <button className="secondary" disabled={cameraBusy || cameraRunning} onClick={startConfiguredCamera}>من إعدادات .env</button>
            <button className="stop-button" disabled={!cameraRunning || cameraBusy} onClick={stopCamera}>إيقاف</button>
          </div>
          <div className="status-line"><span className={`dot ${cameraRunning ? "green" : "amber"}`}></span>{cameraStatus}</div>
          <div className="live-view">
            {cameraRunning ? <img src={`${API}/api/camera/stream`} alt="بث كاميرا EZVIZ المباشر" /> : <div className="live-placeholder"><Camera size={34}/><b>معاينة البث المباشر</b><span>أدخل رابط RTSP واضغط تشغيل البث</span></div>}
            <span className={`live-badge ${cameraRunning ? "on" : ""}`}><i/> {cameraRunning ? "LIVE" : "OFFLINE"}</span>
          </div>
        </section>
        <div className="ops-side">
          <section className="panel system-panel"><div className="panel-head"><div><h3><Activity size={18}/> حالة الخدمات</h3><p>مكونات النظام الأساسية</p></div></div>
            <div className="service"><span><i className={`dot ${health?"green":"red"}`}/> Python Core API</span><b className={health?"ok":"pending"}>{health?"READY":"OFFLINE"}</b></div>
            <div className="service"><span><i className={`dot ${hermes?.api_server?"green":"amber"}`}/> Hermes Agent API</span><b className={hermes?.api_server?"ok":"pending"}>{hermes?.api_server?"READY":"CHECK SETUP"}</b></div>
            <div className="service"><span><i className={`dot ${health?.camera?.running?"green":"amber"}`}/> RTSP Camera</span><b className={health?.camera?.running?"ok":"pending"}>{health?.camera?.running?"LIVE":"STANDBY"}</b></div>
            <div className="service"><span><i className={`dot ${robotStatus?.talker?"green":"amber"}`}/> Voice Services</span><b className={robotStatus?.talker?"ok":"pending"}>{robotStatus?.talker?"ROBOT READY":robotStatus?"OFFLINE":"PLANNED"}</b></div>
            <div className="hint hermes-hint">{hermes?.message || "Hermes API لم يتم التحقق منه بعد."}</div>
          </section>
          <section className="panel robot-mini">
            <div className="panel-head"><div><h3><Bot size={18}/> لمحة الروبوت</h3><p>قراءة سريعة من محرك الروبوت</p></div><span className={`tag ${robotStatus?.running ? "" : "muted"}`}>{robotStatus?.running ? "RUNNING" : "STOPPED"}</span></div>
            <div className="mini-grid">
              <div><small>الوجوه المسجلة</small><b>{robotStatus?.known_faces ?? 0}</b></div>
              <div><small>التتبع PTZ</small><b className={robotStatus?.ptz?"ok":"pending"}>{robotStatus?.ptz?"شغال":"مطفي"}</b></div>
              <div><small>كلمة «بر»</small><b className={robotStatus?.wake?"ok":"pending"}>{robotStatus?.wake?"شغالة":"مطفية"}</b></div>
              <div><small>الحوار</small><b className={robotStatus?.talker?"ok":"pending"}>{robotStatus?.talker?"جاهز":"غير جاهز"}</b></div>
            </div>
            <div className="status-line"><span className={`dot ${robotStatus?.running?"green":"amber"}`}/>{robotStatus?.running ? `شايف: ${robotStatus?.names?.length ? robotStatus.names.join("، ") : "لا أحد — بيبحث عن وجه..."}` : "الروبوت مطفي"}</div>
          </section>
        </div>
      </div>

      <div className="section-head" id="sec-providers"><span className="section-bar"/><h2>المزوّد والمفاتيح</h2><p>اختيار محلي أو سحابي — Gemini، ElevenLabs، وغيرهم</p></div>

      <ProviderPanel />

      <div className="section-head" id="sec-docs"><span className="section-bar"/><h2>فهم الملفات</h2><p>ارفع PDF أو Word أو صورة أو نص واسأل عنه — من غير تأليف</p></div>
      <section className="panel docs-shortcut">
        <div className="panel-head"><div><h3><FileText size={18}/> أسأل روبوت عن ملف</h3><p>الملف بيتحفظ محليًا والرد ملتزم بمحتواه فقط</p></div><span className="tag">DOC QA</span></div>
        <div className="camera-actions">
          <button className="primary" onClick={() => setPage("docs")}><FileText size={15}/> ارفع ملف واسأل</button>
        </div>
      </section>

      <div className="section-head" id="sec-chat"><span className="section-bar"/><h2>التحكم والمحادثة</h2><p>أوامر الروبوت ومحادثة WAHA جنب بعض</p></div>

      <div className="work-grid">
        <RobotPanel />
        <section className="panel chat-panel"><div className="panel-head"><div><h3><Bot size={19}/> محادثة WAHA</h3><p>اختر محرك المحادثة: AI Hybrid أو Hermes Agent</p></div><span className="tag"><span className="dot green"></span> AI CHAT</span></div>
          <div className="hint engine-bar"><label>CHAT ENGINE</label><select value={chatMode} onChange={e=>setChatMode(e.target.value)}><option value="hybrid">Hybrid AI</option><option value="hermes">Hermes Agent</option></select><span className="engine-note">{chatMode === "hermes" ? (hermes?.api_server ? "Hermes API متاح" : "تحقق من إعداد Hermes API") : "Local first · Cloud fallback"}</span></div>
          <div className="messages">{chat.map((m,i)=><div className={`bubble ${m.role}`} key={i}><div className="bubble-label">{m.role==="assistant"?"WAHA AI":"أنت"}</div>{m.content}</div>)}</div>
          <form className="chat-input" onSubmit={e=>{e.preventDefault();sendMessage();}}><input value={message} onChange={e=>setMessage(e.target.value)} placeholder="اكتب رسالة للمساعد..." /><button className="primary" disabled={!message.trim() || replying}>{replying?"...":"إرسال"}</button></form>
        </section>
      </div>
      <footer><span>© 2026 WAHA LABS</span><span><Wifi size={14}/> يعمل محلياً على جهازك</span></footer>
      </>}
    </main>
  </div>;
}
