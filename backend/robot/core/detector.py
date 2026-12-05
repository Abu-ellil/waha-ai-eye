"""وحدة الكشف والتعرف على الوجوه — YuNet + SFace (ONNX) مع تحسين الضوء الخافت.
مستقلة تماماً عن منطق التتبع والتحكم في المحركات."""
from __future__ import annotations

import threading
from pathlib import Path
from typing import Optional

import cv2
import numpy as np

from . import constants as K

# config يُستورد فقط عند الحاجة لتجنب الاستيراد الدائري
def _get_config():
    try:
        from .. import config as C
    except ImportError:
        import sys
        from pathlib import Path
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
        import config as C
    return C


def boost_low_light(frame: np.ndarray) -> np.ndarray:
    """يرفع سطوع الإطارات الغامقة جداً (كاميرات USB رخيصة / ضوء ضعيف)
    عبر Gain تلقائي + Gamma 0.8 باستخدام LUT مخزّن للأداء."""
    gray = cv2.cvtColor(cv2.resize(frame, (160, 90), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
    if float(gray.mean()) >= K.LOW_LIGHT_MEAN_DEFAULT:
        return frame
    p995 = float(np.percentile(gray, 99.5)) + 1e-6
    gain = min(6.0, max(1.2, 240.0 / p995))
    key = round(gain, 2)
    if not hasattr(boost_low_light, "_LUT_CACHE"):
        boost_low_light._LUT_CACHE = {}
    if key not in boost_low_light._LUT_CACHE:
        xs = np.arange(256, dtype=np.float32) / 255.0
        boost_low_light._LUT_CACHE[key] = (255.0 * np.clip(xs * gain, 0.0, 1.0) ** 0.8).astype(np.uint8)
    return cv2.LUT(frame, boost_low_light._LUT_CACHE[key])


class FaceEngine:
    """محرك الكشف (YuNet) والتعرف (SFace) + معرض الوجوه المعروفة."""

    def __init__(
        self,
        detect_model: Optional[Path] = None,
        recog_model: Optional[Path] = None,
        detect_width: int = K.DETECT_WIDTH_DEFAULT,
        detect_score: float = K.DETECT_SCORE_DEFAULT,
        match_threshold: float = K.MATCH_THRESHOLD_DEFAULT,
        recognize_interval: float = K.RECOGNIZE_INTERVAL_DEFAULT,
        vote_window: int = K.VOTE_WINDOW_DEFAULT,
    ):
        self.detect_width = detect_width
        self.detect_score = detect_score
        self.match_threshold = match_threshold
        self.recognize_interval = recognize_interval
        self.vote_window = vote_window

        C = _get_config()
        det_path = str(detect_model or C.DETECT_MODEL)
        rec_path = str(recog_model or C.RECOG_MODEL)

        self.det = cv2.FaceDetectorYN.create(det_path, "", (detect_width, detect_width // 2), detect_score, 0.3, 5000)
        self.rec = cv2.FaceRecognizerSF.create(rec_path, "")
        self._dnn_lock = threading.Lock()

        # المعرض: الاسم → متوسط البصمة (128,) موحّدة الطول
        self.gallery: dict[str, np.ndarray] = {}
        self.counts: dict[str, int] = {}

    # ---------- كشف ----------
    def detect(self, frame: np.ndarray) -> Optional[np.ndarray]:
        """يرجع صفوف YuNet في إحداثيات الصورة الأصلية:
        [x, y, w, h, x1, y1, x2, y2, x3, y3, x4, y4, x5, y5, score]"""
        h, w = frame.shape[:2]
        s = self.detect_width / w
        small = cv2.resize(frame, (self.detect_width, int(round(h * s))), interpolation=cv2.INTER_AREA)
        with self._dnn_lock:
            self.det.setInputSize((small.shape[1], small.shape[0]))
            _, faces = self.det.detect(small)
        if faces is None:
            return None
        faces = faces.copy()
        faces[:, :14] /= s  # إعادة المربعات والعلامات للإحداثيات الأصلية
        return faces

    # ---------- بصمة ----------
    def embedding(self, frame: np.ndarray, face_row: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """يرجع (بصمة SFace 128-d، وجه مصوّب 112x112)"""
        with self._dnn_lock:
            aligned = self.rec.alignCrop(frame, face_row)
            embedding = self.rec.feature(aligned).flatten().astype(np.float32)
        return embedding, aligned

    # ---------- معرض الوجوه ----------
    def load_gallery(self, faces_dir: Optional[Path] = None) -> int:
        """يحمل كل بصمات .npy من مجلدات الأشخاص ويحسب متوسط كل شخص."""
        gallery = {}
        counts = {}
        C = _get_config()
        base = faces_dir or C.FACES_DIR
        for person in sorted(p for p in base.iterdir() if p.is_dir()):
            embs = []
            for f in person.glob("*.npy"):
                e = np.load(f)
                if e is not None and e.size == 128:
                    embs.append(e)
            if embs:
                c = np.mean(embs, axis=0)
                c /= np.linalg.norm(c) + 1e-9
                gallery[person.name] = c
                counts[person.name] = len(embs)
        self.gallery = gallery
        self.counts = counts
        return len(self.gallery)

    def identify(self, emb: np.ndarray) -> tuple[Optional[str], float]:
        """يرجع (الاسم أو None، أعلى تشابه كوساين)."""
        if not self.gallery:
            return None, 0.0
        emb = emb / (np.linalg.norm(emb) + 1e-9)
        best_name, best_sim = None, -1.0
        for name, centroid in self.gallery.items():
            sim = float(emb @ centroid)
            if sim > best_sim:
                best_sim, best_name = sim, name
        return (best_name if best_sim >= self.match_threshold else None), best_sim