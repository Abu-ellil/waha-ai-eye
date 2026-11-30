# وحدة الروبوت — WAHA AI EYE

كل شغل `WAHA_ROBOT` اتنقل هنا **من غير ما نلمس تنظيم AI EYE**: الكود في `backend/robot`، والبيانات في `data/robot`، والواجهة في بانل جوه الداشبورد.

## الملفات

| الملف | وظيفته |
|---|---|
| `backend/robot/config.py` | إعدادات الكاميرا/PTZ/المسارات — كلها من `.env` |
| `backend/robot/engine.py` | YuNet + SFace + Tracker + Follower (نفس معايرة WAHA_ROBOT) |
| `backend/robot/service.py` | خدمة الروبوت: بتبدأ/تقف، بتقرأ إطار الكاميرا المشترك، بتنطق، بتسجّل وجه |
| `backend/robot/api.py` | مسارات `/api/robot/*` جوه Core API |
| `backend/robot/waha_*.py` | نفس وحدات WAHA_ROBOT (صوت، LLM، TTS، PTZ، «بر»، ذاكرة) |
| `backend/robot/waha_talk.py` | سماعة الكاميرا عبر RTSP ONVIF backchannel (PCMU/TCP) + مايك الكاميرا (AAC → PyAV) — من غير SDK |
| `backend/robot/camera_talk_test.py` | اختبار الكلام من سماعة الكاميرا: كل طريقة بكلمة، مع تسجيل مايك الكاميرا وقياس dB |
| `backend/robot/models/*.onnx` | YuNet + SFace |
| `backend/docqa/` | فهم الملفات (PDF/Word/صورة/نص) — استخراج + حفظ + سؤال ملتزم بالمصدر، تفاصيلها في [`DOCUMENTS.md`](DOCUMENTS.md) |
| `src/components/RobotPanel.tsx` | بانل «روبوت WAHA» في الواجهة |
| `src/components/DocsPanel.tsx` | صفحة «فهم الملفات»: رفع، قائمة ملفات، وسؤال من الملف |
| `src/components/Pages.tsx` | صفحات الكاميرا/الوجوه/الصوت والإعدادات |

## البيانات

```
data/robot/
  known_faces/<الاسم>/001.npy + 001.jpg
  greetings/                 كاش TTS + لقطات التحية
  snapshots/                 لقطات تحليل الصور
data/documents/files/<id>/   الملفات المرفوعة (فهم الملفات)
```

`WAHA_TTS_CACHE` و`WAHA_SNAPSHOTS` بتتظبطوا تلقائيًا على المسارات دي.

## التشغيل

```bash
# 1) متطلبات Core
pip install -r backend/requirements.txt
# 2) متطلبات الروبوت (إضافية)
pip install -r backend/requirements-robot.txt
# 3) شغّل Core
py -m uvicorn backend.app:app --host 127.0.0.1 --port 8765
# 4) شغّل الواجهة
npm install
npm run dev
```

> **تنبيه البورت:** لو 8765 مشغول (مثلًا Jarvis AR)، شغّل Core على 8766 وافتح الواجهة بـ:
> `VITE_API_BASE=http://127.0.0.1:8766 npm run dev`

## مسارات API

| المسار | الوظيفة |
|---|---|
| `GET /api/robot/status` | الحالة (شغال، أسماء، PTZ، «بر»، آخر رسالة، لوج) |
| `GET /api/robot/config` | أعلام التشغيل والوجوه المسجلة (بدون أسرار) |
| `POST /api/robot/start` | تشغيل: `{ptz, ask_force, talk_force}` |
| `POST /api/robot/stop` | إيقاف |
| `POST /api/robot/speak` | نطق نص: `{text}` |
| `POST /api/robot/register` | تسجيل وجه من الكاميرا: `{name, seconds}` |
| `POST /api/robot/wake` | تشغيل/إطفاء «بر»: `{enabled}` |
| `GET /api/robot/snapshot` | صورة حالية base64 |
| `GET /api/robot/faces` | الوجوه المسجلة + صورة لكل وجه (لصفحة الأشخاص) |
| `DELETE /api/robot/faces/{name}` | مسح وجه وإعادة تحميل الـ gallery |
| `POST /api/robot/analyze` | لقطة الكاميرا → موديل الرؤية → رد صوتي: `{question}` |

### فهم الملفات (`/api/docs/*`)

`POST /api/docs/upload` لرفع PDF/Word/صورة/نص، `GET /api/docs` للقائمة، `POST /api/docs/ask`
للسؤال `{question, doc_id?}`، و`DELETE /api/docs/{id}` للحذف. الرد ملتزم بالمحتوى فقط،
والمصادر المستخدمة بترجع معاه. الشرح الكامل في [`DOCUMENTS.md`](DOCUMENTS.md).

## التوجيه بالصوت (المخرّج الصوتي — `waha_director.py`)

أثناء أي حوار (أو بعد كلمة «بر») الأوامر دي بتتنفّذ فورًا من غير ما تروح للدماغ، والروبوت بيرد بكلمة قصيرة («تمام» / «أمرك»):

