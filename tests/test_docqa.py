"""اختبارات فهم الملفات: فلتر الالتزام، الأجزاء، وضع المدرّس، ورابط نوايا الروبوت.

شغّلها:  .venv\\Scripts\\python.exe -m unittest tests.test_docqa -v
كلها من غير مزوّد ذكاء (النموذج متماثل) وبدون ملفات حقيقية — قاعدة بيانات مؤقتة.
"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from backend.docqa import config as C
from backend.docqa import service as S
from backend.docqa import tutor as T
from backend.docqa import verify as V
from backend.robot import waha_docs as D


def _chapter(title: str, core: str, filler: str, n: int = 14) -> str:
    """فصل طويل كفاية إن المقسّم يخلّيه جزء مستقل."""
    return title + "\n" + core + "\n" + " ".join(f"{filler} المحور رقم {i} من الفصل بيشرح الفكرة بتفصيل أكثر لكل طالب." for i in range(1, n)) + "\n"


TEXT = ("منهج الرياضيات للصف الأول الثانوي\n"
        + _chapter("الفصل الأول: الأعداد الحقيقية",
                   "الأعداد الحقيقية تشمل الأعداد النسبية وغير النسبية. الجذر التربيعي للعدد 2 عدد غير نسبي، ولا يمكن كتابته في صورة كسر.",
                   "الأعداد النسبية")
        + _chapter("الفصل الثاني: المعادلات",
                   "المعادلة الخطية درجتها الأولى، ولها حل واحد. المعادلة التربيعية لها حلان على الأكثر، وتُحل بالتحليل أو بالقانون العام.",
                   "المعادلات")
        + _chapter("الفصل الثالث: الهندسة",
                   "مساحة الدائرة تساوي π نق² حيث نق هو نصف القطر، ومحيطها يساوي 2 π نق.",
                   "الهندسة"))


class _TempDocs(unittest.TestCase):
    """قاعدة بيانات ومجلد ملفات مؤقتين + ملف منهج صغير."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="waha-docqa-")
        root = Path(self.tmp.name)
        self._p = [mock.patch.object(C, "DATA_DIR", root), mock.patch.object(C, "FILES_DIR", root / "files"),
                   mock.patch.object(C, "DB_PATH", root / "t.db"),
                   mock.patch.object(D, "INTENT_LLM", "off")]
        for p in self._p:
            p.start()
        (root / "files").mkdir(parents=True, exist_ok=True)
        C.init_schema()
        self.doc = S.save_document("math.txt", TEXT.encode("utf-8"), None)
        self.doc_id = self.doc["id"]
        self.chunks = S.load_chunks(self.doc_id)

    def tearDown(self):
        for p in self._p:
            p.stop()
        self.tmp.cleanup()


class SectionTests(_TempDocs):
    def test_parse_section(self):
        cases = {"اشرحلي الصفحة 3": ("page", 3), "الصفحه ٣": ("page", 3), "اشرحلي الجزء التاني": ("part", 2),
                 "اشرحلي الفصل الرابع": ("chapter", 4), "اخر جزء": ("part", -1), "الجزء الأخير": ("part", -1),
                 "صفحة 12 من الملف": ("page", 12), "3 نقاط": None, "اشرحلي الدرس": None, "": None}
        for text, want in cases.items():
            with self.subTest(text=text):
                self.assertEqual(S.parse_section(text), want)

    def test_chunks_by_section_part_and_last(self):
        self.assertEqual(len(self.chunks), 3)
        self.assertEqual([c["ordinal"] for c in S.chunks_by_section(self.doc_id, "part", 2)], [1])
        last = S.chunks_by_section(self.doc_id, "part", -1)
        self.assertEqual([c["ordinal"] for c in last], [2])
        self.assertEqual(S.chunks_by_section(self.doc_id, "part", 99), [])

    def test_chunks_by_section_label_fallback(self):
        got = S.chunks_by_section(self.doc_id, "chapter", 2)
        self.assertTrue(got)
        self.assertTrue(any("الثاني" in c["text"] or "الثاني" in c["label"] for c in got), got)


