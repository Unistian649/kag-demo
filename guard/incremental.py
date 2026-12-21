"""增量导入的差异计算。旧库只读，不重排边，也不复用已分配的正文编号。"""
import hashlib
import json
import re
from copy import deepcopy
from dataclasses import replace

from .knowledge import Knowledge, name_key


def fingerprint(block, method):
    # 包含位置，保证相同原句在不同资料中出现时可以分别溯源。
    parts = ["extract-v1", method, block.source, block.text]
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()


def pending_blocks(blocks, base, method):
    seen = set(base.schema.get("processed_blocks", [])) if base else set()
    last = max((int(k[1:]) for k in base.items if re.fullmatch(r"D[0-9]+", k)), default=0) if base else 0
    pending, keys = [], {}
    for block in blocks:
        digest = fingerprint(block, method)
        if digest in seen:
            continue
        key = f"D{last + len(pending) + 1:04d}"
        keys[key] = digest
        pending.append(replace(block, id=key))
    return pending, keys


class Difference:
    def __init__(self, base: Knowledge | None, *, has_pending=True):
        self.base = base
        self.existing = {}
        self.supports = set()
        self.names = {}
        self.duplicates = 0
        if base and has_pending:
            for node in base.nodes:
                self.names.setdefault(name_key(node), set()).add(node)
            for i, row in enumerate(base.schema["data"], 1):
                edge = base.items[f"G{i}"]
                key = (edge.nodes[0], edge.relation, edge.nodes[1])
                self.existing[key] = i
                for ref in row.get("supports", []):
                    self.supports.add((key, base.items[ref["id"]].source, ref["quote"]))

    def canonical(self, name):
        key = name_key(name)
        options = self.names.get(key)
        if not options and self.base:
            options = self.base.names.get(key)
        if not options:
            self.names[key] = {name}
            return name
        if len(options) > 1:
            raise ValueError(f"实体“{name}”在原库中存在歧义，请改用全称。")
        return next(iter(options))

    def candidate(self, fact, block, edges):
        a, b = self.canonical(fact.head), self.canonical(fact.tail)
        if a == b:
            return
        key = (a, fact.relation, b)
        signature = (key, block.source, fact.quote)
        if signature in self.supports:
            self.duplicates += 1
            return
        self.supports.add(signature)
        edge = edges.setdefault(key, {"head": a, "relation": fact.relation, "tail": b,
                                      "source": block.source, "supports": []})
        edge["supports"].append({"id": block.id, "quote": fact.quote})

    def index(self, edge):
        return self.existing.get((edge["head"], edge["relation"], edge["tail"]))

    def summary(self, rows, skipped):
        nodes = {e[k] for e in rows for k in ("head", "tail")}
        updated = sum(self.index(e) is not None for e in rows)
        return {
            "added_nodes": len(nodes - (self.base.nodes if self.base else set())),
            "added_edges": len(rows) - updated,
            "updated_edges": updated,
            "added_chunks": len({ref["id"] for e in rows for ref in e["supports"]}),
            "added_supports": sum(len(e["supports"]) for e in rows),
            "skipped_blocks": skipped,
            "duplicate_supports": self.duplicates,
        }

    def merge(self, rows, chunks, processed):
        schema = deepcopy(self.base.schema) if self.base else {"relation_types": [], "data": []}
        schema["relation_types"].extend(sorted({e["relation"] for e in rows} - set(schema["relation_types"])))
        schema["processed_blocks"] = sorted(set(schema.get("processed_blocks", [])) | processed)
        for row in rows:
            index = self.index(row)
            if index is None:
                new_id = f"G{len(schema['data']) + 1}"
                if self.base and new_id in self.base.items:
                    raise ValueError(f"新增边编号 {new_id} 与旧正文编号冲突，请先调整旧库。")
                schema["data"].append(deepcopy(row))
                continue
            old = schema["data"][index - 1]
            if "supports" not in old:
                # 旧版手工边没有原句。保存其原标注，新引用的来源必须与原句一致。
                old["original_source"] = self.base.items[f"G{index}"].source
                old["source"] = row["source"]
                old["supports"] = []
            old["supports"].extend(deepcopy(row["supports"]))
        if self.base:
            chunks = deepcopy(self.base.chunks) + chunks
        return Knowledge(schema, chunks), schema, chunks
