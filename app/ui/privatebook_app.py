#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""私人手册 —— 应用主体（路由分发 + 存储 + 密码库加密）。

三个模块：
  ① 账号密码库：主密码加密（PBKDF2-HMAC-SHA256 200k 轮派生 +
     HMAC-SHA256 计数器流加密 + 整体完整性校验），纯标准库。
  ② 人情账本：送出/收进流水 + 汇总 + 按人视图。
  ③ 随手记：文本笔记 + 图片上传。

数据落盘（data-share，三个入口一致）：
    <share>/deskdata/vault.enc    加密密码库
    <share>/deskdata/favor.json   人情账本
    <share>/deskdata/notes.json   随手记
    <share>/deskdata/images/      图片

⚠️ 所有 JSON 输出用 allow_nan=False + _json_safe()（硬规则 1：
   json.dumps 默认 allow_nan=True 会输出裸 Infinity，前端静默失败）。
"""
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
import uuid
import zipfile

APP_NAME = "privatebook"
APP_TITLE = "私人手册"
APP_VERSION = "1.5.1"

# ----------------------------- 数据目录 -----------------------------
# ⚠️ 不硬编码 /vol1（硬规则：不同设备系统盘可能是 vol2/vol3）。
#    优先 /var/apps/<app>/shares/<name> 软链 → TRIM_DATA_SHARE_PATHS → /vol1 兜底。


def resolve_data_dir():
    app = APP_NAME
    for p in (
        "/var/apps/%s/shares/%s" % (app, app),
        "/var/apps/%s/share/%s" % (app, app),
    ):
        if os.path.isdir(p):
            return os.path.join(p, "deskdata")
    env = os.environ.get("TRIM_DATA_SHARE_PATHS", "")
    if env:
        p = env.split(":", 1)[0]
        if p and os.path.isdir(p):
            return os.path.join(p, "deskdata")
    env = os.environ.get("PB_DATA_DIR", "")
    if env:
        return env
    return "/vol1/@appshare/%s/deskdata" % app


_DATA_DIR_DEFAULT = resolve_data_dir()
# 数据目录切换的配置文件：放默认布局的父目录（@appshare/<app>/datadir.conf），
# 不随数据目录本身移动 —— 否则切目录后配置会跟着走，找不到回去的路。
DATADIR_CONF = os.path.join(
    os.path.dirname(os.path.realpath(_DATA_DIR_DEFAULT)), "datadir.conf")


def _resolve_data_dir():
    """数据目录三级解析：显式 env（本地测试）> datadir.conf > 默认。"""
    env = os.environ.get("PB_DATA_DIR", "")
    if env:
        return env
    try:
        with open(DATADIR_CONF, "r", encoding="utf-8") as f:
            p = f.read().strip()
        if p and os.path.isabs(p) and os.path.isdir(p):
            return os.path.realpath(p)
    except Exception:
        pass
    return _DATA_DIR_DEFAULT


DATA_DIR = _resolve_data_dir()
IMAGES_DIR = os.path.join(DATA_DIR, "images")

VAULT_FILE = os.path.join(DATA_DIR, "vault.enc")
ACCOUNT_FILE = os.path.join(DATA_DIR, "account.json")
FAVOR_FILE = os.path.join(DATA_DIR, "favor.json")
NOTES_FILE = os.path.join(DATA_DIR, "notes.json")
UPDATE_DIR = os.path.join(DATA_DIR, "update")
FILES_DIR = os.path.join(DATA_DIR, "files")     # v1.5.0 密码库附件


def _apply_data_dir(new_dir):
    """切换数据目录：同步更新全部派生路径（模块级全局）。"""
    global DATA_DIR, IMAGES_DIR, VAULT_FILE, ACCOUNT_FILE, FAVOR_FILE, NOTES_FILE
    global UPDATE_DIR, FILES_DIR
    DATA_DIR = os.path.realpath(new_dir)
    IMAGES_DIR = os.path.join(DATA_DIR, "images")
    VAULT_FILE = os.path.join(DATA_DIR, "vault.enc")
    ACCOUNT_FILE = os.path.join(DATA_DIR, "account.json")
    FAVOR_FILE = os.path.join(DATA_DIR, "favor.json")
    NOTES_FILE = os.path.join(DATA_DIR, "notes.json")
    UPDATE_DIR = os.path.join(DATA_DIR, "update")
    FILES_DIR = os.path.join(DATA_DIR, "files")

# ----------------------------- 通用工具 -----------------------------

MAX_IMAGE_BYTES = 10 * 1024 * 1024          # 单张图片上限 10MB
ALLOWED_IMAGE_EXT = {"png", "jpg", "jpeg", "gif", "webp"}
MAX_FILE_BYTES = 50 * 1024 * 1024           # v1.5.0 单个附件上限 50MB
MAX_FILES_PER_ENTRY = 20                    # v1.5.0 单条记录最多 20 个附件


class ApiError(Exception):
    """带 HTTP 状态码的业务错误。"""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def _json_safe(obj):
    """递归把不可 JSON 化的值降级（inf/nan → None，硬规则 1）。"""
    if isinstance(obj, float):
        return obj if (obj == obj and obj not in (float("inf"), float("-inf"))) else None
    if isinstance(obj, dict):
        return {k: _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_json_safe(v) for v in obj]
    return obj


def _json_bytes(obj, status=200):
    body = json.dumps(_json_safe(obj), ensure_ascii=False,
                      allow_nan=False, indent=None).encode("utf-8")
    return status, {"Content-Type": "application/json; charset=utf-8",
                    "Cache-Control": "no-store"}, body


def _read_json_file(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _write_json_atomic(path, obj):
    d = os.path.dirname(path)
    os.makedirs(d, exist_ok=True)
    tmp = "%s.tmp.%s" % (path, uuid.uuid4().hex[:8])
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, allow_nan=False, indent=1)
    os.replace(tmp, path)


def _write_bytes_atomic(path, data):
    d = os.path.dirname(path)
    os.makedirs(d, exist_ok=True)
    tmp = "%s.tmp.%s" % (path, uuid.uuid4().hex[:8])
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


def _now_str():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _today_str():
    return time.strftime("%Y-%m-%d")


# ============================================================
# ① 密码库加密（纯标准库）
# ============================================================
# 格式：MAGIC(5) + salt(16) + nonce(16) + ciphertext + tag(32)
#   派生：master = PBKDF2-HMAC-SHA256(password, salt, 200000)
#         key_enc = SHA256(master||0x01)   流加密密钥
#         key_mac = SHA256(master||0x02)   完整性校验密钥
#   加密：counter 流：block_i = HMAC-SHA256(key_enc, nonce||counter_i)
#         ct = pt XOR keystream
#   校验：tag = HMAC-SHA256(key_mac, MAGIC||salt||nonce||ct)（先验 tag 再解密）
#   每次落盘换新 salt+nonce，防重用。

_VAULT_MAGIC = b"PBVB1"
_VAULT_PBKDF_ITERS = 200000


def _vault_derive(password, salt):
    master = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, _VAULT_PBKDF_ITERS)
    return (hashlib.sha256(master + b"\x01").digest(),
            hashlib.sha256(master + b"\x02").digest())


def _vault_keystream(key_enc, nonce, n):
    out = bytearray()
    counter = 0
    while len(out) < n:
        out.extend(hmac.new(key_enc, nonce + counter.to_bytes(4, "big"),
                            hashlib.sha256).digest())
        counter += 1
    return bytes(out[:n])


def _vault_xor(data, key_enc, nonce):
    ks = _vault_keystream(key_enc, nonce, len(data))
    return bytes(a ^ b for a, b in zip(data, ks))


def vault_encrypt_bytes(data, password):
    salt = os.urandom(16)
    nonce = os.urandom(16)
    key_enc, key_mac = _vault_derive(password, salt)
    ct = _vault_xor(data, key_enc, nonce)
    tag = hmac.new(key_mac, _VAULT_MAGIC + salt + nonce + ct,
                   hashlib.sha256).digest()
    return _VAULT_MAGIC + salt + nonce + ct + tag


def vault_decrypt_bytes(blob, password):
    head = len(_VAULT_MAGIC) + 16 + 16 + 32
    if not blob or len(blob) < head or blob[:5] != _VAULT_MAGIC:
        raise ApiError("密码库文件不存在或格式不正确", 500)
    salt = blob[5:21]
    nonce = blob[21:37]
    ct = blob[37:-32]
    tag = blob[-32:]
    key_enc, key_mac = _vault_derive(password, salt)
    expect = hmac.new(key_mac, _VAULT_MAGIC + salt + nonce + ct,
                      hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expect):
        raise ApiError("密码错误", 401)
    return _vault_xor(ct, key_enc, nonce), key_enc, key_mac


# ---- v1.2.0 全量数据加密存储 ----
# favor.json / notes.json / images/* 全部用登录时派生的 key_enc/key_mac
# 加密落盘（格式 PBSV1：MAGIC(5)+nonce(16)+ct+tag(32)），与 vault.enc 同强度，
# 但无需每次 PBKDF（密钥登录时已缓存）。旧明文文件在登录时自动迁移加密。
_SECURE_MAGIC = b"PBSV1"


def _secure_active():
    return bool(_vault.get("unlocked") and _vault.get("key_enc") and _vault.get("key_mac"))


def secure_encrypt_bytes(data):
    if not _secure_active():
        raise ApiError("尚未登录，无法加密数据", 500)
    nonce = os.urandom(16)
    ct = _vault_xor(data, _vault["key_enc"], nonce)
    tag = hmac.new(_vault["key_mac"], _SECURE_MAGIC + nonce + ct,
                   hashlib.sha256).digest()
    return _SECURE_MAGIC + nonce + ct + tag


def secure_decrypt_bytes(blob):
    """解 PBSV1 数据；非本格式返回 None（旧明文，由迁移逻辑处理）。"""
    head = len(_SECURE_MAGIC) + 16 + 32
    if not blob or len(blob) < head or blob[:5] != _SECURE_MAGIC:
        return None
    if not _secure_active():
        raise ApiError("请先登录", 401)
    nonce = blob[5:21]
    ct = blob[21:-32]
    tag = blob[-32:]
    expect = hmac.new(_vault["key_mac"], _SECURE_MAGIC + nonce + ct,
                      hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expect):
        raise ApiError("数据解密失败（密钥不匹配，可能改过密码后数据未重封）", 500)
    return _vault_xor(ct, _vault["key_enc"], nonce)


def _load_secure_json(fp, default):
    """读加密 JSON；旧明文兼容读取（登录时会自动迁移加密）。"""
    try:
        with open(fp, "rb") as f:
            blob = f.read()
    except (FileNotFoundError, IsADirectoryError):
        return default
    plain = secure_decrypt_bytes(blob)
    if plain is None:
        plain = blob
    try:
        data = json.loads(plain.decode("utf-8") or "null")
    except Exception:
        return default
    return data if isinstance(data, dict) else default


def _save_secure_json(fp, data):
    """写加密 JSON（登录态才可能走到这里——接口层已要求 token）。"""
    _write_bytes_atomic(fp, secure_encrypt_bytes(
        json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")))


def _migrate_secure_storage():
    """登录后把旧明文数据一次性迁到 PBSV1 加密（幂等：已加密的跳过）。"""
    migrated = 0
    for fp, default in ((FAVOR_FILE, {"records": []}), (NOTES_FILE, {"notes": []})):
        try:
            with open(fp, "rb") as f:
                blob = f.read()
        except (FileNotFoundError, IsADirectoryError):
            continue
        if blob[:5] == _SECURE_MAGIC:
            continue
        try:
            data = json.loads(blob.decode("utf-8") or "null")
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        _save_secure_json(fp, data)
        migrated += 1
    if os.path.isdir(IMAGES_DIR):
        for name in os.listdir(IMAGES_DIR):
            fp = os.path.join(IMAGES_DIR, name)
            if not os.path.isfile(fp):
                continue
            try:
                with open(fp, "rb") as f:
                    blob = f.read()
            except OSError:
                continue
            if blob[:5] == _SECURE_MAGIC:
                continue
            tmp = fp + ".tmp"
            with open(tmp, "wb") as f:
                f.write(secure_encrypt_bytes(blob))
            os.replace(tmp, fp)
            migrated += 1
    return migrated


def _reseal_secure_storage(old_enc, old_mac, new_enc, new_mac):
    """改密码后用新旧密钥重封全部 PBSV1 数据（先解后封）。"""
    def reseal_file(fp):
        try:
            with open(fp, "rb") as f:
                blob = f.read()
        except OSError:
            return
        if blob[:5] != _SECURE_MAGIC:
            return _migrate_secure_storage()   # 明文文件走迁移（新密钥加密）
        nonce = blob[5:21]
        ct = blob[21:-32]
        tag = blob[-32:]
        expect = hmac.new(old_mac, _SECURE_MAGIC + nonce + ct,
                          hashlib.sha256).digest()
        if not hmac.compare_digest(tag, expect):
            return   # 密钥对不上（可能已用其他方式处理过），留着由迁移兜底
        plain = bytes(a ^ b for a, b in zip(ct, _vault_keystream(old_enc, nonce, len(ct))))
        new_nonce = os.urandom(16)
        new_ct = _vault_xor(plain, new_enc, new_nonce)
        new_tag = hmac.new(new_mac, _SECURE_MAGIC + new_nonce + new_ct,
                           hashlib.sha256).digest()
        tmp = fp + ".tmp"
        with open(tmp, "wb") as f:
            f.write(_SECURE_MAGIC + new_nonce + new_ct + new_tag)
        os.replace(tmp, fp)
    reseal_file(FAVOR_FILE)
    reseal_file(NOTES_FILE)
    if os.path.isdir(IMAGES_DIR):
        for name in os.listdir(IMAGES_DIR):
            reseal_file(os.path.join(IMAGES_DIR, name))
    # v1.5.0：附件目录也必须重封，漏了改密后附件全部解不开
    if os.path.isdir(FILES_DIR):
        for name in os.listdir(FILES_DIR):
            fp = os.path.join(FILES_DIR, name)
            if os.path.isfile(fp):
                reseal_file(fp)


# ---- 密码库运行态（内存；单用户 NAS 场景）----
# v1.0.8：主密码模型改为「账号密码登录」——用户名+密码登录，密码仍是
# vault.enc 的加密密钥（PBKDF2 派生），已有数据无缝兼容（老库首次登录时
# 登记用户名）。闲置自动锁定能力已移除（老板指令：去掉锁定，改登录）。
# tokens 用集合：支持多窗口/多标签各自持会话，互不踢下线（2026-11-29 老板
# 「解锁后又回输入界面」排查引入 —— 旧设计单 token，第二个会话会顶掉第一个）。
_vault = {
    "unlocked": False,
    "entries": [],
    "key_enc": None,
    "key_mac": None,
    "tokens": set(),
}


def _vault_initialized():
    return os.path.exists(VAULT_FILE) and os.path.getsize(VAULT_FILE) > 0


def _account_read():
    """读取登录账号（{username:...}）；不存在/损坏返回 None。"""
    try:
        with open(ACCOUNT_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        name = (data.get("username") or "").strip()
        return name or None
    except Exception:
        return None


def _account_write(username):
    tmp = ACCOUNT_FILE + ".tmp." + uuid.uuid4().hex[:8]
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"username": username, "createdAt": _now_str()},
                  f, ensure_ascii=False)
    os.replace(tmp, ACCOUNT_FILE)


def _vault_sync_state():
    """库文件丢失（被外部删除/移动）时同步清掉内存解锁态。

    否则出现 initialized=false + unlocked=true 的错乱组合：
    已解锁的旧页面继续发请求 → 撞上 409「尚未初始化」且页面不自愈。
    """
    if _vault["unlocked"] and not _vault_initialized():
        vault_lock()


def _vault_save():
    """把内存里的 entries 加密落盘。

    ⚠️ salt 必须复用文件里的既有值：密钥是按 salt 派生的（解锁后缓存在
    内存里省 PBKDF），如果落盘时换新 salt，文件就再也无法用主密码解开了
    （2026-11-29 本地冒烟实测踩到）。每轮落盘只换 nonce；整体换密码走
    _pending_password 分支（新密码派生新密钥 + 新 salt）。
    """
    plain = json.dumps({"entries": _vault["entries"]}, ensure_ascii=False,
                       allow_nan=False).encode("utf-8")
    if _vault["unlocked"] and _vault["key_enc"] and _vault["key_mac"]:
        salt = None
        try:
            with open(VAULT_FILE, "rb") as f:
                head = f.read(21)
            if len(head) == 21 and head[:5] == _VAULT_MAGIC:
                salt = head[5:21]
        except Exception:
            salt = None
        if salt is None:
            raise ApiError("密码库文件异常，请重新登录后再操作", 500)
        nonce = os.urandom(16)
        key_enc, key_mac = _vault["key_enc"], _vault["key_mac"]
        ct = _vault_xor(plain, key_enc, nonce)
        tag = hmac.new(key_mac, _VAULT_MAGIC + salt + nonce + ct,
                       hashlib.sha256).digest()
        blob = _VAULT_MAGIC + salt + nonce + ct + tag
    else:
        blob = vault_encrypt_bytes(plain, _vault["_pending_password"])
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = VAULT_FILE + ".tmp." + uuid.uuid4().hex[:8]
    with open(tmp, "wb") as f:
        f.write(blob)
    os.replace(tmp, VAULT_FILE)


def vault_lock():
    _vault["unlocked"] = False
    _vault["entries"] = []
    _vault["key_enc"] = None
    _vault["key_mac"] = None
    _vault["tokens"] = set()


def _extract_token(headers, query=None):
    """会话 token 三通道取值（2026-11-29：fnOS 网关转发会剥掉自定义
    header X-PB-Token（访问日志实锤：浏览器请求全部 token=False），
    所以主通道改为 Cookie（网关自身鉴权也走 cookie，必透传），
    保留 header 与 ?token= 兼容直连 9911 / 旧客户端。"""
    # 1) Cookie: ...; pb_token=xxx; ...
    cookie = headers.get("Cookie") or headers.get("cookie") or ""
    for part in cookie.split(";"):
        part = part.strip()
        if part.startswith("pb_token="):
            return part[len("pb_token="):]
    # 2) 自定义 header（直连场景）
    t = headers.get("X-PB-Token") or headers.get("x-pb-token") or ""
    if t:
        return t
    # 3) query 参数兜底
    if query and query.get("token"):
        return str(query["token"])
    return ""


def _vault_require_token(headers, query=None):
    """登录态下的敏感操作需要会话 token（防同网段直连端口的其他人）。"""
    if not _vault["unlocked"]:
        raise ApiError("请先登录", 401)
    token = _extract_token(headers, query)
    if not token or token not in _vault["tokens"]:
        raise ApiError("会话已失效，请重新登录", 401)


# ---- 密码库路由 ----

def _vault_lock_api(_m, _path, query, headers, _body):
    """手动锁定（v1.4.0）：暂时离开时一键锁定。

    复用 vault_lock()：清内存解锁态（entries/密钥）+ 作废全部会话 token，
    所有窗口（含其他标签页）下一次 API 调用都会 401 回登录页——锁定的是
    整个应用而不是单个窗口，符合「离开电脑别人不能操作」的语义。
    放登录墙内：未登录者本就无会话可锁，且防同网段恶意反复锁定。
    """
    _vault_require_token(headers, query)
    vault_lock()
    return _json_bytes({"ok": True})


def _vault_status(_m, _path, _query, headers, _body):
    return _json_bytes({
        "initialized": _vault_initialized(),
        "unlocked": _vault["unlocked"],
        "count": len(_vault["entries"]) if _vault["unlocked"] else None,
        "hasAccount": _account_read() is not None,
        "username": _account_read(),
    })


def _vault_setup(_m, _path, _query, _headers, body):
    if _vault_initialized():
        raise ApiError("账号已创建，不能重复创建", 409)
    username = ((body or {}).get("username") or "").strip()
    password = (body or {}).get("password") or ""
    if not (2 <= len(username) <= 32):
        raise ApiError("用户名 2~32 个字符", 400)
    if len(password) < 6:
        raise ApiError("密码至少 6 位", 400)
    _vault["_pending_password"] = password
    _vault["entries"] = []
    _vault_save()
    _account_write(username)
    token = secrets.token_urlsafe(32)
    _vault["unlocked"] = True
    _vault["tokens"] = {token}
    # 从刚落盘的密文里解一次，拿到 key_enc/key_mac 缓存（后续保存省一次 PBKDF）
    with open(VAULT_FILE, "rb") as f:
        _plain, key_enc, key_mac = vault_decrypt_bytes(f.read(), password)
    _vault["key_enc"], _vault["key_mac"] = key_enc, key_mac
    _migrate_secure_storage()   # v1.2.0：首次建号也顺手加密存量明文数据
    return _json_bytes({"ok": True, "token": token, "count": 0,
                        "username": username})


def _vault_unlock(_m, _path, _query, _headers, body):
    if not _vault_initialized():
        raise ApiError("尚未创建账号", 409)
    username = ((body or {}).get("username") or "").strip()
    password = (body or {}).get("password") or ""
    if not username:
        raise ApiError("请输入用户名", 400)
    if not password:
        raise ApiError("请输入密码", 400)
    saved = _account_read()
    if saved is not None and username != saved:
        # ★ 统一口语化报错，不暴露「用户名存在与否」（防枚举）
        raise ApiError("账号或密码错误", 401)
    # ★ 已登录也必须验证密码（2026-11-29 修复沿用：旧逻辑直接返回 token，
    #   同网段任何人不带密码就能白拿会话）。
    try:
        with open(VAULT_FILE, "rb") as f:
            blob = f.read()
        plain, key_enc, key_mac = vault_decrypt_bytes(blob, password)
    except ApiError as e:
        # 老库首次登录（无 account.json）时密码即原主密码；解不开就是密码错
        if saved is None and e.status == 401:
            raise ApiError("账号或密码错误", 401)
        raise
    except Exception as e:
        raise ApiError("密码库读取失败：%s" % e, 500)
    if saved is None:
        # 老库迁移：首次登录成功即登记用户名（密码沿用原主密码）
        _account_write(username)
    data = json.loads(plain.decode("utf-8") or "{}")
    first_unlock = not _vault["unlocked"]
    _vault["entries"] = data.get("entries", [])
    _vault["key_enc"] = key_enc
    _vault["key_mac"] = key_mac
    _vault["unlocked"] = True
    token = secrets.token_urlsafe(32)
    if first_unlock:
        _vault["tokens"] = {token}
    else:
        # 已登录状态再次验证通过：追加新会话，不踢已有窗口
        _vault["tokens"].add(token)
    _migrate_secure_storage()   # v1.2.0：登录即把存量明文数据迁为加密
    return _json_bytes({"ok": True, "token": token,
                        "count": len(_vault["entries"]),
                        "username": username})


def _vault_entries(_m, _path, _query, headers, _body):
    _vault_require_token(headers, _query)
    kw = (_query.get("kw") or "").strip().lower()
    items = []
    for e in _vault["entries"]:
        if kw:
            hay = " ".join([e.get("title", ""), e.get("url", ""),
                            e.get("username", ""), e.get("note", "")]).lower()
            if kw not in hay:
                continue
        items.append(e)
    # 更新时间倒序
    items.sort(key=lambda x: x.get("updated", ""), reverse=True)
    return _json_bytes({"items": items, "total": len(_vault["entries"])})


def _clean_entry_form(body):
    title = ((body or {}).get("title") or "").strip()
    if not title:
        raise ApiError("标题不能为空", 400)
    return {
        "title": title,
        "url": ((body or {}).get("url") or "").strip(),
        "username": ((body or {}).get("username") or "").strip(),
        "password": (body or {}).get("password") or "",
        "note": ((body or {}).get("note") or "").strip(),
        "files": _clean_files_field(body),
    }


def _clean_files_field(body):
    """v1.5.0 附件列表清洗：只接受本页刚上传的附件元数据（id/name/size），
    数量与名字长度都有硬上限；原始文件名里的危险字符全部剥掉。"""
    raw = (body or {}).get("files")
    if not isinstance(raw, list):
        return []
    out = []
    for it in raw:
        if not isinstance(it, dict):
            continue
        fid = str(it.get("id") or "").strip()
        if not fid or not _FILE_ID_RE.match(fid):
            continue
        name = _safe_display_name(it.get("name") or "")
        try:
            size = max(0, int(it.get("size") or 0))
        except (TypeError, ValueError):
            size = 0
        out.append({"id": fid, "name": name, "size": size})
        if len(out) >= MAX_FILES_PER_ENTRY:
            break
    return out


def _vault_entry_add(_m, _path, _query, headers, body):
    _vault_require_token(headers, _query)
    form = _clean_entry_form(body)
    entry = {"id": uuid.uuid4().hex[:12], "created": _now_str(),
             "updated": _now_str()}
    entry.update(form)
    _vault["entries"].append(entry)
    _vault_save()
    return _json_bytes({"ok": True, "item": entry})


def _vault_entry_update(_m, path, _query, headers, body):
    _vault_require_token(headers, _query)
    eid = path.rsplit("/", 1)[-1]
    for e in _vault["entries"]:
        if e.get("id") == eid:
            e.update(_clean_entry_form(body))
            e["updated"] = _now_str()
            _vault_save()
            return _json_bytes({"ok": True, "item": e})
    raise ApiError("记录不存在", 404)


def _vault_entry_delete(_m, path, _query, headers, _body):
    _vault_require_token(headers, _query)
    eid = path.rsplit("/", 1)[-1]
    removed = [e for e in _vault["entries"] if e.get("id") == eid]
    if not removed:
        raise ApiError("记录不存在", 404)
    _vault["entries"] = [e for e in _vault["entries"] if e.get("id") != eid]
    _vault_save()
    _files_gc(removed)          # v1.5.0：独占附件一并清理
    return _json_bytes({"ok": True})


def _vault_entry_delete_many(_m, _path, _query, headers, body):
    """v1.2.1 批量删除：body {ids:[...]}。"""
    _vault_require_token(headers, _query)
    ids = {str(i) for i in ((body or {}).get("ids") or []) if i}
    if not ids:
        raise ApiError("未选择任何记录", 400)
    removed = [e for e in _vault["entries"] if e.get("id") in ids]
    if not removed:
        raise ApiError("所选记录不存在", 404)
    _vault["entries"] = [e for e in _vault["entries"] if e.get("id") not in ids]
    _vault_save()
    _files_gc(removed)          # v1.5.0：独占附件一并清理
    return _json_bytes({"ok": True, "removed": len(removed)})


def _vault_password_change(_m, _path, _query, headers, body):
    """v1.1.0：修改账号（用户名 + 可选改密码），替代原「仅改密码」。
    body: {username: 新用户名, old: 原密码(必填,身份验证),
           new: 新密码(可空=不改密码)}"""
    _vault_require_token(headers, _query)
    username = ((body or {}).get("username") or "").strip()
    old = (body or {}).get("old") or ""
    new = (body or {}).get("new") or ""
    if not (2 <= len(username) <= 32):
        raise ApiError("用户名 2~32 个字符", 400)
    change_pwd = bool(new)
    if change_pwd and len(new) < 6:
        raise ApiError("新密码至少 6 位", 400)
    # 用原密码验证一遍（key 是登录时缓存的，这里再走一次完整校验更稳）
    try:
        with open(VAULT_FILE, "rb") as f:
            vault_decrypt_bytes(f.read(), old)
    except ApiError:
        raise ApiError("原密码错误", 401)
    token = None
    old_enc, old_mac = _vault.get("key_enc"), _vault.get("key_mac")
    if change_pwd:
        # 强制走「新密码整体重加密」路径：清掉缓存密钥，落盘后用新密码重解
        # 拿新密钥（否则 save 会命中登录态分支，只换 nonce 不换密钥）。
        _vault["unlocked"] = False
        _vault["key_enc"] = None
        _vault["key_mac"] = None
        _vault["_pending_password"] = new
        _vault_save()
        del _vault["_pending_password"]
        _vault["unlocked"] = True
        token = secrets.token_urlsafe(32)
        _vault["tokens"] = {token}   # 改密后旧会话全部作废，发新会话
        with open(VAULT_FILE, "rb") as f:
            _plain, key_enc, key_mac = vault_decrypt_bytes(f.read(), new)
        _vault["key_enc"], _vault["key_mac"] = key_enc, key_mac
        # v1.2.0：favor/notes/images 用旧密钥解封、新密钥重封
        _reseal_secure_storage(old_enc, old_mac, key_enc, key_mac)
    if username != _account_read():
        _account_write(username)
    return _json_bytes({"ok": True, "token": token, "username": username})


# ============================================================
# ② 人情账本
# ============================================================
_FAVOR_DIRECTIONS = ("送出", "收进")


def _load_favor():
    data = _load_secure_json(FAVOR_FILE, {"records": []})
    if not isinstance(data, dict) or not isinstance(data.get("records"), list):
        data = {"records": []}
    return data


def _favor_form(body):
    person = ((body or {}).get("person") or "").strip()
    direction = ((body or {}).get("direction") or "").strip()
    try:
        amount = round(float((body or {}).get("amount") or 0), 2)
    except (TypeError, ValueError):
        raise ApiError("金额格式不正确", 400)
    if not person:
        raise ApiError("对象（人）不能为空", 400)
    if direction not in _FAVOR_DIRECTIONS:
        raise ApiError("方向只能是 送出 / 收进", 400)
    if amount <= 0 or amount != amount or amount in (float("inf"), float("-inf")):
        raise ApiError("金额必须大于 0", 400)
    date = ((body or {}).get("date") or "").strip() or _today_str()
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", date):
        raise ApiError("日期格式应为 YYYY-MM-DD", 400)
    return {
        "person": person,
        "direction": direction,
        "event": ((body or {}).get("event") or "").strip(),
        "amount": amount,
        "date": date,
        "note": ((body or {}).get("note") or "").strip(),
    }


def _favor_record_to_json(e):
    """金额统一输出字符串（避免浮点 88.8 之类造成前端精度毛刺）。"""
    d = dict(e)
    d["amount"] = "%.2f" % float(e.get("amount") or 0)
    return d


def _favor_records(_m, _path, query, _headers, _body):
    _vault_require_token(_headers, query)   # v1.2.0 登录墙
    data = _load_favor()
    person = (query.get("person") or "").strip()
    direction = (query.get("direction") or "").strip()
    kw = (query.get("kw") or "").strip().lower()
    items = []
    for r in data["records"]:
        if person and r.get("person") != person:
            continue
        if direction and r.get("direction") != direction:
            continue
        if kw:
            hay = " ".join([r.get("person", ""), r.get("event", ""),
                            r.get("note", "")]).lower()
            if kw not in hay:
                continue
        items.append(r)
    items.sort(key=lambda x: (x.get("date", ""), x.get("created", "")),
               reverse=True)
    return _json_bytes({"items": [_favor_record_to_json(r) for r in items]})


def _favor_summary(_m, _path, _query, _headers, _body):
    _vault_require_token(_headers, _query)  # v1.2.0 登录墙
    data = _load_favor()
    total_out = 0.0
    total_in = 0.0
    persons = {}
    for r in data["records"]:
        amt = float(r.get("amount") or 0)
        if r.get("direction") == "送出":
            total_out += amt
        else:
            total_in += amt
        p = persons.setdefault(r.get("person", ""), {
            "person": r.get("person", ""), "out": 0.0, "in": 0.0,
            "count": 0, "lastDate": ""})
        if r.get("direction") == "送出":
            p["out"] += amt
        else:
            p["in"] += amt
        p["count"] += 1
        if r.get("date", "") > p["lastDate"]:
            p["lastDate"] = r.get("date", "")
    plist = sorted(persons.values(),
                   key=lambda x: (x["out"] + x["in"]), reverse=True)
    for p in plist:
        p["net"] = "%.2f" % (p["in"] - p["out"])   # ⚠️ 先算净额再格式化
        p["out"] = "%.2f" % p["out"]
        p["in"] = "%.2f" % p["in"]
    return _json_bytes({
        "totalOut": "%.2f" % total_out,
        "totalIn": "%.2f" % total_in,
        "net": "%.2f" % (total_in - total_out),
        "count": len(data["records"]),
        "persons": plist,
    })


def _favor_add(_m, _path, _query, _headers, body):
    _vault_require_token(_headers, _query)  # v1.2.0 登录墙
    data = _load_favor()
    rec = {"id": uuid.uuid4().hex[:12], "created": _now_str(),
           "updated": _now_str()}
    rec.update(_favor_form(body))
    data["records"].append(rec)
    _save_secure_json(FAVOR_FILE, data)
    return _json_bytes({"ok": True, "item": _favor_record_to_json(rec)})


def _favor_update(_m, path, _query, _headers, body):
    _vault_require_token(_headers, _query)  # v1.2.0 登录墙
    data = _load_favor()
    rid = path.rsplit("/", 1)[-1]
    for r in data["records"]:
        if r.get("id") == rid:
            r.update(_favor_form(body))
            r["updated"] = _now_str()
            _save_secure_json(FAVOR_FILE, data)
            return _json_bytes({"ok": True, "item": _favor_record_to_json(r)})
    raise ApiError("记录不存在", 404)


def _favor_delete(_m, path, _query, _headers, _body):
    _vault_require_token(_headers, _query)  # v1.2.0 登录墙
    data = _load_favor()
    rid = path.rsplit("/", 1)[-1]
    before = len(data["records"])
    data["records"] = [r for r in data["records"] if r.get("id") != rid]
    if len(data["records"]) == before:
        raise ApiError("记录不存在", 404)
    _save_secure_json(FAVOR_FILE, data)
    return _json_bytes({"ok": True})


def _favor_delete_many(_m, _path, _query, _headers, body):
    """v1.2.1 批量删除：body {ids:[...]}。"""
    _vault_require_token(_headers, _query)
    ids = {str(i) for i in ((body or {}).get("ids") or []) if i}
    if not ids:
        raise ApiError("未选择任何记录", 400)
    data = _load_favor()
    before = len(data["records"])
    data["records"] = [r for r in data["records"] if r.get("id") not in ids]
    removed = before - len(data["records"])
    if not removed:
        raise ApiError("所选记录不存在", 404)
    _save_secure_json(FAVOR_FILE, data)
    return _json_bytes({"ok": True, "removed": removed})


def _favor_persons(_m, _path, _query, _headers, _body):
    _vault_require_token(_headers, _query)  # v1.2.0 登录墙
    data = _load_favor()
    seen = []
    for r in data["records"]:
        p = r.get("person", "")
        if p and p not in seen:
            seen.append(p)
    return _json_bytes({"items": sorted(seen)})


# ============================================================
# ③ 随手记（文本 + 图片）
# ============================================================

def _load_notes():
    data = _load_secure_json(NOTES_FILE, {"notes": []})
    if not isinstance(data, dict) or not isinstance(data.get("notes"), list):
        data = {"notes": []}
    return data


def _note_to_json(n):
    d = dict(n)
    d["snippet"] = (n.get("text") or "")[:120]
    return d


def _notes_list(_m, _path, query, _headers, _body):
    _vault_require_token(_headers, query)   # v1.2.0 登录墙
    data = _load_notes()
    kw = (query.get("kw") or "").strip().lower()
    items = []
    for n in data["notes"]:
        if kw:
            hay = (n.get("title", "") + " " + n.get("text", "")).lower()
            if kw not in hay:
                continue
        items.append(n)
    items.sort(key=lambda x: x.get("updated", ""), reverse=True)
    return _json_bytes({"items": [_note_to_json(n) for n in items]})


def _notes_get(_m, path, _query, _headers, _body):
    _vault_require_token(_headers, _query)  # v1.2.0 登录墙
    data = _load_notes()
    nid = path.rsplit("/", 1)[-1]
    for n in data["notes"]:
        if n.get("id") == nid:
            return _json_bytes({"item": n})
    raise ApiError("笔记不存在", 404)


def _notes_save(_m, _path, _query, _headers, body):
    _vault_require_token(_headers, _query)  # v1.2.0 登录墙
    data = _load_notes()
    title = ((body or {}).get("title") or "").strip()
    text = (body or {}).get("text") or ""
    images = body.get("images") if isinstance(body, dict) else None
    if not isinstance(images, list):
        images = []
    images = [str(i) for i in images if str(i).strip()]
    if not title and not text.strip() and not images:
        raise ApiError("笔记内容不能全为空", 400)
    nid = (body or {}).get("id") or ""
    if nid:
        for n in data["notes"]:
            if n.get("id") == nid:
                n["title"] = title
                n["text"] = text
                n["images"] = images
                n["updated"] = _now_str()
                _save_secure_json(NOTES_FILE, data)
                return _json_bytes({"ok": True, "item": n})
        raise ApiError("笔记不存在", 404)
    note = {"id": uuid.uuid4().hex[:12], "title": title, "text": text,
            "images": images, "created": _now_str(), "updated": _now_str()}
    data["notes"].append(note)
    _save_secure_json(NOTES_FILE, data)
    return _json_bytes({"ok": True, "item": note})


def _notes_delete(_m, path, _query, _headers, _body):
    _vault_require_token(_headers, _query)  # v1.2.0 登录墙
    data = _load_notes()
    nid = path.rsplit("/", 1)[-1]
    before = len(data["notes"])
    target = None
    for n in data["notes"]:
        if n.get("id") == nid:
            target = n
    if target is None:
        raise ApiError("笔记不存在", 404)
    data["notes"] = [n for n in data["notes"] if n.get("id") != nid]
    _save_secure_json(NOTES_FILE, data)
    # 该笔记独有的图片一并清理（别处还引用的保留）
    used = set()
    for n in data["notes"]:
        used.update(n.get("images") or [])
    for img in (target.get("images") or []):
        if img not in used:
            try:
                p = os.path.join(IMAGES_DIR, os.path.basename(img))
                if os.path.exists(p):
                    os.remove(p)
            except Exception:
                pass
    return _json_bytes({"ok": True})


def _notes_delete_many(_m, _path, _query, _headers, body):
    """v1.2.1 批量删除：body {ids:[...]}；独占图片一并清理。"""
    _vault_require_token(_headers, _query)
    ids = {str(i) for i in ((body or {}).get("ids") or []) if i}
    if not ids:
        raise ApiError("未选择任何笔记", 400)
    data = _load_notes()
    removed_items = [n for n in data["notes"] if n.get("id") in ids]
    if not removed_items:
        raise ApiError("所选笔记不存在", 404)
    data["notes"] = [n for n in data["notes"] if n.get("id") not in ids]
    _save_secure_json(NOTES_FILE, data)
    # 被删笔记的图片若别处不再引用，一并清理
    used = set()
    for n in data["notes"]:
        used.update(n.get("images") or [])
    removed = 0
    for n in removed_items:
        for img in (n.get("images") or []):
            if img not in used:
                try:
                    p = os.path.join(IMAGES_DIR, os.path.basename(img))
                    if os.path.exists(p):
                        os.remove(p)
                except Exception:
                    pass
        removed += 1
    return _json_bytes({"ok": True, "removed": removed})


_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _image_serve(_m, path, _query, _headers, _body):
    _vault_require_token(_headers, _query)  # v1.2.0 登录墙（图片也不再裸奔）
    name = path.rsplit("/", 1)[-1]
    name = _SAFE_NAME_RE.sub("", name)
    if not name or name.startswith("."):
        raise ApiError("无效文件名", 400)
    fp = os.path.join(IMAGES_DIR, name)
    if not os.path.isfile(fp):
        raise ApiError("图片不存在", 404)
    ext = name.rsplit(".", 1)[-1].lower()
    ctype = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
             "gif": "image/gif", "webp": "image/webp"}.get(ext, "application/octet-stream")
    with open(fp, "rb") as f:
        data = f.read()
    plain = secure_decrypt_bytes(data)   # PBSV1 解密；旧明文返回 None 原样发
    if plain is not None:
        data = plain
    return 200, {"Content-Type": ctype,
                 "Cache-Control": "max-age=86400"}, data


def _parse_multipart(body, content_type):
    """极简 multipart/form-data 解析（纯标准库，只用于图片上传）。"""
    m = re.search(r'boundary="?([^";]+)"?', content_type or "")
    if not m:
        raise ApiError("缺少 multipart boundary", 400)
    boundary = m.group(1).encode("utf-8")
    delim = b"--" + boundary
    parts = []
    for chunk in body.split(delim):
        chunk = chunk.strip(b"\r\n")
        if not chunk or chunk == b"--":
            continue
        if b"\r\n\r\n" not in chunk:
            continue
        head, _, payload = chunk.partition(b"\r\n\r\n")
        payload = payload.rstrip(b"\r\n")
        headers = {}
        for line in head.split(b"\r\n"):
            if b":" in line:
                k, _, v = line.partition(b":")
                headers[k.decode("latin-1").strip().lower()] = v.decode("latin-1").strip()
        disp = headers.get("content-disposition", "")
        name_m = re.search(r'name="([^"]*)"', disp)
        file_m = re.search(r'filename="([^"]*)"', disp)
        # v1.5.0 修复：filename 的头部值是 latin-1 解出来的，真实字节是 UTF-8
        # （浏览器直接发 UTF-8，不做 RFC5987 编码）⇒ 中文文件名乱码。
        # 图片上传只取扩展名所以历史上没暴露，附件要用原名才炸出来。
        # 这里按 UTF-8 还原，失败回退 latin-1（兼容老客户端/异常字节）。
        fname_raw = file_m.group(1) if file_m else ""
        try:
            fname = fname_raw.encode("latin-1").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            fname = fname_raw
        parts.append({
            "name": name_m.group(1) if name_m else "",
            "filename": fname,
            "data": payload,
        })
    return parts


def _upload(_m, _path, _query, headers, body_bytes, content_type=""):
    _vault_require_token(headers, _query)   # v1.2.0 登录墙
    parts = _parse_multipart(body_bytes, content_type)
    os.makedirs(IMAGES_DIR, exist_ok=True)
    saved = []
    for p in parts:
        if p["name"] != "file" or not p["filename"]:
            continue
        if len(p["data"]) > MAX_IMAGE_BYTES:
            raise ApiError("图片超过 10MB 上限：%s" % p["filename"], 413)
        if not p["data"]:
            continue
        orig = os.path.basename(p["filename"])
        ext = orig.rsplit(".", 1)[-1].lower() if "." in orig else ""
        if ext == "jpeg":
            ext = "jpg"
        if ext not in ALLOWED_IMAGE_EXT:
            raise ApiError("仅支持 png/jpg/gif/webp：%s" % orig, 400)
        fname = "%s.%s" % (uuid.uuid4().hex[:16], ext)
        _write_bytes_atomic(os.path.join(IMAGES_DIR, fname),
                            secure_encrypt_bytes(p["data"]))
        saved.append(fname)
    if not saved:
        raise ApiError("没有可保存的图片文件", 400)
    return _json_bytes({"ok": True, "files": saved})


# ============================================================
# 密码库附件（v1.5.0）：任意文件类型，PBSV1 加密落盘
# 存 files/ 目录，与随手记图片 images/ 分开 —— 引用计数互不干扰。
# ⚠️ 下载一律 Content-Disposition: attachment + 禁 MIME 嗅探：
#    附件可以是 .html/.svg 这类会执行脚本的类型，内联渲染等于把密码库
#    变成 XSS 入口（同源脚本可读 token 与明文密码）。
# ============================================================

_FILE_ID_RE = re.compile(r"^[0-9a-f]{32}$")


def _safe_display_name(name):
    """原始文件名清洗：只留文件名本身（去路径），剥掉控制字符与引号，
    长度截 120。落盘用的是随机 id，原始名只作展示，不参与路径拼接。"""
    n = os.path.basename(str(name or "").replace("\\", "/")).strip()
    n = "".join(ch for ch in n if ch.isprintable() and ch not in '"\\<>')
    return n[:120] or "未命名文件"


def _file_upload(_m, _path, _query, headers, body_bytes, content_type=""):
    _vault_require_token(headers, _query)   # 登录墙
    parts = _parse_multipart(body_bytes, content_type)
    os.makedirs(FILES_DIR, exist_ok=True)
    saved = []
    for p in parts:
        if p["name"] != "file" or not p["filename"]:
            continue
        if not p["data"]:
            continue
        if len(p["data"]) > MAX_FILE_BYTES:
            raise ApiError("附件超过 50MB 上限：%s" % p["filename"], 413)
        fid = uuid.uuid4().hex            # 32 位十六进制，落盘名与展示名解耦
        _write_bytes_atomic(os.path.join(FILES_DIR, fid),
                            secure_encrypt_bytes(p["data"]))
        saved.append({"id": fid,
                      "name": _safe_display_name(p["filename"]),
                      "size": len(p["data"])})
    if not saved:
        raise ApiError("没有可保存的附件", 400)
    return _json_bytes({"ok": True, "files": saved})


def _file_serve(_m, path, _query, headers, _body):
    """下载附件：强制 attachment，绝不内联渲染。"""
    _vault_require_token(headers, _query)   # 登录墙
    fid = path.rsplit("/", 1)[-1]
    if not _FILE_ID_RE.match(fid):
        raise ApiError("无效附件编号", 400)
    fp = os.path.join(FILES_DIR, fid)
    if not os.path.isfile(fp):
        raise ApiError("附件不存在", 404)
    # 展示名从查询参数取（前端 encodeURIComponent 传），仅用于下载文件名
    name = _safe_display_name(_query.get("name") or "attachment")
    with open(fp, "rb") as f:
        data = f.read()
    plain = secure_decrypt_bytes(data)
    if plain is not None:
        data = plain
    # RFC 5987 编码（中文名不炸）+ attachment 强制下载 + nosniff 禁嗅探
    from urllib.parse import quote as _q
    return 200, {
        "Content-Type": "application/octet-stream",
        "Content-Disposition": "attachment; filename=\"attachment\"; "
                               "filename*=UTF-8''%s" % _q(name, safe=""),
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "no-store",
    }, data


def _files_gc(removed_entries):
    """清理被删记录独占的附件：全库扫引用，只删没人再引用的。
    失败静默（残留文件不致命，下次删除会再试）。"""
    used = set()
    for e in _vault["entries"]:
        for f in (e.get("files") or []):
            if isinstance(f, dict) and f.get("id"):
                used.add(f["id"])
    for e in removed_entries:
        for f in (e.get("files") or []):
            fid = f.get("id") if isinstance(f, dict) else None
            if not fid or fid in used or not _FILE_ID_RE.match(str(fid)):
                continue
            try:
                p = os.path.join(FILES_DIR, str(fid))
                if os.path.isfile(p):
                    os.remove(p)
            except Exception:
                pass


# ============================================================
# 桌面图标注册（装 fpk 不会自动建图标 —— 铁律 A，后台线程补登记）
# ============================================================

def ensure_desktop_entry_bg():
    """后台线程：等 appcenter.app_service 出现本应用后写 trim_sac 两张表。

    安装时序：install_callback（我们已把服务拉起）→ APP_INSTALLED（此刻
    fnOS 才写 appcenter 表）。所以这里轮询等待，最多等 10 分钟。
    """
    import threading

    def _worker():
        import sys
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        try:
            import desktop_entry
        except Exception as e:
            _log("[deskentry] desktop_entry 模块加载失败：%s" % e)
            return
        for i in range(30):
            try:
                app_id, err = desktop_entry.get_app_id(APP_NAME)
                if app_id:
                    r = desktop_entry.register_desktop_entry(
                        APP_NAME, title=APP_TITLE)
                    _log("[deskentry] 注册结果 success=%s steps=%s error=%s"
                         % (r.get("success"), r.get("steps"), r.get("error")))
                    return
            except Exception as e:
                err = str(e)
            time.sleep(20)
        _log("[deskentry] 等待 appcenter 超时（10 分钟），放弃自动注册")

    try:
        t = threading.Thread(target=_worker, daemon=True)
        t.start()
    except Exception:
        pass


def _deskentry_register(_m, _path, _query, _headers, _body):
    """手动触发桌面图标注册（诊断用）。"""
    import sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    try:
        import desktop_entry
    except Exception as e:
        return _json_bytes({"success": False, "error": str(e)}, 500)
    r = desktop_entry.register_desktop_entry(APP_NAME, title=APP_TITLE)
    return _json_bytes(r)


def _log(msg):
    try:
        print("[%s] %s" % (_now_str(), msg), flush=True)
    except Exception:
        pass


# ============================================================
# 自动更新（v1.2.8）：仓库公开，匿名检查 GitHub 上的新版本并静默安装。
# 参考实现：fnstyle_server.py（久经实机验证的 脱离会话安装器 模式）。
# 链路：/api/update/check 拉版本清单 → 前端确认 → /api/update/start
#       worker 线程下载(镜像候选) + sha256 校验 → 脱离会话安装脚本
#       （appcenter-cli uninstall + install-fpk 原卷重试）→
#       /api/update/status 轮询进度；数据在 data-share，卸载重装不丢。
# ============================================================

GITHUB_REPO = "xandy0209/PrivateBook"
_REPO_RAW = "https://raw.githubusercontent.com/%s/main/version.json" % GITHUB_REPO
# 版本清单候选（任一可用即可）：直连 + gh 加速代理 + jsDelivr（分支缓存略滞后，仅兜底）
_VERSION_URLS = [
    _REPO_RAW,
    "https://ghfast.top/" + _REPO_RAW,
    "https://gh-proxy.com/" + _REPO_RAW,
    "https://ghproxy.net/" + _REPO_RAW,
    "https://github.moeyy.xyz/" + _REPO_RAW,
    "https://ghproxy.cc/" + _REPO_RAW,
    "https://fastly.jsdelivr.net/gh/xandy0209/PrivateBook@main/version.json",
    "https://gcore.jsdelivr.net/gh/xandy0209/PrivateBook@main/version.json",
    "https://testingcf.jsdelivr.net/gh/xandy0209/PrivateBook@main/version.json",
    "https://cdn.jsdelivr.net/gh/xandy0209/PrivateBook@main/version.json",
]
# fpk 下载候选：Release 直链 + gh 加速代理（jsDelivr 不伺服 Release 资产）
_DL_PROXIES = ("https://ghfast.top/", "https://gh-proxy.com/",
               "https://ghproxy.net/", "https://github.moeyy.xyz/",
               "https://ghproxy.cc/")

UPDATE_LOCK = threading.Lock()
UPDATE_STATE = {"phase": "idle", "progress": 0, "version": "",
                "message": "", "error": ""}


def _update_set(**kw):
    with UPDATE_LOCK:
        for k, v in kw.items():
            if k in UPDATE_STATE:
                UPDATE_STATE[k] = v


def _ver_tuple(v):
    """'1.2.10' → (1,2,10)；容忍 v 前缀与非数字段（按 0 处理）。"""
    v = (v or "").strip().lstrip("vV")
    parts = []
    for seg in re.split(r"[.\-]", v):
        m = re.match(r"(\d+)", seg)
        parts.append(int(m.group(1)) if m else 0)
        if len(parts) >= 4:
            break
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts[:4])


def _fetch_text_any(urls, timeout=20):
    """依次尝试候选地址拉文本，任一成功即返回；全失败抛最后一个异常。"""
    last = None
    for url in urls:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "privatebook-updater"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8", "replace")
        except Exception as e:
            last = e
            _log("拉取失败 %s : %s" % (url, e))
    raise last or RuntimeError("所有地址均失败")


def _update_check(_m, _path, _query, headers, _body):
    _vault_require_token(headers, _query)
    raw = _fetch_text_any(_VERSION_URLS)
    try:
        info = json.loads(raw)
    except Exception:
        raise ApiError("版本清单格式异常（不是合法 JSON）", 500)
    latest = (info.get("version") or "").strip()
    return _json_bytes({
        "current": APP_VERSION,
        "latest": latest,
        "hasUpdate": bool(latest) and _ver_tuple(latest) > _ver_tuple(APP_VERSION),
        "changelog": info.get("changelog") or "",
        "downloadUrl": info.get("downloadUrl") or "",
        "sha256": info.get("sha256") or "",
        "releaseDate": info.get("releaseDate") or "",
    })


def _sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for blk in iter(lambda: f.read(65536), b""):
            h.update(blk)
    return h.hexdigest()


def _download_any(urls, dest, progress_cb):
    """依次尝试候选下载地址（任一成功即返回字节数）；失败时抛异常。"""
    last = None
    for url in urls:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=90) as resp:
                total = int(resp.headers.get("Content-Length", "0") or "0")
                got = 0
                with open(dest, "wb") as f:
                    while True:
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        f.write(chunk)
                        got += len(chunk)
                        if total:
                            progress_cb(min(100, got * 100 // total))
                return got
        except Exception as e:
            last = e
            _log("下载失败 %s : %s" % (url, e))
    raise last or RuntimeError("所有下载地址均失败")


def _launch_detached_installer(fpk, version):
    """完全脱离本服务会话地执行安装，确保本服务被杀也不影响安装继续。

    ⚠️ 关键点（继承 fnstyle 1.1.10~1.1.13 实测教训）：
    1. 本机预装的是 appcenter-cli（/usr/local/bin/appcenter-cli）；
       install-fpk 对已安装应用是空操作，升级必须先 uninstall 再 install-fpk。
    2. 卸载后的全新安装必须 --volume 指定存储卷（否则假成功）；
       卸载前从 target 软链解析原安装卷，装回时优先原卷、失败逐卷重试。
    3. 成败写结果标记文件，/api/update/status 读到 error 标记时把
       restarting 改判为 error，前端才能显示失败并重试。
    4. 数据安全：私人手册数据全在 data-share（@appshare），卸载不动它，
       无需备份/恢复步骤（fnstyle 同款结论，已实机多次验证）。
    """
    log_path = os.path.join(UPDATE_DIR, "update.log")
    result_path = os.path.join(UPDATE_DIR, "update_result")
    try:
        if os.path.exists(result_path):
            os.remove(result_path)
    except Exception:
        pass
    script = (
        "#!/bin/bash\n"
        "FPK='%s'\nLOG='%s'\nVER='%s'\nRESULT='%s'\n"
        "echo \"[$(date)] bootstrap update to $VER\" >> \"$LOG\"\n"
        "CLI=\"$(command -v appcenter-cli 2>/dev/null || true)\"\n"
        "if [ -z \"$CLI\" ]; then CLI=\"/usr/local/bin/appcenter-cli\"; fi\n"
        "if [ ! -x \"$CLI\" ]; then\n"
        "  echo \"[$(date)] 致命：找不到 appcenter-cli（PATH=$PATH）\" >> \"$LOG\"\n"
        "  echo \"error:找不到 appcenter-cli，无法执行自动安装\" > \"$RESULT\"\n"
        "  exit 1\n"
        "fi\n"
        "echo \"[$(date)] cli: $CLI\" >> \"$LOG\"\n"
        "VOL=''\n"
        "TGT=\"$(readlink -f /var/apps/privatebook/target 2>/dev/null || true)\"\n"
        "case \"$TGT\" in /vol[0-9]*) VOL=\"${TGT#/vol}\"; VOL=\"${VOL%%%%/*}\";; esac\n"
        "echo \"[$(date)] 原安装卷: ${VOL:-未知}（$TGT）\" >> \"$LOG\"\n"
        "echo \"[$(date)] uninstall privatebook\" >> \"$LOG\"\n"
        "yes 2>/dev/null | timeout 300 \"$CLI\" uninstall privatebook >> \"$LOG\" 2>&1 || true\n"
        "echo \"[$(date)] install-fpk\" >> \"$LOG\"\n"
        "if [ -n \"$VOL\" ]; then\n"
        "  timeout 600 \"$CLI\" install-fpk \"$FPK\" --volume \"$VOL\" >> \"$LOG\" 2>&1\n"
        "else\n"
        "  timeout 600 \"$CLI\" install-fpk \"$FPK\" >> \"$LOG\" 2>&1\n"
        "fi\n"
        "ok=0\n"
        "for v in \"$VOL\" 1 2 3 4; do\n"
        "  [ -z \"$v\" ] && continue\n"
        "  if [ -d /var/apps/privatebook ] || [ -d /usr/local/apps/@appcenter/privatebook ]; then ok=1; break; fi\n"
        "  echo \"[$(date)] 未检出安装目录，重试 --volume $v\" >> \"$LOG\"\n"
        "  timeout 600 \"$CLI\" install-fpk \"$FPK\" --volume \"$v\" >> \"$LOG\" 2>&1\n"
        "done\n"
        "if [ \"$ok\" -eq 1 ]; then\n"
        "  echo \"[$(date)] updater exit ok\" >> \"$LOG\"\n"
        "  echo ok > \"$RESULT\"\n"
        "else\n"
        "  echo \"[$(date)] updater exit 失败：重试各卷后仍未安装成功\" >> \"$LOG\"\n"
        "  echo \"error:自动安装失败（已尝试各存储卷，详见 $LOG）\" > \"$RESULT\"\n"
        "fi\n"
    ) % (fpk, log_path, version, result_path)
    script_path = os.path.join(UPDATE_DIR, "updater.sh")
    with open(script_path, "w") as f:
        f.write(script)
    os.chmod(script_path, 0o755)
    _log("启动脱离会话安装脚本: %s" % script_path)
    env = dict(os.environ)
    env["PATH"] = "/usr/local/bin:/usr/trim/bin:" + env.get("PATH", "")
    # start_new_session=True 等价 setsid：本服务被应用中心重启杀掉也不影响安装
    subprocess.Popen(
        ["bash", script_path],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL, env=env,
        start_new_session=True,
    )


def _update_worker(url, version, sha256):
    try:
        os.makedirs(UPDATE_DIR, exist_ok=True)
        fpk = os.path.join(UPDATE_DIR, "update_%s.fpk" % version)
        _update_set(phase="downloading", progress=0, version=version,
                    message="正在下载更新包…", error="")
        cands = [url] + [p + url for p in _DL_PROXIES]
        _download_any(cands, fpk, lambda p: _update_set(progress=p))
        _update_set(phase="verifying", message="正在校验安装包…")
        if sha256:
            actual = _sha256_of(fpk)
            if actual.lower() != sha256.lower():
                raise RuntimeError("校验失败：期望 %s 实际 %s" % (sha256[:12], actual[:12]))
        _update_set(phase="installing", progress=100, message="正在静默安装更新（无需操作）…")
        _launch_detached_installer(fpk, version)
        time.sleep(3)
        _update_set(phase="restarting", message="更新已应用，服务即将重启…")
    except Exception as e:
        _update_set(phase="error", error=str(e), message="更新失败：%s" % e)
        _log("自动更新失败: %s" % e)


def _update_start(_m, _path, _query, headers, body):
    _vault_require_token(headers, _query)
    url = ((body or {}).get("downloadUrl") or "").strip()
    version = ((body or {}).get("version") or "").strip()
    sha256 = ((body or {}).get("sha256") or "").strip()
    if not url or not version:
        raise ApiError("缺少 downloadUrl 或 version", 400)
    with UPDATE_LOCK:
        if UPDATE_STATE["phase"] not in ("idle", "done", "error"):
            raise ApiError("已有更新任务进行中", 409)
        UPDATE_STATE.update(phase="queued", progress=0, version=version,
                            message="已接收更新请求", error="")
    threading.Thread(target=_update_worker, args=(url, version, sha256),
                     daemon=True).start()
    return _json_bytes({"ok": True, "phase": "queued"})


def _update_status(_m, _path, _query, headers, _body):
    _vault_require_token(headers, _query)
    with UPDATE_LOCK:
        st = dict(UPDATE_STATE)
    # 安装脚本的结果标记：脚本失败时状态不会自然离开 restarting
    #（服务没被重启），必须依据标记把 phase 改判为 error。
    if st.get("phase") == "restarting":
        try:
            with open(os.path.join(UPDATE_DIR, "update_result")) as f:
                r = f.read().strip()
            if r.startswith("error"):
                st["phase"] = "error"
                st["error"] = r.split(":", 1)[1] if ":" in r else r
        except Exception:
            pass
    return _json_bytes(st)


# ============================================================
# 路由表
# ============================================================
# (method, 精确路径或前缀匹配标记) → handler
# 前缀路由用 "PREFIX:<路径>" 前缀键。

# ============================================================
# 设置：数据目录自定义（v1.0.2）
# ============================================================

def _settings_get(_m, _path, _query, headers, _body):
    _vault_require_token(headers, _query)   # v1.0.9：设置信息（含数据目录）仅登录可见
    return _json_bytes({
        "dataDir": DATA_DIR,
        "defaultDir": os.path.realpath(_DATA_DIR_DEFAULT),
        "custom": os.path.realpath(DATA_DIR) != os.path.realpath(_DATA_DIR_DEFAULT),
        "confFile": DATADIR_CONF,
        "version": APP_VERSION,
        "username": _account_read() or "",
    })


def _settings_datadir(_m, _path, _query, headers, body):
    _vault_require_token(headers, _query)          # 切数据目录必须登录态操作
    new = ((body or {}).get("path") or "").strip().rstrip("/")
    if not new or not os.path.isabs(new):
        raise ApiError("请填写绝对路径（以 / 开头）", 400)
    new = os.path.normpath(new)
    cur = os.path.realpath(DATA_DIR)
    new_real = os.path.realpath(new)
    if new_real == cur:
        return _json_bytes({"ok": True, "dataDir": cur, "migrated": 0})
    # 基本安全约束：NAS 上只允许数据卷路径（防误填系统目录）；
    # 本地测试模式（PB_DATA_DIR 显式设置）放宽为任意绝对路径。
    if not os.environ.get("PB_DATA_DIR"):
        if not new_real.startswith("/vol"):
            raise ApiError("请选择 /vol 开头的数据卷路径（如 /vol1/1000/PrivateBook）", 400)
        if new_real in ("/vol1", "/vol2", "/vol3", "/vol4") or len(new_real) < 8:
            raise ApiError("路径不能是卷根目录", 400)
    try:
        os.makedirs(new_real, exist_ok=True)
        probe = os.path.join(new_real, ".pb-write-test")
        with open(probe, "w") as f:
            f.write("ok")
        os.remove(probe)
    except Exception as e:
        raise ApiError("目录不可写：%s" % e, 400)
    # 迁移：复制现有数据到新目录（旧目录原样保留，作为保底）
    # v1.4.1 安全修正：目标目录已存在的同名文件【绝不覆盖、绝不动它】——
    # 目标里的文件必然是用户更早的数据（可能是老库！），历史上 copy2 无条件
    # 覆盖曾把老 vault.enc 抹成默认目录带来的空库（2026-12-01 老板数据事故
    # 的直接成因之一）。迁移只补缺，不做替换。
    migrated = 0
    skipped = []
    if os.path.isdir(cur):
        for name in os.listdir(cur):
            src = os.path.join(cur, name)
            dst = os.path.join(new_real, name)
            if os.path.isdir(src):
                if not os.path.isdir(dst):
                    shutil.copytree(src, dst)
                    migrated += 1
            elif os.path.exists(dst):
                skipped.append(name)
            else:
                shutil.copy2(src, dst)
                migrated += 1
    # 写配置（原子）→ 切换全局路径 → 清登录态（新目录里的库需重新登录）
    tmpc = DATADIR_CONF + ".tmp." + uuid.uuid4().hex[:8]
    with open(tmpc, "w", encoding="utf-8") as f:
        f.write(new_real + "\n")
    os.replace(tmpc, DATADIR_CONF)
    _apply_data_dir(new_real)
    vault_lock()
    note = "已切换并迁移数据；原目录数据保留未动"
    if skipped:
        note += "；新目录已有 %d 个同名文件，为保护原有数据未覆盖：%s" % (
            len(skipped), "、".join(skipped[:5]) + ("…" if len(skipped) > 5 else ""))
    return _json_bytes({"ok": True, "dataDir": DATA_DIR,
                        "migrated": migrated,
                        "skipped": skipped,
                        "note": note})


def _settings_browse(_m, _path, _query, headers, _body):
    """目录浏览（v1.0.7）：给「数据目录」提供点击选择能力。
    无 path → 列出所有数据卷 /vol*；有 path → 列出其子目录。
    只开放数据卷路径（本地测试模式 PB_DATA_DIR 放宽），跳过 . 开头隐藏目录。"""
    _vault_require_token(headers, _query)
    raw = (_query.get("path") or "").strip()
    loose = bool(os.environ.get("PB_DATA_DIR"))
    if not raw or raw == "/":
        vols = []
        try:
            names = sorted(os.listdir("/"))
        except Exception:
            names = []
        for name in names:
            if name.startswith("vol") and os.path.isdir(os.path.join("/", name)):
                vols.append({"name": name, "path": "/" + name})
        return _json_bytes({"cwd": "", "parent": None, "dirs": vols,
                            "volumes": True})
    p = os.path.normpath(raw)
    if loose:
        if not p.startswith("/"):
            raise ApiError("路径必须以 / 开头", 400)
    else:
        real = os.path.realpath(p)
        if not real.startswith("/vol"):
            raise ApiError("只能浏览数据卷目录（/vol 开头）", 400)
        p = real
    if not os.path.isdir(p):
        raise ApiError("目录不存在：" + p, 400)
    dirs = []
    try:
        for name in sorted(os.listdir(p)):
            if name.startswith("."):
                continue
            full = os.path.join(p, name)
            if os.path.isdir(full):
                dirs.append({"name": name, "path": full})
    except Exception as e:
        raise ApiError("读取目录失败：%s" % e, 400)
    parent = os.path.dirname(p)
    if parent == p or (parent and not loose
                       and not os.path.realpath(parent).startswith("/vol")):
        parent = None
    return _json_bytes({"cwd": p, "parent": parent or None,
                        "dirs": dirs, "volumes": False})


# ============================================================
# 备份导出 / 恢复导入（v1.0.2；zip 纯标准库）
# ============================================================

def _build_backup_zip_bytes():
    """构建备份 zip 的字节内容（手动导出与自动备份共用）。"""
    real = os.path.realpath(DATA_DIR)
    if not os.path.isdir(real):
        raise ApiError("数据目录不存在，没有可备份的内容", 400)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        meta = {"app": APP_NAME, "title": APP_TITLE, "version": APP_VERSION,
                "exportedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
                "note": "vault.enc 为登录密码加密文件，备份同样受密码保护"}
        zf.writestr("backup.json",
                    json.dumps(meta, ensure_ascii=False, allow_nan=False))
        for root, _dirs, files in os.walk(real):
            for fn in files:
                fp = os.path.join(root, fn)
                arc = os.path.relpath(fp, real)
                zf.write(fp, arc)
    return buf.getvalue()


def _backup_export(_m, _path, _query, headers, _body):
    _vault_require_token(headers, _query)          # 备份是敏感操作，需登录态
    body = _build_backup_zip_bytes()
    name = "privatebook-backup-%s.zip" % time.strftime("%Y%m%d-%H%M%S")
    return 200, {
        "Content-Type": "application/zip",
        "Content-Disposition": 'attachment; filename="%s"' % name,
    }, body


def _restore(_m, _path, _query, headers, body_bytes, content_type=""):
    _vault_require_token(headers, _query)          # 恢复覆盖数据，需登录态
    parts = _parse_multipart(body_bytes, content_type)
    data = None
    for p in parts:
        if p["name"] == "file" and p["data"]:
            data = p["data"]
            break
    if not data:
        raise ApiError("没有收到备份文件", 400)
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except Exception:
        raise ApiError("不是有效的 zip 文件", 400)
    names = zf.namelist()
    if "backup.json" not in names:
        raise ApiError("缺少 backup.json —— 不是私人手册的备份文件", 400)
    try:
        meta = json.loads(zf.read("backup.json").decode("utf-8"))
    except Exception:
        raise ApiError("backup.json 无法解析", 400)
    if meta.get("app") != APP_NAME:
        raise ApiError("备份文件来自其他应用，拒绝恢复", 400)
    real = os.path.realpath(DATA_DIR)
    # ① 安全解压到临时目录（逐条校验路径，防 zip 路径穿越）
    tmp = real + ".restore-" + uuid.uuid4().hex[:8]
    os.makedirs(tmp)
    for n in names:
        if n.endswith("/"):
            continue
        dest = os.path.join(tmp, n)
        if not os.path.realpath(dest).startswith(tmp + os.sep):
            continue                        # 路径穿越条目：跳过
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, "wb") as f:
            f.write(zf.read(n))
    if not any(os.path.exists(os.path.join(tmp, f)) for f in
               ("vault.enc", "favor.json", "notes.json")):
        shutil.rmtree(tmp, ignore_errors=True)
        raise ApiError("备份里没有任何数据文件", 400)
    # ② 换目录：旧数据改名保留（.bak-时间戳），临时目录就位
    stamp = time.strftime("%Y%m%d-%H%M%S")
    if os.path.isdir(real):
        os.rename(real, real + ".bak-" + stamp)
    os.rename(tmp, real)
    # ③ 内存态复位（恢复后需重新登录；条目在盘上）
    vault_lock()
    counts = {}
    for key, fn in (("vault", "vault.enc"), ("favor", "favor.json"),
                    ("notes", "notes.json")):
        counts[key] = os.path.exists(os.path.join(real, fn))
    counts["images"] = len(os.listdir(os.path.join(real, "images"))) \
        if os.path.isdir(os.path.join(real, "images")) else 0
    return _json_bytes({"ok": True, "exportedAt": meta.get("exportedAt"),
                        "restored": counts, "bakDir": real + ".bak-" + stamp})


# ============================================================
# 自动备份（v1.4.2）：可配置周期 + 备份位置，到点后台自动执行
# 配置文件 autobackup.conf 与 datadir.conf 同目录（不随数据目录走，
# 理由同 datadir.conf：切目录后配置不能跟着数据走，否则找不到备份位置）。
# ============================================================

AUTOBACKUP_CONF = os.path.join(
    os.path.dirname(os.path.realpath(DATADIR_CONF)), "autobackup.conf")

_BACKUP_NAME_PREFIX = "privatebook-backup-"


def _autobackup_conf_read():
    cfg = {"enabled": False, "days": 1, "dir": "", "keep": 10,
           "lastRun": 0, "lastResult": ""}
    try:
        with open(AUTOBACKUP_CONF, "r", encoding="utf-8") as f:
            cfg.update(json.loads(f.read()))
    except Exception:
        pass
    return cfg


def _autobackup_conf_write(cfg):
    tmpc = AUTOBACKUP_CONF + ".tmp." + uuid.uuid4().hex[:8]
    with open(tmpc, "w", encoding="utf-8") as f:
        f.write(json.dumps(cfg, ensure_ascii=False))
    os.replace(tmpc, AUTOBACKUP_CONF)


def _autobackup_validate_dir(new, loose=False):
    """备份位置校验：绝对路径、数据卷内、可写；绝不指向数据目录里面
    （备份 zip 落在数据目录里会被下次备份连同打包，滚雪球）。"""
    if not new or not os.path.isabs(new):
        raise ApiError("请填写备份位置的绝对路径（以 / 开头）", 400)
    real = os.path.realpath(new)
    if not loose:
        if not real.startswith("/vol"):
            raise ApiError("备份位置请选择 /vol 开头的数据卷路径", 400)
        if real in ("/vol1", "/vol2", "/vol3", "/vol4") or len(real) < 8:
            raise ApiError("备份位置不能是卷根目录", 400)
    data_real = os.path.realpath(DATA_DIR)
    if real == data_real or real.startswith(data_real + os.sep) \
            or data_real.startswith(real + os.sep):
        raise ApiError("备份位置不能是数据目录本身或其内部/上级目录", 400)
    try:
        os.makedirs(real, exist_ok=True)
        probe = os.path.join(real, ".pb-write-test")
        with open(probe, "w") as f:
            f.write("ok")
        os.remove(probe)
    except Exception as e:
        raise ApiError("备份位置不可写：%s" % e, 400)
    return real


def _backup_to_dir(real_dir, keep=10):
    """把备份 zip 写入 real_dir 并轮换，返回备份文件名。
    注意：写盘压缩包 / 数据在盘上加密，失败不触碰任何现有数据文件。"""
    body = _build_backup_zip_bytes()
    name = _BACKUP_NAME_PREFIX + time.strftime("%Y%m%d-%H%M%S") + ".zip"
    fp = os.path.join(real_dir, name)
    tmp = fp + ".tmp." + uuid.uuid4().hex[:8]
    with open(tmp, "wb") as f:
        f.write(body)
    os.replace(tmp, fp)
    # 轮换：按文件名排序（时间戳命名天然有序），保留最近 keep 份
    try:
        zips = sorted(fn for fn in os.listdir(real_dir)
                      if fn.startswith(_BACKUP_NAME_PREFIX)
                      and fn.endswith(".zip"))
        for old in zips[:-keep] if keep > 0 else []:
            try:
                os.remove(os.path.join(real_dir, old))
            except Exception:
                pass
    except Exception:
        pass
    return name


def _autobackup_maybe_run():
    """到期检查 + 执行；任何失败只记进 lastResult，不打扰运行中的服务。"""
    cfg = _autobackup_conf_read()
    if not cfg.get("enabled") or not cfg.get("dir"):
        return
    days = max(1, int(cfg.get("days") or 1))
    if time.time() - float(cfg.get("lastRun") or 0) < days * 86400:
        return
    try:
        name = _backup_to_dir(os.path.realpath(cfg["dir"]),
                              keep=int(cfg.get("keep") or 10))
        cfg["lastRun"] = time.time()
        cfg["lastResult"] = "ok|%s|%s" % (
            time.strftime("%Y-%m-%d %H:%M"), name)
    except Exception as e:
        cfg["lastRun"] = time.time()   # 失败也计一次，避免每 30 分钟反复重试刷盘
        cfg["lastResult"] = "fail|%s|%s" % (
            time.strftime("%Y-%m-%d %H:%M"), str(e)[:120])
    try:
        _autobackup_conf_write(cfg)
    except Exception:
        pass


def _autobackup_loop():
    """后台守护线程：启动时立即检查一次到期（v1.4.5 补漏——原来先睡 30 分钟
    才首次检查 ⇒ 应用重启后要等半小时才补上漏掉的备份），之后每 30 分钟查一次。
    注意：仍依赖应用进程存活；进程挂掉期间到期的备份补不上（2026-12-25 漏备份
    即此原因），所以 GET /api/autobackup 也会触发一次到期检查作为兜底。"""
    while True:
        try:
            _autobackup_maybe_run()
        except Exception:
            pass
        time.sleep(1800)


threading.Thread(target=_autobackup_loop, daemon=True).start()


def _normalize_last_result(raw):
    """规范化 lastResult 为 "ok|fail|时间|详情"。
    v1.4.5 兼容：v1.4.2~1.4.4 的手动备份写过 "ok:时间 文件名"（单冒号分隔），
    前端按 "|" 拆 ⇒ 整串当状态 ⇒ 明明成功却显示 ✗。这里统一归一，存量老数据
    无需重跑备份也能正确显示。"""
    s = (raw or "").strip()
    if not s:
        return ""
    if "|" in s:
        return s
    if s.startswith("ok:") or s.startswith("fail:"):
        ok = s.startswith("ok:")
        rest = s[3:] if ok else s[5:]
        # 时间戳含空格（"2026-12-31 14:12"）⇒ 必须 rsplit 取最后一个空格，
        # 用 partition 会把日期和时间切断（自测断言抓到过）。
        stamp, _, detail = rest.rpartition(" ")
        return "%s|%s|%s" % ("ok" if ok else "fail", stamp, detail)
    return "fail||%s" % s[:120]


def _autobackup_get(_m, _path, _query, headers, _body):
    _vault_require_token(headers, _query)
    # v1.4.5 兜底：打开设置也算一次到期检查 —— 进程挂过又起来、或后台线程
    # 节拍没赶上时，只要有人用就补上，不依赖那个 30 分钟的定时。
    try:
        _autobackup_maybe_run()
    except Exception:
        pass
    cfg = _autobackup_conf_read()
    return _json_bytes({
        "enabled": bool(cfg.get("enabled")),
        "days": cfg.get("days") or 1,
        "dir": cfg.get("dir") or "",
        "keep": cfg.get("keep") or 10,
        "lastRun": float(cfg.get("lastRun") or 0),
        "lastResult": _normalize_last_result(cfg.get("lastResult")),
        "confFile": AUTOBACKUP_CONF,
    })


def _autobackup_save(_m, _path, _query, headers, body):
    _vault_require_token(headers, _query)
    cfg = _autobackup_conf_read()
    enabled = bool((body or {}).get("enabled"))
    days = body.get("days", cfg.get("days") or 1)
    try:
        days = max(1, min(365, int(days)))
    except (TypeError, ValueError):
        raise ApiError("备份周期不合法（1~365 天）", 400)
    keep = body.get("keep", cfg.get("keep") or 10)
    try:
        keep = max(1, min(100, int(keep)))
    except (TypeError, ValueError):
        keep = 10
    new_dir = ((body or {}).get("dir") or "").strip().rstrip("/") \
        if (body or {}).get("dir") is not None else cfg.get("dir") or ""
    loose = bool(os.environ.get("PB_DATA_DIR"))
    real_dir = _autobackup_validate_dir(new_dir, loose=loose) \
        if (enabled or new_dir) else ""
    cfg.update({"enabled": enabled, "days": days, "keep": keep,
                "dir": real_dir or new_dir})
    _autobackup_conf_write(cfg)
    return _json_bytes({"ok": True, "config": {
        "enabled": cfg["enabled"], "days": cfg["days"],
        "dir": cfg["dir"], "keep": cfg["keep"]}})


def _autobackup_run(_m, _path, _query, headers, _body):
    _vault_require_token(headers, _query)
    cfg = _autobackup_conf_read()
    if not cfg.get("dir"):
        raise ApiError("请先在设置里配置备份位置", 400)
    real_dir = _autobackup_validate_dir(cfg["dir"],
                                        loose=bool(os.environ.get("PB_DATA_DIR")))
    name = _backup_to_dir(real_dir, keep=int(cfg.get("keep") or 10))
    cfg["lastRun"] = time.time()
    # v1.4.5 修复：分隔符必须与自动到期路径一致用 "|"，用 ":" 会被前端
    # 拆成一段当状态 ⇒ 明明成功却显示 ✗（2026-12-31 老板实测发现）。
    cfg["lastResult"] = "ok|%s|%s" % (time.strftime("%Y-%m-%d %H:%M"), name)
    _autobackup_conf_write(cfg)
    return _json_bytes({"ok": True, "file": name, "dir": real_dir})


_ROUTES = {
    ("GET", "/api/info"): lambda m, p, q, h, b: _json_bytes({
        "name": APP_NAME, "title": APP_TITLE, "version": APP_VERSION}),

    # ---- 密码库 ----
    ("GET", "/api/vault/status"): _vault_status,
    ("POST", "/api/vault/setup"): _vault_setup,
    ("POST", "/api/vault/unlock"): _vault_unlock,
    ("POST", "/api/vault/lock"): _vault_lock_api,
    ("GET", "/api/vault/entries"): _vault_entries,
    ("POST", "/api/vault/entries"): _vault_entry_add,
    ("POST", "/api/vault/password/change"): _vault_password_change,
    ("POST", "/api/deskentry/register"): _deskentry_register,

    # ---- 人情账本 ----
    ("GET", "/api/favor/records"): _favor_records,
    ("POST", "/api/favor/records"): _favor_add,
    ("GET", "/api/favor/summary"): _favor_summary,
    ("GET", "/api/favor/persons"): _favor_persons,

    # ---- 随手记 ----
    ("GET", "/api/notes/list"): _notes_list,
    ("POST", "/api/notes/save"): _notes_save,
    ("POST", "/api/notes/delete-many"): _notes_delete_many,
    ("POST", "/api/vault/entries/delete-many"): _vault_entry_delete_many,
    ("POST", "/api/favor/records/delete-many"): _favor_delete_many,
    ("POST", "/api/upload"): _upload,

    # ---- 设置 / 备份 ----
    ("GET", "/api/settings"): _settings_get,
    ("POST", "/api/settings/datadir"): _settings_datadir,
    ("GET", "/api/browse"): _settings_browse,
    ("GET", "/api/backup"): _backup_export,
    ("GET", "/api/autobackup"): _autobackup_get,
    ("POST", "/api/autobackup"): _autobackup_save,
    ("POST", "/api/autobackup/run"): _autobackup_run,
    ("POST", "/api/restore"): _restore,

    # ---- 自动更新（v1.2.8）----
    ("GET", "/api/update/check"): _update_check,
    ("POST", "/api/update/start"): _update_start,
    ("GET", "/api/update/status"): _update_status,
}


def _dispatch_dynamic(method, path, query, headers, body, content_type):
    """动态后缀路由：/api/vault/entries/<id>、/api/notes/<id> 等。"""
    if method == "POST" and path.startswith("/api/vault/entries/"):
        tail = path[len("/api/vault/entries/"):]
        if tail == "delete" or tail.endswith("/delete"):
            return _vault_entry_delete(method, path.replace("/delete", ""),
                                       query, headers, body)
        return _vault_entry_update(method, path, query, headers, body)
    if method == "POST" and path.startswith("/api/favor/records/"):
        tail = path[len("/api/favor/records/"):]
        if tail.endswith("/delete"):
            return _favor_delete(method, path.replace("/delete", ""),
                                 query, headers, body)
        return _favor_update(method, path, query, headers, body)
    if method == "GET" and path.startswith("/api/notes/"):
        return _notes_get(method, path, query, headers, body)
    if method == "GET" and path.startswith("/api/image/"):
        return _image_serve(method, path, query, headers, body)
    if method == "GET" and path.startswith("/api/file/"):     # v1.5.0 附件下载
        return _file_serve(method, path, query, headers, body)
    if method == "POST" and path.startswith("/api/notes/"):
        tail = path[len("/api/notes/"):]
        if tail.endswith("/delete"):
            return _notes_delete(method, path.replace("/delete", ""),
                                 query, headers, body)
    return None


def handle_request(method, path, query, headers, body, content_type=""):
    """总入口。返回 (status, headers_dict, body_bytes)。

    query: dict（已解析）；body: 已解析 JSON dict（非 JSON 请求为 None）；
    上传请求传原始字节进 body_bytes。
    """
    path = path.split("?", 1)[0]
    if path.endswith("/"):
        path = path.rstrip("/")
    result = None
    try:
        _vault_sync_state()   # 库文件被外部删除时自愈内存态
        result = _handle_inner(method, path, query, headers, body,
                               content_type)
    except ApiError as e:
        result = _json_bytes({"error": str(e)}, e.status)
    except Exception as e:
        result = _json_bytes({"error": "服务器内部错误：%s" % e}, 500)
    # 访问日志（API only）：解锁异常时拉 server.log 直接定案
    if path.startswith("/api/"):
        try:
            print("[%s] %s %s -> %s token=%s ua=%s" % (
                time.strftime("%Y-%m-%d %H:%M:%S"), method, path,
                result[0], bool(headers.get("X-PB-Token") or
                                headers.get("x-pb-token")),
                (headers.get("User-Agent") or "")[:60]), flush=True)
        except Exception:
            pass
    return result


# multipart 上传路径表（需原始字节 + content_type，与 JSON 路由分开）
_MULTIPART_PATHS = {
    "/api/upload": _upload,
    "/api/file/upload": _file_upload,
}


def _handle_inner(method, path, query, headers, body, content_type):
    key = (method, path)
    # ⚠️ multipart 上传必须放在 _ROUTES 查表【之前】——它们需要原始字节
    # body + content_type，不能走 JSON handler。v1.5.0 曾把 /api/file/upload
    # 写在 `if key in _ROUTES:` 里面却没登记该键 ⇒ 条件永不成立 ⇒ 404
    # 「接口不存在」（2026-12-31 老板实测发现）。
    if method == "POST" and path in _MULTIPART_PATHS:
        return _MULTIPART_PATHS[path](
            method, path, query, headers,
            body if isinstance(body, bytes) else b"", content_type)
    if key in _ROUTES:
        if path == "/api/upload":
            return _upload(method, path, query, headers,
                           body if isinstance(body, bytes) else b"",
                           content_type)
        if path == "/api/restore":
            return _restore(method, path, query, headers,
                            body if isinstance(body, bytes) else b"",
                            content_type)
        return _ROUTES[key](method, path, query, headers, body)
    r = _dispatch_dynamic(method, path, query, headers, body, content_type)
    if r is not None:
        return r
    return _json_bytes({"error": "接口不存在：%s %s" % (method, path)}, 404)