class VerifyTests(_TempDocs):
    def test_drops_fabricated_number_keeps_real(self):
        rep = V.check("المعادلة التربيعية لها حلان على الأكثر. مساحة الدائرة 500 متر مربع.", self.chunks)
        self.assertIn("حلان", rep.answer)
        self.assertNotIn("500", rep.answer)
        self.assertEqual(len(rep.dropped), 1)
        self.assertFalse(rep.grounded)
        self.assertEqual(rep.issues, ["number:500"])

    def test_keeps_numbers_from_source_and_structural_counts(self):
        rep = V.check("الجذر التربيعي للعدد 2 عدد غير نسبي. الملف فيه 3 فصول و 5 أفكار.", self.chunks)
        self.assertTrue(rep.grounded, rep)
        self.assertIn("3 فصول", rep.answer)

    def test_drops_forged_citation_keeps_real(self):
        good = self.chunks[0]["label"]
        rep = V.check(f"المعادلة الخطية لها حل واحد ({good}). الجذر التربيعي للعدد 7 عدد نسبي (كيمياء · وحدة · جزء 1).",
                      self.chunks)
        self.assertIn("حل واحد", rep.answer)
        self.assertNotIn("كيمياء", rep.answer)
        self.assertEqual(rep.issues, ["citation"])

    def test_arabic_digits_and_all_dropped(self):
        rep = V.check("المساحة ٥٠٠ متر.", self.chunks)
        self.assertEqual(rep.answer, V.NO_ANSWER)
        self.assertFalse(rep.grounded)

    def test_sink_speaks_only_verified_sentences(self):
        spoken: list[str] = []
        sink = V.Sink(self.chunks, spoken.append)
        sink("مساحة الدائرة 500 متر.")
        sink("المعادلة التربيعية لها حلان على الأكثر.")
        sink("و")
        sink("الجذر التربيعي للعدد 2 عدد غير نسبي.")
        self.assertEqual(spoken, ["المعادلة التربيعية لها حلان على الأكثر.", "الجذر التربيعي للعدد 2 عدد غير نسبي."])
        rep = sink.report()
        self.assertEqual(len(rep.dropped), 1)
        self.assertIn("2 عدد غير نسبي", rep.answer)

    def test_split_stream(self):
        done, rest = V.split_stream("جملة أولى. جملة تانية. جزء ناقص")
        self.assertEqual(done, ["جملة أولى.", "جملة تانية."])
        self.assertEqual(rest, "جزء ناقص")


