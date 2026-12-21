"""本机 API 的候选预览与建库。客户端只能提交本次抽取的编号，不能指定文件系统路径。"""
import base64
import binascii
import re
import secrets
import threading
from collections import OrderedDict
from functools import lru_cache
from time import monotonic

from .builder import build
from .engine import Engine
from .knowledge import Knowledge


def decode_files(data):
    if not isinstance(data, list) or not 1 <= len(data) <= 20:
        raise ValueError("请选择 1 到 20 个文件。")
    for item in data:
        if (not isinstance(item, dict) or not isinstance(item.get("name"), str)
                or not isinstance(item.get("content"), str)):
            raise ValueError("上传格式无效。")
        try:
            raw = base64.b64decode(item["content"], validate=True)
            item["name"].encode("utf8")
        except (ValueError, binascii.Error):
            raise ValueError("文件名或内容编码无效。") from None
        yield item["name"], raw


class Libraries:
    def __init__(self, initial, root):
        self.initial = initial
        self.root = root
        self.lock = threading.Lock()
        self.busy = threading.Lock()
        self.drafts = OrderedDict()
        self.engine = lru_cache(maxsize=4)(self._load)

    def _load(self, token):
        if not token:
            return self.initial
        if not re.fullmatch("[0-9a-f]{32}", token):
            raise ValueError("知识库编号无效。")
        path = self.root / token
        if not path.is_dir() or path.resolve().parent != self.root.resolve():
            raise ValueError("知识库不存在。")
        return Engine(Knowledge.load(path), self.initial.model)

    def preview(self, data):
        online = data.get("online", False)
        if type(online) is not bool or (online and not self.initial.model):
            raise ValueError("请先使用 --online 配置模型。")
        if not self.busy.acquire(blocking=False):
            raise ValueError("另一个建图任务正在运行，请稍后再试。")
        try:
            draft = build(decode_files(data.get("files")), self.initial.model if online else None)
        finally:
            self.busy.release()
        token = secrets.token_hex(16)
        with self.lock:
            self.drafts[token] = monotonic(), draft
            while len(self.drafts) > 4:
                self.drafts.popitem(last=False)
        return {"draft": token, **draft.preview()}

    def publish(self, data):
        token, selected = data.get("draft"), data.get("selected")
        if not isinstance(token, str) or not isinstance(selected, list):
            raise ValueError("请先预览并勾选候选关系。")
        with self.lock:
            if token not in self.drafts or monotonic() - self.drafts[token][0] > 1800:
                raise ValueError("预览已失效，请重新抽取。")
            _, draft = self.drafts[token]
            library = secrets.token_hex(16)
            kb = draft.publish(self.root / library, selected)
            del self.drafts[token]
        return {"library": library, "nodes": len(kb.nodes), "edges": len(selected)}
