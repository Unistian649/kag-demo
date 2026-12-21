import base64
import json
import tempfile
import unittest
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import Mock

from guard.builder import build
from guard.engine import Engine
from guard.knowledge import Knowledge
from guard.server import create_server
from test_http import KB, running


def doc(text, name="笔记.txt"):
    return name, text.encode("utf-8")


def upload(text, name="笔记.txt"):
    return {"files": [{"name": name, "content": base64.b64encode(text.encode()).decode()}]}


def library(text, name="笔记.txt"):
    return build([doc(text, name)]).materialize()[0]


class IncrementalTests(unittest.TestCase):
    def test_multiple_versions_preserve_ids_and_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = build([doc("矩阵是向量组的先修课。")])
            first.publish(root / "v1")
            original = {p.name: p.read_bytes() for p in (root / "v1").iterdir()}
            base = Knowledge.load(root / "v1")
            draft = build([doc("向量组是特征值的先修课。", "第二讲.md")], base=base)
            draft.publish(root / "v2")
            kb = Knowledge.load(root / "v2")
            self.assertEqual(kb.items["G1"], base.items["G1"])
            self.assertEqual(kb.items["D0001"], base.items["D0001"])
            self.assertEqual(kb.items["G2"].chunk_id, "D0002")
            self.assertEqual(Engine(kb).chat("矩阵和特征值的关系")["required"], ["G1", "G2"])
            self.assertEqual(original, {p.name: p.read_bytes() for p in (root / "v1").iterdir()})
            self.assertNotIn("特征值", base.nodes)
            third = build([doc("特征值是二次型的先修课。", "第三讲.txt")], base=kb)
            third.publish(root / "v3")
            result = Knowledge.load(root / "v3")
            self.assertEqual(result.path("矩阵", "二次型", 3), ["G1", "G2", "G3"])
            self.assertEqual(result.items["G3"].chunk_id, "D0003")
            self.assertEqual(len(result.schema["processed_blocks"]), 3)

    def test_new_support_only(self):
        base = library("机器学习用于分类。")
        draft = build([doc("机器学习用于分类。", "新材料.txt")], base=base)
        entry = draft.preview()["edges"][0]
        self.assertEqual((entry["action"], entry["existing_id"]), ("extend", "G1"))
        kb, schema, chunks = draft.materialize()
        self.assertEqual(len(schema["data"]), 1)
        self.assertEqual(len(chunks), 2)
        self.assertEqual(kb.support_ids["G1"], ("D0001", "D0002"))
        self.assertEqual(kb.items["G1"], base.items["G1"])
        self.assertEqual(len(base.schema["data"][0]["supports"]), 1)
        reply = Engine(kb).chat("机器学习和分类的关系")
        self.assertEqual([e["id"] for e in reply["evidence"]], ["G1", "D0001", "D0002"])

    def test_modified_source_keeps_old_facts(self):
        base = library("甲城包含乙区。")
        draft = build([doc("甲城包含乙区。乙区包含丙村。")], base=base)
        self.assertEqual(draft.summary()["duplicate_supports"], 1)
        self.assertEqual(len(draft.edges), 1)
        kb, _, chunks = draft.materialize()
        self.assertEqual(chunks[1]["text"], "乙区包含丙村。")
        updated = build([doc("甲城包含丁区。")], base=kb)
        self.assertEqual(len(updated.materialize()[1]["data"]), 3)

    def test_reimport_after_partial_approval(self):
        files = [doc("甲城包含乙区。乙区包含丙村。"), doc("书架包含图书。", "额外.md")]
        partial = build(files).materialize([0, 2])[0]
        retry = build(files, base=partial)
        self.assertEqual(retry.skipped, 1)
        self.assertEqual(len(retry.edges), 1)
        self.assertEqual(retry.edges[0]["tail"], "丙村")
        full = retry.materialize()[0]
        self.assertEqual(len(full.nodes), 5)
        last = build(files, base=full)
        self.assertTrue(last.unchanged)
        self.assertEqual(last.skipped, 2)

    def test_online_budget_only_counts_new_blocks(self):
        model = Mock()
        model.name = "stub"
        def calls(a, b):
            return [{"triples": [{"head": a, "relation": "包含", "tail": b,
                                  "quote": f"{a}包含{b}。"}]}, {"supported": [True]}]
        model.ask.side_effect = calls("甲城", "乙区") + calls("乙区", "丙村")
        old = doc("甲城包含乙区。")
        new = doc("乙区包含丙村。", "第二份.md")
        kb = build([old], model).materialize()[0]
        self.assertTrue(build([old], model, base=kb, max_blocks=0).unchanged)
        self.assertEqual(model.ask.call_count, 2)
        both = build([new, old], model, base=kb, max_blocks=1)
        self.assertEqual((both.skipped, model.ask.call_count), (1, 4))
        self.assertEqual(both.materialize()[0].path("甲城", "丙村", 2), ["G1", "G2"])

    def test_alias_legacy_custom_fields_and_id_gaps(self):
        base = Knowledge({"aliases": {"知识图谱": ["KG"]}, "version": "手工",
                          "relation_types": ["用于", "引用"], "data": [
                              {"head": "知识图谱", "relation": "用于", "tail": "查询",
                               "tag": 42, "source": "原始标注"}]},
                         [{"id": "D0010", "node": "知识图谱", "text": "资料", "source": "讲义"}])
        draft = build([doc("KG用于查询。ＫＧ包含实体。")], base=base)
        kb, schema, chunks = draft.materialize()
        self.assertEqual(kb.nodes, {"知识图谱", "查询", "实体"})
        self.assertEqual(kb.locate("kg"), ["知识图谱"])
        self.assertEqual(schema["version"], "手工")
        self.assertEqual(schema["data"][0]["tag"], 42)
        self.assertEqual(schema["data"][0]["original_source"], "原始标注")
        self.assertEqual(base.items["G1"].source, "原始标注")
        self.assertEqual(chunks[0], base.chunks[0])
        self.assertEqual(chunks[1]["id"], "D0011")
        self.assertIn("引用", kb.relations)

    def test_legacy_without_fingerprints(self):
        _, schema, docs = build([doc("甲包含乙。")]).materialize()
        del schema["processed_blocks"]
        old = Knowledge(schema, docs)
        retried = build([doc("甲包含乙。")], base=old)
        self.assertTrue(retried.unchanged)
        self.assertEqual(retried.summary()["duplicate_supports"], 1)

    def test_ambiguous_name(self):
        base = Knowledge({"aliases": {"甲": ["别称"], "乙": ["别称"]},
                          "relation_types": ["引用"], "data": [
                              {"head": "甲", "relation": "引用", "tail": "乙"}]}, [])
        with self.assertRaisesRegex(ValueError, "歧义"):
            build([doc("别称用于查询。")], base=base)

    def test_mixed_cycle_and_selection(self):
        base = library("甲是乙的先修课。乙是丙的先修课。")
        draft = build([doc("丙是甲的先修课。丙是丁的先修课。")], base=base)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "snapshot"
            with self.assertRaisesRegex(ValueError, "循环"):
                draft.publish(out)
            self.assertFalse(out.exists())
            draft.publish(out, [1])
            report = json.loads((out / "report.json").read_text(encoding="utf8"))
            self.assertEqual(report["delta"]["added_edges"], 1)
            self.assertEqual(report["edges"], 3)
            self.assertEqual(len(base.schema["data"]), 2)


