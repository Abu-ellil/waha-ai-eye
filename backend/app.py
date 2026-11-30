from __future__ import annotations
import asyncio
import base64, json, os, re, sqlite3, threading, time, uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit, urlunsplit
import requests
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = Path(os.getenv("WAHA_CONFIG_DIR", str(ROOT))).expanduser()
CONFIG_DIR.mkdir(parents=True, exist_ok=True)
load_dotenv(CONFIG_DIR / ".env")
DATA_DIR = Path(os.getenv("WAHA_DATA_DIR", str(ROOT / "data"))).expanduser()
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "waha.db"

app = FastAPI(title="WAHA AI EYE Core", version="1.0.0")
app.add_middleware(CORSMiddleware, allow_origins=["http://127.0.0.1:5173", "http://localhost:5173", "file://"], allow_credentials=False, allow_methods=["GET", "POST", "PUT", "DELETE"], allow_headers=["Content-Type", "Authorization"])

class CameraPayload(BaseModel):
    rtsp_url: str = Field(min_length=12, max_length=1500)
class MessagePayload(BaseModel):
    message: str = Field(min_length=1, max_length=8000)
    session_id: str | None = None
class VisionPayload(BaseModel):
    prompt: str = Field(default="صف ما يظهر في الصورة بدقة، وميّز بين ما تراه فعلاً وما لا يمكن الجزم به.", max_length=3000)
    image_base64: str = Field(min_length=20)
class EventPayload(BaseModel):
    event_type: str = Field(min_length=1, max_length=80)
    description: str = Field(min_length=1, max_length=4000)
    confidence: float | None = Field(default=None, ge=0, le=1)
    snapshot_path: str | None = None
    source: str = "manual"

# Database

def db():
    con = sqlite3.connect(DB_PATH, timeout=15)
    con.row_factory = sqlite3.Row
    return con

def init_db():
    with db() as con:
        con.executescript('''
        CREATE TABLE IF NOT EXISTS events(id TEXT PRIMARY KEY, created_at TEXT NOT NULL, event_type TEXT NOT NULL, description TEXT NOT NULL, confidence REAL, snapshot_path TEXT, source TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS conversations(id TEXT PRIMARY KEY, created_at TEXT NOT NULL, title TEXT NOT NULL DEFAULT 'محادثة جديدة');
        CREATE TABLE IF NOT EXISTS messages(id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL, created_at TEXT NOT NULL, role TEXT NOT NULL, content TEXT NOT NULL, provider TEXT, FOREIGN KEY(conversation_id) REFERENCES conversations(id));
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_events_created ON events(created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_messages_conversation ON messages(conversation_id, created_at);
        ''')
init_db()

# Camera: one shared capture thread; credentials stay in backend memory only.
_camera_lock = threading.RLock(); _camera_capture = None; _camera_thread = None
_camera_running = False; _camera_frame: bytes | None = None; _camera_error = ""; _camera_stop = threading.Event(); _camera_url = ""

# Robot module (منقول من WAHA_ROBOT) — بيستخدم نفس إطار الكاميرا المشترك
_robot = None
try:
    from backend.robot.api import router as robot_router, configure_robot

    def _robot_event(kind, description, source):
        eid = str(uuid.uuid4()); now = datetime.now(timezone.utc).isoformat()
        with db() as con:
            con.execute('INSERT INTO events VALUES(?,?,?,?,?,?,?)', (eid, now, kind, description, None, None, source or 'robot'))

    _robot = configure_robot(lambda: _camera_frame, _robot_event)
    app.include_router(robot_router)
except Exception as _robot_import_error:   # Core يفضل شغال لو متطلبات الروبوت مش متثبتة
    print('WAHA robot module unavailable:', _robot_import_error)

# فهم الملفات: رفع PDF/Word/صورة/نص + سؤال ملتزم بالمحتوى فقط
_docs_ready = False
try:
    from backend.docqa.api import router as docs_router

    app.include_router(docs_router)
    _docs_ready = True
except Exception as _docs_import_error:
    print('WAHA documents module unavailable:', _docs_import_error)

# صفحة الإعدادات الموحّدة (.env / المزوّدون / النماذج / البيانات / النظام)
from backend.settings_api import router as settings_router, cloud_config  # noqa: E402
app.include_router(settings_router)

def _mask_url(url: str) -> str:
    try:
        p = urlsplit(url)
        if p.username or p.password:
            host = p.hostname or ""; port = f":{p.port}" if p.port else ""
            return urlunsplit((p.scheme, f"***:***@{host}{port}", p.path, p.query, p.fragment))
        return url
    except Exception: return "[redacted]"

