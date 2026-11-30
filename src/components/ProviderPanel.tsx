import { useCallback, useEffect, useState } from "react";
import { Check, Cloud, KeyRound, Mic2, Zap } from "lucide-react";

const API = import.meta.env.VITE_API_BASE || "http://127.0.0.1:8765";

type Field = { key: string; value: string; has_value?: boolean; masked?: string };
type SettingsResp = { sections: { id: string; fields: Field[] }[] };

const PRESETS = [
  { id: "gemini", label: "Google Gemini", base: "https://generativelanguage.googleapis.com/v1beta/openai", model: "gemini-2.5-flash" },
  { id: "openai", label: "OpenAI", base: "https://api.openai.com/v1", model: "gpt-4o-mini" },
  { id: "groq", label: "Groq", base: "https://api.groq.com/openai/v1", model: "llama-3.3-70b-versatile" },
  { id: "openrouter", label: "OpenRouter", base: "https://openrouter.ai/api/v1", model: "google/gemini-2.0-flash-001" },
  { id: "deepseek", label: "DeepSeek", base: "https://api.deepseek.com/v1", model: "deepseek-chat" },
  { id: "mistral", label: "Mistral", base: "https://api.mistral.ai/v1", model: "mistral-small-latest" },
];

const MODES = [["local", "محلي"], ["hybrid", "هجين"], ["cloud", "سحابي"]] as const;
const VOICES = [["auto", "تلقائي (سحابي ← محلي)"], ["elevenlabs", "ElevenLabs"], ["edge", "Microsoft Edge"], ["piper", "Piper (محلي)"]] as const;

