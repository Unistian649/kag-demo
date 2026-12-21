import argparse
import getpass
import json
import os
import sys
from pathlib import Path

from .engine import Engine
from .knowledge import Knowledge
from .model import ChatModel, ModelError
from .server import create_server


def connect():
    if not sys.stdin.isatty():
        return ChatModel.from_env()
    base = os.getenv("KAG_BASE_URL") or input("模型服务地址（含版本路径，例如 https://example.org/v1）> ")
    name = os.getenv("KAG_MODEL") or input("模型名称 > ")
    key = os.getenv("KAG_API_KEY") or getpass.getpass("API Key（隐藏输入，本地免密可留空）> ")
    return ChatModel(base.strip(), name.strip(), key.strip())


def show(result):
    print(f"\n[{result['status']}] {result['answer']}")
    for item in result["evidence"]:
        print(f"  [{item['id']}] {item['text']}\n      {item['source']}")
        if item.get("quote"):
            print(f"      原句 [{item['chunk_id']}] {item['quote']}")


def build_cli(argv):
    from .builder import build
    from .documents import local_files

    parser = argparse.ArgumentParser(prog="python -m guard build", description="从 TXT、Markdown 或文字版 PDF 建图")
    parser.add_argument("files", nargs="+", type=Path)
    parser.add_argument("--base", type=Path, help="基于已有知识库做增量抽取，原库保持不变")
    parser.add_argument("--out", type=Path, help="新的知识库目录，省略时只预览")
    parser.add_argument("--online", action="store_true", help="把文档段落发给模型抽取和核验，默认仅本地规则")
    parser.add_argument("--max-blocks", type=int, default=24, help="在线抽取的最大段数，每段至多两次请求")
    args = parser.parse_args(argv)
    try:
        if args.out and args.out.exists():
            raise ValueError("输出目录已存在，请使用新目录。")
        def report(i, count):
            print(f"处理第 {i}/{count} 段", file=sys.stderr, flush=True)
        base = Knowledge.load(args.base) if args.base else None
        draft = build(local_files(args.files), connect() if args.online else None, base=base,
                      max_blocks=args.max_blocks, progress=report if args.online else None)
        if args.out:
            if args.base:
                delta = draft.summary()
                print(f"跳过 {draft.skipped} 个未变化的段落，新增 {delta['added_nodes']} 个实体、"
                      f"{delta['added_edges']} 条关系，补充 {delta['updated_edges']} 条旧关系的依据。")
            if draft.unchanged:
                print("没有新增关系或出处，继续使用原库，未创建新目录。")
            else:
                kb = draft.publish(args.out, parent=args.base.name if args.base else None)
                print(f"已生成 {args.out.resolve()}，{len(kb.nodes)} 个实体，{len(kb.schema['data'])} 条关系。")
            print(f"已过滤 {draft.rejected} 条模型候选。")
            for warning in draft.warnings:
                print(warning)
        else:
            print(json.dumps(draft.preview(), ensure_ascii=False, indent=2))
    except (ValueError, OSError, ModelError) as exc:
        parser.error(str(exc))


def main():
    if sys.argv[1:2] == ["build"]:
        return build_cli(sys.argv[2:])
    parser = argparse.ArgumentParser(description="雏雁 · 图谱证据问答",
                                     epilog="自动建图请用 python -m guard build --help")
    parser.add_argument("--kb", type=Path, default=Path(__file__).resolve().parents[1] / "example")
    parser.add_argument("--online", action="store_true", help="显式启用环境变量配置的模型服务")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--allow-origin", action="append", default=[], metavar="ORIGIN",
                        help="允许本机开发服务跨域请求，例如 http://localhost:5173，可重复指定")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("command", choices=["check", "ask", "chat", "serve"])
    parser.add_argument("question", nargs="?")
    args = parser.parse_args()
    try:
        kb = Knowledge.load(args.kb)
        if args.command == "check":
            edges = sum(bool(item.relation) for item in kb.items.values())
            print(f"节点 {len(kb.nodes)}，边 {edges}，正文 {len(kb.items)-edges}")
            print("缺少正文", sorted(kb.nodes - kb.by_node.keys()))
            print("重名别名", sorted(k for k, v in kb.names.items() if len(v) > 1))
            return
        app = Engine(kb, connect() if args.online else None)
        if args.command == "serve":
            with create_server(app, args.port, origins=args.allow_origin) as server:
                print(f"API http://127.0.0.1:{server.server_port}/health  按 Ctrl+C 停止", flush=True)
                server.serve_forever()
        elif args.command == "ask":
            result = app.chat(args.question)
            if args.json:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            else:
                show(result)
            if result["status"] == "model_error":
                raise SystemExit(1)
        else:
            focus = ""
            print("输入问题开始对话，/reset 清空上下文，/quit 退出。")
            while True:
                q = input("你 > ").strip()
                if q == "/quit":
                    break
                if q == "/reset":
                    focus = ""
                elif q:
                    result = app.chat(q, focus)
                    show(result)
                    focus = result["focus"]
    except (EOFError, KeyboardInterrupt):
        pass
    except (ValueError, OSError, OverflowError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    main()
