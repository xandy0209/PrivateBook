#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""私人手册 —— CGI 兼容入口（长地址 /cgi/ThirdParty/privatebook/index.cgi）。

把标准 CGI 环境变量翻译成 handle_request 调用，与独立 HTTP 服务共用同一份
应用代码。静态文件（index.html / static / images / config）也由这里直接吐。
"""
import io
import json
import os
import sys
import urllib.parse

UI_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, UI_DIR)

import privatebook_app as app  # noqa: E402

_CGI_PREFIX = "/cgi/ThirdParty/privatebook/index.cgi"

_CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".json": "application/json; charset=utf-8",
}


def _serve_static(rel_path):
    if rel_path in ("/", ""):
        rel_path = "/index.html"
    rel_path = os.path.normpath(rel_path.lstrip("/"))
    if rel_path.startswith(".."):
        return None
    fp = os.path.join(UI_DIR, rel_path)
    if not os.path.isfile(fp):
        return None
    ext = os.path.splitext(fp)[1].lower()
    with open(fp, "rb") as f:
        return 200, _CONTENT_TYPES.get(ext, "application/octet-stream"), f.read()


def main():
    method = os.environ.get("REQUEST_METHOD", "GET").upper()
    raw = os.environ.get("PATH_INFO", "") or os.environ.get("REQUEST_URI", "/")
    # PATH_INFO 已剥到 index.cgi 之后；REQUEST_URI 兜底时自己剥前缀
    if raw.startswith(_CGI_PREFIX):
        raw = raw[len(_CGI_PREFIX):] or "/"
    path = urllib.parse.unquote(raw or "/")
    qs = urllib.parse.parse_qs(os.environ.get("QUERY_STRING", ""))
    query = {k: v[0] for k, v in qs.items()}

    ctype = os.environ.get("CONTENT_TYPE", "")
    body_bytes = b""
    if method == "POST":
        try:
            length = int(os.environ.get("CONTENT_LENGTH") or 0)
        except ValueError:
            length = 0
        if length > 0:
            body_bytes = sys.stdin.buffer.read(length)

    if path.startswith("/api/"):
        body = None
        if method == "POST" and "multipart/form-data" not in ctype:
            try:
                body = json.loads(body_bytes.decode("utf-8")) if body_bytes else {}
            except Exception:
                status, ct, bd = app._json_bytes({"error": "请求体不是合法 JSON"}, 400)
                _emit(status, ct, bd)
                return
        elif method == "POST":
            body = body_bytes
        status, hd, bd = app.handle_request(method, path, query,
                                            dict(os.environ), body, ctype)
        _emit(status, hd, bd)
        return

    r = _serve_static(path)
    if r is None:
        r = _serve_static("/index.html")
    if r is None:
        _emit(404, {"Content-Type": "text/plain"}, b"not found")
        return
    _emit(r[0], {"Content-Type": r[1]}, r[2])


def _emit(status, headers, body):
    sys.stdout.buffer.write(b"Status: %d\r\n" % status)
    for k, v in headers.items():
        sys.stdout.buffer.write(("%s: %s\r\n" % (k, v)).encode("latin-1"))
    sys.stdout.buffer.write(("Content-Length: %d\r\n" % len(body)).encode("latin-1"))
    sys.stdout.buffer.write(b"\r\n")
    sys.stdout.buffer.write(body)
    sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
