"""把本地文件切为带定位信息的正文块。PDF 不进行 OCR。"""
import re
import threading
from dataclasses import dataclass
from pathlib import Path

PDF_LOCK = threading.Lock()
MAX_BYTES = 20 * 1024 * 1024
MAX_CHARS = 500_000
BLOCK_SIZE = 1200


@dataclass(frozen=True)
class Block:
    id: str
    source: str
    text: str


def pages(name, raw):
    ext = Path(name).suffix.lower()
    if ext in (".txt", ".md", ".markdown"):
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise ValueError(f"{name} 需要保存为 UTF-8。") from None
        if "\x00" in text:
            raise ValueError("检测到二进制数据，请选择 UTF-8 文本。")
        yield "", text.replace("\r\n", "\n").replace("\r", "\n")
        return
    if ext != ".pdf":
        raise ValueError("只支持 TXT、Markdown 或文字版 PDF。")
    try:
        import pymupdf
    except ImportError:
        raise ValueError("PDF 解析需要 PyMuPDF，请运行 python -m pip install pymupdf") from None
    # PyMuPDF 不支持同一进程内多线程同时解析。
    with PDF_LOCK:
        try:
            with pymupdf.open(stream=raw, filetype="pdf") as doc:
                if doc.needs_pass:
                    raise ValueError("请先解锁 PDF。")
                if len(doc) > 300:
                    raise ValueError("单份 PDF 最多 300 页，请拆分文件。")
                for i, page in enumerate(doc, 1):
                    # 按原文块处理换行，避免左右栏同行串接。
                    parts = []
                    for block in page.get_text("blocks"):
                        if block[6] != 0:
                            continue
                        text = re.sub(r"(?<=[A-Za-z])-\n(?=[a-z])", "", block[4])
                        text = re.sub(r"(?<=[一-鿿])\n(?=[一-鿿])", "", text)
                        parts.append(" ".join(text.split()))
                    yield f"第 {i} 页 · ", "\n".join(parts)
        except ValueError:
            raise
        except Exception:
            raise ValueError(f"{name} 无法解析，请检查 PDF 是否损坏。") from None


def split_text(text):
    """优先在段落或句末切分，超长单句才硬切。"""
    start = 0
    while start < len(text):
        end = min(start + BLOCK_SIZE, len(text))
        if end < len(text):
            split = max(text.rfind(ch, start + BLOCK_SIZE // 2, end)
                        for ch in ("\n", "。", "！", "？", ". ", "；"))
            if split >= 0:
                end = split + 1
        piece = text[start:end].strip()
        if piece:
            yield piece
        start = end


def read_documents(files):
    blocks, warnings, names = [], [], set()
    size = length = 0
    for name, raw in files:
        if (not name or len(name) > 200 or re.search(r"[/\\\x00-\x1f]", name)
                or name.casefold() in names):
            raise ValueError("文件名无效或重复，请使用不同的文件名。")
        names.add(name.casefold())
        size += len(raw)
        if size > MAX_BYTES or len(names) > 20:
            raise ValueError("一次最多 20 份文件，合计不超过 20 MiB。")
        first = len(blocks)
        for page, text in pages(name, raw):
            length += len(text)
            if length > MAX_CHARS:
                raise ValueError("文字超过 50 万字符，请分批处理。")
            if not text.strip() and page:
                warnings.append(f"{name} · {page}未读到文字，已跳过。")
            for number, value in enumerate(split_text(text), 1):
                source = f"{name} · {page}第 {number} 段"
                blocks.append(Block(f"D{len(blocks)+1:04d}", source, value))
        if first == len(blocks):
            raise ValueError(f"{name} 没有可提取的文字。扫描件请先做 OCR。")
    if not blocks:
        raise ValueError("请添加至少一份文档。")
    return blocks, warnings


def local_files(paths):
    for path in paths:
        with path.open("rb") as file:
            yield path.name, file.read(MAX_BYTES + 1)
