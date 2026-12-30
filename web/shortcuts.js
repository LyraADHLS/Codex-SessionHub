"use strict";

const SessionHubKeys = (() => {
  const tr = typeof module === "object" && module.exports
    ? require("./i18n.js").tr : SessionHubLanguage.tr;
  const names = {
    summon: "全局唤起悬浮球",
    board: "回到全部对话",
    focus: "只看有提示的对话",
    news: "只看本次完成",
    results: "只看有链接",
    layout: "切换紧凑列表与卡片",
    search: "搜索看板",
    refresh: "刷新当前视图",
    keys: "打开快捷键设置",
  };
  function chord(e) {
    if (
      e.isComposing ||
      e.keyCode === 229 ||
      e.metaKey ||
      e.getModifierState?.("AltGraph")
    )
      return "";
    if (/^Numpad[0-9]$/.test(e.code)) return "";
    const key = /^Digit[0-9]$/.test(e.code)
      ? e.code.slice(-1)
      : e.key.length === 1
        ? e.key.toUpperCase()
        : e.key;
    if (!/^(?:[A-Z0-9]|F(?:[1-9]|10|11)|Enter)$/.test(key)) return "";
    return [e.ctrlKey && "Ctrl", e.altKey && "Alt", e.shiftKey && "Shift", key]
      .filter(Boolean)
      .join("+");
  }
  function conflict(map, labels = names) {
    const used = new Map();
    for (const [id, value] of Object.entries(map)) {
      if (!value) continue;
      if (used.has(value))
        return (
          tr("{key} 重复了，请修改「{a}」或「{b}」。", {
            key: value, a: labels[used.get(value)], b: labels[id],
          })
        );
      used.set(value, id);
    }
    return "";
  }
  function fillNumbers(map, ids) {
    const used = new Set(Object.values(map));
    let index = 1,
      n = 0;
    for (const id of ids) {
      if (map[id]) continue;
      while (index <= 9 && used.has("Ctrl+Alt+" + index)) index++;
      if (index > 9) break;
      map[id] = "Ctrl+Alt+" + index++;
      n++;
    }
    return n;
  }

  function mount() {
    const win = $("#keyDialog"),
      list = $("#keyRows"),
      threads = $("#threadKeyRows"),
      query = $("#keyQuery"),
      hint = $("#keyHint");
    const fields = new Map(),
      options = new Map();
    let map = {},
      labels = {},
      capture = "",
      revision = 0,
      saving = false;
    let ticket = null,
      watch = 0;
    const blank = () => tr("尚未设置");
    function message(msg = "", warn = false) {
      const help = $("#conversationKeys").hidden
        ? tr("全局键仅在托盘运行时生效。")
        : tr("试试 Ctrl + Alt + 1。保存后按键只打开对话，不发送消息。");
      hint.textContent = msg || help;
      hint.classList.toggle("bad", warn);
    }
    const globalKey = (id) =>
      id === "summon" || options.get(id)?.value === "codex";
    function issue() {
      const duplicate = conflict(map, labels);
      if (duplicate) return duplicate;
      for (const [id, value] of Object.entries(map)) {
        if (
          value &&
          globalKey(id) &&
          (value.split("+").length < 3 || value.endsWith("+Enter"))
        )
          return (
            tr("「{label}」的全局键请使用两个修饰键加字母、数字或功能键。", { label: labels[id] })
          );
      }
      return "";
    }
    function draw(msg = "", warning = false) {
      for (const [id, el] of fields) {
        const txt = map[id] || "";
        el.setAttribute("aria-pressed", String(capture === id));
        el.classList.toggle("emptyKey", !txt);
        el.replaceChildren();
        if (capture === id) el.textContent = tr("请按下组合键…");
        else if (!txt) el.textContent = blank();
        else
          for (const t of txt.split("+")) {
            const cap = document.createElement("kbd");
            cap.textContent = t;
            el.append(cap);
          }
        el.setAttribute("aria-label", labels[id] + tr("，") + (txt || blank()));
        el.nextElementSibling.disabled = !txt || saving;
      }
      const error = issue();
      $("#keySave").disabled = !!error || !!capture || saving;
      toggleClear();
      message(error || msg, !!error || warning);
    }

    // Windows consumes registered shortcuts before Chromium sees keydown.
    // During recording the tray returns only our own already-registered chords.
    async function listen(session, stop = false) {
      try {
        const res = await fetch("/api", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-SessionHub": token || "",
          },
          body: JSON.stringify({ action: "keyCapture", ...session, stop }),
          keepalive: stop,
        });
        if (stop || session !== ticket) return;
        const data = await res.json();
        if (session !== ticket) return;
        if (!res.ok) throw new Error();
        if (data.combo) return assign(data.combo);
        watch = setTimeout(() => listen(session), 220);
      } catch {
        if (session !== ticket) return;
        stopRecording();
        draw(tr("未能连接托盘，请重新录入。"), true);
      }
    }
    function stopRecording() {
      capture = "";
      clearTimeout(watch);
      const last = ticket;
      ticket = null;
      if (last) listen(last, true);
    }
    function record(id) {
      if (saving) return;
      stopRecording();
      capture = id;
      if (
        state.shortcuts.summon ||
        Object.values(state.threadKeys || {}).some((t) => t.mode === "codex")
      ) {
        ticket = { ticket: crypto.randomUUID(), owner: state.account.id };
        listen(ticket);
      }
      draw(
        globalKey(id)
          ? tr("按下 Ctrl + Alt 和字母或数字。Esc 取消，退格键清空。")
          : tr("按下 Ctrl 或 Alt 加字母、数字、功能键或 Enter。Esc 取消。"),
      );
    }
    function assign(value) {
      if (!capture) return;
      map[capture] = value;
      stopRecording();
      draw(tr("保存后生效。"));
    }
    function addRow(id, text, thread = null) {
      const row = document.createElement("div"),
        title = document.createElement("span"),
        btn = document.createElement("button"),
        clear = document.createElement("button");
      row.className = "keyRow";
      labels[id] = text;
      title.textContent = text;
      row.append(title);
      if (thread) {
        const sel = document.createElement("select");
        row.classList.add("threadKeyRow");
        row.dataset.thread = id;
        row.dataset.match = (text + " " + id).toLowerCase();
        title.className = "keyName";
        const model = thread.missing
          ? tr("暂不可用 · 可清除绑定")
          : SessionHubRefs.model(thread);
        title.title = [text, thread.cwd, id].filter(Boolean).join("\n");
        title.innerHTML =
          tile(thread) +
          '<span class="keyAbout"><b class="ellipsis">' +
          esc(text) +
          '</b><small class="ellipsis">' +
          esc(model) +
          "</small></span>";
        sel.add(new Option(tr("Codex 原会话"), "codex"));
        sel.add(new Option(tr("看板最近对话"), "board"));
        sel.setAttribute("aria-label", text + tr("，打开方式"));
        sel.value = state.threadKeys?.[id]?.mode || "codex";
        sel.onchange = () => draw();
        btn.disabled = sel.disabled = !!thread.missing;
        row.append(sel);
        options.set(id, sel);
      }
      btn.dataset.key = id;
      btn.className = "keyRecord";
      btn.onclick = () => record(id);
      btn.onblur = () => {
        if (capture === id) {
          stopRecording();
          draw();
        }
      };
      clear.className = "keyClear";
      clear.setAttribute("aria-label", tr("清空") + text);
      clear.title = tr("清空快捷键");
      clear.innerHTML = icon("close");
      clear.onclick = () => {
        stopRecording();
        map[id] = "";
        draw();
      };
      fields.set(id, btn);
      row.append(btn, clear);
      (thread ? threads : list).append(row);
    }
    function buildFunctions() {
      for (const id of Object.keys(names)) fields.delete(id);
      list.replaceChildren();
      for (const [id, text] of Object.entries(names)) {
        if (id === "summon" || id === "board") {
          const head = document.createElement("h3");
          head.textContent = id === "summon" ? tr("Windows 全局") : tr("看板窗口内");
          list.append(head);
        }
        addRow(id, tr(text));
      }
    }
    function toggleClear() {
      const clear = $("#keyClearAll");
      clear.textContent = query.value.trim() ? tr("清空匹配项") : tr("清空对话键");
      clear.disabled = ![...options].some(
        ([id, sel]) => !sel.parentElement.hidden && map[id],
      );
    }
    function filter() {
      const q = query.value.trim().toLowerCase();
      let visible = 0;
      for (const row of threads.children) {
        row.hidden = !row.dataset.match.includes(q);
        if (!row.hidden) visible++;
      }
      $("#keyEmpty").hidden = visible > 0;
      $("#keyEmpty").textContent = q
        ? tr("未找到匹配的对话")
        : tr("当前账号暂无可用对话");
      $("#keyFill").disabled = !visible;
      toggleClear();
      threads.scrollTop = 0;
    }
    function tab(isThreads) {
      stopRecording();
      $("#threadTab").setAttribute("aria-pressed", String(isThreads));
      $("#functionTab").setAttribute("aria-pressed", String(!isThreads));
      $("#conversationKeys").hidden = $("#keyClearAll").hidden = !isThreads;
      $("#functionKeys").hidden = $("#keyDefaults").hidden = isThreads;
      draw();
    }
    function resetFields() {
      stopRecording();
      for (const id of options.keys()) fields.delete(id);
      options.clear();
      threads.replaceChildren();
      labels = {};
      map = {};
      query.value = "";
    }
    function show(focusId) {
      if (!state || win.open || busy) return;
      resetFields();
      buildFunctions();
      revision = state.rev;
      map = { ...state.defaultKeys, ...state.shortcuts };
      const bindings = state.threadKeys || {};
      const pinned = new Set(state.rows.map((r) => r.id));
      const rows = [...state.catalog].sort(
        (a, b) => Number(pinned.has(b.id)) - Number(pinned.has(a.id)),
      );
      const available = new Set(rows.map((r) => r.id));
      for (const id of Object.keys(bindings)) {
        if (!available.has(id))
          rows.push({
            id,
            title: tr("对话已移除") + " · " + id.slice(-6),
            missing: true,
          });
      }
      const counts = new Map();
      for (const r of rows) counts.set(r.title, (counts.get(r.title) || 0) + 1);
      for (const r of rows) {
        const title =
          counts.get(r.title) > 1 ? r.title + " · " + r.id.slice(-6) : r.title;
        addRow(r.id, title, r);
        map[r.id] = bindings[r.id]?.combo || "";
      }
      tab(true);
      filter();
      if (state.keyError) message(state.keyError, true);
      win.showModal();
      win.querySelector(".dialogBody").scrollTop = 0;
      threads.scrollTop = list.scrollTop = 0;
      if (focusId && available.has(focusId)) {
        fields.get(focusId).focus();
        fields.get(focusId).scrollIntoView({ block: "nearest" });
      }
    }
    function close() {
      if (win.open) win.close();
      resetFields();
    }
    query.oninput = filter;
    $("#threadTab").onclick = () => tab(true);
    $("#functionTab").onclick = () => tab(false);
    $("#keysClose").onclick = $("#keyCancel").onclick = close;
    $("#keyFill").onclick = () => {
      const visible = [...options].filter(
        ([, sel]) => !sel.disabled && !sel.parentElement.hidden,
      );
      const n = fillNumbers(
        map,
        visible.map(([id]) => id),
      );
      draw(
        n
          ? tr("已填入 {n} 组 Ctrl + Alt + 数字，保存后生效。", { n })
          : tr("当前没有可填入的空位或可用数字。"),
      );
    };
    $("#keyClearAll").onclick = () => {
      for (const [id, sel] of options)
        if (!sel.parentElement.hidden) map[id] = "";
      draw(
        query.value.trim()
          ? tr("保存后将清除匹配的对话键。")
          : tr("保存后将清空所有对话键，功能快捷键不变。"),
      );
    };
    $("#keyDefaults").onclick = () => {
      Object.assign(map, state.defaultKeys);
      draw(tr("功能快捷键已恢复默认，保存后生效。"));
    };
    $("#keySave").onclick = async () => {
      if (saving || capture || issue()) return;
      const shortcuts = {},
        threadKeys = {};
      for (const id of Object.keys(names)) shortcuts[id] = map[id];
      for (const [id, sel] of options) {
        if (map[id]) threadKeys[id] = { combo: map[id], mode: sel.value };
      }
      saving = true;
      win.querySelector(".dialogBody").inert = true;
      $("#keySave").disabled = true;
      try {
        await call("shortcuts", { shortcuts, threadKeys, rev: revision });
      } finally {
        saving = false;
        win.querySelector(".dialogBody").inert = false;
        if (win.open) draw(hint.textContent, hint.classList.contains("bad"));
      }
    };
    win.addEventListener("cancel", (e) => {
      if (saving || capture) {
        e.preventDefault();
        stopRecording();
        draw();
      }
    });
    win.addEventListener("close", () => {
      if (!win.open) resetFields();
    });
    window.addEventListener("blur", () => {
      if (capture) {
        stopRecording();
        draw();
      }
    });
    function recording(e) {
      if (!capture || saving || e.key === "Tab") return;
      e.preventDefault();
      if (
        e.repeat ||
        e.isComposing ||
        e.keyCode === 229 ||
        ["Control", "Alt", "Shift", "Meta"].includes(e.key)
      )
        return;
      if (e.key === "Escape") {
        stopRecording();
        draw();
        return;
      }
      if (e.key === "Delete" || e.key === "Backspace") return assign("");
      const value = chord(e);
      if (!value || (!e.ctrlKey && !e.altKey))
        return draw(tr("请同时按住 Ctrl 或 Alt。"), true);
      assign(value);
    }
    function dispatch(e) {
      if (win.open) return recording(e);
      if (
        !state ||
        busy ||
        closed ||
        !$("#loading").hidden ||
        e.defaultPrevented ||
        $("#targetInfo").open ||
        e.isComposing ||
        e.keyCode === 229
      )
        return;
      const value = chord(e);
      if (!value) return;
      const local = Object.entries(state.threadKeys || {}).find(
        ([tid, binding]) =>
          binding.mode === "board" &&
          binding.combo === value &&
          state.catalog.some((r) => r.id === tid),
      );
      if (local && !modal.open) {
        e.preventDefault();
        if (!e.repeat) window.SessionHubReader.open(local[0]);
        return;
      }
      const id = Object.keys(state.shortcuts).find(
        (key) => state.shortcuts[key] === value,
      );
      if (!id || id === "summon") return;
      const reading = $("#reader").open;
      if (modal.open || (reading && id !== "refresh")) return;
      e.preventDefault();
      if (e.repeat) return;
      if (id === "keys") show();
      else if (id === "layout") act("density");
      else if (id === "search") {
        const search = $("#boardSearch");
        search.focus();
        search.select();
      } else if (id === "refresh") {
        if (reading) window.SessionHubReader.refresh();
        else act("refresh");
      } else {
        board.filter(id === "board" ? "all" : id);
        scrollTo(0, 0);
      }
    }
    document.addEventListener("keydown", dispatch);
    return { show, close, error: (s) => message(s, true) };
  }
  return { mount, chord, conflict, fillNumbers };
})();
if (typeof module === "object" && module.exports) module.exports = SessionHubKeys;
