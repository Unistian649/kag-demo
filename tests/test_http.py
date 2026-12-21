import json
import threading
import unittest
from contextlib import contextmanager
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from guard.engine import Engine
from guard.knowledge import Knowledge
from guard.model import ChatModel
from guard.server import create_server

KB = Knowledge.load(Path(__file__).resolve().parents[1] / "example")


@contextmanager
def running(server):
    with server:
        worker = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        worker.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            worker.join()


def post(port, body, **headers):
    conn = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("POST", "/chat", json.dumps(body).encode(),
                     {"Content-Type": "application/json", **headers})
        response = conn.getresponse()
        return response.status, json.loads(response.read())
    finally:
        conn.close()


class FakeGateway(BaseHTTPRequestHandler):
    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.calls.append((self.path, self.headers["Authorization"], data))
        reply = self.server.replies.pop(0)
        if isinstance(reply, int):
            self.send_error(reply)
            return
        content = json.dumps(reply) if isinstance(reply, dict) else reply
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps({"choices": [{"message": {"content": content}}]}).encode())

    def log_message(self, *args):
        pass


class ApiTests(unittest.TestCase):
    def test_no_web_pages(self):
        with running(create_server(Engine(KB), 0)) as port:
            for method, path in [("GET", "/"), ("GET", "/build"), ("PUT", "/chat")]:
                conn = HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request(method, path)
                response = conn.getresponse()
                self.assertEqual(response.status, 501 if method == "PUT" else 404)
                self.assertIn("application/json", response.getheader("Content-Type"))
                self.assertIn("error", json.loads(response.read()))
                conn.close()

    def test_cors_preflight_and_responses(self):
        origin = "http://localhost:5173"
        with running(create_server(Engine(KB), 0, origins=[origin])) as port:
            def call(method, path, **extra):
                conn = HTTPConnection("127.0.0.1", port, timeout=5)
                headers = {"Origin": origin, **extra}
                conn.request(method, path, headers=headers)
                response = conn.getresponse()
                response.read()
                conn.close()
                return response

            for path in ("/health", "/build", "/publish", "/chat"):
                verb = "GET" if path == "/health" else "POST"
                preflight = {"Access-Control-Request-Method": verb,
                             "Access-Control-Request-Headers": "content-type, x-library"}
                response = call("OPTIONS", path, **preflight)
                self.assertEqual(response.status, 204)
                self.assertEqual(response.getheader("Access-Control-Allow-Origin"), origin)
                self.assertEqual(response.getheader("Access-Control-Allow-Methods"), verb)
                self.assertIn("X-Library", response.getheader("Access-Control-Allow-Headers"))
                actual = call(verb, path)
                self.assertEqual(actual.getheader("Access-Control-Allow-Origin"), origin)
            for bad in ("http://localhost:3000", "https://site.invalid", "null"):
                denied = call("OPTIONS", "/chat", Origin=bad, **preflight)
                self.assertEqual(denied.status, 403)
                self.assertIsNone(denied.getheader("Access-Control-Allow-Origin"))
            self.assertEqual(post(port, {"question": "矩阵"}, Origin=origin)[0], 200)
            self.assertEqual(call("GET", "/health", **{"X-Library": "0"*32}).status, 404)

    def test_no_wildcard_or_remote_origin(self):
        for origin in ("*", "null", "http://example.com", "http://localhost:99999", "http://localhost:5173/"):
            with self.assertRaises(ValueError):
                create_server(Engine(KB), 0, origins=[origin])

    def test_bad_request(self):
        with running(create_server(Engine(KB), 0)) as port:
            self.assertEqual(post(port, {"question": 2})[0], 400)
            self.assertEqual(post(port, {"question": "矩阵", "key": "x"})[0], 400)
            self.assertEqual(post(port, {"question": "矩阵"}, Origin="https://example.org")[0], 403)
            self.assertEqual(post(port, {"question": "矩阵"})[1]["status"], "evidence_only")

    @patch.dict("os.environ", {"no_proxy": "127.0.0.1"})
    def test_gateway(self):
        gateway = ThreadingHTTPServer(("127.0.0.1", 0), FakeGateway)
        gateway.calls = []
        gateway.replies = [{"claims": [{"text": "这是矩形数组。", "ids": ["T3"]}]},
                           {"answers_question": True, "supported": [True]}, "invalid", 401]
        with running(gateway) as target:
            model = ChatModel(f"http://127.0.0.1:{target}/v1", "demo", "fake-secret", timeout=3)
            with running(create_server(Engine(KB, model), 0)) as port:
                question = {"question": "矩阵是什么"}
                status, data = post(port, question)
                self.assertEqual(status, 200)
                self.assertEqual(data["status"], "answered")
                self.assertEqual(data["claims"][0]["ids"], ["T3"])
                self.assertEqual(len(gateway.calls), 2)
                path, auth, body = gateway.calls[0]
                self.assertEqual((path, auth, body["model"]), ("/v1/chat/completions", "Bearer fake-secret", "demo"))
                self.assertEqual(post(port, question)[1]["status"], "rejected")
                status, data = post(port, question)
                self.assertEqual(status, 502)
                self.assertNotIn("fake-secret", str(data))