export default function ProviderPanel() {
  const [mode, setMode] = useState("hybrid");
  const [provider, setProvider] = useState("custom");
  const [model, setModel] = useState("");
  const [voice, setVoice] = useState("auto");
  const [geminiKey, setGeminiKey] = useState("");
  const [elevenKey, setElevenKey] = useState("");
  const [hasGemini, setHasGemini] = useState(false);
  const [hasEleven, setHasEleven] = useState(false);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState("");

  const load = useCallback(async () => {
    try {
      const r = await fetch(`${API}/api/settings`);
      if (!r.ok) return;
      const d: SettingsResp = await r.json();
      const fields = d.sections.flatMap(s => s.fields);
      const get = (key: string) => fields.find(f => f.key === key);
      setMode(get("AI_PROVIDER")?.value || "hybrid");
      setProvider(get("CLOUD_PROVIDER")?.value || "custom");
      setModel(get("CLOUD_MODEL")?.value || "");
      setVoice(get("WAHA_TTS_PROVIDER")?.value || "auto");
      setHasGemini(!!get("GEMINI_API_KEY")?.has_value || !!get("CLOUD_API_KEY")?.has_value);
      setHasEleven(!!get("ELEVENLABS_KEY")?.has_value || !!get("ELEVENLABS_API_KEY")?.has_value);
    } catch { /* Core offline */ }
  }, []);
  useEffect(() => { load(); }, [load]);

  async function save(values: Record<string, string>, note: string, clearInputs = false) {
    setBusy(true); setMsg("");
    try {
      const r = await fetch(`${API}/api/settings`, {
        method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ values }),
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(d.detail || "فشل الحفظ");
      setMsg(note + (d.restart && d.restart !== "none" ? " — محتاج إعادة تشغيل Core" : ""));
      if (clearInputs) { setGeminiKey(""); setElevenKey(""); }
      await load();
    } catch (e) { setMsg((e as Error).message); }
    finally { setBusy(false); }
  }

  async function test(target: string) {
    setBusy(true); setMsg("");
    try {
      const r = await fetch(`${API}/api/settings/test`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ target }),
      });
      const d = await r.json();
      setMsg(d.message || "تم");
    } catch { setMsg("تعذر الاتصال بـ Core."); }
    finally { setBusy(false); }
  }

  function choosePreset(id: string) {
    setProvider(id);
    const p = PRESETS.find(x => x.id === id);
    if (!p) return;
    setModel(p.model);
    void save({ CLOUD_PROVIDER: id, CLOUD_BASE_URL: p.base, CLOUD_MODEL: p.model, AI_PROVIDER: "cloud" }, `السحابة دلوقتي عبر ${p.label}`);
  }

  function saveKeys() {
    const values: Record<string, string> = {};
    if (geminiKey.trim()) values.GEMINI_API_KEY = geminiKey.trim();
    if (elevenKey.trim()) values.ELEVENLABS_KEY = elevenKey.trim();
    if (Object.keys(values).length) void save(values, "اتحفظت المفاتيح", true);
  }

  return (
    <section className="panel provider-panel">
      <div className="panel-head"><div><h3><Cloud size={18}/> المزوّد والمفاتيح</h3><p>محلي أو سحابي — المفاتيح بتتخزن في .env على جهازك</p></div><span className="tag"><span className="dot green"/> LOCAL-FIRST</span></div>
      <div className="provider-grid">
        <div className="provider-col">
          <div className="provider-block">
            <label className="block-label">وضع المحادثة</label>
            <div className="segmented">
              {MODES.map(([id, label]) => (
                <button type="button" key={id} className={mode === id ? "on" : ""} aria-pressed={mode === id} disabled={busy}
                  onClick={() => { setMode(id); void save({ AI_PROVIDER: id }, `الوضع: ${label}`); }}>{label}</button>
              ))}
            </div>
            <div className="hint">هجين = المحلي أولًا، ولو فشل يروح للسحابة تلقائيًا.</div>
          </div>
          <div className="provider-block">
            <label className="block-label">مزوّد السحابة</label>
            <div className="row">
              <select value={provider} disabled={busy} onChange={e => choosePreset(e.target.value)}>
                <option value="custom">مخصص (رابط يدوي)</option>
                {PRESETS.map(p => <option value={p.id} key={p.id}>{p.label}</option>)}
              </select>
              <button type="button" className="mini ghost" disabled={busy} onClick={() => void test(provider === "gemini" ? "gemini" : "cloud")}><Zap size={13}/> اختبر</button>
            </div>
            <div className="row" style={{ marginTop: 8 }}>
              <input dir="ltr" value={model} onChange={e => setModel(e.target.value)} placeholder="النموذج (مثال: gemini-2.5-flash)" />
              <button type="button" className="mini" disabled={busy || !model.trim()} onClick={() => void save({ CLOUD_MODEL: model.trim() }, "اتحفظ النموذج")}>حفظ</button>
            </div>
          </div>
        </div>

        <div className="provider-col">
          <div className="provider-block">
            <label className="block-label"><KeyRound size={13}/> مفاتيح API</label>
            <div className="key-row"><span>Gemini {hasGemini && <Check size={12} className="ok"/>}</span><input type="password" dir="ltr" aria-label="مفتاح Gemini" value={geminiKey} onChange={e => setGeminiKey(e.target.value)} placeholder={hasGemini ? "محفوظ — اكتب الجديد للتغيير" : "AIza..."} /></div>
            <div className="key-row"><span>ElevenLabs {hasEleven && <Check size={12} className="ok"/>}</span><input type="password" dir="ltr" aria-label="مفتاح ElevenLabs" value={elevenKey} onChange={e => setElevenKey(e.target.value)} placeholder={hasEleven ? "محفوظ — اكتب الجديد للتغيير" : "sk_..."} /></div>
            <button type="button" className="primary" disabled={busy || (!geminiKey.trim() && !elevenKey.trim())} onClick={saveKeys}>حفظ المفاتيح</button>
          </div>
          <div className="provider-block">
            <label className="block-label"><Mic2 size={13}/> محرك النطق</label>
            <div className="row"><select value={voice} disabled={busy} onChange={e => { setVoice(e.target.value); void save({ WAHA_TTS_PROVIDER: e.target.value }, "اتحفظ محرك النطق"); }}>
              {VOICES.map(([id, label]) => <option value={id} key={id}>{label}</option>)}
            </select><button type="button" className="mini ghost" disabled={busy} onClick={() => void test("elevenlabs")}><Zap size={13}/> اختبر الصوت</button></div>
          </div>
          {msg && <div className="status-line">{msg}</div>}
        </div>
      </div>
    </section>
  );
}