class AskTests(_TempDocs):
    def _mock(self, sents):
        """MagicMock بيحاكي text_chat: بيثّث الجمل عبر on_sentence ويرجّع النص كله."""
        def fake(messages, max_tokens=None, on_sentence=None):
            for s in sents:
                if on_sentence:
                    on_sentence(s)
            return " ".join(sents), "mock"
        return mock.MagicMock(side_effect=fake)

    def test_ask_filters_fabrication_and_reports(self):
        with mock.patch.object(S.llm, "text_chat", self._mock(["مساحة الدائرة 500 متر.", "المعادلة الخطية لها حل واحد."])):
            r = S.ask("المعادلة الخطية لها كام حل؟", doc_id=self.doc_id)
        self.assertTrue(r["found"])
        self.assertFalse(r["grounded"])
        self.assertEqual(r["mode"], "chat")
        self.assertIn("حل واحد", r["answer"])
        self.assertNotIn("500", r["answer"])
        self.assertEqual(len(r["dropped"]), 1)
        self.assertEqual(r["sources"][0]["doc_id"], self.doc_id)

    def test_ask_grounded_with_sources_and_history(self):
        m = self._mock(["المعادلة التربيعية لها حلان على الأكثر."])
        with mock.patch.object(S.llm, "text_chat", m):
            r = S.ask("المعادلة التربيعية؟", doc_id=self.doc_id, history=[{"role": "user", "content": "ها؟"}])
        self.assertTrue(r["grounded"], r)
        self.assertTrue(r["found"])
        self.assertEqual(r["dropped"], [])
        msgs = m.call_args.args[0]
        self.assertEqual(msgs[0]["role"], "system")
        self.assertIn("مصدرك الوحيد", msgs[-1]["content"])
        self.assertIn("الفصل الثاني", msgs[-1]["content"])

    def test_ask_all_dropped_gives_fixed_sentence(self):
        spoken: list[str] = []
        with mock.patch.object(S.llm, "text_chat", self._mock(["المساحة 500 متر."])):
            r = S.ask("المساحة كام؟", doc_id=self.doc_id, on_sentence=spoken.append)
        self.assertEqual(r["answer"], S.NO_ANSWER)
        self.assertEqual(spoken, [S.NO_ANSWER])

    def test_ask_explain_uses_teacher_prompt_and_section(self):
        m = self._mock(["المعادلة الخطية درجتها الأولى."])
        with mock.patch.object(S.llm, "text_chat", m):
            r = S.ask("اشرح الجزء التاني", doc_id=self.doc_id, mode="explain", section=("part", 2), max_tokens=99)
        self.assertEqual(m.call_args.args[0][0]["content"], C.EXPLAIN_SYSTEM)
        self.assertEqual(m.call_args.kwargs["max_tokens"], 99)
        self.assertIn("المعادلات", m.call_args.args[0][-1]["content"])
        self.assertEqual(r["mode"], "explain")

    def test_ask_summary_uses_summary_prompt(self):
        m = self._mock(["الملف منهج رياضيات في 3 فصول."])
        with mock.patch.object(S.llm, "text_chat", m):
            r = S.ask("لخص", doc_id=self.doc_id, mode="summary")
        self.assertTrue(m.call_args.args[0][0]["content"].startswith(C.GROUND_SYSTEM))
        self.assertEqual(r["grounded"], True)

    def test_ask_without_docs(self):
        with mock.patch.object(S, "load_chunks", return_value=[]):
            r = S.ask("ايه؟", doc_id=None)
        self.assertEqual(r["answer"], S.NO_DOCS)
        self.assertFalse(r["found"])

    def test_brief_presents_file_from_content(self):
        spoken: list[str] = []
        with mock.patch.object(S.llm, "text_chat", self._mock(["الملف منهج رياضيات في 3 فصول."])):
            r = S.brief(self.doc_id, say=spoken.append)
        self.assertTrue(r["found"])
        self.assertIn("ايوه، معايا ملف", r["text"])
        self.assertIn("3 جزء", r["text"])
        self.assertIn("الملف منهج رياضيات", r["text"])
        self.assertGreaterEqual(len(spoken), 3)
        self.assertEqual(r["doc"]["id"], self.doc_id)

    def test_brief_without_docs(self):
        with mock.patch.object(S, "list_documents", return_value=[]):
            spoken: list[str] = []
            r = S.brief(None, say=spoken.append)
        self.assertEqual(r["text"], S.NO_DOCS)
        self.assertEqual(spoken, [S.NO_DOCS])