class IncrementalHttpTests(unittest.TestCase):
    def test_snapshot_lifecycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with running(create_server(Engine(KB), 0, root)) as port:
                def send(endpoint, payload=None, token="", status=200):
                    headers = {"X-Library": token, "Content-Type": "application/json"}
                    conn = HTTPConnection("127.0.0.1", port, timeout=5)
                    try:
                        conn.request("GET" if payload is None else "POST", endpoint,
                                     json.dumps(payload) if payload is not None else None, headers)
                        reply = conn.getresponse()
                        value = json.loads(reply.read())
                        self.assertEqual(reply.status, status, value)
                        return value
                    finally:
                        conn.close()

                data = upload("二次型是最优化的先修课。")
                send("/build", data, "../bad", 400)
                send("/build", data, "0"*32, 404)
                d1 = send("/build", data, "default")
                self.assertEqual(d1["delta"]["added_nodes"], 1)
                save = {"draft": d1["draft"], "selected": [0]}
                send("/publish", save, "0"*32, 400)
                v1 = send("/publish", save)
                self.assertEqual(v1["base_library"], "default")
                self.assertEqual(v1["edges"], 17)
                one = v1["library"]
                more = upload("最优化是算法实验的先修课。", "补充.txt")
                d2 = send("/build", more, one)
                v2 = send("/publish", {"draft": d2["draft"], "selected": [0]}, one)
                two = v2["library"]
                self.assertNotEqual(one, two)
                self.assertEqual(v2["base_library"], one)
                q = {"question": "二次型与算法实验的关系是什么？"}
                self.assertEqual(send("/chat", q, two)["required"], ["G17", "G18"])
                self.assertEqual(send("/chat", q, one)["status"], "insufficient")
                self.assertEqual(send("/health", token="default")["nodes"], len(KB.nodes))
                noop = send("/build", more, two)
                self.assertEqual(noop["edges"], [])
                same = send("/publish", {"draft": noop["draft"], "selected": []})
                self.assertEqual(same["library"], two)
                self.assertEqual(len(list(root.iterdir())), 2)
                send("/publish", {"draft": noop["draft"], "selected": []}, status=400)
            self.assertEqual(len(Knowledge.load(root / two).nodes), len(KB.nodes)+2)
