import json
import unittest
from pathlib import Path
from unittest.mock import Mock

from guard.knowledge import Knowledge
from guard.engine import Engine
from guard.model import ChatModel, ModelError
from guard.retrieval import retrieve

KB = Knowledge.load(Path(__file__).resolve().parents[1] / "example")
VALID = {"claims": [{"text": "矩阵是矩形数组。", "ids": ["T3"]}]}
OK = {"answers_question": True, "supported": [True]}


def scripted(*answers):
    client = Mock()
    client.ask.side_effect = answers
    return Engine(KB, client)


class GraphTests(unittest.TestCase):
    def test_legacy_format(self):
        schema = {"entity_types": ["课程", "知识点"], "relation_types": ["包含", "先修"],
                  "data": [{"head": "线性代数", "relation": "包含", "tail": "第2章 矩阵"},
                           {"head": "第2章 矩阵", "relation": "先修", "tail": "第6章 特征值与特征向量"}]}
        doc = {"id": "c06", "node": "第2章 矩阵", "text": "矩阵定义", "source": "草稿"}
        kb = Knowledge(schema, [doc])
        self.assertEqual(kb.locate("特征向量与矩阵"), ["第6章 特征值与特征向量", "第2章 矩阵"])
        self.assertEqual(retrieve(kb, "特征值先修课").required, ["G2"])
        self.assertTrue(retrieve(kb, "特征值是什么").reason)
        self.assertEqual(kb.items["c06"].source, "草稿")

    def test_alias_and_boundary(self):
        self.assertEqual(KB.locate("RAG 与 kg"), ["检索增强生成", "知识图谱"])
        self.assertEqual(KB.locate("DRAGON"), [])

    def test_reverse_query_preserves_direction(self):
        path = retrieve(KB, "特征根和行列式有什么联系").required
        self.assertEqual(path, ["G7", "G8", "G9"])
        self.assertEqual(KB.path("特征值", "行列式", 4), [])
        self.assertEqual(KB.path("行列式", "特征值", 2), [])

    def test_all_branches(self):
        sel = retrieve(KB, "特征值要先学什么")
        self.assertEqual(set(sel.required), {"G7", "G8", "G9", "G10", "G11"})
        self.assertEqual(len(sel.required), 5)
        self.assertTrue(retrieve(KB, "特征值要先学什么", limit=3).reason)

    def test_shared_parent_not_path(self):
        self.assertTrue(retrieve(KB, "向量组和线性方程组的关系").reason)

    def test_bad_knowledge(self):
        schema = {"relation_types": ["先修"], "data": [{"head": "甲", "relation": "先修", "tail": "乙"}]}
        doc = {"id": "D", "node": "甲", "text": "说明", "source": "资料"}
        for docs in ([doc, doc], [{**doc, "node": "丙"}], [{**doc, "id": "G1"}], [{**doc, "source": ""}]):
            with self.assertRaises(ValueError):
                Knowledge(schema, docs)
        for changes in ({"data": schema["data"] * 2}, {"relation_types": ["引用"]}):
            with self.assertRaises(ValueError):
                Knowledge({**schema, **changes}, [doc])

    def test_ambiguous(self):
        kb = Knowledge({"relation_types": ["引用"], "aliases": {"甲": ["同名"], "乙": ["同名"]},
                        "data": [{"head": "甲", "relation": "引用", "tail": "乙"}]}, [])
        self.assertIn("全称", retrieve(kb, "同名是什么").reason)

    def test_cycle(self):
        with self.assertRaisesRegex(ValueError, "循环"):
            Knowledge({"relation_types": ["先修"], "data": [
                {"head": "甲", "relation": "先修", "tail": "乙"},
                {"head": "乙", "relation": "先修", "tail": "甲"}]}, [])

    def test_custom_relation_without_text(self):
        kb = Knowledge({"relation_types": ["研发"], "data": [
            {"head": "示例公司", "relation": "研发", "tail": "演示模型"}]}, [])
        self.assertEqual(retrieve(kb, "演示模型由谁研发").required, ["G1"])
        self.assertEqual(retrieve(kb, "示例公司研发了演示模型吗").required, ["G1"])
        self.assertTrue(retrieve(kb, "演示模型是什么").reason)

    def test_no_match_no_model(self):
        app = scripted()
        for q in ("概率论需要先学什么", "矩阵与概率论的关系", "地球有多大"):
            self.assertEqual(app.chat(q)["status"], "insufficient")
        app.model.ask.assert_not_called()

    def test_text_fallback(self):
        result = retrieve(KB, "什么是齐次多项式")
        self.assertEqual(result.intent, "text")
        self.assertEqual(result.items[0].id, "T7")

    def test_follow_up(self):
        app = Engine(KB)
        focus = app.chat("特征值怎么求")["focus"]
        self.assertEqual(app.chat("它的先修课有哪些", focus)["intent"], "prerequisites")
        self.assertEqual(app.chat("它的先修课有哪些")["status"], "insufficient")
        self.assertEqual(app.chat("那矩阵是什么", focus)["nodes"], ["矩阵"])

    def test_input(self):
        for bad in (" ", "问"*1001, [], 4):
            with self.assertRaises(ValueError):
                Engine(KB).chat(bad)
        with self.assertRaises(ValueError):
            Engine(KB).chat("它是什么", "伪造实体")


class GuardTests(unittest.TestCase):
    def test_success(self):
        app = scripted(VALID, OK)
        result = app.chat("什么是矩阵")
        self.assertEqual(result["answer"], "矩阵是矩形数组。 [T3]")
        self.assertEqual(app.model.ask.call_count, 2)
        self.assertIn("claims", app.model.ask.call_args.args[1])

    def test_reject_invented_or_unretrieved(self):
        for ids in (["G999"], ["T8"], [], ["T3", "T3"], [1]):
            app = scripted({"claims": [{"text": "无依据", "ids": ids}]})
            self.assertEqual(app.chat("什么是矩阵")["status"], "rejected")
            self.assertEqual(app.model.ask.call_count, 1)

    def test_path_cannot_skip_edge(self):
        app = scripted({"claims": [{"text": "只引一条", "ids": ["G8"]}]})
        self.assertEqual(app.chat("矩阵与特征值的关系")["status"], "rejected")

    def test_verifier_fails_closed(self):
        for vote in ([False], ["true"], [1], [], [True, True]):
            app = scripted(VALID, {"answers_question": True, "supported": vote})
            result = app.chat("矩阵发明于哪年")
            self.assertEqual(result["status"], "rejected")
            self.assertNotIn("矩阵是矩形数组。", json.dumps(result, ensure_ascii=False))

    def test_not_relevant(self):
        app = scripted(VALID, {**OK, "answers_question": False})
        self.assertEqual(app.chat("矩阵发明于哪年")["status"], "rejected")

    def test_abstain(self):
        app = scripted({"claims": []})
        self.assertEqual(app.chat("矩阵是谁发明的")["status"], "insufficient")

    def test_network_failure_in_verification(self):
        app = scripted(VALID, ModelError("连接失败"))
        result = app.chat("矩阵")
        self.assertEqual(result["claims"], [])
        self.assertEqual(result["status"], "model_error")

    def test_config(self):
        for base in ("http://example.com/v1", "https://x:y@example.com", "https://example.com?k=x"):
            with self.assertRaises(ValueError):
                ChatModel(base, "test", "fake")