class TutorTests(_TempDocs):
    Q = json.dumps({"question": "المعادلة التربيعية لها كام حل؟", "reference": "المعادلة التربيعية لها حلان على الأكثر.",
                    "points": ["حلان", "على الأكثر"]}, ensure_ascii=False)
    G = json.dumps({"score": 90, "verdict": "صح", "correct": ["قال حلان"], "missing": []}, ensure_ascii=False)

    def test_quiz_full_flow_with_model(self):
        calls = {"n": 0}

        def fake(messages, max_tokens=320):
            calls["n"] += 1
            return json.loads(self.Q if "سؤال امتحان" in messages[0]["content"] else self.G)

        with mock.patch.object(T.llm, "chat_json", fake):
            r = T.start("s1", self.doc_id)
            self.assertEqual(r["current"]["question"], "المعادلة التربيعية لها كام حل؟")
            self.assertEqual(r["index"], 1)
            a = T.answer("s1", "حلان")
        self.assertEqual(a["grade"]["score"], 90)
        self.assertEqual(a["grade"]["verdict"], "صح")
        self.assertEqual(a["grade"]["graded_by"], "model")
        self.assertIn("next", a)
        self.assertNotIn("finished", a)
        self.assertEqual(a["average"], 90)
        self.assertIsNotNone(T.state("s1"))

    def test_quiz_finishes_after_max_questions(self):
        n = {"q": 0}

        def fake(messages, max_tokens=320):
            if "سؤال امتحان" in messages[0]["content"]:
                n["q"] += 1
                return json.loads(self.Q)
            return json.loads(self.G)

        with mock.patch.object(T.llm, "chat_json", fake):
            T.start("s2", self.doc_id)
            last = None
            for _ in range(C.QUIZ_MAX):
                last = T.answer("s2", "حلان")
        self.assertTrue(last["finished"])
        self.assertEqual(last["summary"]["count"], C.QUIZ_MAX)
        self.assertEqual(last["summary"]["average"], 90)
        self.assertIsNone(T.state("s2"))
        self.assertEqual(n["q"], C.QUIZ_MAX)

    def test_giveup_and_no_pending(self):
        with mock.patch.object(T.llm, "chat_json", lambda m, max_tokens=320: json.loads(self.Q)):
            T.start("s3", self.doc_id)
            a = T.answer("s3", "مش عارف")
        self.assertEqual(a["grade"]["score"], 0)
        self.assertEqual(a["grade"]["verdict"], "غلط")
        with self.assertRaises(S.DocError):
            T.answer("nope", "حاجة")

    def test_heuristic_fallback_when_model_fails(self):
        with mock.patch.object(T.llm, "chat_json", lambda m, max_tokens=320: None):
            r = T.start("s4", self.doc_id)
            self.assertIn("اشرح بأسلوبك", r["current"]["question"])
            good = T.answer("s4", "الأعداد الحقيقية تشمل الأعداد النسبية وغير النسبية والجذر التربيعي للعدد 2 عدد غير نسبي")
            bad = T.next_question("s4")
            self.assertIn("اشرح بأسلوبك", bad["current"]["question"])
            poor = T.answer("s4", "الكورة واللعب")
        self.assertEqual(good["grade"]["graded_by"], "heuristic")
        self.assertGreaterEqual(good["grade"]["score"], 50)
        self.assertEqual(poor["grade"]["score"], 0)

    def test_question_with_fabricated_number_is_retried_or_replaced(self):
        bad = json.dumps({"question": "مساحة 500 متر؟", "reference": "المساحة 500", "points": ["500"]})
        replies = iter([bad, bad])

        def fake(messages, max_tokens=320):
            return json.loads(next(replies))
        with mock.patch.object(T.llm, "chat_json", fake):
            item = T.make_question(self.chunks[1])
        self.assertNotIn("500", item.question)
        self.assertIn("اشرح بأسلوبك", item.question)

    def test_stop_and_state(self):
        with mock.patch.object(T.llm, "chat_json", lambda m, max_tokens=320: json.loads(self.Q)):
            T.start("s5", self.doc_id)
        r = T.stop("s5")
        self.assertTrue(r["stopped"])
        self.assertEqual(r["count"], 0)
        self.assertIsNone(T.state("s5"))
        self.assertFalse(T.stop("s5")["stopped"])