| تقول | بيعمل |
|---|---|
| بص يمين / بص شمال / بص فوق / بص تحت (+ شوية / كتير) | حركة PTZ، والتتبع التلقائي يقف `ROBOT_LOOK_HOLD` ثواني (8) عشان ميرجعش للوجه |
| دور عليا / لف حولين / استدير عليا | يلف 360° بالتصوير على دفعات لحد ما يلاقي وجه (`ROBOT_SPIN_STEP_S` + `ROBOT_SPIN_SETTLE_S`، حد أقصى `ROBOT_SPIN_MAX_S`) — لو وصل لحد المحرك بيعكس الاتجاه ويكمّل؛ ومفيش حد بيقول «لفّيت دورة كاملة ومفيش حد قدّام» |
| ارجع لمكانك / رجع زي ما كنت | يرجع لآخر مسار دوران معروف بعكس الاتجاه (`data/robot/ptz_state.json`) — بيقف لو وصل للحد |
| اعرف حدود الكاميرا / اعرف حدودك | **معايرة مرة واحدة**: يجرب يمين وشمال على دفعات، يقارن إزاحة الصورة (phase correlation) عشان يعرف متى المحرك ما تحرّكش، ويحفظ الحدّين. بعد كده «دور عليا» بيعكس عند الحد من غير ما ينتظر يكتشفه كل مرة |
| أي كلام سمعه المايك ومفيش وجه قدّام | يبدأ نفس بحث الـ 360° تلقائيًا (`ROBOT_VOICE_SPIN`) — عشان يلف ناحية المتكلّم من غير ما تقول «بر» |
| وراك / قدامك (+ بص / لف / دور) | لفّة 180° كاملة (`ROBOT_TURN_180_S` ثواني، قابلة للمعايرة من الإعدادات) — كل مرة تلف نص دورة، فالتانية ترجّعك قدام |
| ارجع في النص / بص قدام | لو فيه وجه → التتبع يلمّه للنص؛ لو مفيش → يعكس صافي الحركة اليدوية |
| بصلي / بص عليا / تعالى هنا | يبص على الصاحب (`ROBOT_OWNER`، افتراضيًا محمود) |
| بص على فلان / كلم فلان / كمل مع فلان | تركيز عليه + تحويل الحوار ليه (من غير جملة افتتاح جديدة لو بيرجع له) |
| ارجع / كمل معاه | يرجع للشخص اللي كان بيكلمه قبل كده |
| دا انا / انا محمود / اسمي محمود | يسجّل الوش الأقرب للمايك كصاحب المعمل (لو مش متعرف) |
| دا وحيد / ده اسمه كريم / دا اخويا كريم | بص على الوش المركز عليه → «أسجله باسم X؟» → تسجيل سريع (`ROBOT_FAST_REGISTER` بصمات) → تحية بالاسم → حوار معاه |
| اللي على اليمين دا وحيد / اللي على الشمال اسمه كريم | نفس الكلام على الشخص اللي على الجنب (`ROBOT_SIDE_VIEW=image|user` لأن يمين الصورة = شمال المتكلم) |
| دا انا واللي على اليمين دا وحيد | الاتنين مع بعض: يسجّل نفسه ثم الجار |
| (الضيف) عايز محمود / محمود فين / قول لمحمود يجي | يبص على الصاحب: «يا محمود، وحيد عايزك» → يسمع رده 7 ث → يرجع للضيف: «يا وحيد، محمود بيقول: …» |
| تعرف تعمل ايه / الأوامر | يقول القائمة |

- «يمين/شمال» من كلام المتكلم، وبيتحول لجانب في الصورة حسب `ROBOT_SIDE_VIEW` (افتراضي `image`: يمين الكادر).
- بعد «بر» الروبوت بيرد فورًا بجملة `WAHA_ACK` (افتراضي «أمرك، اتكلم») قبل ما الدماغ يبدأ يفكر.
- من الواجهة: خانة «أمر توجيه» في لوحة الروبوت → `POST /api/robot/direct {text}` (نفس اللي بيتسمع بالصوت).
- اختبارات الفهم: `py backend/robot/test_director.py` — اختبارات التنفيذ بروبوت وهمي: `py backend/robot/test_director_exec.py`.
- الحالة في `/api/robot/status`: `director`، `command` (آخر أمر)، `partner` (مين اللي بيكلمه).

## إعدادات `.env`

`EZVIZ_IP`, `EZVIZ_USER`, `EZVIZ_CODE`, `EZVIZ_SERIAL`, `EZVIZ_STREAM`, `ROBOT_PTZ`, `ROBOT_SOUND_SCAN`, `ROBOT_WAKE`, `ROBOT_SPEAKER`, `ROBOT_LLM`, `ROBOT_FPS`, `ROBOT_OWNER`, `ROBOT_LOOK_STEP`, `ROBOT_LOOK_HOLD`, `ROBOT_LOOK_TILT`, `ROBOT_SIDE_VIEW`, `ROBOT_FAST_REGISTER`, `WAHA_ACK`.

