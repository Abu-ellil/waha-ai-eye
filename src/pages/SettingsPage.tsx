import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Activity, Bot, Camera, ChevronDown, CircleCheck, CircleX, Copy, Cpu, Database, Download, Eye, EyeOff, FileText, FolderOpen,
  Globe, Hammer, HardDrive, Info, KeyRound, Loader2, Mic, Play, Power, RefreshCw, RotateCcw, Save, Search, Server, Settings,
  Square, Terminal, Trash2, TriangleAlert, Upload, Volume2, Zap,
} from "lucide-react";

const API = import.meta.env.VITE_API_BASE || "http://127.0.0.1:8765";
type Restart = "none" | "robot" | "core" | "app";
type FieldType = "str" | "password" | "int" | "float" | "bool" | "select" | "url" | "path" | "text" | "combo";
type Field = {
  key: string; label: string; type: FieldType; value: string; has_value?: boolean; masked?: string; source?: string; length?: number;
  default: string; help: string; options: string[]; labels: Record<string, string>; restart: Restart; group: string;
  min?: number | null; max?: number | null; unit?: string; placeholder?: string; step?: string | null; secret: boolean; is_default?: boolean;
};
type Section = { id: string; title: string; icon: string; fields: Field[] };
type Runtime = { pid: number; port: number; python: string; uptime_s: number; started_at: string };
type SettingsResp = { env_path: string; env_exists: boolean; env_mtime: string | null; sections: Section[]; pending_restart: string[]; pending_restart_level: Restart; runtime: Runtime };
type TestResult = { ok: boolean; message: string; latency_ms?: number; devices?: { index: number; name: string; hostapi: string; sr: number; default: boolean; channels_in?: number; channels_out?: number }[]; models?: string[]; loaded?: string[]; [k: string]: unknown };
type ModelsResp = { provider: string; lmstudio: { id: string; state: string; type: string; context?: number; size_gb?: number; path?: string }[] | null; loaded: string[]; ollama: { id: string; size_gb: number }[] | null; local_model: string; vision_model: string; robot_llm: string; lms_cli: string; lms_cli_exists: boolean;
  llamacpp?: { bin: string; bin_ok: boolean; version: string; port: number; base_url: string; pid: number | null; running: boolean; model: string; configured_model: string; autostart: boolean; error?: string;
    models: { id: string; path: string; size_gb: number; kind: "model" | "mmproj" | "draft"; source: string }[] } };
type RobotStatus = { running: boolean; talker: boolean; wake: boolean; ptz: boolean; engine_ready: boolean; known_faces: number; names: string[]; partner: string; error: string; ptz_calibrated?: boolean; ptz_min?: number | null; ptz_max?: number | null; ptz_pan_s?: number };

const SECTION_ICONS: Record<string, typeof Settings> = { general: Settings, models: Cpu, providers: KeyRound, servers: Server, camera: Camera, robot: Bot, voice: Mic, data: Database, system: Activity };
const RESTART_BADGE: Record<Restart, string> = { none: "", robot: "روبوت", core: "Core", app: "تشغيل كامل" };
const EXTRA_SECTIONS = ["data", "system"];
const EDGE_VOICES = ["ar-EG-ShakirNeural", "ar-EG-HodaNeural", "ar-SA-HamedNeural", "ar-SA-ZariyahNeural", "en-US-RyanNeural", "en-US-AvaNeural"];

async function api<T = Record<string, unknown>>(path: string, init?: RequestInit): Promise<T> {
  const r = await fetch(`${API}${path}`, { headers: { "Content-Type": "application/json" }, ...init });
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(typeof d.detail === "string" ? d.detail : JSON.stringify(d.detail || d));
  return d as T;
}
const fmtBytes = (n: number) => n > 1e9 ? `${(n / 1e9).toFixed(1)} GB` : n > 1e6 ? `${(n / 1e6).toFixed(1)} MB` : n > 1e3 ? `${(n / 1e3).toFixed(0)} KB` : `${n} B`;
const fmtUptime = (s: number) => s >= 3600 ? `${Math.floor(s / 3600)}س ${Math.floor((s % 3600) / 60)}د` : s >= 60 ? `${Math.floor(s / 60)}د ${s % 60}ث` : `${s}ث`;
const when = (iso: string | null | undefined) => iso ? iso.replace("T", " ") : "—";
const fieldOf = (r: SettingsResp | null, key: string) => r?.sections.flatMap(s => s.fields).find(f => f.key === key);

