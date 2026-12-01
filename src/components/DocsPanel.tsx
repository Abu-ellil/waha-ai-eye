import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import { FileText, FileUp, MessageSquareText, ShieldCheck, Trash2 } from "lucide-react";

const API = import.meta.env.VITE_API_BASE || "http://127.0.0.1:8765";

type Qa = { id: string; question: string; answer: string; created_at: string };
type Doc = {
  id: string; filename: string; title: string; kind: string; size_mb: number;
  pages: number; chunks: number; chars: number; preview: string;
  created_at: string; warnings: string[]; history?: Qa[];
};
type Source = { doc_id: string; label: string; score: number; snippet: string };
type Turn = { role: "user" | "assistant"; content: string; sources?: Source[] };
type AskResult = { answer: string; sources: Source[]; found: boolean; grounded: boolean; provider: string };
type DocsStatus = { models?: string[]; text_model?: string; model_locked?: boolean };

const KIND_LABEL: Record<string, string> = {
  pdf: "PDF", docx: "Word", image: "صورة", text: "نص",
};

export default function DocsPanel() {
  const uid = useId();
  const titleId = `${uid}-title`, fileId = `${uid}-file`, questionId = `${uid}-question`;
  const fileRef = useRef<HTMLInputElement>(null);
  const questionRef = useRef<HTMLTextAreaElement>(null);

  const [docs, setDocs] = useState<Doc[]>([]);
  const [selected, setSelected] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [title, setTitle] = useState("");
  const [question, setQuestion] = useState("");
  const [turns, setTurns] = useState<Turn[]>([]);
  const [uploading, setUploading] = useState(false);
  const [asking, setAsking] = useState(false);
  const [fileError, setFileError] = useState("");
  const [questionError, setQuestionError] = useState("");
  const [notice, setNotice] = useState("");
  const [openText, setOpenText] = useState<Doc | null>(null);
  const [models, setModels] = useState<string[]>([]);
  const [model, setModel] = useState("");
  const [modelNote, setModelNote] = useState("");

  async function refresh() {
    try {
      const r = await fetch(`${API}/api/docs`);
      if (r.ok) setDocs((await r.json()).items || []);
    } catch { /* Core offline */ }
  }

  async function loadStatus() {
    try {
      const r = await fetch(`${API}/api/docs/status`);
      if (!r.ok) return;
      const s = (await r.json()) as DocsStatus;
      setModels(s.models || []);
      setModel(s.model_locked ? s.text_model || "" : "");
    } catch { /* Core offline */ }
  }

  useEffect(() => { refresh(); loadStatus(); }, []);

  async function pickModel(value: string) {
    setModel(value);
    setModelNote("");
    try {
      const r = await fetch(`${API}/api/docs/model`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ model: value }),
      });
      const data = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(data.detail || "تعذر حفظ الموديل.");
      setModels(data.models || models);
      setModelNote(value ? `اتثبّت: ${value} — بيشتغل فورًا` : "رجع الوضع التلقائي.");
    } catch (err) {
      setModelNote(err instanceof Error ? err.message : "تعذر الاتصال بـ Core.");
    }
  }
  useEffect(() => {
    if (!selected && docs.length) setSelected(docs[0].id);
  }, [docs, selected]);

  async function upload(e: FormEvent) {
    e.preventDefault();
    if (!file) {
      setFileError("اختر ملفًا أولًا (PDF، Word، صورة، أو نص).");
      fileRef.current?.focus();
      return;
    }
    setFileError(""); setNotice(""); setUploading(true);
    const body = new FormData();
    body.append("file", file);
    if (title.trim()) body.append("title", title.trim());
    try {
      const r = await fetch(`${API}/api/docs/upload`, { method: "POST", body });
      const data = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(data.detail || "فشل رفع الملف.");
      setNotice(`اتحفظ «${data.document.filename}» — ${data.document.chunks} مقطع جاهز للسؤال.`);
      setFile(null); setTitle("");
      if (fileRef.current) fileRef.current.value = "";
      await refresh();
      setSelected(data.document.id);
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "تعذر الاتصال بـ Core.");
    } finally { setUploading(false); }
  }

  async function ask(e: FormEvent) {
    e.preventDefault();
    const value = question.trim();
    if (!value) {
      setQuestionError("اكتب سؤالك عن الملف أولًا.");
      questionRef.current?.focus();
      return;
    }
    setQuestionError(""); setAsking(true);
    setTurns(t => [...t, { role: "user", content: value }]);
    setQuestion("");
    try {
      const r = await fetch(`${API}/api/docs/ask`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ question: value, doc_id: selected || null }),
      });
      const data = await r.json().catch(() => ({})) as AskResult & { detail?: string };
      setTurns(t => [...t, r.ok ? {
        role: "assistant",
        content: data.answer || "لم يصل رد من النموذج.",
        sources: data.sources || [],
      } : { role: "assistant", content: data.detail || "تعذّر الحصول على رد." }]);
    } catch {
      setTurns(t => [...t, { role: "assistant", content: "تعذر الاتصال بـ Core." }]);
    } finally { setAsking(false); }
  }

  async function remove(id: string) {
    try {
      const r = await fetch(`${API}/api/docs/${id}`, { method: "DELETE" });
      if (r.ok) {
        setNotice("اتمسح الملف.");
        if (selected === id) setSelected("");
        if (openText?.id === id) setOpenText(null);
        await refresh();
      }
    } catch { setNotice("تعذر حذف الملف."); }
  }

  async function showText(doc: Doc) {
    try {
      const r = await fetch(`${API}/api/docs/${doc.id}/text`);
      if (!r.ok) return;
      const data = await r.json();
      setOpenText({ ...doc, preview: data.text || "" });
    } catch { setNotice("تعذر قراءة النص المستخرج."); }
  }

  return (
    <div className="docs-grid">
      <section className="panel docs-upload">
        <div className="panel-head">
          <div><h3><FileUp size={18} /> ارفع ملف واسأل عنه</h3>
            <p>الملف يتحفظ محليًا — والرد يلتزم بمحتواه فقط</p></div>
          <span className="tag"><ShieldCheck size={13} /> grounded</span>
        </div>

        <form onSubmit={upload} noValidate aria-labelledby={`${uid}-upload-heading`}>
          <h4 id={`${uid}-upload-heading`} className="visually-hidden">رفع ملف للتحليل</h4>
          <label htmlFor={titleId}>عنوان الملف (اختياري)</label>
          <input id={titleId} name="title" value={title} onChange={e => setTitle(e.target.value)}
                 placeholder="مثال: تقرير المبيعات" maxLength={200} />
          <label htmlFor={fileId}>الملف <span aria-hidden="true">*</span></label>
          <input ref={fileRef} id={fileId} name="file" type="file" className="doc-file"
                 accept=".pdf,.docx,.txt,.md,.csv,.json,.xml,.log,.png,.jpg,.jpeg,.webp,.bmp,.gif,.tif,.tiff"
                 aria-invalid={!!fileError} aria-describedby={fileError ? `${uid}-file-error` : undefined}
                 onChange={e => { setFile(e.target.files?.[0] || null); setFileError(""); }} />
          {fileError && <div id={`${uid}-file-error`} className="doc-error" role="alert">{fileError}</div>}
          <div className="hint">الصيغ المدعومة: PDF · Word (.docx) · صور · نصوص. الملفات الأكبر من 25MB مرفوضة.</div>
          <button className="primary" type="submit" disabled={uploading}>
            {uploading ? <><progress className="doc-spinner" aria-label="جاري قراءة الملف" /> جاري القراءة...</> : <>رفع وتحليل</>}
          </button>
        </form>

        <div className="doc-status" role="status" aria-live="polite">{notice}</div>

        <label htmlFor={`${uid}-model`}>موديل الفهم (النص) — اختيارك إنت</label>
        <select id={`${uid}-model`} value={model} onChange={e => pickModel(e.target.value)}>
          <option value="">تلقائي — التطبيق يختار من المحمّل</option>
          {models.map(m => <option key={m} value={m}>{m}</option>)}
        </select>
        <div className="hint">اختيارك بيتكتب في ‎.env‎ (DOCS_MODEL) وبيشتغل فورًا على الأسئلة والشرح والاختبار — من غير إعادة تشغيل. {modelNote}</div>

        <div className="section-head compact"><span className="section-bar"/><h2>ملفاتي</h2><p>{docs.length} ملف محفوظ</p></div>
        <ul className="doc-list">
          {docs.length === 0 && <li className="doc-empty">ما فيش ملفات لسه. ارفع أول ملف من فوق.</li>}
          {docs.map(d => (
            <li key={d.id} className={selected === d.id ? "active" : ""}>
              <button type="button" className="doc-pick" onClick={() => setSelected(d.id)}
                      aria-pressed={selected === d.id}>
                <FileText size={15} />
                <span><b>{d.title || d.filename}</b>
                  <small>{KIND_LABEL[d.kind] || d.kind} · {d.chunks} مقطع · {d.size_mb}MB · {d.pages ? `${d.pages} صفحة` : "—"}</small></span>
              </button>
              <button type="button" className="doc-icon" title="النص المستخرج" aria-label={`عرض النص المستخرج من ${d.filename}`}
                      onClick={() => showText(d)}>نص</button>
              <button type="button" className="doc-icon danger" title="حذف" aria-label={`حذف ${d.filename}`}
                      onClick={() => remove(d.id)}><Trash2 size={14} /></button>
            </li>
          ))}
        </ul>
      </section>

      <section className="panel docs-chat">
        <div className="panel-head">
          <div><h3><MessageSquareText size={18} /> اسأل من الملف</h3>
            <p>مفيش إجابات من خارج الملف — لو مش موجود هيقولك كده</p></div>
          <span className={`tag ${selected ? "" : "muted"}`}>{selected ? "ملف محدد" : "كل الملفات"}</span>
        </div>

        <label htmlFor={`${uid}-doc`}>الملف المطلوب</label>
        <select id={`${uid}-doc`} value={selected} onChange={e => setSelected(e.target.value)}>
          <option value="">كل الملفات مع بعض</option>
          {docs.map(d => <option key={d.id} value={d.id}>{d.title || d.filename}</option>)}
        </select>

        <div className="messages doc-messages">
          {turns.length === 0 && <div className="doc-empty">اسأل مثلًا: «إيه الموعد المذكور في الصفحة 2؟» أو «لخصلي الملف».</div>}
          {turns.map((t, i) => (
            <div className={`bubble ${t.role}`} key={i}>
              <div className="bubble-label">{t.role === "assistant" ? "من الملف" : "أنت"}</div>
              <div className="doc-answer">{t.content}</div>
              {!!t.sources?.length && (
                <ul className="doc-sources">
                  {t.sources.slice(0, 3).map((s, j) => <li key={j}>{s.label} — «{s.snippet}»</li>)}
                </ul>
              )}
            </div>
          ))}
        </div>

        <form onSubmit={ask} noValidate aria-labelledby={`${uid}-ask-heading`}>
          <h4 id={`${uid}-ask-heading`} className="visually-hidden">سؤال عن الملف</h4>
          <label htmlFor={questionId}>سؤالك</label>
          <textarea id={questionId} ref={questionRef} name="question" rows={3} maxLength={4000}
                    value={question} onChange={e => { setQuestion(e.target.value); setQuestionError(""); }}
                    aria-invalid={!!questionError}
                    aria-describedby={questionError ? `${uid}-question-error` : undefined}
                    placeholder="اكتب سؤالك هنا..." />
          {questionError && <div id={`${uid}-question-error`} className="doc-error" role="alert">{questionError}</div>}
          <button className="primary" type="submit" disabled={asking}>
            {asking ? <><progress className="doc-spinner" aria-label="جاري البحث في الملف" /> جاري البحث...</> : "اسأل"}
          </button>
        </form>
      </section>

      {openText && (
        <div className="doc-modal" role="dialog" aria-modal="true" aria-label={`النص المستخرج من ${openText.filename}`}>
          <div className="doc-modal-card">
            <div className="panel-head"><div><h3><FileText size={18} /> النص المستخرج</h3><p>{openText.filename}</p></div>
              <button type="button" className="secondary" onClick={() => setOpenText(null)}>إغلاق</button></div>
            <pre className="doc-raw">{openText.preview.slice(0, 200000) || "ما فيش نص مستخرج."}</pre>
          </div>
        </div>
      )}
    </div>
  );
}
