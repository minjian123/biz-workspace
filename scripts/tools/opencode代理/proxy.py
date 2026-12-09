"""本地 OpenAI 兼容代理：转发到 OpenCode Go 网关并补 x-opencode-session 头。

背景：
    OpenCode Go 网关（https://opencode.ai/inference/go）要求每个请求带
    x-opencode-session 头做路由，PyCharm 的 AI Assistant 无法配置自定义请求头，
    因此用本代理在本地补头后转发。

依赖：仅 Python 标准库（3.14）。

启动：
    set OPENCODE_API_KEY=oc_sk_...          # 用户环境变量，已配置
    python proxy.py 8787

PyCharm 配置（Settings → Tools → AI Assistant → Providers & API keys）：
    Provider : OpenAI-compatible
    URL      : http://127.0.0.1:8787/v1
    API Key  : oc_sk_...（代理优先用请求里的 Authorization，没有则用环境变量）
    Model    : deepseek-v4.1-flash

开机自启：Windows 任务计划程序，任务名「OpenCode代理」，登录时触发。
"""
import http.server
import json
import os
import sys
import urllib.error
import urllib.request
import uuid

BASE = os.path.dirname(os.path.abspath(__file__))
LOG_PATH = os.path.join(BASE, "proxy.log")
LOG = open(LOG_PATH, "a", encoding="utf-8", buffering=1)


def log(*args):
    print(*args, file=LOG, flush=True)


UPSTREAM_BASE = "https://opencode.ai/inference/go/openai/v1"
SESSION = os.environ.get("OPENCODE_SESSION") or str(uuid.uuid4())
API_KEY = os.environ.get("OPENCODE_API_KEY", "")
MODEL = os.environ.get("OPENCODE_MODEL", "deepseek-v4.1-flash")


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send(self, code, ctype, data):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        log("GET", self.path)
        if self.path.rstrip("/") in ("/v1/models", "/models"):
            data = json.dumps({
                "object": "list",
                "data": [{"id": MODEL, "object": "model", "owned_by": "opencode"}],
            }).encode()
            self._send(200, "application/json", data)
        else:
            log("GET unknown -> 404")
            self._send(404, "application/json", b'{"error":"not found"}')

    def do_POST(self):
        log("POST", self.path)
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        log("POST body bytes:", len(body))

        path = self.path
        if path.startswith("/v1"):
            path = path[3:]
        upstream = UPSTREAM_BASE + path

        auth = self.headers.get("Authorization") or ("Bearer " + API_KEY)
        req = urllib.request.Request(upstream, data=body, method="POST")
        req.add_header("Content-Type", "application/json")
        req.add_header("Authorization", auth)
        req.add_header("x-opencode-session", SESSION)
        req.add_header("User-Agent", "pycharm-opencode-proxy/1.0")

        try:
            resp = urllib.request.urlopen(req, timeout=600)
        except urllib.error.HTTPError as e:
            data = e.read()
            log("upstream HTTPError", e.code, data[:500])
            self._send(e.code, e.headers.get("Content-Type", "application/json"), data)
            return
        except Exception as e:
            log("upstream exception", repr(e))
            self._send(502, "application/json", json.dumps({"error": str(e)}).encode())
            return

        ctype = resp.headers.get("Content-Type", "application/json")
        cl = resp.headers.get("Content-Length")
        if cl:
            data = resp.read()
            log("upstream OK", resp.status, "len", len(data))
            self._send(resp.status, ctype, data)
            return

        self.send_response(resp.status)
        self.send_header("Content-Type", ctype)
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        try:
            while True:
                chunk = resp.read1(4096)
                if not chunk:
                    break
                self.wfile.write(f"{len(chunk):X}\r\n".encode() + chunk + b"\r\n")
                self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, *args):
        pass


def startup_check():
    import socket
    import time
    try:
        t = time.time()
        ip = socket.gethostbyname("opencode.ai")
        log(f"net: dns ok {ip} in {time.time() - t:.2f}s")
        t = time.time()
        s = socket.create_connection((ip, 443), timeout=10)
        s.close()
        log(f"net: tcp ok in {time.time() - t:.2f}s")
    except Exception as e:
        log("net: check failed:", repr(e))


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8787
    log(f"--- proxy start port={port} session={SESSION} key={'yes' if API_KEY else 'no'} ---")
    startup_check()
    print(f"proxy on http://127.0.0.1:{port}/v1  session={SESSION}", flush=True)
    http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
