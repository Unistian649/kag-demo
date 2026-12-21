"""读取两个 JSON 文件，构造有向多关系图、别名索引和文本倒排索引。"""
import json
import math
import re
import unicodedata
from collections import Counter, defaultdict, deque
from copy import deepcopy
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
from pathlib import Path


def normalize(value: str) -> str:
    return unicodedata.normalize("NFKC", value).casefold().strip()


def name_key(value: str) -> str:
    return re.sub(r"\s+", " ", normalize(value))


def tokens(value: str) -> list[str]:
    """中文相邻二字组，英文及数字按词。避免单个汉字造成大量误召回。"""
    result = []
    for word in re.findall(r"[\u3400-\u9fff]+|[a-z0-9]+", normalize(value)):
        if word.isascii():
            result.append(word)
        else:
            result.extend(word[i:i+2] for i in range(len(word) - 1))
    return result


@dataclass(frozen=True)
class Evidence:
    id: str
    text: str
    source: str
    nodes: tuple[str, ...]
    relation: str = ""
    quote: str = ""
    chunk_id: str = ""


class TextIndex:
    """BM25，文档长度按 tokens 计算。"""

    def __init__(self, items):
        self.postings = defaultdict(dict)
        self.lengths = {}
        for item in items:
            counts = Counter(tokens(item.text))
            self.lengths[item.id] = sum(counts.values())
            for token, count in counts.items():
                self.postings[token][item.id] = count
        self.size = len(self.lengths)
        self.avg = sum(self.lengths.values()) / max(1, self.size) or 1

    def rank(self, query: str) -> list[str]:
        scores = Counter()
        for token in sorted(set(tokens(query))):
            docs = self.postings.get(token, {})
            idf = math.log(1 + (self.size - len(docs) + 0.5) / (len(docs) + 0.5))
            for key, freq in docs.items():
                norm = 0.25 + 0.75 * self.lengths[key] / self.avg
                scores[key] += idf * freq * 2.2 / (freq + 1.2 * norm)
        return [key for key, _ in scores.most_common()]


def field(row, key, limit=160):
    value = row.get(key) if isinstance(row, dict) else None
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError(f"{key} 需要非空字符串，长度不超过 {limit}")
    return value.strip()


def strings(values, key):
    if not isinstance(values, list) or not values:
        raise ValueError(f"{key} 需要非空数组")
    return [field({key: value}, key) for value in values]


