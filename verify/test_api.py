#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""私人手册 —— API 行为断言探针（本地可跑，不依赖 NAS）。

用法：
    python3 verify/test_api.py            # 用临时数据目录跑全量断言
    PB_DATA_DIR=... python3 verify/test_api.py

⚠️ 平台感知（硬规则 19）：本探针只测应用层逻辑（不碰 /proc、docker 等
   平台相关路径），macOS / Linux 都可跑；NAS 侧另做实机验证。
"""
import json
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app", "ui"))

FAILS = []


def chk(name, cond, extra=""):
    if cond:
        print("PASS", name)
    else:
        FAILS.append(name)
        print("FAIL", name, extra)


def main():
    import privatebook_app as app

    tmp = tempfile.mkdtemp(prefix="pbtest_")
    app.DATA_DIR = os.path.join(tmp, "deskdata")
    app.IMAGES_DIR = os.path.join(app.DATA_DIR, "images")
    app.VAULT_FILE = os.path.join(app.DATA_DIR, "vault.enc")
    app.ACCOUNT_FILE = os.path.join(app.DATA_DIR, "account.json")
    app.FAVOR_FILE = os.path.join(app.DATA_DIR, "favor.json")
    app.NOTES_FILE = os.path.join(app.DATA_DIR, "notes.json")

    def call(method, path, body=None, token=None, ctype="application/json",
             raw=None):
        headers = {"X-PB-Token": token or ""}
        status, hd, bd = app.handle_request(
            method, path, {}, headers,
            raw if raw is not None else body, ctype)
        return status, (json.loads(bd.decode())
                        if bd[:1] in (b"{", b"[") else bd)

    try:
        # ---- 信息 ----
        s, r = call("GET", "/api/info")
        chk("info", s == 200 and r["version"] == app.APP_VERSION, r)

        # ---- 登录账号全链路（v1.0.8 账号密码登录模型）----
        s, r = call("GET", "/api/vault/status")
        chk("vault.status 0", s == 200 and r["initialized"] is False, r)
        s, r = call("GET", "/api/settings")
        chk("settings.no-token -> 401", s == 401, r)
        s, r = call("POST", "/api/vault/unlock", {"username": "boss",
                                                  "password": "x"})
        chk("vault.unlock before init -> 409", s == 409, r)
        s, r = call("POST", "/api/vault/setup", {"username": "b",
                                                 "password": "test1234"})
        chk("vault.setup short user -> 400", s == 400, r)
        s, r = call("POST", "/api/vault/setup", {"username": "boss",
                                                 "password": "test1234"})
        chk("vault.setup", s == 200 and r.get("token"), r)
        tok = r.get("token")
        s, r = call("GET", "/api/settings", None, tok)
        chk("settings.with-token ok", s == 200 and "dataDir" in r, r)
        s, r = call("GET", "/api/vault/status")
        chk("vault.hasAccount", r.get("hasAccount") is True, r)
        s, r = call("POST", "/api/vault/entries",
                    {"title": "NAS 管理台", "url": "https://nas.local",
                     "username": "admin", "password": "p@ss"}, tok)
        chk("vault.add1", s == 200, r)
        s, r = call("POST", "/api/vault/entries",
                    {"title": "宽带账号", "username": "13800000000",
                     "password": "abc123", "note": "电信"}, tok)
        chk("vault.add2", s == 200, r)
        s, r = call("GET", "/api/vault/entries", None, tok)
        chk("vault.list", s == 200 and r["total"] == 2, r)
        eid = r["items"][0]["id"]
        s, r = call("GET", "/api/vault/entries")
        chk("vault.no-token -> 401", s == 401, r)
        s, r = call("POST", "/api/vault/entries/" + eid,
                    {"title": "NAS管理台2", "password": "new"}, tok)
        chk("vault.update", s == 200, r)
        # 老会话仍可用（无锁定能力），错账号/错密码必须被拦
        s, r = call("POST", "/api/vault/unlock", {"username": "hacker",
                                                  "password": "test1234"})
        chk("vault.login wrong user -> 401", s == 401, r)
        s, r = call("POST", "/api/vault/unlock", {"username": "boss",
                                                  "password": "wrong"})
        chk("vault.login wrong pass -> 401", s == 401, r)
        s, r = call("POST", "/api/vault/unlock", {"username": "boss",
                                                  "password": "test1234"})
        chk("vault.login ok", s == 200 and r["count"] == 2, r)
        tok = r["token"]
        # salt 稳定性回归：登录态多次增删改后必须还能用密码解开
        s, r = call("POST", "/api/vault/entries",
                    {"title": "邮箱", "username": "a@b.c", "password": "zz"}, tok)
        chk("vault.add3", s == 200, r)
        s, r = call("POST", "/api/vault/entries/%s/delete" % eid, token=tok)
        chk("vault.delete", s == 200, r)
        app.vault_lock()
        s, r = call("POST", "/api/vault/unlock", {"username": "boss",
                                                  "password": "test1234"})
        chk("vault.re-login after edits", s == 200 and r["count"] == 2, r)
        tok = r["token"]
        s, r = call("POST", "/api/vault/password/change",
                    {"username": "boss", "old": "wrong", "new": "newpass9"}, tok)
        chk("vault.change wrong old -> 401", s == 401, r)
        # v1.1.0 修改账号：只改用户名（密码留空，token 不作废）
        s, r = call("POST", "/api/vault/password/change",
                    {"username": "boss2", "old": "test1234", "new": ""}, tok)
        chk("account.rename ok", s == 200 and r.get("username") == "boss2"
            and not r.get("token"), r)
        chk("account.rename persisted", app._account_read() == "boss2")
        s, r = call("GET", "/api/vault/entries", None, tok)
        chk("session alive after rename", s == 200 and r["total"] == 2, r)
        # 用户名 + 密码一起改（新 token 作废旧会话）
        s, r = call("POST", "/api/vault/password/change",
                    {"username": "boss", "old": "test1234", "new": "newpass9"}, tok)
        chk("account.rename+pwd ok", s == 200 and r.get("token")
            and r.get("username") == "boss", r)
        tok = r["token"]
        s, r = call("GET", "/api/vault/entries", None, tok)
        chk("new token works", s == 200, r)
        app.vault_lock()
        s, r = call("POST", "/api/vault/unlock", {"username": "boss",
                                                  "password": "test1234"})
        chk("old password dead -> 401", s == 401, r)
        s, r = call("POST", "/api/vault/unlock", {"username": "boss",
                                                  "password": "newpass9"})
        chk("new password works", s == 200 and r["count"] == 2, r)
        tok = r["token"]
        s, r = call("GET", "/api/vault/entries", None, tok)
        chk("vault entries after change", s == 200 and r["total"] == 2, r)
        s, r = call("POST", "/api/vault/setup", {"username": "again1",
                                                 "password": "again1"})
        chk("vault.setup twice -> 409", s == 409, r)

        # ---- 老库迁移（v1.0.7 及之前：vault.enc 有、account.json 无）----
        app.vault_lock()
        legacy_plain = json.dumps({"entries": [
            {"id": "legacy01", "title": "老记录", "created": "", "updated": ""}]})
        with open(app.VAULT_FILE, "wb") as f:
            f.write(app.vault_encrypt_bytes(
                legacy_plain.encode("utf-8"), "oldmaster6"))
        if os.path.exists(app.ACCOUNT_FILE):
            os.remove(app.ACCOUNT_FILE)
        s, r = call("POST", "/api/vault/unlock", {"username": "boss",
                                                  "password": "wrong"})
        chk("legacy wrong pass -> 401", s == 401, r)
        chk("legacy no account yet",
            not os.path.exists(app.ACCOUNT_FILE))
        s, r = call("POST", "/api/vault/unlock", {"username": "boss",
                                                  "password": "oldmaster6"})
        chk("legacy first login ok", s == 200 and r["count"] == 1, r)
        chk("legacy account registered",
            app._account_read() == "boss")
        app.vault_lock()
        s, r = call("POST", "/api/vault/unlock", {"username": "other",
                                                  "password": "oldmaster6"})
        chk("legacy after register wrong user -> 401", s == 401, r)
        # v1.2.0：favor/notes 接口要登录态 —— 重新登录拿 token
        s, r = call("POST", "/api/vault/unlock", {"username": "boss",
                                                  "password": "oldmaster6"})
        chk("re-unlock for data tests", s == 200, r)
        tok = r["token"]
        # 登录墙负向用例：无 token 一律 401
        s, r = call("GET", "/api/favor/records")
        chk("favor.no-token -> 401", s == 401, r)
        s, r = call("GET", "/api/notes/list")
        chk("notes.no-token -> 401", s == 401, r)
        s, r = call("GET", "/api/image/x.png")
        chk("image.no-token -> 401", s == 401, r)

        # ---- 人情账本 ----
        call("POST", "/api/favor/records", {"person": "张三", "direction": "送出",
             "event": "婚礼", "amount": "800", "date": "2026-10-01"}, tok)
        call("POST", "/api/favor/records", {"person": "张三", "direction": "收进",
             "event": "乔迁", "amount": "600", "date": "2026-11-20", "note": "还席"}, tok)
        call("POST", "/api/favor/records", {"person": "李四", "direction": "送出",
             "event": "满月", "amount": 500, "date": "2026-11-01"}, tok)
        s, r = call("POST", "/api/favor/records",
                    {"person": "", "direction": "送出", "amount": 100}, tok)
        chk("favor.add no person -> 400", s == 400, r)
        s, r = call("POST", "/api/favor/records",
                    {"person": "王五", "direction": "送出", "amount": 100,
                     "date": "2026/11/01"}, tok)
        chk("favor.bad date -> 400", s == 400, r)
        s, r = call("GET", "/api/favor/summary", None, tok)
        chk("favor.summary", s == 200 and r["totalOut"] == "1300.00"
            and r["totalIn"] == "600.00" and r["net"] == "-700.00", r)
        chk("favor.person net",
            r["persons"][0]["net"] == "-200.00"
            and r["persons"][1]["net"] == "-500.00", r["persons"])
        s, r = call("GET", "/api/favor/persons", None, tok)
        chk("favor.persons", s == 200 and r["items"] == ["张三", "李四"], r)
        rid = call("GET", "/api/favor/records", None, tok)[1]["items"][0]["id"]
        s, r = call("POST", "/api/favor/records/%s/delete" % rid, None, tok)
        chk("favor.delete", s == 200, r)
        # v1.2.1 批量删除
        s, r = call("POST", "/api/favor/records/delete-many", {"ids": []}, tok)
        chk("favor.delete-many empty -> 400", s == 400, r)
        s, r = call("POST", "/api/favor/records/delete-many",
                    {"ids": ["nonexist1", "nonexist2"]}, tok)
        chk("favor.delete-many none -> 404", s == 404, r)
        ids_all = [x["id"] for x in call("GET", "/api/favor/records", None, tok)[1]["items"]]
        s, r = call("POST", "/api/favor/records/delete-many", {"ids": ids_all}, tok)
        chk("favor.delete-many ok",
            s == 200 and r["removed"] == 2
            and not call("GET", "/api/favor/records", None, tok)[1]["items"], r)
        chk("favor stored encrypted",
            open(app.FAVOR_FILE, "rb").read()[:5] == b"PBSV1",
            app.FAVOR_FILE)

        # ---- 随手记 + 图片 ----
        s, r = call("POST", "/api/notes/save",
                    {"title": "测试笔记", "text": "内容"}, tok)
        chk("notes.save", s == 200, r)
        nid = r["item"]["id"]
        chk("notes stored encrypted",
            open(app.NOTES_FILE, "rb").read()[:5] == b"PBSV1",
            app.NOTES_FILE)
        png = bytes.fromhex(
            "89504e470d0a1a0a0000000d49484452000000010000000108060000"
            "001f15c4890000000d4944415478da6364000000060002308102a900"
            "00000049454e44ae426082")
        boundary = "XBOUNDARYX"
        mp = (("--%s\r\nContent-Disposition: form-data; name=\"file\"; "
               "filename=\"t.png\"\r\nContent-Type: image/png\r\n\r\n" %
               boundary).encode() + png +
              ("\r\n--%s--\r\n" % boundary).encode())
        s, r = call("POST", "/api/upload", None, tok,
                    "multipart/form-data; boundary=%s" % boundary, mp)
        chk("upload", s == 200 and r["files"], r)
        chk("image stored encrypted",
            open(os.path.join(app.IMAGES_DIR, r["files"][0]), "rb").read()[:5] == b"PBSV1",
            r["files"][0])
        img = r["files"][0]
        s, r = call("POST", "/api/notes/save",
                    {"id": nid, "title": "测试笔记改", "text": "内容2",
                     "images": [img]}, tok)
        chk("notes.update", s == 200 and r["item"]["images"] == [img], r)
        s, r = call("GET", "/api/image/" + img, None, tok)
        chk("image serve", s == 200 and r[:8] == png[:8], type(r))
        s, r = call("GET", "/api/image/../../etc/passwd", None, tok)
        chk("image traversal blocked", s != 200, r)
        s, r = call("POST", "/api/upload", None, tok,
                    "multipart/form-data; boundary=%s" % boundary,
                    mp.replace(b"t.png", b"t.exe"))
        chk("upload bad ext -> 400", s == 400, r)
        s, r = call("GET", "/api/notes/" + nid, None, tok)
        chk("notes.get", s == 200 and r["item"]["title"] == "测试笔记改", r)
        s, r = call("POST", "/api/notes/%s/delete" % nid, None, tok)
        chk("notes.delete", s == 200, r)
        # v1.2.1 笔记批量删除（含图片清理）
        s, r = call("POST", "/api/notes/save", {"title": "b1", "text": "x"}, tok)
        nid2 = r["item"]["id"]
        s, r = call("POST", "/api/notes/save",
                    {"title": "b2", "text": "y", "images": [img]}, tok)
        nid3 = r["item"]["id"]
        s, r = call("POST", "/api/notes/delete-many", {"ids": [nid2, nid3]}, tok)
        chk("notes.delete-many ok", s == 200 and r["removed"] == 2, r)
        chk("notes.delete-many cleaned image",
            not os.path.exists(os.path.join(app.IMAGES_DIR, img)))
        # 密码库批量删除
        call("POST", "/api/vault/entries", {"title": "m1", "password": "p1"}, tok)
        call("POST", "/api/vault/entries", {"title": "m2", "password": "p2"}, tok)
        eids = [x["id"] for x in call("GET", "/api/vault/entries", None, tok)[1]["items"]]
        s, r = call("POST", "/api/vault/entries/delete-many", {"ids": eids[:1]}, tok)
        chk("vault.delete-many ok", s == 200 and r["removed"] == 1
            and call("GET", "/api/vault/entries", None, tok)[1]["total"] == 2, r)
        chk("image cleaned",
            not os.path.exists(os.path.join(app.IMAGES_DIR, img)))
        s, r = call("GET", "/api/nope")
        chk("404 route", s == 404, r)

    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print("---- FAIL:", len(FAILS), FAILS)
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