def _camera_reader():
    global _camera_running, _camera_frame, _camera_error, _camera_capture
    import cv2
    cap = None
    try:
        while not _camera_stop.is_set():
            with _camera_lock: cap = _camera_capture
            if cap is None: break
            try:
                ok, frame = cap.read()
            except Exception:            # cap اتقفل من /stop أثناء القراءة — خروج نظيف
                break
            if not ok or frame is None:
                _camera_error = "انقطع بث الكاميرا؛ جارٍ انتظار إطار جديد."
                time.sleep(.25); continue
            ok, encoded = cv2.imencode('.jpg', frame, [int(cv2.IMWRITE_JPEG_QUALITY), int(os.getenv('CAMERA_JPEG_QUALITY','82'))])
            if ok:
                with _camera_lock: _camera_frame = encoded.tobytes()
                _camera_error = ""
    finally:
        with _camera_lock:
            _camera_running = False
            if cap is not None and _camera_capture is cap:
                _camera_capture = None
        if cap is not None:
            try: cap.release()
            except Exception: pass

def camera_state():
    with _camera_lock:
        return {"running": _camera_running, "has_frame": _camera_frame is not None, "error": _camera_error}

def _open_capture(url: str):
    import cv2
    # Set FFmpeg transport before VideoCapture; supported by OpenCV FFmpeg builds.
    os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", os.getenv("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp"))
    cap = cv2.VideoCapture(url, cv2.CAP_FFMPEG)
    try:
        cap.set(cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, int(os.getenv('CAMERA_OPEN_TIMEOUT_MS','8000')))
        cap.set(cv2.CAP_PROP_READ_TIMEOUT_MSEC, int(os.getenv('CAMERA_READ_TIMEOUT_MS','5000')))
        # تأخير البث: بدون تقييد المخزن بيتراكم إطارات قديمة جوه FFmpeg (تأخير واضح في التتبع)
        cap.set(cv2.CAP_PROP_BUFFERSIZE, int(os.getenv('CAMERA_BUFFER_SIZE', '1')))
    except Exception: pass
    return cap

@app.get('/api/health')
def health():
    return {"status":"ok","app":"WAHA AI EYE","version":"1.0.0","camera":camera_state(),"ai_provider":os.getenv('AI_PROVIDER','hybrid'),"data_dir":str(DATA_DIR)}

@app.post('/api/camera/test')
def camera_test(payload: CameraPayload):
    if not payload.rtsp_url.lower().startswith('rtsp://'): raise HTTPException(400,'يجب إدخال رابط RTSP صحيح.')
    try: import cv2
    except ImportError: raise HTTPException(503,'OpenCV غير مثبت. ثبّت متطلبات Backend.')
    cap = _open_capture(payload.rtsp_url)
    try:
        ok, frame = cap.read()
        if not ok or frame is None: return {"ok":False,"message":"تعذر استقبال إطار. تحقق من عنوان IP والمنفذ ومسار RTSP ورمز التحقق."}
        h,w = frame.shape[:2]
        return {"ok":True,"message":f"نجح الاتصال: {w}×{h} بكسل."}
    except Exception as exc: return {"ok":False,"message":f"فشل اختبار الاتصال: {str(exc)[:160]}"}
    finally: cap.release()

@app.post('/api/camera/start')
def camera_start(payload: CameraPayload):
    global _camera_capture,_camera_thread,_camera_running,_camera_frame,_camera_error,_camera_url
    if not payload.rtsp_url.lower().startswith('rtsp://'): raise HTTPException(400,'رابط RTSP غير صحيح.')
    if _camera_running: return {"ok":True,"message":"الكاميرا تعمل بالفعل.",**camera_state()}
    try: import cv2
    except ImportError: raise HTTPException(503,'OpenCV غير مثبت.')
    cap = _open_capture(payload.rtsp_url)
    ok, frame = cap.read()
    if not ok or frame is None:
        cap.release(); return {"ok":False,"message":"لم يصل إطار من الكاميرا. تحقق من إعداد RTSP."}
    ok_jpg, enc = cv2.imencode('.jpg',frame)
    if not ok_jpg: cap.release(); return {"ok":False,"message":"تعذر ترميز إطار الكاميرا."}
    with _camera_lock:
        _camera_stop.clear(); _camera_capture=cap; _camera_frame=enc.tobytes(); _camera_error=""; _camera_running=True; _camera_url=payload.rtsp_url
        _camera_thread=threading.Thread(target=_camera_reader,daemon=True,name='waha-camera-reader'); _camera_thread.start()
    return {"ok":True,"message":"تم تشغيل البث المباشر.",**camera_state()}