class Knowledge:
    @classmethod
    def load(cls, directory: Path):
        def read(name):
            return json.loads((directory / name).read_text(encoding="utf-8-sig"))
        return cls(read("schema.json"), read("chunks.json"))

    def __init__(self, schema, chunks):
        if not isinstance(schema, dict) or not isinstance(chunks, list):
            raise ValueError("schema 应为对象，chunks 应为数组")
        processed = schema.get("processed_blocks", [])
        if not isinstance(processed, list) or not all(
                isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value) for value in processed):
            raise ValueError("processed_blocks 中的段落指纹格式无效")
        relations = set(strings(schema.get("relation_types"), "relation_types"))
        rows = schema.get("data")
        if not isinstance(rows, list) or not rows:
            raise ValueError("schema.data 需要非空三元组数组")
        self.items: dict[str, Evidence] = {}
        self.outgoing = defaultdict(list)
        self.incoming = defaultdict(list)
        self.by_node = defaultdict(list)
        self.nodes = set()
        self.relations = relations
        self.support_ids = {}
        prerequisites = TopologicalSorter()
        seen = set()
        for i, row in enumerate(rows, 1):
            a, r, b = (field(row, k) for k in ("head", "relation", "tail"))
            if r not in relations or (a, r, b) in seen:
                raise ValueError(f"第 {i} 条边关系未声明或三元组重复")
            seen.add((a, r, b))
            source = field(row, "source", 500) if "source" in row else f"schema.json / data[{i-1}]"
            refs = row.get("supports", [])
            if not isinstance(refs, list) or ("supports" in row and not refs):
                raise ValueError(f"G{i} 的原句列表为空或格式无效")
            edge = Evidence(f"G{i}", f"{a} --{r}--> {b}", source, (a, b), r,
                            field(refs[0], "quote", 500) if refs else "",
                            field(refs[0], "id") if refs else "")
            self.nodes.update((a, b))
            self.items[edge.id] = edge
            self.outgoing[a].append(edge)
            self.incoming[b].append(edge)
            if r == "先修":
                prerequisites.add(b, a)

        try:
            prerequisites.prepare()
        except CycleError as exc:
            raise ValueError(f"先修关系存在循环 {exc.args[1]}") from None

        for row in chunks:
            key = field(row, "id")
            if not re.fullmatch(r"[\w.-]{1,64}", key) or key in self.items:
                raise ValueError(f"无效或重复的证据 ID {key}")
            nodes = tuple(dict.fromkeys(strings(row.get("nodes", [row.get("node")]), "nodes")))
            if not set(nodes) <= self.nodes:
                raise ValueError(f"{key} 关联了图中不存在的节点")
            doc = Evidence(key, field(row, "text", 2000), field(row, "source", 500), nodes)
            self.items[key] = doc
            for n in nodes:
                self.by_node[n].append(key)

        aliases = schema.get("aliases", {})
        if not isinstance(aliases, dict) or not set(aliases) <= self.nodes:
            raise ValueError("aliases 需要以已存在的节点名为键")
        self.names = defaultdict(set)
        for n in sorted(self.nodes):
            core = re.sub(r"^(第[\d一二三四五六七八九十]+章|附录\d+)\s*", "", n)
            names = [n, core]
            if core != n:
                names.extend(x for x in re.split("[、，,与及和]", core) if len(x) >= 2)
            if n in aliases:
                names.extend(strings(aliases[n], "aliases"))
            for name in names:
                if normalize(name):
                    self.names[name_key(name)].add(n)
        # 已声明的唯一别名也可出现在原句中。两个实体共用的别名不能证明其中任何一个。
        spellings = {n: {name_key(n)} for n in self.nodes}
        for name, options in self.names.items():
            if len(options) == 1:
                spellings[next(iter(options))].add(name)
        for i, row in enumerate(rows, 1):
            edge = self.items[f"G{i}"]
            ids = {}
            for ref in row.get("supports", []):
                doc = self.items.get(field(ref, "id"))
                quote = field(ref, "quote", 500)
                flat = name_key(quote)
                if (not doc or doc.relation or quote not in doc.text
                        or not set(edge.nodes) <= set(doc.nodes)
                        or any(not any(alias in flat for alias in spellings[n]) for n in edge.nodes)
                        or (doc.id == edge.chunk_id and doc.source != edge.source)):
                    raise ValueError(f"G{i} 的出处、原句或实体与正文不一致")
                ids[doc.id] = None
            self.support_ids[edge.id] = tuple(ids)
        # 保存原始字段（包括旧版自定义属性），合并时只修改副本。
        self.schema = deepcopy(schema)
        self.chunks = deepcopy(chunks)
        self.index = TextIndex(self.items.values())

    def locate(self, query: str) -> list[str]:
        """最长匹配优先。同一别名若对应两个节点，要求用户消歧。"""
        text = name_key(query)
        spans = []
        for name in self.names:
            pattern = re.escape(name)
            if name[0].isascii() and name[0].isalnum():
                pattern = r"(?<![a-z0-9])" + pattern
            if name[-1].isascii() and name[-1].isalnum():
                pattern += r"(?![a-z0-9])"
            for match in re.finditer(pattern, text):
                spans.append((match.start(), -len(name), name))
        end, found = 0, []
        for start, _, name in sorted(spans):
            if start < end:
                continue
            options = self.names[name]
            if len(options) > 1:
                raise Ambiguous(f"“{name}”可能指{'、'.join(sorted(options))}，请使用全称。")
            node = next(iter(options))
            if node not in found:
                found.append(node)
            end = start + len(name)
        return found

    def path(self, start, target, hops, relation=None):
        """有向 BFS。绝不把共同父节点当成两个子节点间的依赖。"""
        queue = deque([(start, [])])
        seen = {start}
        while queue:
            node, path = queue.popleft()
            if len(path) >= hops:
                continue
            for edge in self.outgoing.get(node, ()):
                nxt = edge.nodes[1]
                if nxt in seen or (relation and edge.relation != relation):
                    continue
                extended = path + [edge.id]
                if nxt == target:
                    return extended
                seen.add(nxt)
                queue.append((nxt, extended))
        return []

    def prerequisites(self, node, hops, limit):
        """逐层查找先修入边，覆盖分支，去重并限制扩展。"""
        queue, seen, edges = deque([(node, 0)]), {node}, []
        while queue:
            current, depth = queue.popleft()
            if depth >= hops:
                continue
            for edge in self.incoming.get(current, ()):
                if edge.relation != "先修":
                    continue
                edges.append(edge.id)
                if len(edges) > limit:
                    return edges
                parent = edge.nodes[0]
                if parent not in seen:
                    seen.add(parent)
                    queue.append((parent, depth + 1))
        return edges[::-1]


class Ambiguous(ValueError):
    pass