class RouteTests(_TempDocs):
    TABLE = {
        "شفت الملف اللي اديتهولك": "presence", "شفت الملف؟": "presence", "وصلك الملف اللي بعتهولك؟": "presence",
        "عندك ملفات؟": "presence", "ملف التقرير وصل؟": "presence",
        "ايه اللي في الملف": "summary", "الملف بيتكلم عن ايه": "summary", "هو الملف فيه ايه": "summary",
        "لخصلي الملف": "summary", "لخص تقرير المبيعات": "summary",
        "اشرحلي الجزء التاني من الملف": "explain", "اشرحلي الصفحه 3": "explain", "اشرحلي اخر جزء": "explain",
        "اختبرني في الملف": "quiz_start", "امتحان في المنهج": "quiz_start",
        "اطلع من الملف": "exit", "خلص سيب الملف": "exit",
        "قوللي عن منهج الرياضيات": "question",
        # مش عن الملف → الدماغ العام
        "ازيك يا اوزوريس": "other", "الساعه كام": "other", "بص يمين": "other", "اروح فين": "other",
        "عايز محمود": "other", "الصوت عالي": "other", "افتح الكاميرا": "other", "امسح الملف": "other",
        "رفع الملف ده": "other", "تحميل يوتيوب": "other", "الجو حار النهارده": "other",
    }

    def test_intents_without_session(self):
        for text, want in self.TABLE.items():
            with self.subTest(text=text):
                self.assertEqual(D.route(text).kind, want, D.route(text))

    def test_sections_parsed_in_decision(self):
        self.assertEqual(D.route("اشرحلي الجزء التاني من الملف").section, ("part", 2))
        self.assertEqual(D.route("اشرحلي الصفحه 3").section, ("page", 3))
        self.assertEqual(D.route("اشرحلي اخر جزء").section, ("part", -1))
        self.assertEqual(D.route("اشرحلي الجزء التاني من الملف").topic, "جزء تاني")

    def test_doc_reference_resolves_by_title(self):
        d = D.route("لخص ملف math")
        self.assertEqual(d.kind, "summary")
        self.assertEqual(d.doc_ref, self.doc_id)
        d = D.route("شفت ملف كيمياء؟")
        self.assertEqual(d.kind, "presence")
        self.assertIsNone(d.doc_ref)

    def test_followups_without_the_word_file(self):
        s = D.DocSession("t")
        s.touch("presence", "chat", self.doc_id)
        self.assertEqual(D.route("اشرحلي الجزء التاني", s).kind, "explain")
        self.assertEqual(D.route("ايه سعر الاشتراك كام؟", s).kind, "question")
        self.assertEqual(D.route("طب الصفحه 5؟", s).kind, "question")
        self.assertEqual(D.route("و اللي بعده ايه", s).kind, "question")
        self.assertEqual(D.route("اختبرني", s).kind, "quiz_start")
        self.assertEqual(D.route("لخصلي", s).kind, "summary")
        self.assertEqual(D.route("ازيك", s).kind, "other")
        self.assertEqual(D.route("الساعه كام", s).kind, "other")
        self.assertEqual(D.route("بص يمين", s).kind, "other")
        self.assertTrue(D.wants_doc("اشرحلي الجزء التاني", s))

    def test_expired_session_falls_back_to_general(self):
        s = D.DocSession("old")
        s.touch("presence", "chat", self.doc_id)
        s.last_ts -= D.SESSION_TTL + 1
        self.assertFalse(s.fresh())
        self.assertEqual(D.route("اشرحلي الجزء التاني", s).kind, "explain")   # فيها جزء → مفهومة برضه
        self.assertEqual(D.route("ايه السعر؟", s).kind, "other")

    def test_quiz_pending_routes_answers(self):
        with mock.patch.object(T.llm, "chat_json", lambda m, max_tokens=320: json.loads(TutorTests.Q)):
            r = T.start("voice:t9", self.doc_id)
        s = D.DocSession("t9")
        s.touch("quiz_start", "quiz", self.doc_id)
        self.assertEqual(D.route("حلان", s).kind, "quiz_answer")
        self.assertEqual(D.route("مش عارف", s).kind, "quiz_answer")
        self.assertEqual(D.route("السؤال ده تاني؟", s).kind, "quiz_repeat")
        self.assertEqual(D.route("كرر السؤال", s).kind, "quiz_repeat")
        self.assertEqual(D.route("بطل", s).kind, "quiz_stop")
        self.assertEqual(D.route("وقف كده", s).kind, "quiz_stop")
        self.assertEqual(D.route("اللي بعده", s).kind, "quiz_next")
        self.assertEqual(D.route("لخصلي الملف", s).kind, "summary")
        T.stop("voice:t9")

    def test_llm_tiebreak_only_when_configured(self):
        s = D.DocSession("l")
        s.touch("question", "chat", self.doc_id)
        with mock.patch.object(D, "INTENT_LLM", "auto"), mock.patch.object(D.docs.llm, "classify", return_value=True) as m:
            self.assertEqual(D.route("بيتكلم عن اهل الكهف ولا ايه", s).kind, "question")
            self.assertEqual(m.call_count, 1)
            m.return_value = False
            self.assertEqual(D.route("بيتكلم عن اهل الكهف ولا ايه", s).kind, "other")
        with mock.patch.object(D, "INTENT_LLM", "off"), mock.patch.object(D.docs.llm, "classify") as m:
            self.assertEqual(D.route("بيتكلم عن اهل الكهف ولا ايه", s).kind, "other")
            self.assertEqual(m.call_count, 0)


