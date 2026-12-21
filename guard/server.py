"""仅监听本机的 JSON API。按启动参数显式允许开发环境的跨域请求。"""
import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from .libraries import Libraries
from .model import ModelError

ROUTES = {"/health": "GET", "/chat": "POST", "/build": "POST", "/publish": "POST"}


def create_server(engine, port, root=None, *, origins=()):
    origins = frozenset(origins)
    for origin in origins:
        match = re.fullmatch(r"https?://(?:localhost|127\.0\.0\.1)(?::([1-9][0-9]{0,4}))?", origin)
        if not match or int(match[1] or 0) > 65535:
            raise ValueError("--allow-origin 需要完整本机来源，例如 http://localhost:5173，不带路径或尾斜线。")
    libraries = Libraries(engine, root or Path.cwd() / "private")

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(15)

        def reply(self, data, code=200):
            content = b"" if code == 204 else json.dumps(data, ensure_ascii=False).encode()
            self.send_response(code)
            if code != 204:
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Vary", "Origin")
            origin = self.headers.get("Origin")
            if origin and self.allowed():
                self.send_header("Access-Control-Allow-Origin", origin)
                if code == 204:
                    self.send_header("Access-Control-Allow-Methods", ROUTES[self.path])
                    self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Library")
            self.end_headers()
            if content:
                self.wfile.write(content)

        def allowed(self):
            host = self.headers.get("Host")
            origin = self.headers.get("Origin")
            return host in (f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}") and (
                origin is None or origin == f"http://{host}" or origin in origins)

        def do_OPTIONS(self):
            if not self.allowed():
                return self.reply({"error": "请求来源未获允许"}, 403)
            if self.path not in ROUTES:
                return self.reply({"error": "未知路径"}, 404)
            headers = self.headers.get("Access-Control-Request-Headers", "")
            requested = {h.strip().lower() for h in headers.split(",") if h.strip()}
            if (self.headers.get("Access-Control-Request-Method") != ROUTES[self.path]
                    or not requested <= {"content-type", "x-library"}):
                return self.reply({"error": "不支持的跨域方法或请求头"}, 403)
            self.reply(None, 204)

        def active_engine(self):
            token = self.headers.get("X-Library", "")
            if token and token != "default" and not re.fullmatch("[0-9a-f]{32}", token):
                self.reply({"error": "知识库编号格式无效。"}, 400)
                return None
            try:
                return libraries.engine(token)
            except (ValueError, OSError):
                self.reply({"error": "无法打开指定知识库。"}, 404)
                return None

        def send_error(self, code, message=None, explain=None):
            # 禁止标准库为未支持的方法生成 HTML 错误页面。
            if not hasattr(self, "headers"):
                self.close_connection = True
                return
            self.reply({"error": "不支持的请求方法" if code == 501 else "请求无效"}, code)

        def do_GET(self):
            if not self.allowed():
                return self.reply({"error": "请求来源未获允许"}, 403)
            if self.path == "/health":
                active = self.active_engine()
                if active is None:
                    return
                return self.reply({"online": active.model is not None, "nodes": len(active.kb.nodes),
                                   "evidence": len(active.kb.items)})
            self.reply({"error": "未知路径"}, 404)

        def do_POST(self):
            if not self.allowed():
                return self.reply({"error": "请求来源未获允许"}, 403)
            if ROUTES.get(self.path) != "POST":
                return self.reply({"error": "未知路径"}, 404)
            if self.headers.get_content_type() != "application/json":
                return self.reply({"error": "需要 application/json"}, 415)
            try:
                size = int(self.headers.get("Content-Length", "0"))
                limit = {"/build": 28 * 1024 * 1024, "/publish": 65536, "/chat": 16384}[self.path]
                if not 0 < size <= limit:
                    return self.reply({"error": "请求体为空或过大"}, 413)
                data = json.loads(self.rfile.read(size).decode("utf-8"))
                if not isinstance(data, dict):
                    raise ValueError
                if self.path in ("/build", "/publish"):
                    parent = self.headers.get("X-Library", "")
                    if self.path == "/build" and parent and self.active_engine() is None:
                        return
                    try:
                        action = libraries.preview if self.path == "/build" else libraries.publish
                        output = action(data, parent)
                    except ModelError as exc:
                        return self.reply({"error": str(exc)}, 502)
                    except ValueError as exc:
                        return self.reply({"error": str(exc)}, 400)
                    except OSError:
                        return self.reply({"error": "知识库保存失败，请检查目录权限。"}, 500)
                    return self.reply(output)
                if not set(data) <= {"question", "focus"}:
                    raise ValueError
                data.get("question", "").encode("utf-8")
                active = self.active_engine()
                if active is None:
                    return
                response = active.chat(data.get("question"), data.get("focus", ""))
            except (ValueError, AttributeError, RecursionError):
                message = "请检查 question 和 focus 的格式、长度及实体名。" if self.path == "/chat" else "请提交有效的 JSON 对象。"
                return self.reply({"error": message}, 400)
            self.reply(response, 502 if response["status"] == "model_error" else 200)

        def log_message(self, *args):
            pass

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)