export default function SettingsPage() {
  const [resp, setResp] = useState<SettingsResp | null>(null);
  const [draft, setDraft] = useState<Record<string, string>>({});
  const [clearKeys, setClearKeys] = useState<Record<string, boolean>>({});
  const [active, setActive] = useState("general");
  const [q, setQ] = useState("");
  const [busy, setBusy] = useState(false);
  const [toast, setToast] = useState<{ kind: "ok" | "err" | "info"; text: string } | null>(null);
  const [tests, setTests] = useState<Record<string, TestResult>>({});
  const [testBusy, setTestBusy] = useState<string>("");
  const [models, setModels] = useState<ModelsResp | null>(null);
  const [modelBusy, setModelBusy] = useState("");
  const [voices, setVoices] = useState<{ id: string; name: string; category: string }[] | null>(null);
  const [summary, setSummary] = useState<Record<string, any> | null>(null);
  const [backups, setBackups] = useState<{ name: string; bytes: number; created_at: string }[]>([]);
  const [sys, setSys] = useState<Record<string, any> | null>(null);
  const [logs, setLogs] = useState<string[]>([]);
  const [robot, setRobot] = useState<RobotStatus | null>(null);
  const [calibrating, setCalibrating] = useState(false);
  const [cameraOn, setCameraOn] = useState(false);
  const [restarting, setRestarting] = useState<"" | "core" | "app">("");
  const [confirm, setConfirm] = useState<{ title: string; text: string; yes: string; onYes: () => void } | null>(null);
  const [envOpen, setEnvOpen] = useState(false);
  const [envText, setEnvText] = useState("");
  const [ttsText, setTtsText] = useState("أهلاً يا باشا، أنا واهة آي آي، كل حاجة تمام.");
  const [pruneDays, setPruneDays] = useState(30);
  const toastTimer = useRef<number | undefined>(undefined);

  const say = useCallback((kind: "ok" | "err" | "info", text: string) => {
    setToast({ kind, text });
    window.clearTimeout(toastTimer.current);
    toastTimer.current = window.setTimeout(() => setToast(null), 4500);
  }, []);

  const load = useCallback(async () => {
    try { setResp(await api<SettingsResp>("/api/settings")); }
    catch (e) { say("err", (e as Error).message); }
  }, [say]);
  const loadAll = useCallback(async () => {
    await load();
    api<ModelsResp>("/api/models/local").then(setModels).catch(() => setModels(null));
    api("/api/data/summary").then(setSummary).catch(() => {});
    api("/api/data/backups").then(d => setBackups((d as any).items || [])).catch(() => {});
    api("/api/system/info").then(setSys).catch(() => {});
    api("/api/system/logs?lines=200").then(d => setLogs((d as any).lines || [])).catch(() => {});
  }, [load]);
  useEffect(() => {
    loadAll();
    const r = setInterval(() => api<RobotStatus>("/api/robot/status").then(setRobot).catch(() => setRobot(null)), 3000);
    const c = setInterval(() => api("/api/camera/status").then(d => setCameraOn(!!(d as any).running)).catch(() => setCameraOn(false)), 3000);
    return () => { clearInterval(r); clearInterval(c); };
  }, [loadAll]);

  // ------------------------------------------------------------------ حفظ
  const dirty = useMemo(() => Object.keys(draft).filter(k => { const f = fieldOf(resp, k); return f && draft[k] !== f.value; }), [draft, resp]);
  async function save() {
    setBusy(true);
    try {
      const values: Record<string, string> = {};
      for (const k of dirty) values[k] = draft[k];
      const clears = Object.keys(clearKeys).filter(k => clearKeys[k]);
      const d = await api<{ written: string[]; removed: string[]; restart: Restart; restart_label: string; pending_restart: string[] }>("/api/settings", { method: "PUT", body: JSON.stringify({ values, clear: clears }) });
      setDraft({}); setClearKeys({});
      say(d.restart === "none" ? "ok" : "info", `اتحفظ ${d.written.length + d.removed.length} إعداد${d.restart !== "none" ? ` — محتاج ${d.restart_label}` : " وبتفعل فورًا"}`);
      await load();
    } catch (e) { say("err", (e as Error).message); }
    finally { setBusy(false); }
  }
  const setD = (key: string, v: string) => setDraft(d => ({ ...d, [key]: v }));
  const revert = (key: string) => setDraft(d => { const n = { ...d }; delete n[key]; return n; });
  const revertAll = () => { setDraft({}); setClearKeys({}); };

  // ------------------------------------------------------------------ اختبارات
  async function test(target: string, value?: string) {
    setTestBusy(target);
    try { const d = await api<TestResult>("/api/settings/test", { method: "POST", body: JSON.stringify({ target, value }) }); setTests(t => ({ ...t, [target]: d })); }
    catch (e) { setTests(t => ({ ...t, [target]: { ok: false, message: (e as Error).message } })); }
    finally { setTestBusy(""); }
  }
  async function loadModels() { try { setModels(await api<ModelsResp>("/api/models/local")); } catch (e) { say("err", (e as Error).message); } }
  async function modelAction(kind: "load" | "unload", provider: string, model: string) {
    setModelBusy(`${kind}:${model}`);
    try { const d = await api<{ ok: boolean; message: string }>(`/api/models/${kind}`, { method: "POST", body: JSON.stringify({ provider, model }) }); say(d.ok ? "ok" : "err", d.message); await loadModels(); }
    catch (e) { say("err", (e as Error).message); }
    finally { setModelBusy(""); }
  }
  const [hfRepo, setHfRepo] = useState("");
  async function llamacppServer(action: "start" | "stop") {
    setModelBusy(`srv:${action}`);
    try { const d = await api<{ ok: boolean; message: string }>(`/api/models/server`, { method: "POST", body: JSON.stringify({ provider: "llamacpp", action }) }); say(d.ok ? "ok" : "err", d.message); await loadModels(); }
    catch (e) { say("err", (e as Error).message); }
    finally { setModelBusy(""); }
  }
  async function loadVoices() {
    try { const d = await api<{ items: { id: string; name: string; category: string }[] }>("/api/models/eleven-voices"); setVoices(d.items); }
    catch (e) { say("err", (e as Error).message); }
  }

  // ------------------------------------------------------------------ بيانات
  async function refreshData() {
    setSummary(await api("/api/data/summary"));
    setBackups(((await api("/api/data/backups")) as any).items || []);
  }
  async function dataAction(path: string, body: Record<string, unknown> = {}) {
    setBusy(true);
    try { const d = await api<{ message: string }>("/api/data/" + path, { method: "POST", body: JSON.stringify(body) }); say("ok", d.message); await refreshData(); }
    catch (e) { say("err", (e as Error).message); }
    finally { setBusy(false); }
  }
  function askClear(kind: string, title: string, text: string) {
    setConfirm({ title, text, yes: "امسح", onYes: () => dataAction("clear", { kind, confirm: true }) });
  }
  function download(url: string) { const a = document.createElement("a"); a.href = `${API}${url}`; a.click(); }

  // ------------------------------------------------------------------ إعادة تشغيل
  async function restart(kind: "core" | "app") {
    setConfirm({
      title: kind === "core" ? "إعادة تشغيل Core" : "إعادة تشغيل التطبيق بالكامل",
      text: kind === "core" ? "الـ Core هيقفل ويفتح تاني خلال ثواني. الواجهة هتفضل مفتوحة وترجع لوحدها، والروبوت والكاميرا هيترجعوا لو كانوا شغالين." : "المشغّل هيفتح في نافذة جديدة ويعمل إيقاف وتشغيل لكل حاجة (Core + الواجهة + الكاميرا + الروبوت).",
      yes: "أعد التشغيل", onYes: async () => {
        setRestarting(kind);
        try { await api(`/api/system/${kind === "core" ? "restart-core" : "restart-app"}`, { method: "POST", body: "{}" }); } catch { /* الهاندل بيقطع الاتصال */ }
        if (kind === "app") return;
        const t0 = Date.now();
        const poll = async () => {
          while (Date.now() - t0 < 120000) {
            await new Promise(r => setTimeout(r, 1500));
            try { const r = await fetch(`${API}/api/health`); if (r.ok) { setRestarting(""); say("ok", "الـ Core رجع شغال."); loadAll(); return; } } catch { /* لسه */ }
          }
          setRestarting(""); say("err", "الـ Core ماردش خلال دقيقتين — بص على نافذة «WAHA Core».");
        };
        void poll();
      },
    });
  }

  // ------------------------------------------------------------------ .env محرر
  async function openEnv() {
    try { const d = await api<{ content: string; path: string }>("/api/settings/env-file"); setEnvText(d.content); setEnvOpen(true); } catch (e) { say("err", (e as Error).message); }
  }
  async function saveEnv() {
    setBusy(true);
    try { const d = await api<{ message: string }>("/api/settings/env-file", { method: "PUT", body: JSON.stringify({ content: envText }) }); say("info", d.message); setEnvOpen(false); await load(); }
    catch (e) { say("err", (e as Error).message); }
    finally { setBusy(false); }
  }

  const allFields = useMemo(() => resp?.sections.flatMap(s => s.fields.map(f => ({ ...f, section: s.id, sectionTitle: s.title }))) || [], [resp]);
  const searching = q.trim().length > 0;
  const results = useMemo(() => {
    const t = q.trim().toLowerCase();
    return t ? allFields.filter(f => f.key.toLowerCase().includes(t) || f.label.includes(t) || f.group.includes(t) || f.help.includes(t)) : [];
  }, [q, allFields]);
  const section: Section | undefined = resp?.sections.find(s => s.id === active);
  const pending = resp?.pending_restart || [];
  const pendingLevel = resp?.pending_restart_level || "none";
  const robotOn = !!robot?.running;

  // ------------------------------------------------------------------ رسم حقل
  function control(f: Field, value: string, onChange: (v: string) => void) {
    const isDirty = value !== f.value;
    const clear = !!clearKeys[f.key];
    switch (f.type) {
      case "bool": return (
        <label className={`sw ${value === "true" ? "on" : ""}`}><input type="checkbox" checked={value === "true"} onChange={e => onChange(e.target.checked ? "true" : "false")} /><i /><span>{value === "true" ? "شغّال" : "مطفي"}</span></label>
      );
      case "select": return (
        <select value={value} onChange={e => onChange(e.target.value)} className={isDirty ? "dirty" : ""}>
          {f.options.map(o => <option key={o} value={o}>{f.labels[o] || o}</option>)}
          {!f.options.includes(value) && <option value={value}>{value || "—"}</option>}
        </select>
      );
      case "text": return <textarea rows={4} value={value} onChange={e => onChange(e.target.value)} className={isDirty ? "dirty" : ""} />;
      case "int": case "float": {
        const step = parseFloat(f.step || "1") || 1, lo = f.min ?? null, hi = f.max ?? null, cur = parseFloat(value);
        const bump = (d: number) => { let n = (Number.isFinite(cur) ? cur : ((lo ?? hi ?? parseFloat(f.default)) || 0)) + d * step; if (lo !== null) n = Math.max(lo, n); if (hi !== null) n = Math.min(hi, n); onChange(String(+n.toFixed(3))); };
        return (
          <div className="num">
            {lo !== null && <button type="button" className="step" onClick={() => bump(-1)} disabled={Number.isFinite(cur) && cur <= lo}>−</button>}
            <input type="number" dir="ltr" value={value} min={lo ?? undefined} max={hi ?? undefined} step={f.step || "any"} placeholder={f.default} onChange={e => onChange(e.target.value)} className={isDirty ? "dirty" : ""} />
            {hi !== null && <button type="button" className="step" onClick={() => bump(1)} disabled={Number.isFinite(cur) && cur >= hi}>+</button>}
            {f.unit && <span className="unit">{f.unit}</span>}
          </div>);
      }
      case "password": return (
        <div className="pw">
          <input type="password" dir="ltr" autoComplete="off" value={value} placeholder={f.has_value ? `محفوظ ${f.masked || ""} — اكتب الجديد عشان تغيّره` : (f.placeholder || "مش متحطط")} onChange={e => onChange(e.target.value)} className={isDirty ? "dirty" : ""} />
          {f.has_value && !isDirty && <button type="button" className={`mini ${clear ? "danger" : ""}`} onClick={() => setClearKeys(c => ({ ...c, [f.key]: !clear }))}>{clear ? "هيتمسح عند الحفظ" : "امسح المفتاح"}</button>}
          {value && <span className="len">{value.length} حرف</span>}
        </div>
      );
      case "combo": return (
        <div className="pw"><input list={`dl-${f.key}`} dir={/[A-Za-z]/.test(value || f.default) ? "ltr" : undefined} value={value} placeholder={f.placeholder || f.default} onChange={e => onChange(e.target.value)} className={isDirty ? "dirty" : ""} />
          <datalist id={`dl-${f.key}`}>{(f.key === "GREET_VOICE" ? EDGE_VOICES : f.options).map(o => <option key={o} value={o} />)}</datalist></div>
      );
      default: return <input dir={["url", "path"].includes(f.type) || /^[A-Za-z0-9./:\\%_-]*$/.test(value || f.default) ? "ltr" : undefined} value={value} placeholder={f.placeholder || (f.default ? `افتراضي: ${f.default}` : "")} onChange={e => onChange(e.target.value)} className={isDirty ? "dirty" : ""} />;
    }
  }
  function fieldRow(f: Field, showSection?: string) {
    const value = draft[f.key] ?? f.value;
    const isDirty = value !== f.value || !!clearKeys[f.key];
    const isPending = pending.includes(f.key);
    return (
      <div className={`srow ${isDirty ? "changed" : ""}`} key={f.key}>
        <div className="srow-label">
          {showSection && <span className="sec-chip">{showSection}</span>}
          <b>{f.label}</b>
          <code>{f.key}</code>
          <span className="badges">
            {f.restart !== "none" && <span className={`badge r-${f.restart}`} title="التغيير بيشتغل بعد إعادة التشغيل">{RESTART_BADGE[f.restart]}</span>}
            {isPending && <span className="badge pending" title="اتغير ومستني إعادة تشغيل">مستني restart</span>}
            {!isDirty && f.value === "" && !f.secret && <span className="badge def">افتراضي</span>}
            {f.secret && f.has_value && <span className="badge saved">محفوظ {f.masked}{f.source === "profile" ? " (من بروفايل Hermes)" : ""}</span>}
          </span>
          {f.help && <small>{f.help}</small>}
        </div>
        <div className="srow-ctl">
          {control(f, value, v => setD(f.key, v))}
          {isDirty && <button type="button" className="mini ghost" onClick={() => { revert(f.key); setClearKeys(c => ({ ...c, [f.key]: false })); }} title="تراجع"><RotateCcw size={13} /></button>}
        </div>
      </div>
    );
  }
  function renderFields(fields: Field[], showSection?: string) {
    const groups: { name: string; items: Field[] }[] = [];
    for (const f of fields) { const g = groups.find(x => x.name === f.group); if (g) g.items.push(f); else groups.push({ name: f.group, items: [f] }); }
    return <div className="srows">{groups.map(g => <div key={g.name} className="sgroup">{g.name && <h4>{g.name}</h4>}{g.items.map(f => fieldRow(f, showSection))}</div>)}</div>;
  }

  // ------------------------------------------------------------------ لوحات المساعدة
  const TestLine = ({ target, label, value }: { target: string; label: string; value?: string }) => {
    const t = tests[target];
    return (
      <div className="tline">
        <button type="button" className="secondary" disabled={testBusy === target} onClick={() => test(target, value)}>{testBusy === target ? <Loader2 size={14} className="spin" /> : <Zap size={14} />} {label}</button>
        {t && <span className={`tmsg ${t.ok ? "ok" : "err"}`}>{t.ok ? <CircleCheck size={14} /> : <CircleX size={14} />}{t.message}{t.latency_ms !== undefined && <em>{t.latency_ms}ms</em>}</span>}
      </div>
    );
  };

  function modelsPanel() {
    const lm = models?.lmstudio || [];
    const lc = models?.llamacpp;
    const downloaded = lm.filter(m => m.type === "llm" || !m.type);
    const vision = lm.filter(m => m.type === "vlm" || /vl|vision|image/i.test(m.id));
    const lmUrl = draft.LMSTUDIO_BASE_URL ?? fieldOf(resp, "LMSTUDIO_BASE_URL")?.value ?? "";
    const lmKey = draft.LOCAL_API_KEY ?? "";
    const Table = ({ title, rows, setKey }: { title: string; rows: typeof lm; setKey: string }) => (
      <div className="sub">
        <div className="sub-head"><h4>{title}</h4><span className="muted">{rows.length} نموذج</span></div>
        <div className="table-wrap"><table className="tbl"><thead><tr><th>النموذج</th><th>الحالة</th><th>السياق</th><th>الحجم</th><th></th></tr></thead>
          <tbody>{rows.map(m => (
            <tr key={m.id} className={m.state === "loaded" ? "hl" : ""}>
              <td dir="ltr">{m.id}</td>
              <td><span className={`tag ${m.state === "loaded" ? "" : "muted"}`}>{m.state === "loaded" ? "محمّل" : "متنزّل"}</span></td>
              <td dir="ltr">{m.context ?? "—"}{m.state === "loaded" && (m as any).loaded_ctx && (m as any).loaded_ctx !== m.context ? ` (${(m as any).loaded_ctx})` : ""}</td>
              <td dir="ltr">{m.size_gb ?? "—"} GB</td>
              <td className="acts">
                {m.state === "loaded"
                  ? <button type="button" className="mini" disabled={modelBusy === `unload:${m.id}`} onClick={() => modelAction("unload", "lmstudio", m.id)}>{modelBusy === `unload:${m.id}` ? "..." : "فرّغ"}</button>
                  : <button type="button" className="mini" disabled={modelBusy === `load:${m.id}`} onClick={() => modelAction("load", "lmstudio", m.id)}><Play size={12} /> {modelBusy === `load:${m.id}` ? "بيحمّل..." : "حمّل"}</button>}
                <button type="button" className="mini ghost" title={`استخدمه في ${setKey}`} onClick={() => setD(setKey, m.id)}>استخدم</button>
              </td>
            </tr>))}{!rows.length && <tr><td colSpan={5} className="empty-cell">{models?.lmstudio === null ? "LM Studio مش شغال أو /api/v0 مقفول — شغّل السيرفر من LM Studio" : "مفيش"}</td></tr>}</tbody></table></div>
      </div>
    );
    return (
      <div className="extra">
        <div className="extra-head"><div><h3><Cpu size={16} /> إدارة نماذج LM Studio</h3><p>السيرفر: <code dir="ltr">{lmUrl || "http://127.0.0.1:1234/v1"}</code>{lmKey ? " · بمفتاح" : ""} · «استخدم» بيحط النموذج في الإعداد المناسب (متنساش تحفظ)</p></div>
          <div className="row"><TestLine target="lmstudio" label="فحص السيرفر" /><button type="button" className="secondary" onClick={loadModels}><RefreshCw size={14} /> تحديث</button>{models && !models.lms_cli_exists && <button type="button" className="secondary" onClick={() => test("internet")}><Globe size={14} /> إنترنت</button>}</div></div>
        {Table({ title: "نماذج المحادثة (LLM)", rows: downloaded, setKey: "LOCAL_MODEL" })}
        {Table({ title: "نماذج الرؤية (VL)", rows: vision, setKey: "VISION_MODEL" })}
        <div className="sub">
          <div className="sub-head"><h4>Ollama</h4><span className="muted">{models?.ollama ? `${models.ollama.length} نموذج` : "مش شغال"}</span></div>
          <div className="table-wrap"><table className="tbl"><thead><tr><th>النموذج</th><th>الحجم</th><th></th></tr></thead><tbody>
            {(models?.ollama || []).map(m => <tr key={m.id}><td dir="ltr">{m.id}</td><td dir="ltr">{m.size_gb} GB</td><td className="acts"><button type="button" className="mini" onClick={() => modelAction("load", "ollama", m.id)}><Play size={12} /> حمّل</button><button type="button" className="mini ghost" onClick={() => setD("LOCAL_MODEL", m.id)}>استخدم</button></td></tr>)}
            {!models?.ollama && <tr><td colSpan={3} className="empty-cell">Ollama مش شغال (OLLAMA_BASE_URL)</td></tr>}</tbody></table></div>
        </div>
        <div className="sub">
          <div className="sub-head"><h4>llama.cpp — سيرفر مباشر (GGUF)</h4><span className="muted">
            {lc && !lc.bin_ok ? <span className="pending">llama-server.exe مش موجود — حط المسار في LLAMACPP_BIN (المزوّدون)</span> : <>بناء <code dir="ltr">{lc?.version || "؟"}</code> · <code dir="ltr">{lc?.bin}</code></>}
            {lc?.running ? <span className="tag"><span className="dot green" /> شغال على بورت {lc.port} — <code dir="ltr">{lc.model}</code>{lc.pid ? ` · PID ${lc.pid}` : ""}</span> : <span className="tag muted"><span className="dot" /> مطفي (بورت {lc?.port})</span>}
          </span></div>
          <div className="row">
            <button type="button" className="primary" disabled={!!modelBusy || !lc?.bin_ok || !!lc?.running || !lc?.configured_model} onClick={() => llamacppServer("start")}><Play size={14} /> شغّل السيرفر (النموذج المحفوظ)</button>
            <button type="button" className="danger" disabled={!!modelBusy || !lc?.running} onClick={() => llamacppServer("stop")}><Square size={14} /> وقّف السيرفر</button>
            <TestLine target="llamacpp" label="فحص" />
            <span className="muted">{lc?.configured_model ? <>النموذج المحفوظ: <code dir="ltr">{lc.configured_model}</code></> : "مفيش LLAMACPP_MODEL محفوظ — دوس «استخدم» على أي GGUF تحت وحفّظ"}</span>
          </div>
          <div className="table-wrap"><table className="tbl"><thead><tr><th>ملف GGUF</th><th>الحجم</th><th>المجلد</th><th></th></tr></thead><tbody>
            {(lc?.models || []).filter(m => m.kind === "model").map(m => { const alias = m.id.split("/").pop()!.replace(/\.gguf$/i, ""); const on = !!lc?.running && (lc.model === alias || lc.configured_model === m.path); return (
              <tr key={m.path} className={on ? "hl" : ""}><td dir="ltr">{alias}</td><td dir="ltr">{m.size_gb} GB</td><td dir="ltr">{m.id.includes("/") ? m.id.slice(0, m.id.lastIndexOf("/")) : "—"}</td>
                <td className="acts"><button type="button" className="mini" disabled={!!modelBusy} onClick={() => modelAction("load", "llamacpp", m.path)}>{modelBusy === `load:${m.path}` ? "بيحمّل..." : <><Play size={12} /> شغّل</>}</button><button type="button" className="mini ghost" onClick={() => { setD("LLAMACPP_MODEL", m.path); setD("LOCAL_PROVIDER", "llamacpp"); }}>استخدم</button></td></tr>); })}
            {lc && !lc.models.length && <tr><td colSpan={4} className="empty-cell">مفيش GGUF في {fieldOf(resp, "LLAMACPP_MODELS_DIR")?.value || "المجلد"} (LLAMACPP_MODELS_DIR)</td></tr>}
            {!lc && <tr><td colSpan={4} className="empty-cell">بيحمّل...</td></tr>}</tbody></table></div>
          {(lc?.models || []).some(m => m.kind !== "model") && <div className="hint">+ {(lc?.models || []).filter(m => m.kind !== "model").length} ملف مساعد (mmproj/mtp) — مش بيشتغلوا لوحدهم، بيتحملوا مع نموذج الرؤية.</div>}
          <div className="sub-head" style={{ marginTop: 12 }}><h4>تحميل من HuggingFace</h4><span className="muted">بيتحمل في كاش HuggingFace وبيشتغل على طول</span></div>
          <div className="row"><input dir="ltr" placeholder="owner/repo:Q4_K_M   مثال: Qwen/Qwen2.5-0.5B-Instruct-GGUF:q4_k_m" value={hfRepo} onChange={e => setHfRepo(e.target.value)} style={{ flex: 1 }} /><button type="button" className="secondary" disabled={!hfRepo.trim() || !!modelBusy} onClick={() => modelAction("load", "llamacpp-hf", hfRepo.trim())}><Download size={14} /> {modelBusy === `load:${hfRepo.trim()}` ? "بيحمّل..." : "حمّل وشغّل"}</button></div>
          <div className="hint">عشان المحادثة تستخدمه: «مزوّد المحادثة المحلي» = llama.cpp (قسم «عام»)، و«استخدم» بتظبطه معاك · للتشغيل التلقائي مع المشغّل: LLAMACPP_AUTOSTART (المزوّدون) · إعدادات السياق/الـ GPU/الخيوط في «النماذج» فوق.</div>
        </div>
        <div className="sub">
          <div className="sub-head"><h4>أصوات ElevenLabs</h4><button type="button" className="secondary" onClick={loadVoices}><Download size={14} /> جيب الأصوات</button></div>
          {voices === null ? <div className="hint">محتاج مفتاح ElevenLabs محفوظ عشان نجيب قائمة الأصوات — أو اكتب Voice ID يدوي في الإعداد.</div> : (
            <div className="chips">{voices.map(v => <button type="button" key={v.id} className={`chip ${((draft.WAHA_ELEVEN_VOICE ?? fieldOf(resp, "WAHA_ELEVEN_VOICE")?.value) === v.id) ? "on" : ""}`} onClick={() => setD("WAHA_ELEVEN_VOICE", v.id)} title={v.id}><b>{v.name}</b><small>{v.category}</small></button>)}</div>)}
        </div>
      </div>
    );
  }

  function serversPanel() {
    const camIp = draft.EZVIZ_IP ?? fieldOf(resp, "EZVIZ_IP")?.value ?? "";
    const rows: [string, string, string, string | undefined][] = [
      ["lmstudio", "LM Studio", "http://127.0.0.1:1234/v1", undefined], ["robot_llm", "دماغ الروبوت (LM Studio)", "", undefined], ["ollama", "Ollama", "http://127.0.0.1:11434", undefined],
      ["cloud", "السحابي (OpenAI-compatible)", "", undefined], ["vision", "الرؤية", "", undefined], ["hermes", "Hermes Agent API", "http://127.0.0.1:8642", undefined],
      ["elevenlabs", "ElevenLabs", "", undefined], ["camera", `كاميرا EZVIZ (${camIp || "؟"})`, "", camIp], ["internet", "الإنترنت", "", undefined],
    ];
    return (
      <div className="extra">
        <div className="extra-head"><div><h3><Server size={16} /> حالة الخوادم</h3><p>فحص فوري لكل خدمة بالقيم الحالية (أو اللي بتكتبها دلوقتي للكاميرا)</p></div><button type="button" className="secondary" onClick={() => rows.forEach(([t, , , v]) => test(t, v))}><Zap size={14} /> افحص الكل</button></div>
        <div className="table-wrap"><table className="tbl"><thead><tr><th>الخدمة</th><th>الحالة</th><th>التفاصيل</th><th>الزمن</th><th></th></tr></thead><tbody>
          {rows.map(([t, label, url, v]) => { const r = tests[t]; return (
            <tr key={t}><td><b>{label}</b>{url && <code dir="ltr">{url}</code>}</td>
              <td>{r ? <span className={`dot ${r.ok ? "green" : "red"}`} /> : <span className="dot" />}{r ? (r.ok ? "متصل" : "مرفوض/مطفي") : "مش متفحص"}</td>
              <td className="wrap">{r?.message || "—"}</td><td dir="ltr">{r?.latency_ms ?? "—"}{r?.latency_ms !== undefined ? "ms" : ""}</td>
              <td className="acts"><button type="button" className="mini" disabled={testBusy === t} onClick={() => test(t, v)}>{testBusy === t ? "..." : "افحص"}</button></td></tr>); })}
        </tbody></table></div>
        <div className="sub-head" style={{ marginTop: 14 }}><h4>الشبكة</h4><span className="muted">{(sys?.ips || []).map((ip: string) => <code key={ip} dir="ltr" style={{ marginInlineStart: 6 }}>{ip}</code>)}{!sys?.ips?.length && "—"}</span></div>
      </div>
    );
  }

  function cameraPanel() {
    return (
      <div className="extra">
        <div className="extra-head"><div><h3><Camera size={16} /> البث</h3><p>الحالة: {cameraOn ? <span className="ok">شغال</span> : <span className="pending">مطفي</span>}</p></div>
          <div className="row">
            {!cameraOn ? <button type="button" className="primary" disabled={busy} onClick={async () => { setBusy(true); try { const d = await api<{ message: string }>("/api/camera/start-configured", { method: "POST", body: "{}" }); say("ok", d.message); } catch (e) { say("err", (e as Error).message); } finally { setBusy(false); } }}><Play size={14} /> شغّل البث من الإعدادات</button>
              : <button type="button" className="stop-button" disabled={busy} onClick={async () => { setBusy(true); try { await api("/api/camera/stop", { method: "POST", body: "{}" }); } finally { setBusy(false); } }}><Square size={14} /> إيقاف البث</button>}
            <TestLine target="camera" label="اختبار الاتصال (ping + ARP + RTSP)" value={draft.EZVIZ_IP} />
          </div></div>
        {tests.camera && <div className="kv">{(["ip", "ping", "arp", "tcp"] as const).map(k => <div key={k}><span>{({ ip: "IP", ping: "Ping", arp: "ARP", tcp: "TCP RTSP" } as Record<string, string>)[k]}</span><b className={typeof tests.camera[k] === "boolean" ? ((tests.camera[k] as boolean) ? "ok" : "pending") : ""}>{String(tests.camera[k])}</b></div>)}</div>}
      </div>
    );
  }

  function robotPanel() {
    return (
      <div className="extra">
        <div className="extra-head"><div><h3><Bot size={16} /> تشغيل الروبوت</h3><p>{robot ? `الوجوه: ${robot.names?.length ? robot.names.join("، ") : "—"} · مسجّلين: ${robot.known_faces} · بيكلم: ${robot.partner || "—"}` : "الخدمة مش متاحة"}</p></div>
          <div className="row">
            {!robotOn ? <button type="button" className="primary" disabled={busy} onClick={async () => { setBusy(true); try { await api("/api/robot/start", { method: "POST", body: "{}" }); say("info", "الروبوت بيشتغل (تحميل الموديلات ~20 ث)"); } catch (e) { say("err", (e as Error).message); } finally { setBusy(false); } }}><Play size={14} /> شغّل الروبوت</button>
              : <><button type="button" className="stop-button" disabled={busy} onClick={async () => { setBusy(true); try { await api("/api/robot/stop", { method: "POST", body: "{}" }); } finally { setBusy(false); } }}><Square size={14} /> وقّف</button>
                <button type="button" className="secondary" disabled={busy} onClick={async () => { setBusy(true); try { await api("/api/robot/stop", { method: "POST", body: "{}" }); await new Promise(r => setTimeout(r, 1500)); await api("/api/robot/start", { method: "POST", body: "{}" }); say("info", "الروبوت اتعاد تشغيله — الإعدارات الثابتة محتاجة restart Core"); } catch (e) { say("err", (e as Error).message); } finally { setBusy(false); } }}><RefreshCw size={14} /> أعد تشغيل الروبوت</button></>}
          </div></div>
        {robot?.error && <div className="status-line error">{robot.error}</div>}
        <div className="row" style={{ marginTop: 8 }}>
          <button type="button" className="secondary" disabled={busy || calibrating || !robotOn} onClick={async () => {
            setCalibrating(true);
            try {
              const d = await api<{ ok: boolean; message?: string; pan_min?: number; pan_max?: number }>("/api/robot/calibrate", { method: "POST", body: "{}" });
              say(d.ok ? "ok" : "err", d.ok ? `اتحفظت الحدود: ${d.pan_min?.toFixed(1)} … ${d.pan_max?.toFixed(1)} ث` : (d.message || "المعايرة فشلت"));
              setRobot(await api<RobotStatus>("/api/robot/status"));
            } catch (e) { say("err", (e as Error).message); }
            finally { setCalibrating(false); }
          }}><Settings size={14} /> {calibrating ? "بيرجّب الحدود..." : "اعرف حدود الكاميرا"}</button>
          <span className="muted">{robot?.ptz_calibrated ? `الحدود: ${robot.ptz_min?.toFixed(1)} … ${robot.ptz_max?.toFixed(1)} ث · الموضع ${robot.ptz_pan_s?.toFixed(1)}` : "الحدود مش معروفة — دوس «اعرف حدود الكاميرا» مرة واحدة"}</span>
        </div>
      </div>
    );
  }

  function voicePanel() {
    const mic = tests.mic, spk = tests.speaker;
    const Devices = ({ t, title }: { t?: TestResult; title: string }) => (
      <div className="sub"><div className="sub-head"><h4>{title}</h4><span className="muted">{t ? `${t.devices?.length || 0} جهاز` : "دوس «افحص»"}</span></div>
        {t?.devices?.length ? <div className="table-wrap"><table className="tbl"><thead><tr><th></th><th>الجهاز</th><th>المضيف</th><th>القنوات</th><th>العينة</th></tr></thead><tbody>{t.devices.map(d => <tr key={d.index} className={d.default ? "hl" : ""}><td>{d.default && <span className="tag">افتراضي</span>}</td><td>{d.name}</td><td>{d.hostapi}</td><td dir="ltr">{d.channels_in ? `in ${d.channels_in}` : ""}{d.channels_out ? ` out ${d.channels_out}` : ""}</td><td dir="ltr">{d.sr} Hz</td></tr>)}</tbody></table></div> : <div className="hint">{t?.message}</div>}</div>
    );
    return (
      <div className="extra">
        <div className="extra-head"><div><h3><Mic size={16} /> الأجهزة والنطق</h3><p>مايك وسماعات الجهاز + تجربة النطق بمحرك الروبوت</p></div></div>
        <div className="row" style={{ marginBottom: 10 }}><TestLine target="mic" label="افحص المايكات" /><TestLine target="speaker" label="افحص السماعات" /><TestLine target="piper" label="فحص Piper" /></div>
        <div className="two">{Devices({ t: mic, title: "مايكات (إدخال)" })}{Devices({ t: spk, title: "سماعات (إخراج)" })}</div>
        <div className="sub"><div className="sub-head"><h4>تجربة النطق</h4></div>
          <div className="row"><input value={ttsText} onChange={e => setTtsText(e.target.value)} placeholder="اكتب جملة..." style={{ flex: 1 }} /><button type="button" className="primary" disabled={testBusy === "tts" || !ttsText.trim()} onClick={() => test("tts", ttsText)}>{testBusy === "tts" ? <Loader2 size={14} className="spin" /> : <Volume2 size={14} />} انطق</button></div>
          {tests.tts && <div className={`tmsg ${tests.tts.ok ? "ok" : "err"}`}>{tests.tts.message}</div>}</div>
      </div>
    );
  }

  function dataPanel() {
    const s = summary; const c = s?.counts || {};
    const Card = ({ label, value, sub, icon: Icon }: { label: string; value: string | number; sub?: string; icon: typeof Database }) => (
      <div className="dcard"><div className="metric-icon"><Icon size={16} /></div><div><small>{label}</small><b>{value}</b>{sub && <span>{sub}</span>}</div></div>
    );
    const Act = ({ label, danger, onClick, disabled }: { label: string; danger?: boolean; onClick: () => void; disabled?: boolean }) => <button type="button" className={`secondary ${danger ? "danger" : ""}`} disabled={disabled} onClick={onClick}>{label}</button>;
    return (
      <div className="extra">
        <div className="extra-head"><div><h3><Database size={16} /> البيانات</h3><p><code dir="ltr">{s?.data_dir}</code> · إجمالي {s?.human?.total}</p></div><div className="row"><button type="button" className="secondary" onClick={refreshData}><RefreshCw size={14} /> تحديث</button><button type="button" className="secondary" onClick={() => dataAction("open", { which: "data" })}><FolderOpen size={14} /> افتح المجلد</button></div></div>
        <div className="dcards">
          <Card icon={Database} label="قاعدة البيانات" value={s?.human?.db} sub={`${c.conversations ?? 0} محادثة · ${c.messages ?? 0} رسالة · ${c.events ?? 0} حدث`} />
          <Card icon={FileText} label="الوجوه" value={s?.faces?.length ?? 0} sub={`${s?.faces_samples ?? 0} بصمة · ${(s?.faces || []).map((f: any) => f.name).join("، ") || "—"}`} />
          <Card icon={Volume2} label="كاش النطق والتحيات" value={s?.greetings?.files ?? 0} sub={fmtBytes(s?.greetings?.bytes || 0)} />
          <Card icon={Camera} label="اللقطات" value={s?.snapshots?.files ?? 0} sub={fmtBytes(s?.snapshots?.bytes || 0)} />
          <Card icon={Bot} label="ذاكرة الروبوت" value={s?.memory?.persons ?? 0} sub={s?.memory?.exists ? `${fmtBytes(s.memory.bytes)} · حقائق لكل شخص` : "فاضية"} />
          <Card icon={Terminal} label="لوج المشغّل" value={fmtBytes(s?.logs?.launcher_log_bytes || 0)} sub={s?.env_path ? `.env: ${fmtBytes(s.env_bytes)}` : ""} />
        </div>
        <div className="sub"><div className="sub-head"><h4>تنظيف</h4></div>
          <div className="acts-grid">
            <Act label="امسح الرسائل والمحادثات" onClick={() => askClear("messages", "مسح الرسائل", "كل المحادثات والرسائل هتتمسح من قاعدة البيانات.")} />
            <Act label="امسح الأحداث" onClick={() => askClear("events", "مسح الأحداث", "كل الأحداث المسجلة (تحية، تعرف، لقطات) هتتمسح.")} />
            <Act label="امسح اللقطات" onClick={() => askClear("snapshots", "مسح اللقطات", "صور snapshots هتتمسح من data/robot/snapshots.")} />
            <Act label="امسح كاش النطق" onClick={() => askClear("greetings", "مسح كاش النطق", "ملفات الصوت المولّدة هتتمسح وبتتولد تاني عند الحاجة.")} />
            <Act label="امسح ذاكرة الروبوت" danger onClick={() => askClear("robot_memory", "مسح ذاكرة الروبوت", "كل اللي الروبوت فاكره عن الأشخاص (chat_memory.json) هيتمسح.")} />
            <Act label="امسح الوجوه" danger onClick={() => askClear("faces", "مسح كل الوجوه", "كل بصمات الوجوه المسجلة هتتمسح — مفيش رجوع غير من نسخة احتياطية.")} />
            <Act label="فضّي اللوج" onClick={() => dataAction("clear", { kind: "logs" })} />
            <Act label="امسح كل حاجة" danger onClick={() => askClear("all", "مسح كل البيانات", "رسائل + أحداث + لقطات + كاش + ذاكرة + وجوه + لوج. خد نسخة احتياطية الأول.")} />
          </div>
          <div className="row" style={{ marginTop: 10 }}><span className="muted">امسح الأقدم من</span><input type="number" dir="ltr" value={pruneDays} min={1} max={3650} onChange={e => setPruneDays(+e.target.value)} style={{ width: 90 }} /><span className="muted">يوم</span><button type="button" className="secondary" onClick={() => dataAction("prune", { days: pruneDays })}>نظّف + اضغط القاعدة (VACUUM)</button></div>
        </div>
        <div className="sub"><div className="sub-head"><h4>تصدير</h4></div>
          <div className="acts-grid"><button type="button" className="secondary" onClick={() => download("/api/data/export")}><Download size={14} /> تصدير JSON (بدون الأسرار)</button><button type="button" className="secondary" onClick={() => dataAction("backup", {})}><Save size={14} /> نسخة احتياطية (DB + وجوه + تحيات + ذاكرة)</button><button type="button" className="secondary" onClick={() => dataAction("backup", { include_env: true })}><Save size={14} /> نسخة كاملة (مع .env)</button><button type="button" className="secondary" onClick={() => dataAction("open", { which: "backups" })}><FolderOpen size={14} /> مجلد النسخ</button></div>
          <div className="table-wrap" style={{ marginTop: 10 }}><table className="tbl"><thead><tr><th>نسخة احتياطية</th><th>الحجم</th><th>التاريخ</th><th></th></tr></thead><tbody>
            {backups.map(b => <tr key={b.name}><td dir="ltr">{b.name}</td><td>{fmtBytes(b.bytes)}</td><td>{when(b.created_at)}</td><td className="acts"><button type="button" className="mini" onClick={() => download(`/api/data/backups/${encodeURIComponent(b.name)}/download`)}><Download size={12} /></button><button type="button" className="mini" onClick={() => setConfirm({ title: "استرجاع نسخة", text: `هتكتب فوق البيانات الحالية من ${b.name}. هياخد نسخة احتياطية من الحالة الحالية الأول.`, yes: "استرجع", onYes: () => dataAction("restore", { name: b.name, confirm: true }) })}><Upload size={12} /> استرجع</button><button type="button" className="mini danger" onClick={() => setConfirm({ title: "حذف نسخة", text: b.name, yes: "احذف", onYes: async () => { await fetch(`${API}/api/data/backups/${encodeURIComponent(b.name)}`, { method: "DELETE" }); refreshData(); } })}><Trash2 size={12} /></button></td></tr>)}
            {!backups.length && <tr><td colSpan={4} className="empty-cell">مفيش نسخ لسه</td></tr>}</tbody></table></div>
        </div>
        {(s?.faces?.length ?? 0) > 0 && <div className="sub"><div className="sub-head"><h4>الوجوه المسجلة</h4></div><div className="chips">{s?.faces.map((f: any) => <button type="button" key={f.name} className="chip" onClick={() => setConfirm({ title: "مسح وجه", text: `${f.name} (${f.samples} بصمة)`, yes: "امسح", onYes: async () => { await fetch(`${API}/api/robot/faces/${encodeURIComponent(f.name)}`, { method: "DELETE" }); refreshData(); } })}><b>{f.name}</b><small>{f.samples} بصمة · اضغط للمسح</small></button>)}</div></div>}
      </div>
    );
  }

  function systemPanel() {
    const i = sys; if (!i) return <div className="extra"><Loader2 className="spin" /> بيجيب المعلومات...</div>;
    const tools: [string, string, string, boolean][] = [["node", "Node.js", i.tools.node, i.tools.node_ok], ["ffmpeg", "ffmpeg", i.tools.ffmpeg, i.tools.ffmpeg_ok], ["lms", "LM Studio CLI (lms.exe)", i.tools.lms_cli, i.tools.lms_ok], ["hcn", "HCNetSDK (EZVIZ)", i.tools.hcnetsdk, i.tools.hcnetsdk_ok], ["py32", "Python 32-bit (SDK)", i.tools.py32 || "مش متحطط", i.tools.py32_ok], ["piper", "Piper", `${i.tools.piper_python || "—"} · ${i.tools.piper_voice || "—"}`, i.tools.piper_ok]];
    const KV = ({ items }: { items: [string, string | number | undefined][] }) => <div className="kv">{items.map(([k, v]) => <div key={k}><span>{k}</span><b dir={/^[A-Za-z0-9.\\/:%-]/.test(String(v ?? "")) ? "ltr" : undefined}>{String(v ?? "—")}</b></div>)}</div>;
    return (
      <div className="extra">
        <div className="extra-head"><div><h3><Activity size={16} /> النظام</h3><p>WAHA AI EYE {i.version} · Core PID {i.pid} على بورت {i.port} · شغال من {fmtUptime(i.uptime_s)}</p></div>
          <div className="row">
            <button type="button" className="secondary" onClick={() => { api("/api/system/info").then(setSys); api("/api/system/logs?lines=200").then(d => setLogs((d as any).lines || [])); }}><RefreshCw size={14} /> تحديث</button>
            <button type="button" className="secondary" disabled={!!restarting} onClick={() => restart("core")}>{restarting === "core" ? <Loader2 size={14} className="spin" /> : <RotateCcw size={14} />} {restarting === "core" ? "بيرجّع..." : "أعد تشغيل Core"}</button>
            <button type="button" className="secondary" disabled={!!restarting} onClick={() => restart("app")}><Power size={14} /> إعادة تشغيل كاملة</button>
          </div></div>
        {restarting === "core" && <div className="notice"><Loader2 size={16} className="spin" /> الـ Core بيرجع يفتح — الواجهة هترجع لوحدها...</div>}
        <div className="two">
          <div className="sub"><div className="sub-head"><h4>الجهاز</h4></div>
            <KV items={[["النظام", `${i.platform.system} ${i.platform.release} (${i.platform.machine})`], ["المعالج", `${i.platform.processor} · ${i.platform.cpus} نواة`], ["الرام", `${i.platform.ram.total_gb ?? "?"} GB (${i.platform.ram.free_gb ?? "?"} حر · ${i.platform.ram.load_pct ?? "?"}%)`], ["كارت الشاشة", i.gpu.length ? i.gpu.join(" | ") : "مفيش NVIDIA / nvidia-smi"], ["اسم الجهاز", i.platform.hostname], ["العناوين", i.ips.join(" · ")], ["الديسك (D:)", i.disk ? `${i.disk.total_gb} GB إجمالي · ${i.disk.free_gb} GB فاضي${i.disk.free_gb < 15 ? " ⚠ قليل" : ""}` : "—"]]} /></div>
          <div className="sub"><div className="sub-head"><h4>بيئة التشغيل</h4></div>
            <KV items={[["Python", `${i.python.version} ${i.python.venv ? "(venv)" : ""}`], ["المسار", i.python.executable], ["Node.js", i.node_version || "مش موجود"], ["بدأ في", when(i.started_at)], ["مجلد البيانات", i.paths.data], ["ملف .env", `${i.paths.env} (${when(i.env_mtime)})`], ["المشغّل", i.paths.launcher], ["اللوج", i.paths.log]]} /></div>
        </div>
        <div className="sub"><div className="sub-head"><h4>الأدوات</h4><button type="button" className="secondary" onClick={() => api("/api/system/info").then(setSys)}><RefreshCw size={13} /></button></div>
          <div className="table-wrap"><table className="tbl"><thead><tr><th>الأداة</th><th>الحالة</th><th>المسار</th></tr></thead><tbody>{tools.map(([k, label, path, ok]) => <tr key={k}><td><b>{label}</b></td><td><span className={`dot ${ok ? "green" : "red"}`} /> {ok ? "موجود" : "ناقص"}</td><td dir="ltr" className="wrap">{path}</td></tr>)}</tbody></table></div></div>
        <div className="two">
          <div className="sub"><div className="sub-head"><h4>الاعتماديات</h4><span className="muted">{i.versions.length} حزمة</span></div>
            <div className="deps">{i.versions.map((v: any) => <div key={v.package}><span>{v.package}</span><b dir="ltr">{v.version}</b></div>)}</div></div>
          <div className="sub"><div className="sub-head"><h4>مجلدات</h4></div>
            <div className="acts-grid">{[["data", "مجلد البيانات"], ["env", "مجلد .env"], ["faces", "الوجوه"], ["greetings", "التحيات"], ["snapshots", "اللقطات"], ["backups", "النسخ الاحتياطية"]].map(([w, l]) => <button type="button" key={w} className="secondary" onClick={() => dataAction("open", { which: w })}><FolderOpen size={14} /> {l}</button>)}</div>
            {i.robot && typeof i.robot === "object" && <div className="hint" style={{ marginTop: 8 }}>الروبوت: {i.robot.running ? "شغال" : "مطفي"} · PTZ {i.robot.ptz ? "نعم" : "لا"} · wake {i.robot.wake ? "نعم" : "لا"} · faces {i.robot.known_faces ?? "—"}</div>}
          </div>
        </div>
        <div className="sub"><div className="sub-head"><h4>لوج المشغّل <span className="muted">({logs.length} سطر)</span></h4><div className="row"><button type="button" className="mini" onClick={() => navigator.clipboard?.writeText(logs.join("\n"))}><Copy size={12} /> نسخ</button><button type="button" className="mini" onClick={() => dataAction("clear", { kind: "logs" })}><Trash2 size={12} /> فضّي</button></div></div>
          <pre className="logbox" dir="ltr">{logs.join("\n") || "مفيش لوج"}</pre></div>
      </div>
    );
  }

  // ------------------------------------------------------------------ عرض
  const tabs = useMemo(() => [...(resp?.sections || []).map(s => ({ id: s.id, title: s.title, icon: SECTION_ICONS[s.id] || Settings })), { id: "data", title: "البيانات", icon: Database }, { id: "system", title: "النظام", icon: Activity }], [resp]);
  const Icon = SECTION_ICONS[active] || Activity;

  return (
    <div className="settings-shell">
      <aside className="settings-nav">
        <div className="snav-search"><Search size={14} /><input value={q} onChange={e => setQ(e.target.value)} placeholder="دوّر على أي إعداد..." /></div>
        {tabs.map(t => { const T = t.icon; const n = resp?.sections.find(s => s.id === t.id)?.fields.filter(f => draft[f.key] !== undefined && draft[f.key] !== f.value).length || 0; return (
          <button type="button" key={t.id} className={`snav ${active === t.id && !searching ? "on" : ""}`} onClick={() => { setActive(t.id); setQ(""); }}><T size={15} /> <span>{t.title}</span>{n > 0 && <em>{n}</em>}</button>); })}
        <div className="snav-foot">
          <button type="button" className="snav" onClick={openEnv}><FileText size={15} /> <span>محرّر .env</span></button>
          <div className="envinfo"><code dir="ltr">{resp?.env_path?.split(/[\\/]/).pop()}</code>{resp?.env_exists ? <small>آخر تعديل {when(resp.env_mtime)}</small> : <small className="pending">مش موجود — هيتعمل أول حفظ</small>}</div>
        </div>
      </aside>

      <section className="settings-main">
        <header className="settings-head">
          <div><div className="eyebrow">SETTINGS / {active.toUpperCase()}</div><h2><Icon size={20} /> {searching ? `نتايج البحث (${results.length})` : tabs.find(t => t.id === active)?.title}</h2>
            <p>{searching ? "كل الإعدادات اللي بتطابق من كل الأقسام" : active === "data" ? "قاعدة البيانات، الوجوه، الذاكرة، النسخ الاحتياطية" : active === "system" ? "الجهاز، البيئة، الأدوات، اللوج، إعادة التشغيل" : section?.fields.length + " إعداد — القيم بتتحفظ في .env"}</p></div>
          <div className="row">
            <span className={`tag ${robotOn ? "" : "muted"}`}><span className={`dot ${robotOn ? "green" : ""}`} />{robotOn ? "الروبوت شغال" : "الروبوت مطفي"}</span>
            <span className={`tag ${cameraOn ? "" : "muted"}`}><span className={`dot ${cameraOn ? "green" : ""}`} />{cameraOn ? "الكاميرا LIVE" : "الكاميرا OFFLINE"}</span>
            {resp && <span className="tag muted">Core PID {resp.runtime.pid} · {fmtUptime(resp.runtime.uptime_s)}</span>}
          </div>
        </header>

        {(pending.length > 0 || dirty.length > 0) && <div className={`restart-banner ${pendingLevel !== "none" ? "" : "soft"}`}>
          {pending.length > 0 ? <><TriangleAlert size={16} /><div><b>فيه {pending.length} إعداد محفوظ ومستني إعادة تشغيل ({RESTART_BADGE[pendingLevel]})</b><small>الأسماء: {pending.filter(k => k !== "__envfile__").join("، ")}</small></div>
            {pendingLevel === "app" ? <button type="button" className="primary" disabled={!!restarting} onClick={() => restart("app")}><Power size={14} /> إعادة تشغيل كاملة</button> : <button type="button" className="primary" disabled={!!restarting} onClick={() => restart("core")}><RotateCcw size={14} /> {restarting === "core" ? "بيرجّع..." : "أعد تشغيل Core"}</button>}</>
            : <><Info size={16} /><div><b>فيه {dirty.length} تغيير غير محفوظ</b><small>الحفظ بيكتبي في .env فورًا، وبعدين يقولك محتاج إعادة تشغيل ولا لا</small></div></>}
        </div>}

        {searching ? (
          <div className="panel">{results.length ? <div className="srows">{results.map(f => fieldRow(f as Field, f.sectionTitle))}</div> : <div className="empty">مفيش إعداد بالاسم ده</div>}</div>
        ) : (
          <>
            {section && <div className="panel">{renderFields(section.fields)}</div>}
            {active === "models" && modelsPanel()}
            {active === "providers" && <div className="extra"><div className="extra-head"><div><h3><KeyRound size={16} /> اختبار المزوّدين</h3><p>بالعناوين والمفاتيح المحفوظة حاليًا — لو غيّرت حاجة احفظها الأول</p></div></div>
              <div className="tests-grid"><TestLine target="lmstudio" label="LM Studio" /><TestLine target="robot_llm" label="دماغ الروبوت" /><TestLine target="ollama" label="Ollama" /><TestLine target="cloud" label="السحابي" /><TestLine target="gemini" label="Gemini" /><TestLine target="vision" label="الرؤية" /><TestLine target="hermes" label="Hermes" /><TestLine target="elevenlabs" label="ElevenLabs" /><TestLine target="internet" label="الإنترنت" /></div>
              {tests.cloud?.models && <div className="hint">موديلات السحابي: {tests.cloud.models.slice(0, 20).join("، ")}{tests.cloud.models.length > 20 ? " ..." : ""}</div>}
              {tests.vision?.models && <div className="hint">موديلات الرؤية المتاحة: {tests.vision.models.filter(m => /vl|vision|image|gemma4v|minicpm/i.test(m)).join("، ") || tests.vision.models.slice(0, 10).join("، ")}</div>}
              {(tests.elevenlabs as any)?.subscription && <div className="hint">الخطة: {String((tests.elevenlabs as any).subscription.tier)} · الحروف: {String((tests.elevenlabs as any).subscription.character_count)} / {String((tests.elevenlabs as any).subscription.character_limit)}</div>}
              {(tests.hermes as any)?.capabilities && Object.keys((tests.hermes as any).capabilities).length > 0 && <pre className="logbox" dir="ltr">{JSON.stringify((tests.hermes as any).capabilities, null, 1).slice(0, 1200)}</pre>}
            </div>}
            {active === "servers" && serversPanel()}
            {active === "camera" && cameraPanel()}
            {active === "robot" && robotPanel()}
            {active === "voice" && voicePanel()}
            {active === "data" && dataPanel()}
            {active === "system" && systemPanel()}
            {!EXTRA_SECTIONS.includes(active) && active !== "providers" && <div className="hint" style={{ marginTop: 10 }}><Info size={12} /> شارة «Core» يعني التغيير بيشتغل بعد إعادة تشغيل Core من تبويب النظام (أو من الشريط الأصفر فوق). اللي من غير شارة بيشتغل فورًا.</div>}
          </>
        )}
      </section>

      {dirty.length > 0 && <div className="settings-bar">
        <span><b>{dirty.length}</b> تغيير غير محفوظ{Object.values(clearKeys).some(Boolean) ? ` · ${Object.values(clearKeys).filter(Boolean).length} مفتاح هيتمسح` : ""}</span>
        <div className="row"><button type="button" className="secondary" onClick={revertAll}><UndoIcon /> تراجع عن الكل</button><button type="button" className="primary" disabled={busy} onClick={save}>{busy ? <Loader2 size={14} className="spin" /> : <Save size={14} />} احفظ التغييرات</button></div>
      </div>}

      {envOpen && <div className="modal" onClick={() => setEnvOpen(false)}><div className="modal-box" onClick={e => e.stopPropagation()}>
        <div className="extra-head"><div><h3><FileText size={16} /> محرّر .env</h3><p>الأسرار ظاهرة كـ •••• — لو سبته زي ما هو بيفضل محفوظ. أي سطر سر بتكتبه صريح بيتحفظ كما هو.</p></div><button type="button" className="secondary" onClick={() => setEnvOpen(false)}>إلغاء</button></div>
        <textarea className="env-editor" dir="ltr" spellCheck={false} value={envText} onChange={e => setEnvText(e.target.value)} />
        <div className="row" style={{ justifyContent: "flex-end", marginTop: 10 }}><span className="muted">{envText.split("\n").length} سطر</span><button type="button" className="primary" disabled={busy} onClick={saveEnv}><Save size={14} /> احفظ الملف</button></div>
      </div></div>}

      {confirm && <div className="modal" onClick={() => setConfirm(null)}><div className="modal-box small" onClick={e => e.stopPropagation()}>
        <h3><TriangleAlert size={18} /> {confirm.title}</h3><p>{confirm.text}</p>
        <div className="row" style={{ justifyContent: "flex-end" }}><button type="button" className="secondary" onClick={() => setConfirm(null)}>إلغاء</button><button type="button" className="stop-button" onClick={() => { const f = confirm.onYes; setConfirm(null); f(); }}>{confirm.yes}</button></div>
      </div></div>}

      {toast && <div className={`toast ${toast.kind}`}>{toast.kind === "ok" ? <CircleCheck size={15} /> : toast.kind === "err" ? <CircleX size={15} /> : <Info size={15} />}{toast.text}</div>}
    </div>
  );
}

function UndoIcon() { return <RotateCcw size={14} />; }