class HandleTests(_TempDocs):
    def _mock(self, sents):
        def fake(messages, max_tokens=None, on_sentence=None):
            for s in sents:
                if on_sentence:
                    on_sentence(s)
            return " ".join(sents), "mock"
        return mock.MagicMock(side_effect=fake)

    def test_handle_without_docs(self):
        spoken: list[str] = []
        with mock.patch.object(D.docs, "list_documents", return_value=[]):
            out = D.handle("شفت الملف اللي اديتهولك؟", D.DocSession("h0"), speak=spoken.append)
        self.assertEqual(out, S.NO_DOCS)
        self.assertEqual(spoken, [S.NO_DOCS])

    def test_handle_other_returns_empty(self):
        self.assertEqual(D.handle("ازيك يا اوزوريس", D.DocSession("h1"), speak=lambda s: self.fail(s)), "")

    def test_presence_then_explain_streams_sentences(self):
        spoken: list[str] = []
        s = D.DocSession("h2")
        with mock.patch.object(S.llm, "text_chat", self._mock(["الملف منهج رياضيات في 3 فصول."])):
            out = D.handle("شفت الملف اللي اديتهولك", s, speak=spoken.append)
        self.assertTrue(out.startswith("ايوه، معايا ملف"))
        self.assertIn("منهج رياضيات", out)
        self.assertGreaterEqual(len(spoken), 3)
        self.assertTrue(s.active)
        self.assertEqual(s.doc_id, self.doc_id)
        self.assertTrue(D.wants_doc("اشرحلي الجزء التاني", s))
        spoken.clear()
        m = self._mock(["المعادلة الخطية درجتها الأولى."])
        with mock.patch.object(S.llm, "text_chat", m):
            out = D.handle("اشرحلي الجزء التاني", s, speak=spoken.append)
        self.assertEqual(out, "المعادلة الخطية درجتها الأولى.")
        self.assertEqual(spoken, ["المعادلة الخطية درجتها الأولى."])
        self.assertEqual(m.call_args.args[0][0]["content"], C.EXPLAIN_SYSTEM)
        self.assertEqual(s.mode, "explain")
        self.assertEqual(len(s.history), 4)

    def test_exit_resets_session(self):
        s = D.DocSession("h3")
        s.touch("question", "chat", self.doc_id)
        out = D.handle("اطلع من الملف", s, speak=lambda _s: None)
        self.assertIn("سايب الملف", out)
        self.assertFalse(s.active)

    def test_quiz_voice_round_trip(self):
        spoken: list[str] = []
        s = D.DocSession("h4")
        replies = iter([TutorTests.Q, TutorTests.G, TutorTests.Q, TutorTests.Q])

        def fake(messages, max_tokens=320):
            return json.loads(next(replies))
        with mock.patch.object(T.llm, "chat_json", fake):
            out = D.handle("اختبرني في الملف", s, speak=spoken.append)
            self.assertIn("هنبدأ اختبار من ملف", out)
            self.assertIn("المعادلة التربيعية لها كام حل؟", out)
            self.assertEqual(s.mode, "quiz")
            spoken.clear()
            out = D.handle("كرر السؤال", s, speak=spoken.append)
            self.assertEqual(out, "السؤال: المعادلة التربيعية لها كام حل؟")
            spoken.clear()
            out = D.handle("حلان", s, speak=spoken.append)
        self.assertIn("النسبة 90 بالمية", out)
        self.assertIn("السؤال التاني", out)
        self.assertEqual(len(spoken), 2)
        self.assertIn("المعادلة التربيعية", spoken[1])
        r = D.handle("بطل", s, speak=lambda _s: None)
        self.assertIn("خلص الاختبار", r)
        T.stop("voice:h4")