### تتبع لحظي (تقليل التأخير)

الافتراضي كان «مريح»: 12 كشف/ث، سرعة محرك 4، وانتظار بعد الحركة لحد 2.5 ث عشان البث يورّي المكان الجديد. للتبع لحظي اضبط في `.env` (ثم أعد تشغيل Core):

| المتغير | الافتراضي القديم | قيمة لحظية | الأثر |
|---|---|---|---|
| `ROBOT_FPS` | 12 | 24 | قرارات أسرع |
| `CAMERA_BUFFER_SIZE` | (بدون تحديد) | 1 | يمنع تراكم إطارات قديمة في RTSP |
| `TRACK_SMOOTH` | 0.6 | 0.85 | المربع بيتبع الحركة بسرعة |
| `FOLLOW_MIN_HITS` | 3 | 2 | أول حركة بعد كشفين بدل ثلاثة |
| `RECOGNIZE_INTERVAL` | 0.4 | 0.5 | بصمات SFace أقل → كشف أسرع |
| `PTZ_SPEED` | 4 | 10 | سرعة دوران المحرك نفسها (1..10) |
| `PTZ_MIN_MOVE` | 0.30 | 0.50 | نبضة أطول = login أقل ومسافة أكبر |
| `PTZ_MAX_MOVE` | 1.20 | 1.50 | نبضة أطول = مسافة أكبر في كل تصحيح |
| `PTZ_GAIN_X` / `PTZ_GAIN_Y` | 1.75 / 1.60 | 2.2 / 2.0 | تصحيح أكبر للخطأ نفسه |
| `PTZ_DEADBAND` | 0.15 | 0.12 | إيقاف أقرب للمركز |
| `PTZ_SETTLE_MIN` | 1.00 | 0.60 | تصحيح تالي بعد انتظار أقصر |
| `PTZ_SETTLE_MAX` | 2.50 | 1.30 | حد أقصى للانتظار |
| `PTZ_CMD_GAP` | 0.40 | 0.50 | مهلة بعد كل نبضة |
| `PTZ_MIN_CMD_GAP` | — | 0.80 | فاصل أدنى بين أوامر PTZ — الكاميرا ترفض الـ login المتقارب (مع إعادة محاولة تلقائية) |

> لو الروبوت «يبصّ وراك» ويتذبذب، زوّد `PTZ_SETTLE_MIN`/`PTZ_SETTLE_MAX` تدريجيًا (مثال 0.6/1.2) أو زوّد `PTZ_DEADBAND` لـ 0.15 — deps على تأخير بث الكاميرا نفسها. `.env.example` فيه البروفايل جاهز.

- `ROBOT_SPEAKER=pc` افتراضي؛ `camera` يشغّل من سماعة الكاميرا (RTSP backchannel أولًا، ولو الكاميرا مش بتدعمه → HCNetSDK) ويرجع للجهاز لو فشل.
- `ROBOT_SPEAKER` + `camera`: `ROBOT_TALK_BACKEND=rtsp|hcnetsdk` يفرض مسار واحد (افتراضي `auto`). ولو البث فشل، الصوت بيرجع تلقائيًا لسماعة الجهاز.
- `EZVIZ_RTSP_PORT` (افتراضي 554) لو الكاميرا على بورت RTSP مختلف.
- `WAHA_OFFLINE=1` يخلّي TTS Piper بس (للابتوب بدون إنترنت).
- `WAHA_LMS_CLI` يحدد مسار `lms.exe` لو مش في PATH.

## سماعة الكاميرا (اختياري — EZVIZ CS-TY1)

المسار المجرّب على الكاميرا الحقيقية: **RTSP ONVIF backchannel + PCMU/TCP** (بورت 554، بايثون 64-bit عادي، من غير EZVIZ Studio).
مسار HCNetSDK (بورت 8000) محتاج `HCNetSDK.dll` + بايثون 32-bit، وبيشتغل fallback لو الـ RTSP مش متاح.

```bash
# من backend/robot — الكاميرا هتنطق «واحد، واحد، واحد» والمايك بيسجّل عشان نقيس الصوت
python camera_talk_test.py --check        # الوصول للكاميرا بس
python camera_talk_test.py --probe        # التراكات المتاحة (backchannel؟)
python camera_talk_test.py --methods 1    # الطريقة المجرّبة (rtsp-tcp-pcmu)
```

التقرير في `data/robot/talk_test_report.json` وتسجيلات المايك في `data/robot/talk_test/`.
ملاحظة: مايك الكاميرا بيتكتم أثناء التشغيل (AEC) فبيسجّل أول ~200ms بس — القرار على ارتفاع dB مش على Whisper.

## الفرق عن WAHA_ROBOT

- مفيش نافذة OpenCV منفصلة: الروبوت بيقرأ نفس إطار الكاميرا المشترك بتاع AI EYE.
- التحية/التسجيل/التحليل بيسجّلوا أحداث في `events` بتاعة AI EYE.
- باقي الكود (PTZ، الصوت، LLM، «بر»، التحليل) نفسه بالظبط.
