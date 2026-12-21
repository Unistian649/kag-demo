"""先确定查询需要的结构证据，再补充正文。"""
import re
from dataclasses import dataclass

from .knowledge import Ambiguous, Evidence, Knowledge, tokens

FOLLOW = re.compile(r"^(那|它|该|这个|这章|其|上面|还有|接着)|^(怎么求|有什么用|需要先学)")
PRE = re.compile("先修|前置|先学|先掌握|之前|基础课|先了解|学前")
LINK = re.compile("关系|关联|联系|路径|连接|依赖|先后|顺序")
BELONG = re.compile("包含|属于|哪门课|哪些章|所属|包括哪些章")
FILLER = re.compile("是什么|什么是|有哪些|为什么|请问|介绍一下|怎么|如何|哪些|什么|一个|多少|可以|有什么|需要|一下|关于")


@dataclass
class Selection:
    nodes: list[str]
    items: list[Evidence]
    required: list[str]
    reason: str = ""
    intent: str = "content"


def retrieve(kb: Knowledge, question: str, focus: str = "", *, hops=4, limit=8) -> Selection:
    try:
        nodes = kb.locate(question)
        # 自动建图可能把“关系”本身也识别为节点。区分查询词与实体名。
        if len(nodes) > 1:
            nodes = [n for n in nodes if not (
                n in ("关系", "联系", "关联", "路径") and
                re.search(r"(?:什么|何|的|有无|有)" + n, question))]
    except Ambiguous as exc:
        return Selection([], [], [], str(exc))
    if focus and FOLLOW.search(question) and (not nodes or "它" in question):
        nodes = list(dict.fromkeys([focus, *nodes]))
    if len(nodes) > 3:
        return Selection(nodes, [], [], "一次最多查询三个实体，请拆分问题。")

    pre = bool(PRE.search(question))
    link = bool(LINK.search(question))
    belong = bool(BELONG.search(question))
    if not nodes:
        if pre or link or belong:
            return Selection([], [], [], "没有定位到要查询的实体，请补充名称。")
        # 文本兜底只接受至少两个有区分度的词项，不能凭一个通用词命中。
        terms = set(tokens(FILLER.sub(" ", question)))
        docs = []
        for key in kb.index.rank(question):
            item = kb.items[key]
            hits = terms.intersection(tokens(item.text))
            if not item.relation and len(hits) >= max(2, 0.6 * len(terms)):
                docs.append(item)
        if not docs:
            return Selection([], [], [], "资料中没有匹配到足够的证据。")
        return Selection([], docs[:min(3, limit)], [], intent="text")

    required = []
    intent = "content"
    named = [r for r in kb.relations if r not in ("包含", "先修") and r in question]
    if len(nodes) >= 2 and (link or pre or belong or named):
        if len(nodes) != 2:
            return Selection(nodes, [], [], "请指定两个需要查找路径的实体。")
        a, b = nodes
        relation = "先修" if pre else "包含" if belong else named[0] if len(named) == 1 and not link else None
        paths = [kb.path(a, b, hops, relation), kb.path(b, a, hops, relation)]
        required = min(filter(bool, paths), key=len, default=[])
        intent = "path"
    elif pre:
        required = kb.prerequisites(nodes[0], hops, limit)
        intent = "prerequisites"
    elif belong:
        n = nodes[0]
        incoming = re.search("属于|哪门课|所属", question)
        edges = kb.incoming if incoming else kb.outgoing
        required = [e.id for e in edges.get(n, ()) if e.relation == "包含"]
        intent = "membership"
    elif link and len(nodes) == 1 and not named:
        return Selection(nodes, [], [], "没有定位到关系的另一端，请给出两个实体的名称。")
    elif named:
        n = nodes[0]
        adjacent = [*kb.outgoing.get(n, ()), *kb.incoming.get(n, ())]
        required = list(dict.fromkeys(e.id for e in adjacent if e.relation in named))
        if required:
            intent = "relation"

    if intent != "content" and not required:
        return Selection(nodes, [], [], "图谱中未找到所需的有向关系，无法据此作答。")
    if len(required) > limit:
        return Selection(nodes, [], [], "相关边超出证据预算，请缩小查询范围。")

    chosen = list(required)
    chosen.extend(kb.items[key].chunk_id for key in required if kb.items[key].chunk_id)
    # 先保证路径上各边的主要依据有机会入选，再补充增量导入的其他出处。
    for key in required:
        chosen.extend(kb.support_ids[key][1:])
    ranked = kb.index.rank(question)
    priority = {key: i for i, key in enumerate(ranked)}
    associated = [*nodes]
    for key in required:
        associated.extend(kb.items[key].nodes)
    extras = []
    for node in dict.fromkeys(associated):
        docs = sorted(kb.by_node.get(node, ()), key=lambda k: priority.get(k, len(ranked)))
        if not docs and intent == "content":
            return Selection(nodes, [], [], f"只有图谱结构，缺少“{node}”的正文依据。")
        if docs:
            chosen.append(docs[0])
            extras.extend(docs[1:])
    chosen.extend(sorted(extras, key=lambda k: priority.get(k, len(ranked)))[:3])
    ids = list(dict.fromkeys(chosen))[:limit]
    return Selection(nodes, [kb.items[k] for k in ids], required, intent=intent)