@app.post('/api/camera/start-configured')
def camera_start_configured():
    """تشغيل البث برابط EZVIZ من إعدادات الروبوت في .env — من غير إظهار الرابط."""
    if _camera_running:
        return {"ok": True, "message": "الكاميرا تعمل بالفعل.", **camera_state()}
    try:
        from backend.robot.config import RTSP_URL
    except Exception:
        raise HTTPException(503, "إعدادات الروبوت غير متاحة.")
    return camera_start(CameraPayload(rtsp_url=RTSP_URL))


@app.post('/api/camera/stop')
def camera_stop():
    global _camera_capture,_camera_running,_camera_frame,_camera_url
    _camera_stop.set()
    with _camera_lock:
        cap=_camera_capture; _camera_capture=None; _camera_running=False; _camera_frame=None; _camera_url=""
    if cap is not None: cap.release()
    return {"ok":True,"message":"تم إيقاف بث الكاميرا."}

@app.get('/api/camera/status')
def camera_status(): return camera_state()

@app.get('/api/camera/snapshot')
def camera_snapshot():
    with _camera_lock: frame=_camera_frame
    if not frame: raise HTTPException(409,'لا يوجد بث نشط لالتقاط صورة.')
    return {"image_base64":base64.b64encode(frame).decode('ascii'),"mime_type":"image/jpeg","captured_at":datetime.now(timezone.utc).isoformat()}

@app.get('/api/camera/stream')
def camera_stream():
    def gen():
        last=None
        while True:
            with _camera_lock: running=_camera_running; frame=_camera_frame
            if not running: break
            if frame is not None and frame is not last:
                last=frame
                yield b'--frame\r\nContent-Type: image/jpeg\r\nContent-Length: '+str(len(frame)).encode()+b'\r\n\r\n'+frame+b'\r\n'
            time.sleep(.035)
    return StreamingResponse(gen(),media_type='multipart/x-mixed-replace; boundary=frame',headers={'Cache-Control':'no-store','X-Accel-Buffering':'no'})

# AI providers
SYSTEM_PROMPT = "أنت WAHA AI EYE، مساعد عربي دقيق. لا تدّع أنك شاهدت الكاميرا إلا إذا أرسلت لك صورة أو نتيجة تحليل فعلية. وضّح درجة عدم اليقين."
def _system_prompt(): return os.getenv('WAHA_SYSTEM_PROMPT', '').strip() or SYSTEM_PROMPT
def _local_chat(messages):
    provider=os.getenv('LOCAL_PROVIDER','lmstudio').lower(); model=os.getenv('LOCAL_MODEL','')
    if provider=='llamacpp':
        base=(os.getenv('LLAMACPP_BASE_URL','') or f'http://127.0.0.1:{os.getenv("LLAMACPP_PORT","8080")}/v1').rstrip('/')
        headers={}; key=os.getenv('LLAMACPP_API_KEY','').strip()
        if key: headers['Authorization']='Bearer '+key
        m=os.getenv('LLAMACPP_MODEL','').strip(); m=Path(m).stem if m else 'local-model'   # --alias = اسم الملف من غير .gguf
        r=requests.post(base+'/chat/completions',headers=headers,json={'model':m,'messages':messages,'temperature':0.4},timeout=120); r.raise_for_status(); return r.json()['choices'][0]['message']['content'],f'llamacpp:{m}'
    if provider=='ollama':
        base=os.getenv('OLLAMA_BASE_URL','http://127.0.0.1:11434').rstrip('/')
        r=requests.post(base+'/api/chat',json={'model':model,'stream':False,'messages':messages},timeout=120); r.raise_for_status(); return r.json()['message']['content'],f'ollama:{model}'
    base=os.getenv('LMSTUDIO_BASE_URL','http://127.0.0.1:1234/v1').rstrip('/')
    headers={}; key=os.getenv('LOCAL_API_KEY','').strip()
    if key: headers['Authorization']='Bearer '+key
    r=requests.post(base+'/chat/completions',headers=headers,json={'model':model or 'local-model','messages':messages,'temperature':0.4},timeout=120); r.raise_for_status(); return r.json()['choices'][0]['message']['content'],f'lmstudio:{model or "active-model"}'
def _cloud_chat(messages):
    cfg=cloud_config()
    if not cfg['key']: raise RuntimeError(f'لم يتم ضبط مفتاح {cfg["label"]}.')
    if not cfg['base']: raise RuntimeError('لم يتم ضبط عنوان المزوّد السحابي.')
    r=requests.post(cfg['base']+'/chat/completions',headers={'Authorization':'Bearer '+cfg['key']},json={'model':cfg['model'],'messages':messages,'temperature':0.4},timeout=120)
    r.raise_for_status(); return r.json()['choices'][0]['message']['content'],f'{cfg["provider"]}:{cfg["model"]}'
