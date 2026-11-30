#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""fnOS 桌面图标注册 —— 写 trim_sac 库的两张表。

═══════════════════════════════════════════════════════════════════════
🔴🔴 血泪：装 fpk **不会**自动建桌面图标
═══════════════════════════════════════════════════════════════════════
2026-11-29 实测（NAS fnOS 1.2.1102）：

    appcenter-cli install-fpk <pkg>.fpk
      → appcenter.app / app_service / app_shortcut 三张表**都写对了**
        （app_shortcut 里有 desktop 行 → 应用中心显示「桌面快捷方式」）
      → 但 trim_sac.entry（图标注册表）与
        trim_sac.user_desktop_entry（用户桌面摆放）**一行都没有**
      → 结果：应用能装、能跑、能在应用中心看到，
             但 fnOS 桌面上**没有图标**，getEntryList 也过滤掉它。

铁律 20（2026-11-28 记）：`entry.state` 必须 = `running`，
否则 getEntryList 直接过滤 → 桌面看不到。

⇒ **必须显式 INSERT 这两张表**（fnOS 不会自动重建它们）。

═══════════════════════════════════════════════════════════════════════
两张表的列结构（2026-11-29 实测，29 列 / 13 列）
═══════════════════════════════════════════════════════════════════════
`trim_sac.entry`（列序即 INSERT 顺序）：
    id | source | app_name | service_name | app_id | app_type | title
    | desc | icon | open_type | gateway_socket | gateway_prefix | url
    | full_url | fn_connect_allow_proxy | is_admin | is_display
    | display_order | status | file | state | micro_app | native_app
    | install_time | update_time | created_at | updated_at | feature
    | app_source

    🔴 title / desc / url / feature 是 **json 多语言**字段，要带双引号：
       title='"OpenList"'、url='{"path":"/cgi/ThirdParty/openlist/index.cgi"}'
    🔴 app_id 是**数字** → appcenter.app.id（不是 app_name！）

`trim_sac.user_desktop_entry`：
    id | uid | parent_id | item_type | app_name | service_name | entry_id
    | name | folder_path | sort | is_deleted | created_at | updated_at

    🔴 entry_id 留空是正常态（11-25 铁律）
    🔴 sort 从 100 起递增（避免与内置 0~8 / 官方 10~70 撞车）
