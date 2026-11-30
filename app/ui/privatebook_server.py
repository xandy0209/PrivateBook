#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""私人手册 —— 独立 HTTP 服务（与 FnStyle 同一验证过的架构）。

三种访问方式，同一份代码、同一份数据：
  1. 短地址（推荐）：/app/privatebook —— 本服务监听 unix socket
     （<target>/privatebook.sock），fnOS 网关整段反代，走网关鉴权。
  2. 长地址（兼容）：/cgi/ThirdParty/privatebook/index.cgi/ —— index.cgi。
  3. 独立端口：service_port（默认 9911）直连。

单进程、双监听（TCP + Unix socket），静态文件直接由本服务提供，
/api/* 交给 privatebook_app.handle_request。
"""
import json
import os
import signal
import socketserver
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

UI_DIR = os.environ.get("PB_UI_DIR",
                        "/var/apps/privatebook/target/ui")
APP_PORT = int(os.environ.get("PB_PORT") or 9911)
SOCK_PATH = os.environ.get("PB_SOCKET") or ""
GATEWAY_PREFIX = (os.environ.get("PB_GATEWAY_PREFIX") or
                  "/app/privatebook").rstrip("/")
LOG_PATH = os.environ.get("PB_SERVER_LOG", "")

sys.path.insert(0, UI_DIR)
import privatebook_app as app  # noqa: E402

_CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".json": "application/json; charset=utf-8",
}


def _log(msg):
    try:
        print(msg, flush=True)
    except Exception:
        pass


def _strip_prefix(path):
    """剥掉网关前缀 /app/privatebook（网关不剥，转过来的路径仍带前缀）。"""
    if GATEWAY_PREFIX and path.startswith(GATEWAY_PREFIX + "/"):
        return path[len(GATEWAY_PREFIX):]
    if GATEWAY_PREFIX and path == GATEWAY_PREFIX:
        return "/"
    if path.startswith("/cgi/ThirdParty/privatebook/index.cgi"):
        p = path[len("/cgi/ThirdParty/privatebook/index.cgi"):]
        return p or "/"
    return path


def _serve_static(rel_path):
    """静态文件：/ → index.html；/static/*、/images/*、/config 直接映射 UI_DIR。"""
    if rel_path in ("/", ""):
        rel_path = "/index.html"
    rel_path = os.path.normpath(rel_path.lstrip("/"))
    if rel_path.startswith(".."):
        return None
    fp = os.path.join(UI_DIR, rel_path)
    if not os.path.isfile(fp):
        return None
    ext = os.path.splitext(fp)[1].lower()
    ctype = _CONTENT_TYPES.get(ext, "application/octet-stream")
    with open(fp, "rb") as f:
        return 200, {"Content-Type": ctype}, f.read()


class Handler(BaseHTTPRequestHandler):
    server_version = "PrivateBook/" + app.APP_VERSION
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # 静默默认访问日志（写文件的是 app 日志）
        pass

    # ---- 工具 ----
    def _read_body(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0:
            return b""
        return self.rfile.read(length)

    def _reply(self, status, headers, body):
        try:
            self.send_response(status)
            for k, v in headers.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    # ---- 动词 ----
    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def do_HEAD(self):
        self._handle("GET")

    def _handle(self, method):
        parsed = urllib.parse.urlsplit(self.path)
        path = _strip_prefix(urllib.parse.unquote(parsed.path))
        query = urllib.parse.parse_qs(parsed.query)
        query = {k: v[0] for k, v in query.items()}

        ctype = self.headers.get("Content-Type") or ""

        if path.startswith("/api/"):
            body_bytes = self._read_body()
            body = None
            if method == "POST" and "multipart/form-data" not in ctype:
                try:
                    body = json.loads(body_bytes.decode("utf-8")) if body_bytes else {}
                except Exception:
                    status, hd, bd = app._json_bytes(
                        {"error": "请求体不是合法 JSON"}, 400)
                    self._reply(status, hd, bd)
                    return
            elif method == "POST":
                body = body_bytes  # multipart：传原始字节
            status, hd, bd = app.handle_request(
                method, path, query, dict(self.headers.items()), body, ctype)
            self._reply(status, hd, bd)
            return

        # 静态
        if method != "GET":
            self._reply(405, {"Content-Type": "text/plain"}, b"method not allowed")
            return
        r = _serve_static(path)
        if r is None:
            # 单页兜底：任何未知路径回 index.html（iframe 内直接访问子路径也能打开）
            r = _serve_static("/index.html")
        if r is None:
            self._reply(404, {"Content-Type": "text/plain"}, b"not found")
            return
        status, hd, bd = r
        hd = dict(hd)
        hd.setdefault("Cache-Control", "no-cache")
        self._reply(status, hd, bd)


class UnixHTTPServer(ThreadingHTTPServer):
    address_family = __import__("socket").AF_UNIX
    daemon_threads = True
    allow_reuse_address = True


class TCPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main():
    app.ensure_desktop_entry_bg()   # 桌面图标后台补登记（铁律 A）

    servers = []
    tcp = TCPServer(("0.0.0.0", APP_PORT), Handler)
    servers.append(tcp)
    _log("[server] TCP 监听 0.0.0.0:%d" % APP_PORT)

    if SOCK_PATH:
        try:
            if os.path.exists(SOCK_PATH):
                os.remove(SOCK_PATH)
            unix = UnixHTTPServer(SOCK_PATH, Handler)
            servers.append(unix)
            _log("[server] 网关 socket 监听 %s（前缀 %s）"
                 % (SOCK_PATH, GATEWAY_PREFIX))
        except Exception as e:
            _log("[server] 网关 socket 建立失败：%s（短地址将不可用）" % e)

    def _shutdown(*_a):
        _log("[server] 收到退出信号")
        for s in servers:
            try:
                s.shutdown()
            except Exception:
                pass
        os._exit(0)

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    threads = []
    for s in servers:
        t = threading.Thread(target=s.serve_forever, daemon=True)
        t.start()
        threads.append(t)
    for t in threads:
        t.join()


if __name__ == "__main__":
    main()