def _save_message(session_id, role, content, provider=None):
    now=datetime.now(timezone.utc).isoformat()
    with db() as con:
        con.execute('INSERT OR IGNORE INTO conversations(id,created_at,title) VALUES(?,?,?)',(session_id,now,content[:50] if role=='user' else 'محادثة جديدة'))
        con.execute('INSERT INTO messages(id,conversation_id,created_at,role,content,provider) VALUES(?,?,?,?,?,?)',(str(uuid.uuid4()),session_id,now,role,content,provider))

def _history(session_id):
    with db() as con: rows=con.execute('SELECT role,content FROM messages WHERE conversation_id=? ORDER BY created_at DESC LIMIT 16',(session_id,)).fetchall()
    return [{'role':r['role'],'content':r['content']} for r in reversed(rows)]

@app.post('/api/chat')
def chat(payload: MessagePayload):
    sid=payload.session_id or str(uuid.uuid4()); _save_message(sid,'user',payload.message)
    messages=[{'role':'system','content':_system_prompt()}]+_history(sid)
    mode=os.getenv('AI_PROVIDER','hybrid').lower(); errors=[]
    try:
        if mode in ('hybrid','local','lmstudio','ollama','llamacpp'):
            try: reply,provider=_local_chat(messages)
            except Exception as e:
                errors.append(str(e))
                if mode!='hybrid': raise
                reply,provider=_cloud_chat(messages)
        elif mode=='cloud': reply,provider=_cloud_chat(messages)
        else: raise RuntimeError('AI_PROVIDER يجب أن يكون hybrid أو local أو cloud.')
        _save_message(sid,'assistant',reply,provider)
        return {'reply':reply,'provider':provider,'session_id':sid,'fallback_used':bool(errors)}
    except Exception as exc: raise HTTPException(502,f'تعذر الحصول على رد من مزود AI: {str(exc)[:220]}')

@app.post('/api/vision/analyze')
def vision_analyze(payload: VisionPayload):
    provider=os.getenv('VISION_PROVIDER','lmstudio').lower(); model=os.getenv('VISION_MODEL',os.getenv('LOCAL_MODEL',''))
    base=os.getenv('VISION_BASE_URL',os.getenv('LMSTUDIO_BASE_URL','http://127.0.0.1:1234/v1')).rstrip('/')
    key=os.getenv('VISION_API_KEY',os.getenv('LOCAL_API_KEY','')).strip()
    try:
        raw=base64.b64decode(payload.image_base64,validate=True)
        if len(raw)>12*1024*1024: raise ValueError('حجم الصورة أكبر من 12MB.')
        mime='image/jpeg'; data=f'data:{mime};base64,{base64.b64encode(raw).decode()}'
        headers={'Authorization':'Bearer '+key} if key else {}
        body={'model':model or 'vision-model','messages':[{'role':'user','content':[{'type':'text','text':payload.prompt},{'type':'image_url','image_url':{'url':data}}]}],'temperature':0.2}
        r=requests.post(base+'/chat/completions',headers=headers,json=body,timeout=150); r.raise_for_status()
        return {'analysis':r.json()['choices'][0]['message']['content'],'provider':provider,'model':model}
    except Exception as exc: raise HTTPException(502,f'تعذر تحليل الصورة. تأكد أن النموذج يدعم Vision: {str(exc)[:200]}')

# Hermes API bridge: address and token are configured locally, never returned to renderer.
def _hermes_base(): return os.getenv('HERMES_BASE_URL','http://127.0.0.1:8642').rstrip('/')
def _hermes_headers():
    token=os.getenv('HERMES_API_KEY','').strip(); return {'Authorization':'Bearer '+token} if token else {}
@app.get('/api/hermes/status')
def hermes_status():
    base=_hermes_base(); result={'configured':os.getenv('HERMES_ENABLED','true').lower()=='true','base_url':base,'reachable':False,'api_server':False,'capabilities':None,'message':'لم يتم التحقق بعد.'}
    try:
        h=requests.get(base+'/health',headers=_hermes_headers(),timeout=3)
        if h.ok: result['reachable']=True; result['message']='Hermes API Server يستجيب.'
        else: result['message']=f'Hermes رد بحالة HTTP {h.status_code}.'
    except Exception as exc: result['message']=f'تعذر الوصول إلى Hermes: {str(exc)[:140]}'
    try:
        c=requests.get(base+'/v1/capabilities',headers=_hermes_headers(),timeout=3)
        if c.ok: result['capabilities']=c.json(); result['api_server']=True
    except Exception: pass
    return result
