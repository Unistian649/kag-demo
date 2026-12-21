import base64
import json
import tempfile
import unittest
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import Mock

from guard.builder import build
from guard.documents import BLOCK_SIZE, split_text
from guard.engine import Engine
from guard.extract import rules
from guard.knowledge import Knowledge
from guard.model import ModelError
from guard.server import create_server
from test_http import KB, running


def note(text, name="笔记.md"):
    return name, text.encode("utf-8")


class RuleTests(unittest.TestCase):
    def test_directions_and_chain(self):
        d = build([note("矩阵是向量组的先修课。学习特征值之前需要先掌握向量组。")])
        kb, _, _ = d.materialize()
        self.assertEqual(kb.path("矩阵", "特征值", 2), ["G1", "G2"])
        self.assertEqual(kb.path("特征值", "矩阵", 2), [])
        response = Engine(kb).chat("矩阵与特征值有何关系")
        self.assertEqual(response["required"], ["G1", "G2"])
        for edge in response["evidence"][:2]:
            self.assertIn(edge["quote"], kb.items[edge["chunk_id"]].text)

    def test_lists(self):
        d = build([note("线性代数包含行列式、矩阵和向量组。")])
        self.assertEqual([edge["tail"] for edge in d.edges], ["行列式", "矩阵", "向量组"])

    def test_english(self):
        facts = list(rules("Knowledge Graphs can be used directly as external knowledge."))
        self.assertEqual(facts[0].tail, "external knowledge")
        self.assertEqual(list(rules("GNN is proposed as a deep-learning architecture.")), [])
        self.assertEqual(list(rules("Models contain biases of what is right and wrong to do.")), [])

    def test_negative_question_and_speculation(self):
        for text in ("甲不是乙的先修课。", "甲用于乙吗？", "甲可能包含乙。", "甲包含甲。", "A does not contain B."):
            self.assertFalse(list(rules(text)), text)

    def test_duplicates_keep_origins(self):
        d = build([note("AI用于搜索。"), note("ＡＩ用于搜索。", "参考.txt")])
        self.assertEqual(len(d.edges), 1)
        self.assertEqual(len(d.edges[0]["supports"]), 2)
        kb, _, chunks = d.materialize()
        self.assertEqual(len(chunks), 2)
        self.assertEqual(kb.locate("ai"), ["AI"])

    def test_preserve_contiguous_text(self):
        text = "a" * 2000 + "。" + "b" * 400
        pieces = list(split_text(text))
        self.assertEqual("".join(pieces), text)
        self.assertTrue(all(len(p) <= BLOCK_SIZE for p in pieces))

    def test_invalid_files(self):
        for files in ([note("空白", "x.exe")], [note("")], [note("a"), note("b")],
                      [("broken.txt", b"\xff")], [note("test", "../note.md")]):
            with self.assertRaises(ValueError):
                build(files)

    def test_pdf_page(self):
        try:
            import pymupdf
        except ImportError:
            self.skipTest("无 PDF 可选依赖")
        with pymupdf.open() as doc:
            doc.new_page()
            doc.new_page().insert_text((70, 70), "Atlas uses Python.")
            pdf = doc.tobytes()
        d = build([("notes.pdf", pdf)])
        self.assertIn("第 2 页", d.edges[0]["source"])
        self.assertTrue(d.warnings)
        with self.assertRaises(ValueError):
            build([("bad.pdf", b"not pdf")])

    def test_persistence_and_review(self):
        draft = build([note("甲包含乙。丙包含丁。")])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "mykb"
            draft.publish(path, [0])
            kb = Knowledge.load(path)
            self.assertEqual(kb.nodes, {"甲", "乙"})
            self.assertNotIn("丙", kb.items["D0001"].text)
            with self.assertRaises(ValueError):
                draft.publish(path, [1])
            self.assertEqual(Knowledge.load(path).nodes, kb.nodes)

    def test_prevent_damaged_provenance(self):
        _, schema, docs = build([note("甲包含乙。")]).materialize()
        schema["data"][0]["supports"][0]["quote"] = "篡改的原句"
        with self.assertRaises(ValueError):
            Knowledge(schema, docs)

    def test_no_partial_graph(self):
        draft = build([note("甲是乙的先修课。乙是甲的先修课。")])
        with tempfile.TemporaryDirectory() as tmp:
            for selection in (None, [], [99], [True], [0, 0]):
                with self.assertRaises(ValueError):
                    draft.publish(Path(tmp) / "bad", selection)
            self.assertFalse(list(Path(tmp).iterdir()))
            self.assertEqual(len(draft.materialize([0])[0].nodes), 2)


class ModelTests(unittest.TestCase):
    valid = {"head": "甲", "relation": "包含", "tail": "乙", "quote": "甲包含乙。"}

    def test_filter_invented_data_and_verify(self):
        model = Mock()
        model.ask.side_effect = [
            {"triples": [self.valid, {**self.valid, "tail": "丙"},
                         {**self.valid, "quote": "甲也包含乙。"},
                         {**self.valid, "relation": "生成的未知关系"},
                         {**self.valid, "head": "乙", "tail": "甲"}]},
            {"supported": [True, False]},
        ]
        d = build([note("甲包含乙。")], model)
        self.assertEqual(d.rejected, 4)
        self.assertEqual(len(d.edges), 1)
        self.assertEqual(model.ask.call_count, 2)

    def test_budget_before_first_call(self):
        model = Mock()
        with self.assertRaises(ValueError):
            build([note("甲包含乙。" * 300)], model, max_blocks=1)
        model.ask.assert_not_called()

    def test_stop_on_invalid_response(self):
        for answers in ([{"triples": "bad"}], [{"triples": [self.valid]}, {"supported": ["true"]}]):
            model = Mock()
            model.ask.side_effect = answers
            with self.assertRaises(ValueError):
                build([note("甲包含乙。")], model)
        model = Mock()
        model.ask.side_effect = ModelError("无连接")
        with self.assertRaises(ModelError):
            build([note("甲包含乙。")], model)


class WebTests(unittest.TestCase):
    def test_build_review_and_chat(self):
        with tempfile.TemporaryDirectory() as tmp, running(create_server(Engine(KB), 0, Path(tmp))) as port:
            def send(path, data, library=""):
                conn = HTTPConnection("127.0.0.1", port, timeout=5)
                try:
                    conn.request("POST", path, json.dumps(data), {"Content-Type": "application/json",
                                                                "X-Library": library})
                    response = conn.getresponse()
                    return response.status, json.loads(response.read())
                finally:
                    conn.close()
            files = [{"name": "A.md", "content": base64.b64encode("甲城包含乙区。乙区包含丙村。".encode()).decode()}]
            self.assertEqual(send("/build", {"files": files, "online": True})[0], 400)
            status, draft = send("/build", {"files": files})
            self.assertEqual(status, 200)
            self.assertEqual(len(draft["edges"]), 2)
            self.assertEqual(list(Path(tmp).iterdir()), [])
            selection = {"draft": draft["draft"], "selected": [0, 1]}
            status, result = send("/publish", selection)
            self.assertEqual(status, 200)
            self.assertEqual(send("/publish", selection)[0], 400)
            q = {"question": "甲城和丙村有什么关系？"}
            self.assertEqual(send("/chat", q, result["library"])[1]["required"], ["G1", "G2"])
            self.assertEqual(send("/chat", q)[1]["status"], "insufficient")
            self.assertEqual(send("/chat", q, "../invalid")[0], 400)
