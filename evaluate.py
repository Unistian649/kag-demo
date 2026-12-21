"""用相同语料和相同条数上限，比较文本排序和图谱混合检索。"""
import argparse
import json
from collections import defaultdict
from pathlib import Path

from guard.knowledge import Knowledge
from guard.retrieval import retrieve


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--kb", type=Path, default=Path(__file__).parent / "example")
    parser.add_argument("--top", type=int, choices=range(1, 17), default=8)
    args = parser.parse_args()
    kb = Knowledge.load(args.kb)
    cases = json.loads((args.kb / "cases.json").read_text(encoding="utf8"))
    counts = defaultdict(lambda: [0, 0, 0])
    for case in cases:
        question, gold = case["question"], case["gold"]
        for option in gold:
            if not option or not set(option) <= kb.items.keys():
                raise ValueError(f"请检查标准证据 ID，题目为 {question}")

        def hit(ids):
            return any(set(option) <= set(ids) for option in gold) if gold else not ids

        lexical = kb.index.rank(question)[:args.top]
        hybrid = [e.id for e in retrieve(kb, question, limit=args.top).items][:args.top]
        row = counts[case["kind"]]
        row[0] += int(hit(lexical))
        row[1] += int(hit(hybrid))
        row[2] += 1
        print(question, "\n  BM25", lexical, "\n  图谱", hybrid)
    print(f"\n完整证据命中题数（最多 {args.top} 条），无答案题单独统计空检索数")
    for name, (text, graph, n) in counts.items():
        print(f"{name}    BM25 {text}/{n}    图谱混合 {graph}/{n}")


if __name__ == "__main__":
    main()