"""

import json
import os
import subprocess
import time

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

TRIM_SAC_DB = "trim_sac"
APPCENTER_DB = "appcenter"

ENTRY_COLUMNS = [
    "id", "source", "app_name", "service_name", "app_id", "app_type",
    "title", '"desc"', "icon", "open_type", "gateway_socket", "gateway_prefix",
    "url", "full_url", "fn_connect_allow_proxy", "is_admin", "is_display",
    "display_order", "status", "file", "state", "micro_app", "native_app",
    "install_time", "update_time", "created_at", "updated_at", "feature",
    "app_source",
]

UDE_COLUMNS = [
    "id", "uid", "parent_id", "item_type", "app_name", "service_name",
    "entry_id", "name", "folder_path", "sort", "is_deleted",
    "created_at", "updated_at",
]

SOURCE_APP_CENTER = "trim.app-center"
ENTRY_TYPE_IFRAME = "iframe"
APP_TYPE_INSTALLED = "installed"
STATE_RUNNING = "running"

# 桌面 sort 起点 —— 内置 0~8、官方 10~70、老板自己的壳应用 90~120
#   → 我们从 200 起，避免与既有条目撞车
DESKTOP_SORT_BASE = 200


def _psql(db, sql, timeout=30):
    """以 postgres 身份执行 SQL，返回 (rc, stdout, stderr)。"""
    cmd = ["sudo", "-u", "postgres", "psql", "-d", db, "-t", "-A", "-F", "\x1f",
           "-c", sql]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout, r.stderr
    except Exception as e:  # pragma: no cover - 环境异常
        return -1, "", str(e)


def _q(value):
    """把值转成可直接嵌进 SQL 的字面量。"""
    if value is None:
        return "NULL"
    s = str(value)
    return "'" + s.replace("'", "''") + "'"


def _json_q(obj):
    """JSON 字段的字面量（保留双引号，Postgres 里是 text 列）。"""
    return _q(json.dumps(obj, ensure_ascii=False))


def _rows(db, sql, timeout=30):
    rc, out, err = _psql(db, sql, timeout=timeout)
    if rc != 0:
        return None, (err or out).strip()
    rows = []
    for line in out.splitlines():
        if line.strip():
            rows.append(line.split("\x1f"))
    return rows, ""


def get_app_id(appname):
    """取 appcenter.app.id（数字）—— entry.app_id 必须用这个。

    🔴 `appcenter.app` 表**没有英文内部名列**（只有 id / name / i18n_matadata，
    其中 name 是**中文显示名**）→ 不能用 appname 直接查 app 表。
    正确路径：`app_service.app_id`（数字）→ `app.id`。
    """
    sql = ("SELECT a.id FROM app_service s JOIN app a ON a.id = s.app_id "
           "WHERE s.service_name = %s LIMIT 1;" % _q(appname + ".main"))
    rows, err = _rows(APPCENTER_DB, sql)
    if err:
        return None, err
    if not rows:
        return None, "appcenter.app_service 里找不到 %s.main" % appname
    try:
        return int(rows[0][0]), ""
    except Exception:
        return None, "app.id 解析失败：%r" % rows[0][0]


def _get_service_info(appname):
    """取 appcenter.app_service 的关键字段（url / gateway_socket / gateway_prefix）。"""
    sql = ("SELECT id, app_id, url, default_url, gateway_socket, gateway_prefix "
           "FROM app_service WHERE service_name = %s LIMIT 1;"
           % _q(appname + ".main"))
    rows, err = _rows(APPCENTER_DB, sql)
    if err:
        return None, err
    if not rows:
        return None, "appcenter.app_service 里找不到 %s.main" % appname
    r = rows[0]
    return {
        "service_id": r[0],
        "app_id": r[1],
        "url": r[2] or "",
        "default_url": r[3] or "",
        "gateway_socket": r[4] or "",
        "gateway_prefix": r[5] or "",
        "open_type": ENTRY_TYPE_IFRAME,
    }, ""


def _entry_exists(appname):
    sql = "SELECT id FROM entry WHERE app_name = %s LIMIT 1;" % _q(appname)
    rows, err = _rows(TRIM_SAC_DB, sql)
    if err:
        return None, err
    return (rows[0][0] if rows else None), ""


def _ude_exists(appname):
    sql = ("SELECT id FROM user_desktop_entry "
           "WHERE app_name = %s AND item_type = 'entry' LIMIT 1;" % _q(appname))
    rows, err = _rows(TRIM_SAC_DB, sql)
    if err:
        return None, err
    return (rows[0][0] if rows else None), ""


def _next_id(table):
    sql = "SELECT COALESCE(MAX(id), 0) + 1 FROM %s;" % table
    rows, err = _rows(TRIM_SAC_DB, sql)
    if err:
        return None, err
    try:
        return int(rows[0][0]), ""
    except Exception:
        return None, "id 计算失败"


def _next_sort():
    """取桌面 sort：取现有关键词最大 sort + 10（下限 DESKTOP_SORT_BASE）。"""
    sql = ("SELECT COALESCE(MAX(sort), 0) FROM user_desktop_entry "
           "WHERE item_type = 'entry';")
    rows, err = _rows(TRIM_SAC_DB, sql)
    if err:
        return None, err
    try:
        cur = int(rows[0][0])
    except Exception:
        cur = 0
    return max(cur + 10, DESKTOP_SORT_BASE), ""


def register_desktop_entry(appname, title=None, uid=1000, is_admin="f"):
    """把一个已安装的第三方应用注册成桌面图标。

    返回 dict：{success, entry_id, sort, steps, error}
    """
    steps = []

    app_id, err = get_app_id(appname)
    if app_id is None:
        return {"success": False, "error": err, "steps": steps}
    steps.append("取得 app.id=%s" % app_id)

    svc, err = _get_service_info(appname)
    if svc is None:
        return {"success": False, "error": err, "steps": steps}
    steps.append("取得 service：url=%s" % (svc["url"] or "(空)")[:80])

    # 入口 URL：app_service.url 形如 ://${host}/cgi/ThirdParty/<app>/index.cgi
    #            → 取其 path 部分作为 trim_sac.entry.url
    url_path = svc["url"] or svc["default_url"] or ""
    if "://${host}" in url_path:
        url_path = url_path.split("://${host}", 1)[1]
    elif "://" in url_path:
        url_path = "/" + url_path.split("://", 1)[1].split("/", 1)[-1]
    if not url_path.startswith("/"):
        url_path = "/cgi/ThirdParty/%s/index.cgi" % appname

    title = title or appname
    now = time.strftime("%Y-%m-%d %H:%M:%S")

    # ---- ① entry 表 ----
    exist_id, err = _entry_exists(appname)
    if err:
        return {"success": False, "error": err, "steps": steps}
    if exist_id:
        entry_id = int(exist_id)
        # 已存在 → 更新关键字段（幂等重发布）
        # 🔴 app_id 必须一起更新：重装后 appcenter.app.id 会变
        #    （旧行指向已不存在的 app_id ⇒ 孤儿 entry，getEntryList 查不到）
        sql = (
            "UPDATE entry SET title=%s, \"desc\"=%s, icon=%s, open_type=%s, "
            "gateway_socket=%s, gateway_prefix=%s, url=%s, state=%s, "
            "app_id=%s, service_name=%s, updated_at=%s WHERE id=%s;"
            % (_json_q(title), _json_q(""),
               _q("/app-center-static/serviceicon/%s/ui/images/icon_{0}.png"
                  % appname),
               _q(svc["open_type"] or ENTRY_TYPE_IFRAME),
               _q(svc["gateway_socket"]), _q(svc["gateway_prefix"]),
               _json_q({"path": url_path}), _q(STATE_RUNNING),
               str(app_id), _q(appname + ".main"), _q(now),
               entry_id))
        rc, out, err = _psql(TRIM_SAC_DB, sql)
        if rc != 0:
            return {"success": False,
                    "error": "更新 entry 失败：%s" % err.strip()[:300],
                    "steps": steps}
        steps.append("更新 entry（id=%s）" % entry_id)
    else:
        entry_id, err = _next_id("entry")
        if entry_id is None:
            return {"success": False, "error": err, "steps": steps}
        vals = [
            str(entry_id), _q(SOURCE_APP_CENTER), _q(appname),
            _q(appname + ".main"), str(app_id), _q(APP_TYPE_INSTALLED),
            _json_q(title), _json_q(""),
            _q("/app-center-static/serviceicon/%s/ui/images/icon_{0}.png"
               % appname),
            _q(svc["open_type"] or ENTRY_TYPE_IFRAME),
            _q(svc["gateway_socket"]), _q(svc["gateway_prefix"]),
            _json_q({"path": url_path}), _q(""), "0", _q(is_admin), "'t'",
            "0", "NULL", "'{}'", _q(STATE_RUNNING), "'f'", "'f'",
            _q(now), _q(now), _q(now), _q(now), _json_q({}),
            _q("thirdparty"),
        ]
        sql = ("INSERT INTO entry (%s) VALUES (%s);"
               % (", ".join(ENTRY_COLUMNS), ", ".join(vals)))
        rc, out, err = _psql(TRIM_SAC_DB, sql)
        if rc != 0:
            return {"success": False,
                    "error": "写入 entry 失败：%s" % err.strip()[:300],
                    "steps": steps}
        steps.append("写入 entry（id=%s）" % entry_id)

    # ---- ② user_desktop_entry 表 ----
    ude_id, err = _ude_exists(appname)
    if err:
        return {"success": False, "error": err, "steps": steps}
    if ude_id:
        steps.append("桌面摆放记录已存在（id=%s）" % ude_id)
        return {"success": True, "entry_id": entry_id, "sort": None,
                "steps": steps}

    sort, err = _next_sort()
    if sort is None:
        return {"success": False, "error": err, "steps": steps}
    ude_new_id, err = _next_id("user_desktop_entry")
    if ude_new_id is None:
        return {"success": False, "error": err, "steps": steps}
    vals = [
        str(ude_new_id), str(uid), "0", "'entry'", _q(appname),
        _q(appname + ".main"), "NULL", "NULL", "NULL", str(sort), "'f'",
        _q(now), _q(now),
    ]
    sql = ("INSERT INTO user_desktop_entry (%s) VALUES (%s);"
           % (", ".join(UDE_COLUMNS), ", ".join(vals)))
    rc, out, err = _psql(TRIM_SAC_DB, sql)
    if rc != 0:
        return {"success": False,
                "error": "写入 user_desktop_entry 失败：%s" % err.strip()[:300],
                "steps": steps}
    steps.append("写入桌面摆放（id=%s, sort=%s）" % (ude_new_id, sort))

    return {"success": True, "entry_id": entry_id, "sort": sort,
            "steps": steps}


def unregister_desktop_entry(appname):
    """移除桌面图标登记（卸载壳应用时用）。"""
    steps = []
    for table, key in (("entry", "app_name"), ("user_desktop_entry", "app_name")):
        sql = ("DELETE FROM %s WHERE %s = %s AND "
               "(%s <> 'trim.app-center' OR %s IS NOT NULL);"
               % (table, key, _q(appname), key, key))
        rc, out, err = _psql(TRIM_SAC_DB, sql)
        if rc != 0:
            steps.append("%s 删除失败：%s" % (table, err.strip()[:200]))
        else:
            steps.append("%s 已清理" % table)
    return {"success": True, "steps": steps}


def list_desktop_entries():
    """列出桌面图标登记（供「已发布」判定与诊断用）。"""
    rows, err = _rows(
        TRIM_SAC_DB,
        "SELECT id, app_name, service_name, state, source, display_order, title "
        "FROM entry ORDER BY id;")
    if err:
        return {"success": False, "error": err, "items": []}
    items = []
    for r in rows:
        # title 是 json 多语言字段，取 zh-CN 优先，其次原样
        title = ""
        raw = r[6] or ""
        try:
            obj = json.loads(raw)
            if isinstance(obj, dict):
                title = obj.get("zh-CN") or obj.get("zh") or ""
                if not title and len(obj) == 1:
                    title = list(obj.values())[0]
            elif isinstance(obj, str):
                title = obj
        except Exception:
            title = raw.strip('"')
        items.append({
            "id": r[0], "appName": r[1], "serviceName": r[2],
            "state": r[3], "source": r[4], "displayOrder": r[5],
            "title": title,
        })
    return {"success": True, "items": items}


if __name__ == "__main__":  # 手工自检
    import sys
    print(json.dumps(list_desktop_entries(), ensure_ascii=False, indent=2))
