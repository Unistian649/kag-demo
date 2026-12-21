"""建图事务。候选边、原句、分段绑定在一起，只有完整通过索引校验才发布。"""
import json
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from .documents import Block, read_documents
from .extract import model_facts, rules
from .incremental import Difference, pending_blocks
from .knowledge import Knowledge
from .model import InvalidOutput, Model


@dataclass
class Draft:
    blocks: list[Block]
    edges: list[dict]
    warnings: list[str]
    method: str
    rejected: int
    diff: Difference
    fingerprints: dict[str, str]
    skipped: int

    @property
    def unchanged(self):
        return self.diff.base is not None and not self.edges

    def summary(self, selected=None):
        rows = self.edges if selected is None else [self.edges[i] for i in selected]
        return self.diff.summary(rows, self.skipped)

    def preview(self):
        sources = {b.id: b.source for b in self.blocks}
        result = {
            "blocks": len(self.blocks) + self.skipped,
            "method": self.method,
            "warnings": self.warnings,
            "rejected": self.rejected,
            "edges": [{**e, "supports": [{**s, "source": sources[s["id"]]} for s in e["supports"]]}
                      for e in self.edges],
        }
        if self.diff.base is not None:
            result["delta"] = self.summary()
            for edge in result["edges"]:
                index = self.diff.index(edge)
                edge["action"] = "extend" if index else "add"
                if index:
                    edge["existing_id"] = f"G{index}"
        return result

    def materialize(self, selected=None):
        if selected is None:
            selected = list(range(len(self.edges)))
        if not isinstance(selected, list) or not selected:
            raise ValueError("没有选中的关系。请补充明确陈述或切换抽取方式。")
        if (any(type(i) is not int or not 0 <= i < len(self.edges) for i in selected)
                or len(selected) != len(set(selected))):
            raise ValueError("选择的关系编号无效。")
        rows = [self.edges[i] for i in sorted(selected)]
        links = defaultdict(dict)
        quotes = defaultdict(dict)
        for edge in rows:
            for ref in edge["supports"]:
                quotes[ref["id"]][ref["quote"]] = None
                for key in ("head", "tail"):
                    links[ref["id"]][edge[key]] = None
        chunks = []
        for block in self.blocks:
            if block.id not in links:
                continue
            # 仅保留入选关系的原句，避免同一段落的其他陈述随之入库。
            sentences = sorted(quotes[block.id], key=block.text.index)
            text = "\n".join(sentences)
            chunks.append({"id": block.id, "source": block.source, "text": text,
                           "nodes": list(links[block.id])})
        # 部分勾选的段落下次仍可补录，不能把未入库的候选视为已完成。
        chosen = set(selected)
        partial = {ref["id"] for i, e in enumerate(self.edges) if i not in chosen for ref in e["supports"]}
        processed = {v for key, v in self.fingerprints.items() if key not in partial}
        return self.diff.merge(rows, chunks, processed)

    def publish(self, target: Path, selected=None, *, parent=None):
        if target.exists():
            raise ValueError("输出目录已存在，请换一个新目录以保留旧库。")
        kb, schema, chunks = self.materialize(selected)
        target.parent.mkdir(parents=True, exist_ok=True)
        # 同目录暂存，所有写入完成后一次重命名。目录名由 Web 服务端生成。
        with TemporaryDirectory(dir=target.parent, prefix=".building-") as tmp:
            folder = Path(tmp) / "ready"
            folder.mkdir()
            for name, data in (("schema", schema), ("chunks", chunks), ("report", {
                "method": self.method, "blocks": len(self.blocks) + self.skipped, "linked_blocks": len(chunks),
                "nodes": len(kb.nodes), "edges": len(schema["data"]), "candidates": len(self.edges),
                "rejected": self.rejected, "warnings": self.warnings,
                "delta": self.summary(selected), "base_library": parent,
            })):
                (folder / f"{name}.json").write_text(
                    json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            Knowledge.load(folder)
            folder.rename(target)
        return kb


def build(files, model: Model | None = None, *, base: Knowledge | None = None,
          max_blocks=24, progress=None) -> Draft:
    blocks, warnings = read_documents(files)
    method = "model" if model is not None else "rules"
    extractor = f"model:{getattr(model, 'name', type(model).__name__)}" if model is not None else method
    total = len(blocks)
    blocks, fingerprints = pending_blocks(blocks, base, extractor)
    skipped = total - len(blocks)
    if model is not None and len(blocks) > max_blocks:
        raise ValueError(f"共有 {len(blocks)} 段，超过在线预算 {max_blocks} 段，未调用模型。请拆分文档或调整 --max-blocks。")
    diff = Difference(base, has_pending=bool(blocks))
    edges = {}
    rejected = 0

    for i, block in enumerate(blocks, 1):
        if progress:
            progress(i, len(blocks))
        if model is not None:
            try:
                facts, dropped = model_facts(model, block.text)
            except InvalidOutput:
                raise ValueError(f"{block.source} 的模型输出无效，已停止建图。") from None
            rejected += dropped
        else:
            facts = rules(block.text)
        for fact in facts:
            diff.candidate(fact, block, edges)
        if len(edges) > 3000:
            raise ValueError("候选关系超过 3000 条，请拆分文档。")
    linked = {s["id"] for e in edges.values() for s in e["supports"]}
    if len(linked) < len(blocks):
        warnings.append(f"{len(blocks)-len(linked)} 段没有新的可用关系或出处。")
    diff.supports.clear()
    return Draft(blocks, list(edges.values()), warnings, method, rejected, diff, fingerprints, skipped)
