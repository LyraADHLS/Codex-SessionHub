"use strict";
const $ = (s) => document.querySelector(s),
  $$ = (s) => [...document.querySelectorAll(s)];
const esc = (s) =>
  String(s ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
const icons = {
  bell: "M5.5 10a6.5 6.5 0 0 1 13 0c0 6 2 5.5 2 7a1 1 0 0 1-1 1h-15a1 1 0 0 1-1-1c0-1.5 2-1 2-7M10 21q2 2 4 0M12 2v1.5",
  muted:
    "M3 3l18 18M9 4.2a6.5 6.5 0 0 1 9.5 5.8q0 3 1 4.5M5.9 8q-.4 1-.4 2c0 6-2 5.5-2 7a1 1 0 0 0 1 1H18M10 21q2 2 4 0M12 2v1.5",
  floating:
    "M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0M6.6 12.3C10.1 11.6 8.6 7.2 12 6.6M8.5 15.6C13.2 14 10.8 10 15.5 8.4M12 17.4C15.4 16.8 13.9 12.4 17.4 11.7",
  panel: "M5 3h14q2 0 2 2v14q0 2-2 2H5q-2 0-2-2V5q0-2 2-2M9 3v18",
  grid: "M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z",
  list: "M4 5h1m4 0h11M4 12h1m4 0h11M4 19h1m4 0h11",
  plus: "M5 12h14M12 5v14",
  close: "M6 6l12 12M6 18 18 6",
  right: "m9 6 6 6-6 6",
  settings:
    "M9 2h6l.6 3 2.1 1.2 3-.6 2 4.4-2.4 2 0 2 1.4 2-3.4 4-2.6-1-1.6 1-.6 2h-4l-.6-2-2-1-2.6 1L1 16l2-2v-3L1 9l2.5-4 3 .8L8.5 5zM15.5 12a3.5 3.5 0 1 1-7 0 3.5 3.5 0 1 1 7 0",
  sliders:
    "M3 7h4m5 0h9M3 17h9m5 0h4M12 7a2.5 2.5 0 1 1-5 0 2.5 2.5 0 1 1 5 0M17 17a2.5 2.5 0 1 1-5 0 2.5 2.5 0 1 1 5 0",
  search: "M17.5 10.5a7 7 0 1 1-14 0 7 7 0 1 1 14 0M16 16l5 5",
  image:
    "M5 3h14q2 0 2 2v14q0 2-2 2H5q-2 0-2-2V5q0-2 2-2M3 17l5-5 4 4 5-6 4 5M9 8a1.5 1.5 0 1 1-3 0 1.5 1.5 0 1 1 3 0",
  send: "M21 3 3 10l8 3 3 8zM11 13 21 3",
  shield: "m12 2 8 3v6q0 7-8 11-8-4-8-11V5zM8.5 12l2.5 2.5 4.5-5",
  chat: "M5 4h14q2 0 2 2v10q0 2-2 2h-9l-6 4v-4q-2 0-2-2V7q0-3 3-3M7 9h9m-9 4h6",
  pen: "M4 15 16 3l5 5L9 20l-6 1zM13 6l5 5",
  user: "M16 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0M4 21v-2a6 6 0 0 1 6-6h4a6 6 0 0 1 6 6v2",
};
const icon = (name) =>
  '<svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="' +
  icons[name] +
  '"/></svg>';
$$("[data-i]").forEach((el) =>
  el.insertAdjacentHTML("afterbegin", icon(el.dataset.i)),
);
const grow = '<div class="grow"></div>',
  btn = (a, t, c = "btn", id = "") =>
    '<button class="' +
    c +
    '" data-a="' +
    a +
    '" data-id="' +
    esc(id) +
    '">' +
    t +
    "</button>";
const token = location.hash.slice(1) || sessionStorage.getItem("codex-sessionhub");
if (token) sessionStorage.setItem("codex-sessionhub", token);
history.replaceState(null, "", "/");
const states = {
  running: "执行中",
  completed: "任务完成",
  stale: "久未更新",
  aborted: "已中断",
  error: "出现错误",
  unknown: "状态未知",
};
const pill = (s) =>
  '<span class="pill ' + s + '"><i class="dot"></i>' + tr(states[s]) + "</span>";
const time = (n, long = false) =>
  n
    ? new Date(n * 1000).toLocaleString(SessionHubLanguage.locale, {
        ...(long ? { month: "2-digit", day: "2-digit" } : {}),
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
        hour12: false,
      })
    : "—";
const when = (n) =>
  time(n, new Date(n * 1000).toDateString() !== new Date().toDateString());
const tile = (r) => {
  const initial = Array.from((r.title || "").trim())[0] || "·";
  const color = String(r.id || "").split("").reduce(
    (sum, ch) => (sum * 31 + ch.charCodeAt(0)) % 5, 0,
  );
  return '<span class="tile t' + color + '" aria-hidden="true">' + esc(initial) + "</span>";
};
let state = null,
  busy = false,
  closed = false,
  toastTimer,
  modalRev = 0,
  serial = 0;
const modal = $("#modal");
const row = (id) => state.rows.find((r) => r.id === id);
const board = SessionHubBoard.mount();
SessionHubRefs.init();
const keys = SessionHubKeys.mount();
function toast(t) {
  $("#toast").textContent = t;
  $("#toast").hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => ($("#toast").hidden = true), 4100);
}
function openModal(title, html, actions = "", ok = null) {
  modalRev = state?.rev;
  modal.innerHTML =
    '<div class="dialogBody"><div class="line"><h2>' +
    title +
    "</h2>" +
    grow +
    '<button title="' + tr("关闭窗口") + '" data-a="close" data-i="close">' +
    icon("close") +
    "</button></div>" +
    html +
    '<p class="danger" id="err"></p>' +
    (actions
      ? '<div class="actions">' + btn("close", tr("取消")) + actions + "</div>"
      : "") +
    "</div>";
  if (!modal.open) modal.showModal();
  if (ok)
    $("#modal [data-a=ok]").onclick = async () => {
      try {
        await ok();
      } catch (e) {
        $("#err").textContent = e.message;
      }
    };
}
function confirmAction(title, html, label, action) {
  openModal(title, html, btn("ok", label, "btn primary"), action);
}
function hide() {
  modal.close();
  modal.innerHTML = "";
}
function reset() {
  SessionHubRefs.close();
  keys.close();
  window.SessionHubReader?.close();
  board.reset();
  hide();
  $("#sideList").replaceChildren();
  $("#identity").replaceChildren();
  state = null;
}
async function call(action = "state", payload = {}) {
  if (closed || busy) return;
  const write = action !== "state",
    ticket = ++serial;
  if (write) {
    busy = true;
    $("#busy").hidden = action === "send";
    $("#busy b").textContent =
      action === "verify" ? tr("正在核验账号…") : tr("正在处理…");
    modal.dataset.loading = "true";
    if (modal.open) $("#err").textContent = $("#busy b").textContent;
  }
  try {
    const res = await fetch("/api", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-SessionHub": token || "" },
      body: JSON.stringify({
        action,
        owner: state?.account.id,
        rev: modal.open ? modalRev : state?.rev,
        request: crypto.randomUUID(),
        ...payload,
      }),
    });
    const d = await res.json();
    if (ticket !== serial) return;
    if (!res.ok) throw new Error(d.message || tr("连接失败"));
    if (action === "language") {
      updateLanguage(d.language);
      toast(tr("语言已保存"));
      return;
    }
    updateLanguage(d.language);
    if (action === "shortcuts") {
      keys.close();
      if (modal.open) {
        modalRev = d.state?.rev;
        $("#err").textContent = "";
      }
    } else if (write && action !== "send") hide();
    if (d.state.error) {
      if (state) reset();
      $("#loading").hidden = false;
      $("#waitText").textContent = tr(d.state.error);
      return;
    }
    if (state && state.account.id !== d.state.account.id) reset();
    $("#loading").hidden = true;
    document.title = tr("Codex SessionHub · 会话中枢");
    state = d.state;
    render();
    if (action === "send") return d.result?.[0];
    if (write && !["refresh", "density"].includes(action))
      toast(
        action === "floating"
          ? tr("已唤起悬浮球")
          : action === "orbSettings"
            ? tr("已打开悬浮球设置")
            : action === "shortcuts"
              ? tr("快捷键已保存")
              : action === "notifications"
                ? tr("通知设置已保存")
                : tr("操作完成"),
      );
  } catch (e) {
    const msg =
      e instanceof TypeError ? tr("连接已断开，请从托盘重新打开 Codex SessionHub") : e.message;
    if (ticket !== serial) return;
    if (action === "language" && $("#language"))
      $("#language").value = SessionHubLanguage.mode;
    if (action === "send") throw new Error(msg);
    if (action === "shortcuts") keys.error(msg);
    else if (!write) {
      document.title = tr("Codex SessionHub 连接中断");
      SessionHubRefs.close();
      keys.close();
      window.SessionHubReader?.close();
      $("#loading").hidden = false;
      $("#waitText").textContent = msg;
      hide();
    } else if (modal.open) $("#err").textContent = msg;
    else toast(msg);
  } finally {
    if (write) {
      busy = false;
      $("#busy").hidden = true;
      modal.dataset.loading = "false";
    }
  }
}
function render() {
  const s = state;
  window.SessionHubReader?.sync(s);
  SessionHubNotices.sync(s);
  $("#identity").innerHTML =
    '<span class="avatar">' +
    icon("user") +
    '</span><span class="ellipsis"><b>' + tr("Codex 账号") + '</b><small>' + tr("已连接本机") + '</small></span>' +
    grow +
    icon("right");
  $("#sideList").innerHTML = s.rows
    .map((r) =>
      btn(
        "history",
        tile(r) +
          '<span class="ellipsis">' +
          esc(r.title) +
          "</span>" +
          grow +
          (SessionHubBoard.signals(r) ? '<span class="fresh" title="' + tr("待查看的已完成任务") + '">' + SessionHubBoard.signals(r) + "</span>" : "") +
          '<i class="dot ' +
          r.status +
          '"></i>',
        "",
        r.id,
      ),
    )
    .join("");
  $("#sync").innerHTML = icon("shield") + " " + tr("本地同步于") + " " + time(s.synced);
  $("#warning").innerHTML =
    s.problem || s.keyError
      ? '<div class="notice">' +
        esc([s.problem, s.keyError].filter(Boolean).map((msg) => tr(msg)).join(" ")) +
        "</div>"
      : "";
  const layout = $("#layoutSwitch"),
    dense = !!s.dense;
  const viewName = dense ? tr("卡片视图") : tr("紧凑列表");
  layout.innerHTML =
    icon(dense ? "grid" : "list") + "<span>" + viewName + "</span>";
  layout.title =
    tr("切换到") +
    viewName +
    (s.shortcuts.layout ? " · " + s.shortcuts.layout : "");
  layout.setAttribute("aria-label", tr("切换到") + viewName);
  $("#cardGrid").classList.toggle("dense", dense);
  board.sync(s);
}
function pick(list, ids, readable = false) {
  return (
    '<div class="list" id="choices">' +
    list
      .map(
        (r) =>
          '<div class="pickRow"><label class="item check"><input type="checkbox" value="' +
          esc(r.id) +
          '" ' +
          (ids.has(r.id) ? "checked" : "") +
          ">" +
          tile(r) +
          '<span class="grow ellipsis">' +
          esc(r.title) +
          "<small>" +
          esc(SessionHubRefs.model(r)) +
          " · " +
          esc(r.id.slice(-8)) +
          " · " +
          time(r.updated, true) +
          "</small></span></label>" +
          (readable ? btn("history", tr("最近一轮"), "link", r.id) : "") +
          "</div>",
      )
      .join("") +
    "</div>"
  );
}
const chosen = () => $$("#choices input:checked").map((el) => el.value);
function manage() {
  confirmAction(
    tr("管理对话"),
    '<p>' + tr("只显示当前账号与工作区的本机对话。移除监控不会删除原对话。") + '</p><label class="search">' +
      icon("search") +
      '<input id="find" placeholder="' + tr("搜索名称或编号") + '"></label>' +
      pick(state.catalog, new Set(state.ids), true),
    tr("保存选择"),
    () => call("manage", { ids: chosen() }),
  );
  $("#find").oninput = (e) =>
    $$("#choices .pickRow").forEach(
      (l) =>
        (l.hidden = !l.textContent
          .toLowerCase()
          .includes(e.target.value.toLowerCase())),
    );
}
let pendingLanguage;
document.addEventListener("close", () => {
  if (pendingLanguage && !closed) updateLanguage(pendingLanguage);
}, true);
function updateLanguage(setting) {
  if (!setting) return;
  // Don't replace unfinished forms opened in another window. Apply the newest
  // selection on the next sync after the user closes that dialog.
  if (document.querySelector("#keyDialog[open], #targetInfo[open]") ||
      (modal.open && !$("#language"))) {
    pendingLanguage = setting;
    return;
  }
  pendingLanguage = null;
  if (!SessionHubLanguage.sync(setting)) return;
  board.relabel();
  window.SessionHubReader?.relabel();
  if (modal.open) preferences(true);
  if (state) render();
}
function preferences(keep = false) {
  const seconds = keep ? +$("#seconds").value : state.seconds;
  const sound = keep ? $("#sound").checked : state.sound;
  const revision = modalRev;
  const scroll = modal.querySelector(".dialogBody")?.scrollTop || 0;
  confirmAction(
    tr("账号与平台设置"),
    '<div class="item languageRow"><label for="language" class="grow"><b>' +
      tr("界面语言") + '</b><small>' + tr("语言立即生效") + '</small></label>' +
      '<select id="language"><option value="auto">' + tr("跟随系统") +
      '</option><option value="zh-CN" lang="zh-CN">简体中文</option>' +
      '<option value="en" lang="en">English</option></select></div>' +
      '<div class="item"><span class="avatar">' +
      icon("user") +
      '</span><div class="grow"><b>' + tr("本机 Codex 账号") + '</b><small>' + tr("已核验当前工作区") + '</small></div>' +
      btn("verify", tr("重新核验")) +
      '</div><p>' + tr("跟随本机 Codex 登录。切换账号请先在 Codex 中操作，再重新核验。无法验证身份时停止发送。") + '</p><label class="field">' + tr("看板刷新间隔") + '<select id="seconds">' +
      [5, 15, 30, 60, 120]
        .map(
          (n) =>
            '<option value="' +
            n +
            '" ' +
            (n === seconds ? "selected" : "") +
            ">" +
            n +
            " " + tr("秒") + "</option>",
        )
        .join("") +
      '</select></label><label class="check"><input id="sound" type="checkbox" ' +
      (sound ? "checked" : "") +
      ">" + tr("为任务完成、进度、链接和阶段回复播放提示音") + "</label>" +
      '<div class="item"><span class="grow">' + tr("对话与功能快捷键") + '</span>' +
      btn("keys", tr("设置快捷键")) +
      '</div><div class="item"><span class="grow">' + tr("消息提醒与完全退出") + '</span>' +
      btn("orbSettings", tr("悬浮球设置")) +
      "</div><p>" + tr("关闭看板后悬浮球继续运行。") + "</p>",
    tr("保存设置"),
    () =>
      call("prefs", {
        seconds: +$("#seconds").value,
        sound: $("#sound").checked,
      }),
  );
  const select = $("#language");
  select.value = SessionHubLanguage.mode;
  select.onchange = () => call("language", { language: select.value });
  if (keep) {
    modalRev = revision;
    select.focus({ preventScroll: true });
    modal.querySelector(".dialogBody").scrollTop = scroll;
  }
}
function act(a, id) {
  if (busy || closed || a === "ok") return;
  if (a !== "collapse" && matchMedia("(max-width: 900px)").matches)
    document.body.classList.remove("compact");
  if (a === "close") return hide();
  if (a === "verify") return call("verify");
  if (a === "orbSettings") return call("orbSettings");
  if (!state) return;
  const r = row(id);
  switch (a) {
    case "board":
      board.filter("all");
      scrollTo(0, 0);
      break;
    case "collapse":
      document.body.classList.toggle("compact");
      break;
    case "keys":
      return keys.show(id);
    case "notices":
      return SessionHubNotices.open();
    case "floating":
      return call("floating");
    case "density":
      return call("density", { dense: !state.dense });
    case "native":
      return SessionHubRefs.native(id);
    case "manage":
      return manage();
    case "prefs":
    case "account":
      return preferences();
    case "refresh":
      return call("refresh");
    case "history":
      if (modal.open && !$("#choices")) hide();
      return window.SessionHubReader.open(id);
    case "detail":
      if (!r) return;
      openModal(
        tr("对话详情"),
        '<div class="item">' +
          tile(r) +
          '<b class="ellipsis">' +
          esc(r.title) +
          "</b>" +
          grow +
          pill(r.status) +
          "</div><p>" +
          esc(SessionHubRefs.describe(r)) +
          "</p><p>" +
          esc(r.cwd) +
          "</p><p>" + tr("最后写入") + " " +
          time(r.updated, true) +
          "　·　" + tr("排队") + " " +
          (r.pending ?? tr("未知")) +
          '</p><div class="line"><h3>' + tr("最近回复预览") + '</h3>' +
          grow +
          btn("history", tr("最近一轮"), "link", id) +
          '</div><div class="quote" id="detailPreview"></div>' +
          "<p>" + tr("状态依据本机日志估计，长时间没有新记录不会被判断为已完成。") + "</p>",
        btn("native", tr("原会话 ↗"), "btn", id),
      );
      return SessionHubRefs.render(
        $("#detailPreview"),
        r.preview || tr("近期日志中没有可用回复"),
        r.preview_refs,
        id,
      );
  }
}
document.addEventListener("click", (e) => {
  const b = e.target.closest("[data-a]");
  if (b) act(b.dataset.a, b.dataset.id);
});
modal.addEventListener("cancel", (e) => {
  e.preventDefault();
  if (!busy) hide();
});
async function followOrb() {
  // Only an explicit, authenticated shutdown should close the board. A
  // connection failure must leave the user's current page alone.
  while (!closed) {
    try {
      const response = await fetch("/api", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-SessionHub": token || "" },
        body: JSON.stringify({ action: "lifetime" }),
      });
      if (response.status === 429) {
        await new Promise((resolve) => setTimeout(resolve, 5000));
        continue;
      }
      if (!response.ok) return;
      if (!(await response.json()).closed) continue;
      closed = true;
      ++serial;
      clearInterval(poll);
      reset();
      document.title = tr("Codex SessionHub 已退出");
      $("#loading").hidden = false;
      $("#waitText").textContent = tr("Codex SessionHub 已退出，可以关闭此窗口。");
      $$("#loading button").forEach((b) => (b.hidden = true));
      if (window.opener || history.length === 1) window.close();
    } catch {
      return;
    }
  }
}
const poll = setInterval(() => {
  if (!document.hidden && !busy) call();
}, 4000);
call();
followOrb();
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) call();
});