class SpeechTests(unittest.TestCase):
    def test_for_speech_strips_citations_and_markdown(self):
        self.assertEqual(D._for_speech("المعادلة **الخطية** لها حل واحد (math · الفصل الثاني · جزء 2).\n- وكمان"),
                         "المعادلة الخطية لها حل واحد. وكمان")

    def test_grade_and_summary_speech(self):
        g = D._grade_speech({"score": 60, "answer": "حاجة", "missing": ["النقطة الأولى", "التانية"], "correct": ["جزء"],
                             "reference": "المرجع"})
        self.assertIn("جزئيًا، النسبة 60 بالمية", g)
        self.assertIn("اللي ناقص: النقطة الأولى، التانية", g)
        self.assertIn("الإجابة الصح من الملف: المرجع", g)
        self.assertIn("مفيش إجابة", D._grade_speech({"score": 0, "answer": ""}))
        self.assertIn("ممتاز", D._summary_speech(90, 5))
        self.assertIn("محتاج تراجع", D._summary_speech(30, 5))
        self.assertIn("من غير إجابات", D._summary_speech(None, 0))


class ModelPickTests(unittest.TestCase):
    """اختيار الموديل يدويًا: /api/docs/model بيكتب DOCS_MODEL ويطبّقه فورًا."""

    def test_set_and_clear_model(self):
        import tempfile

        from backend.docqa import api as A

        old_env, old_model = os.environ.get("DOCS_MODEL"), C.MODEL
        tmp = Path(tempfile.mkdtemp()) / ".env"
        tmp.write_text("DOCS_PROVIDER=auto\nDOCS_MODEL=\nLOCAL_PROVIDER=lmstudio\n", encoding="utf-8")
        try:
            with mock.patch("backend.settings_api.ENV_PATH", tmp), mock.patch.object(A.llm, "chat_models", return_value=["m1"]):
                r = A.set_text_model(A.ModelPayload(model="qwen3.5-9b"))
            self.assertEqual(r["model"], "qwen3.5-9b")
            self.assertIn("DOCS_MODEL=qwen3.5-9b", tmp.read_text(encoding="utf-8"))
            self.assertEqual(os.environ.get("DOCS_MODEL"), "qwen3.5-9b")
            self.assertEqual(C.MODEL, "qwen3.5-9b")
            with mock.patch("backend.settings_api.ENV_PATH", tmp), mock.patch.object(A.llm, "chat_models", return_value=[]):
                r = A.set_text_model(A.ModelPayload(model=""))
            self.assertEqual(r["model"], "")
            self.assertEqual(C.MODEL, "")
            self.assertIn("DOCS_MODEL=\n", tmp.read_text(encoding="utf-8"))
            self.assertNotIn("DOCS_MODEL=qwen3.5-9b", tmp.read_text(encoding="utf-8"))
        finally:
            if old_env is None:
                os.environ.pop("DOCS_MODEL", None)
            else:
                os.environ["DOCS_MODEL"] = old_env
            C.MODEL = old_model


if __name__ == "__main__":
    unittest.main()
