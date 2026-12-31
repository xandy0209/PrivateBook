/* 私人手册 —— 前端逻辑
 * 纪律：
 *  - 所有请求带 AbortController 超时 + 网络失败重试一次（硬规则 6）
 *  - 所有用户内容渲染前 HTML 转义
 *  - JSON 解析失败按错误处理，绝不静默
 */
(function () {
  "use strict";

  /* ================================================================
   * v1.2.7：往 fnOS 原生窗口标题栏注入「刷新 / 新标签页」按钮
   * （与 fnstyle Docker 入口承载页同款做法：
   *   本页与桌面同源 → 可操作 window.top.document；
   *   按钮插在窗口右上控制按钮组（含 svg 的那个子元素）之前，
   *   视觉上位于「最小化」左侧。）
   *
   * 🔴 三级定位，绝不兜底到「全文档第一个 header」——
   *    fnOS 桌面多窗口并存时那正是按钮跑到别的窗口的元凶（fnstyle 踩过）：
   *    ① window.frameElement 父链找包含本 iframe 的窗口容器；
   *    ② 按标题文本「私人手册」匹配；
   *    ③ 都不行 ⇒ 宁可不注入。
   * ================================================================ */
  (function injectTitlebarActions() {
    if (window.top === window.self) return;   // 非窗口内嵌（直接开标签页）不注入
    var MY_TITLE = "私人手册";
    var INJECT_ID = "__pb_titlebar_actions__";
    var APP_URL = "/app/privatebook/";

    function topDoc() {
      try { return window.top.document; } catch (e) { return null; }
    }
    function findOwningWindow() {
      var d = topDoc(); if (!d) return null;
      var fe = null;
      try { fe = window.frameElement; } catch (e) { fe = null; }
      if (!fe) return null;
      var node = fe, guard = 0;
      while (node && guard < 30) {
        guard++;
        if (node.querySelector && node.querySelector(".trim-ui__app-layout--header")) return node;
        node = node.parentNode;
      }
      return null;
    }
    function findHeader() {
      var d = topDoc(); if (!d) return null;
      var own = findOwningWindow();
      if (own) {
        var h = own.querySelector(".trim-ui__app-layout--header");
        if (h) return h;
      }
      var all = d.querySelectorAll(".trim-ui__app-layout--header");
      for (var i = 0; i < all.length; i++) {
        var t = all[i].querySelector(".trim-ui__app-layout--header-title");
        var txt = t ? (t.textContent || "").replace(/\s+/g, "") : "";
        if (txt && txt.indexOf(MY_TITLE) >= 0) return all[i];
      }
      return null;   // ③ 绝不兜底到第一个 header
    }
    function buildActions() {
      var d = window.top.document;
      var wrap = d.createElement("div");
      wrap.id = INJECT_ID;
      wrap.className = "flex items-center shrink-0";
      wrap.setAttribute("data-pb-actions", "1");
      function mkBtn(title, innerHTML, onClick) {
        var b = d.createElement("div");
        b.className = "flex h-full items-center shrink-0 cursor-pointer px-[10px]";
        b.setAttribute("title", title);
        b.setAttribute("role", "button");
        b.innerHTML = innerHTML;
        b.addEventListener("click", function (e) {
          e.preventDefault(); e.stopPropagation();
          onClick();
        });
        return b;
      }
      var icoR = '<span style="display:inline-flex;align-items:center;margin-right:4px;font-size:13px;line-height:1">&#8635;</span>';
      var icoP = '<span style="display:inline-flex;align-items:center;margin-right:4px;font-size:13px;line-height:1">&#8599;</span>';
      wrap.appendChild(mkBtn("重新加载", icoR +
        '<span style="font-size:13px;line-height:1;white-space:nowrap">刷新</span>',
        function () { location.reload(); }));
      wrap.appendChild(mkBtn("在浏览器新标签页打开", icoP +
        '<span style="font-size:13px;line-height:1;white-space:nowrap">新标签页</span>',
        function () { window.open(APP_URL, "_blank", "noopener"); }));
      return wrap;
    }
    function tryInject() {
      var d = topDoc(); if (!d) return true;   // 无法访问顶层 → 放弃
      var hdr = findHeader();
      if (!hdr) return false;
      var titleEl = hdr.querySelector(".trim-ui__app-layout--header-title");
      var ctrlZone = null;
      for (var i = 0; i < hdr.children.length; i++) {
        var c = hdr.children[i];
        if (c !== titleEl && c.querySelector && c.querySelector("svg")) { ctrlZone = c; break; }
      }
      if (!ctrlZone) return false;
      // 清掉历史残留（含跑到别的窗口的旧按钮）
      var strays = d.querySelectorAll("[data-pb-actions]");
      for (var j = 0; j < strays.length; j++) {
        var st = strays[j];
        if (st.id !== INJECT_ID || st.parentNode !== ctrlZone) {
          if (st.parentNode) st.parentNode.removeChild(st);
        }
      }
      if (!d.getElementById(INJECT_ID)) ctrlZone.parentNode.insertBefore(buildActions(), ctrlZone);
      return true;
    }
    // 窗口 chrome 渲染可能晚于本页 → 短间隔重试，成功或超时(15s)即停
    var tries = 0;
    var timer = setInterval(function () {
      tries++;
      if (tryInject() || tries > 30) clearInterval(timer);
    }, 500);
  })();

  var $ = function (sel) { return document.querySelector(sel); };
  var vaultToken = sessionStorage.getItem("pb_vault_token") || "";
  var vaultEntries = [];
  var showPw = {};          // entryId -> bool
  var favorView = "flow";

  function setToken(t) {
    vaultToken = t || "";
    if (t) {
      sessionStorage.setItem("pb_vault_token", t);
      // ★ 主通道走 Cookie：fnOS 网关转发会剥掉自定义 header（访问日志
      // 实锤），cookie 与 fnOS 自身鉴权同通道必然透传。path=/ 覆盖
      // iframe 内所有路径；SameSite=Lax 同源请求全带。
      document.cookie = "pb_token=" + encodeURIComponent(t) +
        "; path=/; SameSite=Lax";
    } else {
      sessionStorage.removeItem("pb_vault_token");
      document.cookie = "pb_token=; path=/; max-age=0";
    }
  }

  // ---------------- 基础 ----------------
  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }

  var toastTimer = null;
  function toast(msg, isErr) {
    var t = $("#toast");
    t.textContent = msg;
    t.className = "toast" + (isErr ? " err" : "");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { t.classList.add("hidden"); }, 2600);
  }

  function api(method, path, body, extra) {
    extra = extra || {};
    var ctrl = new AbortController();
    var timer = setTimeout(function () { ctrl.abort(); }, 10000);
    var opts = {
      method: method,
      signal: ctrl.signal,
      headers: { "X-PB-Token": extra.token || "" }
    };
    if (body !== undefined && body !== null) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    var attempt = function () {
      return fetch(path, opts).then(function (res) {
        return res.text().then(function (txt) {
          var data;
          try { data = JSON.parse(txt); }
          catch (e) { throw new Error("接口返回非 JSON（HTTP " + res.status + "）"); }
          if (!res.ok) {
            var err = new Error(data.error || ("HTTP " + res.status));
            err.status = res.status;
            err.data = data;
            throw err;
          }
          return data;
        });
      });
    };
    return attempt().catch(function (e) {
      if (e.name === "AbortError") e = new Error("请求超时");
      if (e.status) throw e;                 // 业务错误不重试
      return attempt().catch(function (e2) { // 网络失败重试一次
        if (e2.name === "AbortError") throw new Error("请求超时");
        throw e2;
      });
    }).finally(function () { clearTimeout(timer); });
  }

  function copyText(text) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(function () {
        toast("已复制");
      }).catch(function () { fallbackCopy(text); });
    } else { fallbackCopy(text); }
  }
  function fallbackCopy(text) {
    var ta = document.createElement("textarea");
    ta.value = text;
    ta.style.cssText = "position:fixed;left:-9999px;top:0";
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand("copy"); toast("已复制"); }
    catch (e) { toast("复制失败，请手动复制", true); }
    document.body.removeChild(ta);
  }

  // ---------------- 弹层 ----------------
  // v1.2.3：滚动条只作用于内容区（.modal-body），顶部标题固定不随滚动
  // v1.2.4：标题栏右侧加关闭叉叉（底部关闭按钮保留）
  function openModal(html) {
    var box = $("#modalBox");
    box.innerHTML = html;
    var first = box.firstElementChild;
    if (first && (first.tagName === "H2" || first.tagName === "H3")) {
      var head = document.createElement("div");
      head.className = "modal-head";
      box.replaceChild(head, first);
      head.appendChild(first);
      var x = document.createElement("button");
      x.type = "button"; x.className = "modal-x"; x.textContent = "×";
      x.setAttribute("aria-label", "关闭");
      x.addEventListener("click", closeModal);
      head.appendChild(x);
      var body = document.createElement("div");
      body.className = "modal-body";
      while (head.nextSibling) body.appendChild(head.nextSibling);
      box.appendChild(body);
    }
    $("#modal").classList.remove("hidden");
  }
  function closeModal() { $("#modal").classList.add("hidden"); }
  $("#modal").addEventListener("click", function (e) {
    if (e.target === $("#modal")) closeModal();
  });
  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape") closeModal();
  });

  function confirmThen(msg, fn) {
    if (window.confirm(msg)) fn();
  }

  // ---------------- 标签页 ----------------
  $("#tabs").addEventListener("click", function (e) {
    var btn = e.target.closest(".tab");
    if (!btn) return;
    document.querySelectorAll(".tab").forEach(function (t) {
      t.classList.toggle("active", t === btn);
    });
    document.querySelectorAll(".view").forEach(function (v) {
      v.classList.remove("active");
    });
    $("#view-" + btn.dataset.tab).classList.add("active");
    if (btn.dataset.tab === "vault") loadVault();
    if (btn.dataset.tab === "favor") loadFavor();
    if (btn.dataset.tab === "notes") loadNotes();
  });

  // ============================================================
  // 密码库
  // ============================================================
  function vaultShow(which) {
    $("#vaultSetup").classList.toggle("hidden", which !== "setup");
    $("#vaultLock").classList.toggle("hidden", which !== "lock");
    $("#vaultMain").classList.toggle("hidden", which !== "main");
    // v1.0.9：未登录（创建账号/登录视图）时隐藏顶部标签栏与设置按钮，
    // 登录后才能操作任何菜单（老板指出的设计缺陷）。
    $("#topbarRight").classList.toggle("hidden", which !== "main");
  }

  function loadVault() {
    api("GET", "api/vault/status").then(function (r) {
      if (!r.initialized) { setToken(""); vaultShow("setup"); }
      else if (!r.unlocked) { setToken(""); vaultShow("lock"); }
      else if (vaultToken) { vaultShow("main"); refreshEntries(); autoCheckUpdate(); }
      else {
        // ★ 服务端已登录但本页无会话（另一窗口登录后刷新本页等）——
        // 停在登录视图等用户登录，绝不带空 token 进主界面。
        vaultShow("lock");
      }
    }).catch(function (e) { toast(e.message, true); });
  }

  // ---- 自动检查更新（v1.2.9）：进主界面静默查一次/页面会话，发现新版本
  //      把顶栏版本徽标变成提示，点击直达设置弹层的更新入口。失败静默不打扰。 ----
  var updAutoChecked = false;
  function autoCheckUpdate() {
    if (updAutoChecked || !vaultToken) return;
    updAutoChecked = true;
    api("GET", "api/update/check", null, { token: vaultToken })
      .then(function (r) {
        if (!r.hasUpdate) return;
        var tag = $("#verTag");
        if (!tag) return;
        tag.textContent = "新版本 v" + r.latest + "，点击更新";
        tag.style.cursor = "pointer";
        tag.style.color = "#c0392b";
        tag.onclick = function () {
          if (!vaultToken) { toast("请先登录", true); return; }
          api("GET", "api/settings").then(openSettingsModal)
            .catch(function (e) { toast(e.message, true); });
        };
      })
      .catch(function () { /* 离线/网络异常不打扰 */ });
  }

  $("#btnSetup").addEventListener("click", function () {
    var u = $("#setupUser").value.trim();
    var p1 = $("#setupPass1").value, p2 = $("#setupPass2").value;
    if (u.length < 2 || u.length > 32) { toast("用户名 2~32 个字符", true); return; }
    if (!p1 || p1.length < 6) { toast("密码至少 6 位", true); return; }
    if (p1 !== p2) { toast("两次输入不一致", true); return; }
    api("POST", "api/vault/setup", { username: u, password: p1 }).then(function (r) {
      setToken(r.token);
      vaultShow("main");
      refreshEntries();
      autoCheckUpdate();
      toast("账号已创建");
      $("#setupUser").value = "";
      $("#setupPass1").value = $("#setupPass2").value = "";
    }).catch(function (e) { toast(e.message, true); });
  });

  function doLogin() {
    var u = $("#unlockUser").value.trim();
    var p = $("#unlockPass").value;
    if (!u) { toast("请输入用户名", true); return; }
    if (!p) { toast("请输入密码", true); return; }
    api("POST", "api/vault/unlock", { username: u, password: p }).then(function (r) {
      setToken(r.token);
      vaultShow("main");
      refreshEntries();
      autoCheckUpdate();
      $("#unlockPass").value = "";
    }).catch(function (e) {
      toast(e.message, true);
      // 库文件被删除（未创建账号）时自动切回创建页，不让旧页面卡死在登录视图
      if (e.message && (e.message.indexOf("尚未创建账号") >= 0
        || e.message.indexOf("尚未初始化") >= 0)) loadVault();
    });
  }
  $("#btnUnlock").addEventListener("click", doLogin);
  $("#unlockUser").addEventListener("keydown", function (e) {
    if (e.key === "Enter") $("#unlockPass").focus();
  });
  $("#unlockPass").addEventListener("keydown", function (e) {
    if (e.key === "Enter") doLogin();
  });

  // v1.1.1：「修改账号」挪进设置弹层（工具栏不再放按钮）
  // v1.1.2：取消/保存后返回设置弹层（重新拉取，保证用户名等信息最新）
  function backToSettings() {
    api("GET", "api/settings").then(openSettingsModal).catch(closeModal);
  }

  function openAccountModal() {
    // 改弹窗为「修改账号」——用户名与密码均可改，密码可留空不改
    api("GET", "api/vault/status").then(function (st) {
      openModal(
        '<h2>修改账号</h2><div class="form">' +
        '<label>用户名</label><input type="text" id="chgUser" value="' +
          esc(st.username || "") + '">' +
        '<label>原密码（验证身份，必填）</label><input type="password" id="chgOld">' +
        '<label>新密码（留空表示不修改密码）</label><input type="password" id="chgNew1">' +
        '<label>确认新密码</label><input type="password" id="chgNew2">' +
        '<div class="modal-foot">' +
        '<button class="btn" id="btnChgBack">取消</button>' +
        '<button class="btn primary" id="btnChgSave">保存</button></div></div>'
      );
      $("#btnChgBack").addEventListener("click", backToSettings);
      $("#btnChgSave").addEventListener("click", function () {
        var u = $("#chgUser").value.trim();
        var o = $("#chgOld").value, n1 = $("#chgNew1").value, n2 = $("#chgNew2").value;
        if (u.length < 2 || u.length > 32) { toast("用户名 2~32 个字符", true); return; }
        if (!o) { toast("请输入原密码验证身份", true); return; }
        if (n1 || n2) {
          if (n1.length < 6) { toast("新密码至少 6 位", true); return; }
          if (n1 !== n2) { toast("两次新密码不一致", true); return; }
        }
        api("POST", "api/vault/password/change",
            { username: u, old: o, new: n1 }, { token: vaultToken })
          .then(function (r) {
            if (r.token) setToken(r.token);
            backToSettings();   // 保存成功同样回到设置弹层
            toast(n1 ? "账号已更新（密码已修改）" : "账号已更新");
          }).catch(function (e) { toast(e.message, true); });
      });
    }).catch(function (e) { toast(e.message, true); });
  }

  function bindModalClose() {
    var c = $("#modalBox").querySelector("[data-close]");
    if (c) c.addEventListener("click", closeModal);
  }

  function refreshEntries() {
    var kw = $("#vaultKw").value.trim();
    api("GET", "api/vault/entries" + (kw ? "?kw=" + encodeURIComponent(kw) : ""),
      null, { token: vaultToken })
      .then(function (r) {
        vaultEntries = r.items || [];
        renderEntries();
      })
      .catch(function (e) {
        if (e.status === 401) { setToken(""); vaultShow("lock"); return; }
        toast(e.message, true);
      });
  }
  $("#vaultKw").addEventListener("input", function () { pagerReset("vault"); refreshEntries(); });
  $("#btnAddEntry").addEventListener("click", function () { entryModal(null); });

  function entryModal(entry) {
    var e = entry || {};
    var files = (e.files || []).slice();
    openModal(
      '<h2>' + (entry ? "编辑记录" : "新增记录") + '</h2><div class="form">' +
      '<label>标题 *</label><input id="fTitle" value="' + esc(e.title || "") + '" placeholder="如：NAS 管理台">' +
      '<label>网址</label><input id="fUrl" value="' + esc(e.url || "") + '" placeholder="https://">' +
      '<label>用户名 / 账号</label><input id="fUser" value="' + esc(e.username || "") + '">' +
      '<label>密码</label><input id="fPass" value="' + esc(e.password || "") + '">' +
      '<label>备注</label><textarea id="fNote" style="min-height:64px">' + esc(e.note || "") + '</textarea>' +
      // v1.5.0 附件：任意类型，加密存储，下载强制附件（不内联渲染）
      '<label>附件</label>' +
      '<div class="file-list" id="fFiles"></div>' +
      '<input type="file" id="fFile" multiple class="hidden">' +
      '<div><button class="btn sm" id="fAddFile">＋ 添加附件</button> ' +
      '<span class="upload-hint" id="fFileHint">任意格式，单个 ≤50MB，最多 20 个；加密存储</span></div>' +
      '<div class="modal-foot">' +
      '<button class="btn" data-close="1">取消</button>' +
      '<button class="btn primary" id="btnEntrySave">保存</button></div></div>'
    );

    function fmtSize(n) {
      n = +n || 0;
      if (n < 1024) return n + " B";
      if (n < 1048576) return (n / 1024).toFixed(1) + " KB";
      return (n / 1048576).toFixed(1) + " MB";
    }
    function renderFiles() {
      $("#fFiles").innerHTML = files.length
        ? files.map(function (f, i) {
            var url = "api/file/" + encodeURIComponent(f.id) +
              "?name=" + encodeURIComponent(f.name || "");
            return '<div class="file-item">' +
              '<a class="file-name" href="' + url + '" download title="点击下载">' +
              esc(f.name || "未命名文件") + '</a>' +
              '<span class="file-size">' + fmtSize(f.size) + '</span>' +
              '<button type="button" class="file-del" data-i="' + i +
              '" aria-label="移除" title="移除">×</button></div>';
          }).join("")
        : '<div class="file-empty">暂无附件</div>';
    }
    renderFiles();

    $("#fFiles").addEventListener("click", function (ev) {
      var d = ev.target.closest(".file-del");
      if (!d) return;
      files.splice(+d.dataset.i, 1);
      renderFiles();
    });

    $("#fAddFile").addEventListener("click", function () { $("#fFile").click(); });

    $("#fFile").addEventListener("change", function () {
      var list = Array.prototype.slice.call(this.files || []);
      this.value = "";
      if (!list.length) return;
      if (files.length + list.length > 20) {
        toast("最多 20 个附件", true);
        return;
      }
      var hint = $("#fFileHint");
      list.forEach(function (f) {
        if (f.size > 50 * 1024 * 1024) {
          toast("超过 50MB：" + f.name, true);
          return;
        }
        var fd = new FormData();
        fd.append("file", f);
        var ctrl = new AbortController();
        var timer = setTimeout(function () { ctrl.abort(); }, 60000);
        hint.textContent = "上传中… " + f.name;
        fetch("api/file/upload", { method: "POST", body: fd, signal: ctrl.signal })
          .then(function (res) { return res.json(); })
          .then(function (r) {
            if (r.error) throw new Error(r.error);
            (r.files || []).forEach(function (f2) { files.push(f2); });
            renderFiles();
          })
          .catch(function (err) {
            toast(err.name === "AbortError" ? "上传超时：" + f.name
              : (err.message || "上传失败"), true);
          })
          .finally(function () {
            clearTimeout(timer);
            hint.textContent = "任意格式，单个 ≤50MB，最多 20 个；加密存储";
          });
      });
    });

    $("#btnEntrySave").addEventListener("click", function () {
      var body = {
        title: $("#fTitle").value, url: $("#fUrl").value,
        username: $("#fUser").value, password: $("#fPass").value,
        note: $("#fNote").value, files: files
      };
      var p = entry
        ? api("POST", "api/vault/entries/" + entry.id, body, { token: vaultToken })
        : api("POST", "api/vault/entries", body, { token: vaultToken });
      p.then(function () { closeModal(); refreshEntries(); toast("已保存"); })
        .catch(function (err) {
          if (err.status === 401) { setToken(""); vaultShow("lock"); return; }
          toast(err.message, true);
        });
    });
    bindModalClose();
  }

  // ---------------- 分页（v1.2.0，三个列表共用） ----------------
  var pager = {
    vault: { page: 1, size: 20 },
    favor: { page: 1, size: 20 },
    notes: { page: 1, size: 20 }
  };
  var pagerRender = {};   // key -> 重渲染函数（点击翻页后调用）

  document.addEventListener("click", function (e) {
    var bar = e.target.closest(".list-foot");
    if (!bar) return;
    var key = bar.dataset.tab;
    var st = pager[key];
    if (!st) return;
    if (e.target.closest(".pg-prev")) st.page -= 1;
    else if (e.target.closest(".pg-next")) st.page += 1;
    else return;
    if (pagerRender[key]) pagerRender[key]();
  });
  document.addEventListener("change", function (e) {
    var selEl = e.target.closest(".pg-size");
    if (!selEl) return;
    var bar = e.target.closest(".list-foot");
    if (!bar) return;
    var key = bar.dataset.tab;
    pager[key].size = +selEl.value;
    pager[key].page = 1;
    if (pagerRender[key]) pagerRender[key]();
  });
  function pagerReset(key) { pager[key].page = 1; }

  // ---------------- 多选批量删除（v1.2.1，三个列表共用） ----------------
  var sel = { vault: {}, favor: {}, notes: {} };
  var selApi = { vault: "api/vault/entries", favor: "api/favor/records", notes: "api/notes" };
  var selLabel = { vault: "条密码记录", favor: "笔往来记录", notes: "则笔记" };

  // v1.2.2：全选+删除所选在左、分页在右，合并为列表底部单独一行（不换行）
  function listFootHtml(key, total, pageIds) {
    var st = pager[key];
    var pages = Math.max(1, Math.ceil(total / st.size));
    if (st.page > pages) st.page = pages;
    if (st.page < 1) st.page = 1;
    var n = Object.keys(sel[key]).length;
    var allChecked = pageIds.length > 0 &&
      pageIds.every(function (id) { return sel[key][id]; });
    var opts = [10, 20, 50, 100].map(function (m) {
      return '<option value="' + m + '"' + (st.size === m ? " selected" : "") +
        '>' + m + ' 条/页</option>';
    }).join("");
    return '<div class="list-foot" data-tab="' + key + '">' +
      '<div class="lf-left">' +
      '<label class="sel-all"><input type="checkbox" class="sel-all-ck"' +
      (allChecked ? " checked" : "") + '>全选本页</label>' +
      '<span class="sel-info">' + (n ? "已选 " + n + " 项" : "未选择") + '</span>' +
      '<button class="btn sm danger batch-del"' + (n ? "" : " disabled") + '>删除所选</button>' +
      '</div>' +
      '<div class="lf-right">' +
      '<select class="pg-size">' + opts + '</select>' +
      '<span class="pg-total">共 ' + total + ' 条</span>' +
      '<button class="btn sm pg-prev"' + (st.page <= 1 ? " disabled" : "") + '>‹ 上一页</button>' +
      '<span class="pg-cur">' + st.page + ' / ' + pages + ' 页</span>' +
      '<button class="btn sm pg-next"' + (st.page >= pages ? " disabled" : "") + '>下一页 ›</button>' +
      '</div></div>';
  }

  function updateSelInfo(key) {
    var bar = document.querySelector('.list-foot[data-tab="' + key + '"]');
    if (!bar) return;
    var n = Object.keys(sel[key]).length;
    bar.querySelector(".sel-info").textContent = n ? "已选 " + n + " 项" : "未选择";
    bar.querySelector(".batch-del").disabled = !n;
  }

  document.addEventListener("change", function (e) {
    if (e.target.classList && e.target.classList.contains("sel-ck")) {
      var key = e.target.dataset.tab, id = e.target.dataset.id;
      if (!key || !id) return;
      if (e.target.checked) sel[key][id] = true;
      else delete sel[key][id];
      updateSelInfo(key);
      return;
    }
    var all = e.target.closest && e.target.closest(".sel-all-ck");
    if (all) {
      var bar = all.closest(".list-foot");
      var key2 = bar.dataset.tab;
      Array.prototype.forEach.call(
        bar.parentElement.querySelectorAll(".sel-ck"),
        function (ck) {
          ck.checked = all.checked;
          if (ck.checked) sel[key2][ck.dataset.id] = true;
          else delete sel[key2][ck.dataset.id];
        });
      updateSelInfo(key2);
    }
  });

  document.addEventListener("click", function (e) {
    var btn = e.target.closest(".batch-del");
    if (!btn || btn.disabled) return;
    var key = btn.closest(".list-foot").dataset.tab;
    var ids = Object.keys(sel[key]);
    if (!ids.length) return;
    confirmThen("确定删除所选 " + ids.length + " " + selLabel[key] +
      "？删除后不可恢复。", function () {
      api("POST", selApi[key] + "/delete-many", { ids: ids }, { token: vaultToken })
        .then(function (r) {
          sel[key] = {};
          toast("已删除 " + (r.removed || ids.length) + " 项");
          if (pagerRender[key]) pagerRender[key]();
        }).catch(function (er) { toast(er.message, true); });
    });
  });

  function renderEntries() {
    var box = $("#vaultList");
    if (!vaultEntries.length) {
      box.innerHTML = '<div class="card flow-empty">暂无记录，点右上角「新增记录」添加</div>';
      return;
    }
    var st = pager.vault;
    var pages = Math.max(1, Math.ceil(vaultEntries.length / st.size));
    if (st.page > pages) st.page = pages;
    var slice = vaultEntries.slice((st.page - 1) * st.size, st.page * st.size);
    var pageIds = slice.map(function (e) { return e.id; });
    box.innerHTML =
      slice.map(function (e) {
      var shown = showPw[e.id];
      var pwHtml = shown
        ? esc(e.password)
        : '<span class="pw-mask">' + esc(e.password.replace(/./g, "•")) + '</span>';
      return (
        '<div class="entry" data-id="' + e.id + '">' +
        '<div class="e-head"><label class="e-sel"><input type="checkbox" class="sel-ck" data-tab="vault" data-id="' + e.id + '"' +
        (sel.vault[e.id] ? " checked" : "") + '></label><div class="e-title">' + esc(e.title) + '</div>' +
        '<span class="muted" style="font-size:11px">' + esc(e.updated || "") + '</span></div>' +
        '<div class="e-row"><span class="e-label">账号</span>' +
        '<span class="e-value">' + (e.username ? esc(e.username) : '<span class="muted">-</span>') + '</span></div>' +
        '<div class="e-row"><span class="e-label">密码</span>' +
        '<span class="e-value">' + (e.password ? pwHtml : '<span class="muted">-</span>') + '</span>' +
        '<button class="ico-btn" data-act="toggle-pw">' + (shown ? "隐藏" : "显示") + '</button>' +
        '<button class="ico-btn" data-act="copy-pw">复制</button></div>' +
        (e.url ? '<div class="e-row"><span class="e-label">网址</span>' +
          '<span class="e-value"><a href="' + esc(e.url) + '" target="_blank" rel="noopener">' + esc(e.url) + '</a></span>' +
          '<button class="ico-btn" data-act="copy-url">复制</button></div>' : "") +
        (e.note ? '<div class="e-note">' + esc(e.note) + '</div>' : "") +
        // v1.5.0：有附件的记录显示数量标记
        ((e.files || []).length ? '<div class="e-files">' +
          (e.files || []).map(function (f) {
            return '<a class="e-file" href="api/file/' + encodeURIComponent(f.id) +
              '?name=' + encodeURIComponent(f.name || "") + '" download title="下载 ' +
              esc(f.name || "") + '">📎 ' + esc(f.name || "未命名文件") + '</a>';
          }).join("") + '</div>' : "") +
        '<div class="e-foot">' +
        '<button class="ico-btn" data-act="copy-user">复制账号</button>' +
        '<button class="ico-btn" data-act="edit">编辑</button>' +
        '<button class="ico-btn danger" data-act="del">删除</button></div>' +
        '</div>'
      );
    }).join("") + listFootHtml("vault", vaultEntries.length, pageIds);
  }
  pagerRender.vault = renderEntries;

  $("#vaultList").addEventListener("click", function (e) {
    var btn = e.target.closest("[data-act]");
    if (!btn) return;
    var card = e.target.closest(".entry");
    var id = card.dataset.id;
    var entry = vaultEntries.find(function (x) { return x.id === id; });
    if (!entry) return;
    var act = btn.dataset.act;
    if (act === "toggle-pw") { showPw[id] = !showPw[id]; renderEntries(); }
    else if (act === "copy-pw") copyText(entry.password || "");
    else if (act === "copy-url") copyText(entry.url || "");
    else if (act === "copy-user") copyText(entry.username || "");
    else if (act === "edit") entryModal(entry);
    else if (act === "del") {
      confirmThen("确定删除「" + entry.title + "」？", function () {
        api("POST", "api/vault/entries/" + id + "/delete", null, { token: vaultToken })
          .then(function () { delete sel.vault[id]; refreshEntries(); toast("已删除"); })
          .catch(function (err) { toast(err.message, true); });
      });
    }
  });

  // ============================================================
  // 人情账本
  // ============================================================
  var favorPersonsCache = [];

  function loadFavor() {
    api("GET", "api/favor/summary").then(function (r) {
      $("#favorStats").innerHTML =
        stat("累计送出", r.totalOut, "out") +
        stat("累计收进", r.totalIn, "in") +
        stat("往来净额（收进−送出）", r.net, parseFloat(r.net) >= 0 ? "net-pos" : "net-neg") +
        stat("记录笔数", String(r.count || 0), "");
    }).catch(function (e) { toast(e.message, true); });

    api("GET", "api/favor/persons").then(function (r) {
      favorPersonsCache = r.items || [];
      var sel = $("#favorFilterPerson");
      var cur = sel.value;
      sel.innerHTML = '<option value="">全部对象</option>' +
        favorPersonsCache.map(function (p) {
          return '<option value="' + esc(p) + '">' + esc(p) + '</option>';
        }).join("");
      if (cur) sel.value = cur;
      renderFavorPersons();
    }).catch(function (e) { /* 静默：汇总卡片已报错则不重复弹 */ });

    loadFavorFlow();
  }

  function stat(label, value, cls) {
    return '<div class="stat"><div class="s-label">' + esc(label) + '</div>' +
      '<div class="s-value ' + cls + '">' + esc(value) + '</div></div>';
  }

  $("#favorViewSeg").addEventListener("click", function (e) {
    var btn = e.target.closest(".seg-btn");
    if (!btn) return;
    favorView = btn.dataset.favorview;
    document.querySelectorAll("#favorViewSeg .seg-btn").forEach(function (b) {
      b.classList.toggle("active", b === btn);
    });
    $("#favorFlow").classList.toggle("hidden", favorView !== "flow");
    $("#favorPersons").classList.toggle("hidden", favorView !== "persons");
  });

  $("#favorFilterPerson").addEventListener("change", function () { pagerReset("favor"); loadFavorFlow(); });
  $("#favorFilterDir").addEventListener("change", function () { pagerReset("favor"); loadFavorFlow(); });

  function loadFavorFlow() {
    var person = $("#favorFilterPerson").value;
    var dir = $("#favorFilterDir").value;
    var qs = [];
    if (person) qs.push("person=" + encodeURIComponent(person));
    if (dir) qs.push("direction=" + encodeURIComponent(dir));
    api("GET", "api/favor/records" + (qs.length ? "?" + qs.join("&") : ""))
      .then(renderFavorFlow)
      .catch(function (e) { toast(e.message, true); });
  }

  function renderFavorFlow(r) {
    var items = r.items || [];
    if (!items.length) {
      $("#favorFlow").innerHTML = '<div class="flow-empty">暂无往来记录，点右上角「记一笔」开始</div>';
      return;
    }
    var st = pager.favor;
    var pages = Math.max(1, Math.ceil(items.length / st.size));
    if (st.page > pages) st.page = pages;
    var slice = items.slice((st.page - 1) * st.size, st.page * st.size);
    var favorIds = slice.map(function (x) { return x.id; });
    $("#favorFlow").innerHTML =
      '<table class="flow"><thead><tr>' +
      '<th class="sel-td"></th>' +
      '<th>日期</th><th>对象</th><th>方向</th><th>事由</th>' +
      '<th>金额（元）</th><th class="note-td">备注</th><th></th></tr></thead><tbody>' +
      slice.map(function (x) {
        return '<tr data-id="' + x.id + '">' +
          '<td class="sel-td"><input type="checkbox" class="sel-ck" data-tab="favor" data-id="' + x.id + '"' +
          (sel.favor[x.id] ? " checked" : "") + '></td>' +
          '<td>' + esc(x.date) + '</td>' +
          '<td>' + esc(x.person) + '</td>' +
          '<td>' + esc(x.direction) + '</td>' +
          '<td>' + (x.event ? esc(x.event) : '<span class="muted">-</span>') + '</td>' +
          '<td class="amt ' + (x.direction === "送出" ? "out" : "in") + '">' + esc(x.amount) + '</td>' +
          '<td class="note-td muted">' + esc(x.note || "") + '</td>' +
          '<td><button class="ico-btn" data-act="edit">编辑</button> ' +
          '<button class="ico-btn danger" data-act="del">删除</button></td></tr>';
      }).join("") + '</tbody></table>' + listFootHtml("favor", items.length, favorIds);
  }
  pagerRender.favor = function () { loadFavorFlow(); };

  $("#favorFlow").addEventListener("click", function (e) {
    var btn = e.target.closest("[data-act]");
    if (!btn) return;
    var id = e.target.closest("tr").dataset.id;
    api("GET", "api/favor/records").then(function (r) {
      var rec = (r.items || []).find(function (x) { return x.id === id; });
      if (!rec) { toast("记录不存在", true); return; }
      if (btn.dataset.act === "edit") favorModal(rec);
      else confirmThen("确定删除这笔记录？", function () {
        api("POST", "api/favor/records/" + id + "/delete")
          .then(function () { delete sel.favor[id]; loadFavor(); toast("已删除"); })
          .catch(function (err) { toast(err.message, true); });
      });
    }).catch(function (err) { toast(err.message, true); });
  });

  $("#btnAddFavor").addEventListener("click", function () { favorModal(null); });

  function favorModal(rec) {
    var e = rec || {};
    var today = new Date();
    var ymd = today.getFullYear() + "-" +
      String(today.getMonth() + 1).padStart(2, "0") + "-" +
      String(today.getDate()).padStart(2, "0");
    openModal(
      '<h2>' + (rec ? "编辑往来" : "记一笔") + '</h2><div class="form">' +
      '<div class="row2">' +
      '<div><label>对象（人）*</label><input id="fPerson" list="personList" value="' + esc(e.person || "") + '" placeholder="姓名 / 称呼">' +
      '<datalist id="personList">' + favorPersonsCache.map(function (p) {
        return '<option value="' + esc(p) + '">';
      }).join("") + '</datalist></div>' +
      '<div><label>方向 *</label><select id="fDir">' +
      '<option value="送出"' + (e.direction !== "收进" ? " selected" : "") + '>送出</option>' +
      '<option value="收进"' + (e.direction === "收进" ? " selected" : "") + '>收进</option>' +
      '</select></div></div>' +
      '<div class="row2">' +
      '<div><label>金额（元）*</label><input id="fAmount" type="number" step="0.01" min="0.01" value="' + esc(e.amount || "") + '"></div>' +
      '<div><label>日期</label><input id="fDate" type="date" value="' + esc(e.date || ymd) + '"></div></div>' +
      '<label>事由</label><input id="fEvent" list="eventList" value="' + esc(e.event || "") + '" placeholder="婚礼 / 生日 / 乔迁…">' +
      '<datalist id="eventList">' +
      ["婚礼", "满月/百日", "生日", "乔迁", "升学", "探病", "吊唁", "过节", "日常往来", "其他"]
        .map(function (x) { return '<option value="' + x + '">'; }).join("") +
      '</datalist>' +
      '<label>备注</label><textarea id="fNote" style="min-height:56px">' + esc(e.note || "") + '</textarea>' +
      '<div class="modal-foot">' +
      '<button class="btn" data-close="1">取消</button>' +
      '<button class="btn primary" id="btnFavorSave">保存</button></div></div>'
    );
    $("#btnFavorSave").addEventListener("click", function () {
      var body = {
        person: $("#fPerson").value, direction: $("#fDir").value,
        amount: $("#fAmount").value, date: $("#fDate").value,
        event: $("#fEvent").value, note: $("#fNote").value
      };
      var p = rec
        ? api("POST", "api/favor/records/" + rec.id, body)
        : api("POST", "api/favor/records", body);
      p.then(function () { closeModal(); loadFavor(); toast("已保存"); })
        .catch(function (err) { toast(err.message, true); });
    });
    bindModalClose();
  }

  function renderFavorPersons() {
    api("GET", "api/favor/summary").then(function (r) {
      var persons = r.persons || [];
      if (!persons.length) {
        $("#favorPersons").innerHTML = '<div class="flow-empty">暂无往来对象</div>';
        return;
      }
      $("#favorPersons").innerHTML = '<div class="person-grid">' +
        persons.map(function (p) {
          var netVal = parseFloat(p.net);
          var netCls = netVal >= 0 ? "ok" : "warn";
          return '<div class="person-card" data-person="' + esc(p.person) + '">' +
            '<div class="p-head"><span class="p-name">' + esc(p.person) + '</span>' +
            '<span class="p-count">往来 ' + p.count + ' 笔</span></div>' +
            '<div class="p-stats">' +
            '<span>送出 <b class="muted" style="color:var(--warn)">' + esc(p.out) + '</b></span>' +
            '<span>收进 <b style="color:var(--ok)">' + esc(p.in) + '</b></span>' +
            '<span>净额 <b style="color:var(--' + netCls + ')">' + esc(p.net) + '</b></span></div>' +
            '<div class="dir-detail" data-loaded="0">点击展开明细</div></div>';
        }).join("") + '</div>';
    }).catch(function () { });
  }

  $("#favorPersons").addEventListener("click", function (e) {
    var card = e.target.closest(".person-card");
    if (!card) return;
    var detail = card.querySelector(".dir-detail");
    if (detail.dataset.loaded === "1") {
      detail.classList.toggle("hidden");
      return;
    }
    var person = card.dataset.person;
    api("GET", "api/favor/records?person=" + encodeURIComponent(person))
      .then(function (r) {
        detail.dataset.loaded = "1";
        detail.innerHTML = (r.items || []).map(function (x) {
          return '<div class="d-row"><span class="d-txt">' + esc(x.date) + ' ' +
            esc(x.event || "") + (x.note ? "（" + esc(x.note) + "）" : "") +
            '</span><b style="color:var(--' + (x.direction === "送出" ? "warn" : "ok") + ')">' +
            esc(x.direction === "送出" ? "-" : "+") + esc(x.amount) + '</b></div>';
        }).join("") || '<div class="d-row">无明细</div>';
      }).catch(function (err) { toast(err.message, true); });
  });

  // ============================================================
  // 随手记
  // ============================================================
  function loadNotes() {
    var kw = $("#notesKw").value.trim();
    api("GET", "api/notes/list" + (kw ? "?kw=" + encodeURIComponent(kw) : ""))
      .then(function (r) { renderNotes(r.items || []); })
      .catch(function (e) { toast(e.message, true); });
  }
  $("#notesKw").addEventListener("input", function () { pagerReset("notes"); loadNotes(); });
  $("#btnAddNote").addEventListener("click", function () { noteModal(null); });

  function renderNotes(items) {
    if (!items.length) {
      $("#notesList").innerHTML = '<div class="notes-empty">还没有笔记，点右上角「新建笔记」开始记录</div>';
      return;
    }
    var st = pager.notes;
    var pages = Math.max(1, Math.ceil(items.length / st.size));
    if (st.page > pages) st.page = pages;
    var slice = items.slice((st.page - 1) * st.size, st.page * st.size);
    var noteIds = slice.map(function (n) { return n.id; });
    $("#notesList").innerHTML =
      slice.map(function (n) {
      var thumbs = (n.images || []).slice(0, 4).map(function (img) {
        return '<img src="api/image/' + encodeURIComponent(img) + '" loading="lazy" alt="">';
      }).join("");
      return '<div class="note-card" data-id="' + n.id + '">' +
        '<div class="n-title">' + (n.title ? esc(n.title) : '<span class="muted">（无标题）</span>') + '</div>' +
        (n.text ? '<div class="n-text">' + esc(n.text) + '</div>' : "") +
        (thumbs ? '<div class="n-thumbs">' + thumbs + '</div>' : "") +
        '<div class="n-foot"><span class="n-time">' + esc(n.updated || "") + '</span>' +
        '<span class="n-ops">' +
        '<label class="n-sel"><input type="checkbox" class="sel-ck" data-tab="notes" data-id="' + n.id + '"' +
        (sel.notes[n.id] ? " checked" : "") + '> 选择</label>' +
        '<button class="btn sm n-edit" data-id="' + n.id + '">编辑</button>' +
        '<button class="btn sm danger n-del" data-id="' + n.id + '">删除</button>' +
        '</span></div></div>';
    }).join("") + listFootHtml("notes", items.length, noteIds);
  }
  pagerRender.notes = function () { loadNotes(); };

  function openNote(id) {
    api("GET", "api/notes/" + id)
      .then(function (r) { noteModal(r.item); })
      .catch(function (err) { toast(err.message, true); });
  }
  function deleteNote(id) {
    if (!window.confirm("确定删除这条笔记吗？（笔记独占的图片会一并清理）")) return;
    api("POST", "api/notes/" + id + "/delete", null, { token: vaultToken })
      .then(function () { closeModal(); delete sel.notes[id]; toast("笔记已删除"); loadNotes(); })
      .catch(function (e) { toast(e.message, true); });
  }

  $("#notesList").addEventListener("click", function (e) {
    if (e.target.closest(".n-sel") || e.target.closest(".sel-ck")) return;  // 点选择框不打开笔记
    var del = e.target.closest(".n-del");
    if (del) { deleteNote(del.dataset.id); return; }
    var edit = e.target.closest(".n-edit");
    if (edit) { openNote(edit.dataset.id); return; }
    var card = e.target.closest(".note-card");
    if (!card) return;
    openNote(card.dataset.id);
  });

  function noteModal(note) {
    var n = note || {};
    var images = (n.images || []).slice();
    openModal(
      '<h2>' + (note ? "编辑笔记" : "新建笔记") + '</h2><div class="form">' +
      '<label>标题</label><input id="nTitle" value="' + esc(n.title || "") + '">' +
      '<label>内容</label><textarea id="nText" placeholder="记点什么…">' + esc(n.text || "") + '</textarea>' +
      '<label>图片</label>' +
      '<div class="img-pick" id="nThumbs"></div>' +
      '<input type="file" id="nFile" accept="image/png,image/jpeg,image/gif,image/webp" multiple class="hidden">' +
      '<div><button class="btn sm" id="nAddImg">＋ 添加图片</button> ' +
      '<span class="upload-hint">支持 png/jpg/gif/webp，单张 ≤10MB</span></div>' +
      '<div class="modal-foot">' +
      (note ? '<button class="btn danger" id="btnNoteDel">删除笔记</button>' : "") +
      '<button class="btn" data-close="1">取消</button>' +
      '<button class="btn primary" id="btnNoteSave">保存</button></div></div>'
    );
    if (note) {
      $("#btnNoteDel").addEventListener("click", function () {
        deleteNote(note.id);   // 删除成功后 loadNotes 列表会刷新
      });
    }

    function renderThumbs() {
      $("#nThumbs").innerHTML = images.map(function (img, i) {
        return '<span class="img-del" data-i="' + i + '">' +
          '<img src="api/image/' + encodeURIComponent(img) + '" alt=""></span>';
      }).join("");
    }
    renderThumbs();

    $("#nThumbs").addEventListener("click", function (e) {
      var d = e.target.closest(".img-del");
      if (d) { images.splice(+d.dataset.i, 1); renderThumbs(); }
    });

    $("#nAddImg").addEventListener("click", function () { $("#nFile").click(); });

    $("#nFile").addEventListener("change", function () {
      var files = Array.prototype.slice.call(this.files || []);
      if (!files.length) return;
      files.forEach(function (f) {
        var fd = new FormData();
        fd.append("file", f);
        var ctrl = new AbortController();
        var timer = setTimeout(function () { ctrl.abort(); }, 20000);
        fetch("api/upload", { method: "POST", body: fd, signal: ctrl.signal })
          .then(function (res) { return res.json(); })
          .then(function (r) {
            if (r.error) throw new Error(r.error);
            (r.files || []).forEach(function (f2) { images.push(f2); });
            renderThumbs();
          })
          .catch(function (err) {
            toast(err.name === "AbortError" ? "上传超时" : (err.message || "上传失败"), true);
          })
          .finally(function () { clearTimeout(timer); });
      });
      this.value = "";
    });

    $("#btnNoteSave").addEventListener("click", function () {
      var body = { title: $("#nTitle").value, text: $("#nText").value, images: images };
      if (note) body.id = note.id;
      api("POST", "api/notes/save", body)
        .then(function () { closeModal(); loadNotes(); toast("已保存"); })
        .catch(function (err) { toast(err.message, true); });
    });
    bindModalClose();
  }

  // ---------------- 设置：数据目录 / 备份恢复 ----------------
  $("#btnSettings").addEventListener("click", function () {
    if (!vaultToken) { toast("请先登录", true); return; }
    api("GET", "api/settings").then(openSettingsModal)
      .catch(function (e) { toast(e.message, true); });
  });

  // ---------------- 手动锁定（v1.4.0）：暂时离开一键锁 ----------------
  // 后端作废全部会话 + 清内存解锁态 → 所有窗口都回登录页；数据仍是
  // 加密落盘的，重新登录即恢复，不影响内容。
  $("#btnLock").addEventListener("click", function () {
    if (!vaultToken) { toast("请先登录", true); return; }
    api("POST", "api/vault/lock").then(function () {
      setToken("");
      vaultShow("lock");
      toast("已锁定");
    }).catch(function (e) { toast(e.message, true); });
  });

  function openSettingsModal(s) {
    openModal(
      '<h3 class="modal-title">设置</h3>' +
      '<div class="set-block">' +
      '<div class="set-label">数据存储目录</div>' +
      '<div class="set-path">当前：' + esc(s.dataDir) +
      (s.custom ? "（自定义）" : "（默认 data-share）") + "</div>" +
      '<div class="set-row"><input type="text" id="setDataDir" class="grow" placeholder="新目录绝对路径，如 /vol1/1000/PrivateBook">' +
      '<button class="btn" id="ddBrowse">选择…</button></div>' +
      '<div id="ddBox" class="dir-browser hidden">' +
      '<div class="dir-crumbs" id="ddCrumbs"></div>' +
      '<div class="dir-list" id="ddList"></div>' +
      '<div class="set-row"><button class="btn sm" id="ddUp">← 返回上级</button>' +
      '<button class="btn sm primary" id="ddPick">使用此目录</button></div>' +
      '</div>' +
      '<div class="set-hint">切换后现有数据复制到新目录（原目录原样保留）。数据在数据卷上，卸载重装、系统重装（保留数据卷）都不会丢。</div>' +
      '<button class="btn" id="btnSaveDataDir">切换并迁移</button>' +
      "</div>" +
      '<div class="set-block">' +
      '<div class="set-label">备份 / 恢复</div>' +
      '<div class="set-row"><button class="btn" id="btnBackup">导出备份（.zip）</button>' +
      '<button class="btn" id="btnRestorePick">从备份恢复</button></div>' +
      '<input type="file" id="restoreFile" accept=".zip" class="hidden">' +
      '<div class="set-hint">全部数据（密码库 / 人情账本 / 随手记 / 图片）均以登录密码加密存储，备份文件同样加密，离开本机也无法被读取。恢复会覆盖当前数据，旧数据自动保留为 .bak 目录。</div>' +
      "</div>" +
      '<div class="set-block">' +
      '<div class="set-label">自动备份</div>' +
      '<div id="abStatus" class="set-path">当前：加载中…</div>' +
      '<div class="set-row"><select id="abEnabled"><option value="0">停用</option>' +
      '<option value="1">启用</option></select>' +
      '<select id="abDays"><option value="1">每天</option>' +
      '<option value="3">每 3 天</option><option value="7">每 7 天</option>' +
      '<option value="14">每 14 天</option><option value="30">每 30 天</option></select></div>' +
      '<div class="set-row"><input type="text" id="abDir" class="grow" placeholder="备份位置绝对路径，如 /vol2/1000/备份">' +
      '<button class="btn" id="abBrowse">选择…</button></div>' +
      '<div id="abBox" class="dir-browser hidden">' +
      '<div class="dir-crumbs" id="abCrumbs"></div>' +
      '<div class="dir-list" id="abList"></div>' +
      '<div class="set-row"><button class="btn sm" id="abUp">← 返回上级</button>' +
      '<button class="btn sm primary" id="abPick">使用此目录</button></div>' +
      '</div>' +
      '<div class="set-row"><button class="btn primary" id="abSave">保存设置</button>' +
      '<button class="btn" id="abRun">立即备份</button></div>' +
      '<div class="set-hint">到点后自动把全部数据打包为加密 zip 存到备份位置，保留最近 10 份自动轮换；运行中每半小时检查一次是否到期，应用重启也不会漏。备份文件与数据同样加密，离开本机无法读取。</div>' +
      "</div>" +
      '<div class="set-block">' +
      '<div class="set-label">账号</div>' +
      '<div class="set-path">当前：' + esc(s.username || "") + "</div>" +
      '<div class="set-row"><button class="btn" id="btnAccount">修改账号（用户名 / 密码）</button></div>' +
      "</div>" +
      '<div class="set-block">' +
      '<div class="set-label">软件更新</div>' +
      '<div class="set-path">当前版本：v' + esc(s.version || "") + '</div>' +
      '<div class="set-row"><button class="btn" id="btnUpdCheck">检查更新</button></div>' +
      '<div id="updInfo" class="set-hint"></div>' +
      '<div class="set-hint">检查 GitHub 仓库的新版本；发现新版本后一键自动下载、校验并静默安装，数据不受影响。</div>' +
      "</div>"
      // v1.2.5：底部「关闭」按钮移除——标题栏右侧叉叉（×）/ 点遮罩 / Esc 均可关闭
    );
    bindModalClose();
    $("#btnAccount").addEventListener("click", openAccountModal);
    // ---- 目录浏览器（v1.4.2 工厂化：数据目录 / 自动备份位置两处复用） ----
    function mountDirBrowser(p, inputId) {
      var cwd = "";
      function show(s) { $("#" + p + "Box").classList.toggle("hidden", !s); }
      function rowHtml(label, path, isUp) {
        return '<div class="dir-row' + (isUp ? " dir-up" : "") + '" data-path="' +
          esc(path) + '"><span class="dir-ico">' + (isUp ? "↩" : "📁") +
          '</span><span class="dir-name">' + esc(label) + '</span></div>';
      }
      function render(r) {
        cwd = r.cwd || "";
        $("#" + p + "Crumbs").textContent = r.volumes ? "请选择数据卷" : r.cwd;
        var html = "";
        if (r.parent !== null && r.parent !== undefined && !r.volumes) {
          html += rowHtml("..（上级目录）", r.parent, true);
        } else if (!r.volumes) {
          html += rowHtml("..（返回数据卷列表）", "", true);
        }
        (r.dirs || []).forEach(function (d) {
          html += rowHtml(d.name, d.path, false);
        });
        if (!(r.dirs || []).length) {
          html += '<div class="dir-empty">（无子目录）</div>';
        }
        $("#" + p + "List").innerHTML = html;
        Array.prototype.forEach.call(
          document.querySelectorAll("#" + p + "List .dir-row"),
          function (el) {
            el.addEventListener("click", function () {
              load(el.getAttribute("data-path"));
            });
          });
      }
      function load(path) {
        var q = path ? "?path=" + encodeURIComponent(path) : "";
        $("#" + p + "List").innerHTML = '<div class="dir-empty">加载中…</div>';
        api("GET", "api/browse" + q, null, { token: vaultToken })
          .then(render)
          .catch(function (e) { toast(e.message, true); show(false); });
      }
      $("#" + p + "Browse").addEventListener("click", function () {
        if (!vaultToken) { toast("请先登录", true); return; }
        show(true);
        load("");
      });
      $("#" + p + "Up").addEventListener("click", function () {
        if (!cwd) { toast("已在最上层", true); return; }
        load(cwd.replace(/\/+$/, "").replace(/\/[^\/]*$/, "") || "");
      });
      $("#" + p + "Pick").addEventListener("click", function () {
        if (!cwd) { toast("请先进入一个数据卷", true); return; }
        $(inputId).value = cwd;
        show(false);
      });
    }
    mountDirBrowser("dd", "#setDataDir");
    mountDirBrowser("ab", "#abDir");   // v1.4.3 修复：备份位置的目录选择漏绑事件

    // ---- 自动备份（v1.4.2）：周期 + 位置可配置，立即备份 / 到期后台跑 ----
    function abStatusText(c) {
      var st = "当前：" + (c.enabled ? "已启用（每 " + c.days + " 天）" : "未启用");
      if (c.lastResult) {
        var seg = c.lastResult.split("|");
        st += "；上次：" + (seg[0] === "ok" ? "✓ " : "✗ ") + seg.slice(1).join("｜");
      } else {
        st += "；上次：无记录";
      }
      return st;
    }
    api("GET", "api/autobackup").then(function (c) {
      $("#abEnabled").value = c.enabled ? "1" : "0";
      $("#abDays").value = String(c.days || 1);
      if (c.dir) { $("#abDir").value = c.dir; }
      $("#abStatus").textContent = abStatusText(c);
    }).catch(function () {
      $("#abStatus").textContent = "当前：状态读取失败";
    });
    $("#abSave").addEventListener("click", function () {
      api("POST", "api/autobackup", {
        enabled: $("#abEnabled").value === "1",
        days: parseInt($("#abDays").value, 10),
        dir: $("#abDir").value.trim()
      }).then(function (r) {
        toast("自动备份设置已保存");
        $("#abStatus").textContent = abStatusText(r.config);
      }).catch(function (e) { toast(e.message, true); });
    });
    $("#abRun").addEventListener("click", function () {
      var btn = $("#abRun");
      btn.disabled = true;
      api("POST", "api/autobackup/run").then(function (r) {
        toast("备份完成：" + r.file);
        return api("GET", "api/autobackup").then(function (c) {
          $("#abStatus").textContent = abStatusText(c);
        });
      }).catch(function (e) { toast(e.message, true); })
        .then(function () { btn.disabled = false; });
    });
    $("#btnSaveDataDir").addEventListener("click", function () {
      var p = $("#setDataDir").value.trim();
      if (!p) { toast("请填写目录路径", true); return; }
      if (!vaultToken) { toast("请先登录", true); return; }
      api("POST", "api/settings/datadir", { path: p }, { token: vaultToken })
        .then(function (r) {
          // v1.4.1：迁移不再覆盖新目录已有文件，有跳过时明确提示
          toast(r.skipped && r.skipped.length
            ? "已切换：" + r.dataDir + "（" + r.skipped.length + " 个原有文件未覆盖，已保护）"
            : "已切换：" + r.dataDir);
          closeModal();
        })
        .catch(function (e) { toast(e.message, true); });
    });
    // ---- 软件更新（v1.2.8）：检查 → 确认 → 自动下载/校验/静默安装 → 轮询进度 ----
    function updInfo(html) { $("#updInfo").innerHTML = html; }
    function waitServerBack() {
      // 安装会重启服务并清掉登录会话：等应用回来了就整页刷新（回到登录页）
      api("GET", "api/vault/status").then(function () { location.reload(); })
        .catch(function () { setTimeout(waitServerBack, 3000); });
    }
    function pollUpdateStatus() {
      api("GET", "api/update/status", null, { token: vaultToken })
        .then(function (st) {
          var map = {
            queued: "排队中…",
            downloading: "下载中 " + (st.progress || 0) + "%",
            verifying: "校验安装包…",
            installing: "静默安装中（无需操作）…",
            restarting: "安装完成，服务重启中，页面即将自动刷新…",
            done: "更新完成",
            error: "更新失败：" + esc(st.error || "未知错误")
          };
          updInfo(map[st.phase] || esc(st.message || ""));
          if (st.phase === "restarting") { waitServerBack(); return; }
          if (st.phase === "error" || st.phase === "done") return;
          setTimeout(pollUpdateStatus, 1000);
        })
        .catch(function () { setTimeout(pollUpdateStatus, 2500); });
    }
    $("#btnUpdCheck").addEventListener("click", function () {
      if (!vaultToken) { toast("请先登录", true); return; }
      updInfo("检查中…");
      api("GET", "api/update/check", null, { token: vaultToken })
        .then(function (r) {
          if (!r.hasUpdate) {
            updInfo("已是最新版本（v" + esc(r.current) + "）");
            return;
          }
          updInfo('<span style="color:var(--accent,#c00)">发现新版本 v' + esc(r.latest) + '</span>' +
            (r.changelog ? "：" + esc(r.changelog) : "") +
            ' <button class="btn sm primary" id="btnUpdDo">立即更新</button>');
          $("#btnUpdDo").addEventListener("click", function () {
            updInfo("排队中…");
            api("POST", "api/update/start",
                { version: r.latest, downloadUrl: r.downloadUrl, sha256: r.sha256 },
                { token: vaultToken })
              .then(function () { pollUpdateStatus(); })
              .catch(function (e) { updInfo("更新失败：" + esc(e.message)); });
          });
        })
        .catch(function (e) { updInfo("检查失败：" + esc(e.message)); });
    });
    $("#btnBackup").addEventListener("click", function () {
      if (!vaultToken) { toast("请先登录", true); return; }
      var ctrl = new AbortController();
      var timer = setTimeout(function () { ctrl.abort(); }, 120000);
      fetch("api/backup", { headers: { "X-PB-Token": vaultToken },
                            signal: ctrl.signal })
        .then(function (res) {
          if (!res.ok) return res.json().then(function (d) {
            throw new Error(d.error || "HTTP " + res.status);
          });
          var cd = res.headers.get("Content-Disposition") || "";
          var m = cd.match(/filename="([^"]+)"/);
          return res.blob().then(function (b) { return { blob: b, name: m ? m[1] : "privatebook-backup.zip" }; });
        })
        .then(function (r) {
          var a = document.createElement("a");
          a.href = URL.createObjectURL(r.blob);
          a.download = r.name;
          document.body.appendChild(a);
          a.click();
          a.remove();
          toast("备份已导出：" + r.name);
        })
        .catch(function (e) {
          toast(e.name === "AbortError" ? "导出超时" : (e.message || "导出失败"), true);
        })
        .finally(function () { clearTimeout(timer); });
    });
    $("#btnRestorePick").addEventListener("click", function () {
      if (!vaultToken) { toast("请先登录", true); return; }
      $("#restoreFile").click();
    });
    $("#restoreFile").addEventListener("change", function () {
      var f = this.files[0];
      this.value = "";
      if (!f) return;
      if (!window.confirm("恢复会覆盖当前全部数据（旧数据保留为 .bak 目录），继续？")) return;
      var fd = new FormData();
      fd.append("file", f, f.name);
      var ctrl = new AbortController();
      var timer = setTimeout(function () { ctrl.abort(); }, 120000);
      fetch("api/restore", { method: "POST",
                             headers: { "X-PB-Token": vaultToken },
                             body: fd, signal: ctrl.signal })
        .then(function (res) {
          return res.json().then(function (d) {
            if (!res.ok) throw new Error(d.error || "HTTP " + res.status);
            return d;
          });
        })
        .then(function (r) {
          toast("恢复完成（备份于 " + (r.exportedAt || "未知时间") + "）");
          closeModal();
          setToken("");
          vaultEntries = [];
          loadVault();
        })
        .catch(function (e) {
          toast(e.name === "AbortError" ? "恢复超时" : (e.message || "恢复失败"), true);
        })
        .finally(function () { clearTimeout(timer); });
    });
  }

  // ---------------- 启动 ----------------
  api("GET", "api/info").then(function (r) {
    $("#verTag").textContent = "v" + r.version;
    document.title = r.title || "私人手册";
  }).catch(function () { });
  loadVault();
})();