@app.post('/api/hermes/chat')
def hermes_chat(payload: MessagePayload):
    base=_hermes_base(); sid=payload.session_id or 'waha-'+str(uuid.uuid4())
    body={'model':os.getenv('HERMES_MODEL','hermes-agent'),'messages':[{'role':'user','content':payload.message}], 'stream':False}
    try:
        r=requests.post(base+'/v1/chat/completions',headers=_hermes_headers(),json=body,timeout=180); r.raise_for_status()
        data=r.json(); reply=data.get('choices',[{}])[0].get('message',{}).get('content','')
        if isinstance(reply,list): reply='\n'.join(x.get('text','') for x in reply if isinstance(x,dict))
        if not reply: raise ValueError('Hermes أعاد ردًا فارغًا.')
        return {'reply':reply,'provider':'hermes-agent','session_id':sid}
    except Exception as exc: raise HTTPException(502,f'فشل الاتصال بـ Hermes API: {str(exc)[:220]}')

# Events
@app.post('/api/events')
def create_event(payload: EventPayload):
    eid=str(uuid.uuid4()); now=datetime.now(timezone.utc).isoformat()
    with db() as con: con.execute('INSERT INTO events VALUES(?,?,?,?,?,?,?)',(eid,now,payload.event_type,payload.description,payload.confidence,payload.snapshot_path,payload.source))
    return {'ok':True,'id':eid,'created_at':now}
@app.get('/api/events')
def list_events(limit:int=50, event_type:str|None=None):
    limit=max(1,min(limit,250)); sql='SELECT * FROM events'; args=[]
    if event_type: sql+=' WHERE event_type=?'; args.append(event_type)
    sql+=' ORDER BY created_at DESC LIMIT ?'; args.append(limit)
    with db() as con: rows=con.execute(sql,args).fetchall()
    return {'items':[dict(r) for r in rows]}
@app.delete('/api/events/{event_id}')
def delete_event(event_id:str):
    with db() as con: cur=con.execute('DELETE FROM events WHERE id=?',(event_id,))
    if not cur.rowcount: raise HTTPException(404,'الحدث غير موجود.')
    return {'ok':True}
@app.get('/api/conversations/{session_id}')
def get_conversation(session_id:str):
    with db() as con: rows=con.execute('SELECT role,content,provider,created_at FROM messages WHERE conversation_id=? ORDER BY created_at',(session_id,)).fetchall()
    return {'session_id':session_id,'messages':[dict(r) for r in rows]}
@app.get('/api/config')
def config():
    cfg=cloud_config()
    eleven=(os.getenv('ELEVENLABS_KEY','') or os.getenv('ELEVENLABS_API_KEY','')).strip()
    return {'ai_provider':os.getenv('AI_PROVIDER','hybrid'),'local_provider':os.getenv('LOCAL_PROVIDER','lmstudio'),'local_model':os.getenv('LOCAL_MODEL',''),
            'vision_provider':os.getenv('VISION_PROVIDER','lmstudio'),'vision_model':os.getenv('VISION_MODEL',''),'voice_enabled':False,
            'hermes_enabled':os.getenv('HERMES_ENABLED','true').lower()=='true','robot_enabled':_robot is not None,
            'documents_enabled':_docs_ready,
            'cloud_provider':cfg['provider'],'cloud_model':cfg['model'],'cloud_ready':bool(cfg['key'] and cfg['base']),
            'elevenlabs_ready':bool(eleven),'voice_provider':os.getenv('WAHA_TTS_PROVIDER','auto')}

@app.on_event('startup')
def startup():
    # Windows Proactor: المتصفح يغلق بث MJPEG فجأة → shutdown() على سocket مقفول.
    # مش خطأ حقيقي، لكنه يعمل Traceback في اللوج وينبه بلا داعي.
    loop = asyncio.get_running_loop()
    default_handler = loop.get_exception_handler()
    def handler(loop, context):
        exc = context.get("exception")
        if isinstance(exc, ConnectionResetError):
            return
        if default_handler:
            default_handler(loop, context)
        else:
            loop.default_exception_handler(context)
    loop.set_exception_handler(handler)


@app.on_event('shutdown')
def shutdown():
    global _camera_capture,_camera_running,_camera_frame
    if _robot is not None:
        try: _robot.stop()
        except Exception: pass
    _camera_stop.set()
    with _camera_lock: cap=_camera_capture; _camera_capture=None; _camera_running=False; _camera_frame=None
    if cap is not None: cap.release()
