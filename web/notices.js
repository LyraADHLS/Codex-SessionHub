"use strict";

// Keep edits local while the dashboard continues to poll for new activity.
const SessionHubNotices = (() => {
  const modeName = (c) => [
    "任务完成",
    c.mode === "A" && "进度",
    c.updates && "提问与异常",
    c.quiet === "always" && "只亮灯",
  ].filter(Boolean).join(" · ");
  const options = (choices, chosen) =>
    choices
      .map(
        ([key, text]) =>
          '<option value="' +
          key +
          '"' +
          (key === chosen ? " selected" : "") +
          ">" +
          text +
          "</option>",
      )
      .join("");

  function thread(r, config) {
    const choice = config.overrides[r.id] || "";
    return `<label class="ntThread">
      ${tile(r)}
      <span class="ntInfo"><b class="ellipsis" title="${esc(r.title)}">${esc(r.title)}</b>
      <small>${esc([SessionHubRefs.model(r), r.id.slice(-6)].join(" · "))}</small></span>
      <select data-nt-thread="${esc(r.id)}" aria-label="${esc(r.title)} 的通知方式">
        ${options(
          [
            ["", "跟随全局"],
            ["B", "仅任务完成"],
            ["A", "完成和进度"],
            ["off", "静音"],
          ],
          choice,
        )}
      </select></label>`;
  }

  function settings(s) {
    const c = s.notifications;
    return `<section id="ntSettings">
      <div class="ntHeading"><div><h3>任务提醒</h3>
      <small id="ntHint"></small></div>
      <input type="checkbox" role="switch" id="ntEnabled" aria-label="任务提醒" ${c.enabled ? "checked" : ""}></div>
      <fieldset id="ntFields">
        <label class="ntHeading ntProgress" for="ntProgress">
          <span><b>实时进度提醒</b>
          <small>进度不计数。主任务完成后，在 Codex 读过的提醒会自动收起。</small></span>
          <input type="checkbox" role="switch" id="ntProgress" aria-label="实时进度提醒" ${c.mode === "A" ? "checked" : ""}>
        </label>
        <label class="ntHeading ntProgress" for="ntUpdates">
          <span><b>提问与异常</b>
          <small>提问和授权卡片保留到回应或收起。失败和中断提示 3 秒。均不响铃。</small></span>
          <input type="checkbox" role="switch" id="ntUpdates" aria-label="提问与异常" ${c.updates ? "checked" : ""}>
        </label>
        <div class="ntChoices">
          <label class="ntWide">只亮灯<select id="ntQuiet">${options(
            [
              ["auto", "全屏时"],
              ["always", "始终"],
              ["never", "关闭"],
            ],
            c.quiet,
          )}</select></label>
          <small class="ntWide ntLightHint">球边短暂亮起，不弹窗、不响铃。进度只记在最近提醒。</small>
          <label class="ntWide">完成和进度停留时间<select id="ntSeconds">${options(
            [
              [3, "3 秒"],
              [6, "6 秒"],
              [10, "10 秒"],
              [0, "手动收起"],
            ],
            c.seconds,
          )}</select></label>
          <label class="check"><input type="checkbox" id="ntSound" ${s.sound ? "checked" : ""}>播放提示音</label>
          <label class="check"><input type="checkbox" id="ntPreview" ${c.preview ? "checked" : ""}>显示消息摘要</label>
        </div>
        <div class="ntHeading"><h3>单独设置对话</h3><small>已接入 ${s.rows.length} 个</small></div>
        <div id="ntThreads">${s.rows.map((r) => thread(r, c)).join("") || "<p>先在看板点击「管理对话」接入会话。</p>"}</div>
      </fieldset>
    </section>`;
  }

  function read() {
    return {
      enabled: $("#ntEnabled").checked,
      mode: $("#ntProgress").checked ? "A" : "B",
      updates: $("#ntUpdates").checked,
      quiet: $("#ntQuiet").value,
      seconds: +$("#ntSeconds").value,
      corner: state.notifications.corner,
      preview: $("#ntPreview").checked,
      overrides: Object.fromEntries(
        $$("[data-nt-thread]")
          .filter((el) => el.value)
          .map((el) => [el.dataset.ntThread, el.value]),
      ),
    };
  }

  function update() {
    const c = read();
    $("#ntFields").disabled = !c.enabled;
    $("#ntTest").disabled = !c.enabled;
    $("#ntTest span").textContent = c.quiet === "always" ? "预览灯光" : "预览提醒";
    $("#ntSeconds").disabled = $("#ntSound").disabled = c.quiet === "always";
    $("#ntHint").textContent = c.enabled
      ? "主任务完成时提醒一次，约每 " + state.signalSeconds + " 秒检查一次"
      : "已关闭弹窗和提示音，悬浮球仍显示待查看的完成数";
    for (const el of $$("[data-nt-thread]")) {
      el.options[0].textContent = "跟随全局";
      el.classList.toggle("ntCustom", !!el.value && el.value !== "off");
    }
  }

  function recent(n) {
    const link = n.native ? "原会话 ↗" : "查看对话";
    return `<article class="ntThread">
      ${tile(n)}<div class="ntInfo"><b class="ellipsis" title="${esc(n.title)}">${esc(n.title)}</b>
      <small>${esc([n.kind, when(n.at), n.model && SessionHubRefs.model(n)].filter(Boolean).join(" · "))}</small>
      ${n.text ? '<div class="ntExcerpt">' + esc(n.text) + "</div>" : ""}</div>
      <button class="link" data-nt-open="${esc(n.key)}" aria-label="${link} ${esc(n.title)}">${link}</button>
    </article>`;
  }

  function sync(s) {
    const notes = s.recentNotices || [],
      bell = $("#noticeBell"),
      enabled = s.notifications.enabled;
    bell
      .querySelector("path")
      .setAttribute("d", icons[enabled ? "bell" : "muted"]);
    bell.title =
      "消息通知 · " +
      (enabled ? modeName(s.notifications) : "已暂停") +
      (notes.length ? " · 最近 " + notes.length + " 条" : "");
    bell.classList.toggle("withNews", enabled && notes.length > 0);
    if (!modal.open || !$("#noticePane")) return;
    $("#ntCount").textContent = notes.length;
    const list = $("#ntList"),
      fingerprint =
        notes.map((n) => n.key).join() + "/" + s.notifications.preview;
    if (list.dataset.shown === fingerprint) return;
    list.dataset.shown = fingerprint;
    list.innerHTML =
      notes.map(recent).join("") ||
      '<div class="ntEmpty">' +
        icon("bell") +
        "<b>暂无提醒</b><small>有新通知时，可以在这里重新打开。</small></div>";
    $("#ntClear").hidden = !notes.length;
  }

  async function action(operation, button, extra = {}) {
    const pane = $("#noticePane"),
      feedback = $("#ntFeedback");
    if (busy || pane.dataset.waiting) return;
    pane.dataset.waiting = "1";
    button.disabled = true;
    feedback.textContent = "";
    try {
      const response = await fetch("/api", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-SessionHub": token || "" },
        body: JSON.stringify({
          action: "notice",
          operation,
          owner: state.account.id,
          ...extra,
        }),
      });
      const info = await response.json();
      if (!response.ok) throw new Error(info.message || "无法操作通知");
      if (!pane.isConnected || !modal.open) return;
      feedback.textContent = info.message;
      if (operation === "clear") {
        state.recentNotices = [];
        sync(state);
        call();
      }
    } catch (error) {
      feedback.textContent =
        error.message || "操作失败，请检查 Codex SessionHub 是否运行。";
    } finally {
      button.disabled = false;
      delete pane.dataset.waiting;
      if (pane.isConnected) update();
    }
  }

  function tab(history) {
    for (const [name, active] of [
      ["ntSettings", !history],
      ["ntRecent", history],
    ]) {
      $("#" + name).hidden = !active;
      $("#" + name + "Tab").setAttribute("aria-pressed", String(active));
    }
    $("#ntFeedback").textContent = "";
    $("#modal .actions").hidden = history;
    $("#noticeContent").scrollTop = 0;
  }

  function open() {
    openModal(
      "消息通知",
      `<div id="noticePane">
      <div class="ntTabs" role="group" aria-label="通知页面">
        <button id="ntSettingsTab" aria-pressed="true" aria-controls="ntSettings">通知设置</button>
        <button id="ntRecentTab" aria-pressed="false" aria-controls="ntRecent">最近提醒<span id="ntCount"></span></button>
      </div>
      <div id="noticeContent">${settings(state)}
      <section id="ntRecent" hidden>
       <div class="ntHeading"><small>最多保留 60 条。Codex 已读后自动移除，退出即清空。</small>
       <button class="link" id="ntClear">清空提醒</button></div>
       <div id="ntList"></div>
      </section></div>
      <div id="ntFeedback" role="status"></div></div>`,
      '<button class="link" id="ntTest">' +
        icon("bell") +
        "<span>预览提醒</span></button>" +
        btn("ok", "保存设置", "btn primary"),
      () =>
        call("notifications", {
          notifications: read(),
          sound: $("#ntSound").checked,
        }),
    );
    $("#ntSettingsTab").onclick = () => tab(false);
    $("#ntRecentTab").onclick = () => tab(true);
    $("#ntSettings").onchange = () => {
      $("#ntFeedback").textContent = "";
      update();
    };
    $("#ntTest").onclick = (e) =>
      action("preview", e.currentTarget, { notifications: read() });
    $("#ntClear").onclick = (e) => action("clear", e.currentTarget);
    $("#ntList").onclick = (e) => {
      const button = e.target.closest("[data-nt-open]");
      if (button) action("open", button, { key: button.dataset.ntOpen });
    };
    update();
    sync(state);
  }
  return { open, sync };
})();
