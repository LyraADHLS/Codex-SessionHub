"use strict";

// The reader owns one turn, the board owns one draft per conversation.
window.SessionHubReader = (() => {
  const ui = (name) => document.getElementById("reader" + name);
  const dialog = ui(""),
    list = ui("Messages"),
    scroller = ui("Scroll"),
    compose = ui("Compose");
  const names = { user: "你", assistant: "Codex", progress: "进度" };
  let view = null,
    request = null,
    feedbackTimer,
    note = "";
  function showNote(value) {
    ui("Note").hidden = !value;
    ui("Note").textContent = value;
  }
  function feedback(text) {
    showNote(text);
    clearTimeout(feedbackTimer);
    feedbackTimer = setTimeout(() => showNote(note), 2400);
  }
  function release() {
    request?.abort();
    request = null;
    view?.restore?.();
    view = null;
    clearTimeout(feedbackTimer);
    note = "";
    showNote("");
    list.replaceChildren();
    compose.replaceChildren();
    compose.hidden = true;
    for (const name of ["Title", "Meta", "Tile", "Model"]) {
      ui(name).replaceChildren();
      ui(name).removeAttribute("title");
    }
  }
  function close() {
    if (dialog.open) dialog.close();
    release();
  }
  function sync(s) {
    if (!view) return;
    const info = s?.catalog.find((r) => r.id === view.id),
      r = s?.rows.find((r) => r.id === view.id);
    if (!info || s.account.id !== view.owner || (!r && view.restore))
      return close();
    ui("Title").title = ui("Title").textContent = info.title;
    ui("Model").textContent = SessionHubRefs.model(r || info);
    ui("Model").title = SessionHubRefs.describe(r || info);
    if (request || !view.ready) return;
    const changed =
      !view.before && r && view.context && r.context !== view.context;
    ui("Refresh").hidden = !(changed || view.newer);
    ui("Refresh").textContent = tr("有新消息 · 刷新");
  }
  function node(tag, cls, text = "") {
    const el = document.createElement(tag);
    el.className = cls;
    el.textContent = text;
    return el;
  }
  function timeLabel(value) {
    const d = new Date(value);
    if (!value || isNaN(+d)) return "";
    const today = d.toDateString() === new Date().toDateString();
    return d.toLocaleString(SessionHubLanguage.locale, {
      ...(today ? {} : { month: "2-digit", day: "2-digit" }),
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    });
  }
  // Use the same validated references and plain text nodes as the compact view.
  function richText(body, { blocks, refs = [] }) {
    function fill(parent, runs) {
      for (const [style, value] of runs) {
        if (style === "link") {
          if (Number.isInteger(value) && refs[value])
            parent.append(SessionHubRefs.linkNode(refs[value], view.id));
        } else if (style === "strong" || style === "code") {
          parent.append(node(style, "", value));
        } else parent.append(document.createTextNode(value));
      }
    }
    const tags = { title: "h3", heading: "h4", rule: "hr", quote: "blockquote", pre: "pre" };
    let code = null;
    for (const [kind, gap, runs] of blocks) {
      if (kind === "pre" && code && !gap) {
        code.append("\n");
        fill(code, runs);
        continue;
      }
      const line = node(tags[kind] || "div", "read-" + kind);
      if (gap >= 5) line.classList.add("read-gap");
      code = kind === "pre" ? line : null;
      if (kind === "list") {
        const marker = runs[0][1], text = node("div", "");
        const depth = (marker.length - marker.trimStart().length) / 2;
        line.classList.add("read-depth-" + depth);
        line.append(node("span", "read-marker", marker.trim()), text);
        fill(text, runs.slice(1));
      } else if (kind === "table") {
        const table = node("table", ""), head = table.createTHead(), rows = table.createTBody();
        runs.forEach((row, index) => {
          const tableRow = (index ? rows : head).insertRow();
          for (const cell of row) {
            const td = node(index ? "td" : "th", "");
            fill(td, cell);
            tableRow.append(td);
          }
        });
        line.append(table);
      } else if (kind !== "rule") fill(line, runs);
      body.append(line);
    }
  }
  function message(m) {
    const card = node("article", "entry " + m.role),
      meta = node("div", "entryMeta");
    meta.append(
      node("b", "", tr(names[m.role])),
      node("time", "", timeLabel(m.at)),
    );
    meta.querySelector("time").dataset.at = m.at || "";
    const body = node("div", "entryBody");
    if (m.blocks?.length) richText(body, m);
    else SessionHubRefs.render(body, m.text, m.refs, view.id);
    card.append(meta, body);
    return card;
  }
  function render(messages) {
    const fragment = document.createDocumentFragment();
    let pending = [];
    function fold() {
      if (!pending.length) return;
      const group = node("details", "progressGroup"),
        items = pending;
      group.append(node("summary", "", tr("查看 {n} 条进度", { n: items.length })));
      group.dataset.count = items.length;
      group.ontoggle = () => {
        if (group.open && group.childElementCount === 1 && group.isConnected)
          group.append(...items.map(message));
      };
      fragment.append(group);
      pending = [];
    }
    for (const [index, m] of messages.entries()) {
      if (m.role === "progress" && index !== messages.length - 1)
        pending.push(m);
      else {
        fold();
        fragment.append(message(m));
      }
    }
    fold();
    if (!messages.length)
      fragment.append(node("div", "empty", tr("这一轮还没有可显示的消息。")));
    list.replaceChildren(fragment);
    scroller.scrollTop = 0;
    if (scroller.scrollHeight > scroller.clientHeight) {
      const last = list.lastElementChild;
      if (last && last.offsetHeight > scroller.clientHeight * 0.8)
        last.scrollIntoView({ block: "start" });
      else scroller.scrollTop = scroller.scrollHeight;
    }
  }
  async function load(before = null) {
    if (!view) return;
    request?.abort();
    const req = new AbortController();
    request = req;
    clearTimeout(feedbackTimer);
    note = "";
    showNote("");
    view.ready = false;
    view.before = before;
    for (const name of ["Earlier", "Refresh", "Latest"])
      ui(name).hidden = true;
    ui("Meta").textContent = before ? tr("正在读取上一轮…") : tr("正在读取最近一轮…");
    list.replaceChildren();
    scroller.scrollTop = 0;
    compose.hidden = !!before || !view.restore;
    compose.inert = true;
    try {
      const response = await fetch("/api", {
        method: "POST",
        signal: req.signal,
        cache: "no-store",
        headers: { "Content-Type": "application/json", "X-SessionHub": token || "" },
        body: JSON.stringify({
          action: "history",
          owner: view.owner,
          tid: view.id,
          before,
        }),
      });
      const data = await response.json();
      if (request !== req || !dialog.open) return;
      if (!response.ok || !Array.isArray(data.messages))
        throw new Error(data.message || tr("暂时无法读取对话。"));
      view.start = data.start;
      view.newer = !!data.newer || !!data.partial;
      view.context = data.context || row(view.id)?.context;
      view.ready = true;
      view.earlier = !!data.earlier;
      ui("Earlier").hidden = !data.earlier;
      ui("Meta").textContent = before
        ? tr("历史消息")
        : data.earlier
          ? ""
          : tr("最近一轮");
      ui("Latest").hidden = !before;
      if (data.clipped || data.skipped)
        note = tr("本轮有部分内容未显示，可打开原会话查看。");
      showNote(note);
      render(data.messages);
      compose.inert = false;
      if (row(view.id)) call();
    } catch (err) {
      if (request !== req || req.signal.aborted) return;
      ui("Meta").textContent = "";
      ui("Refresh").hidden = false;
      ui("Refresh").textContent = tr("重试");
      ui("Latest").hidden = !before;
      list.replaceChildren(
        node(
          "div",
          "empty",
          err instanceof TypeError
            ? tr("连接已断开，请从托盘打开 Codex SessionHub。")
            : err.message,
        ),
      );
    } finally {
      if (request === req) {
        request = null;
        sync(state);
      }
    }
  }
  function open(id) {
    const r = state.catalog.find((item) => item.id === id);
    if (!r) return toast(tr("对话暂不可用，请刷新列表"));
    release();
    view = { id, owner: state.account.id };
    if (row(id) && !modal.open) view.restore = board.borrow(id, compose);
    ui("Tile").innerHTML = tile(r);
    sync(state);
    if (!dialog.open) dialog.showModal();
    load();
  }
  function relabel() {
    if (!view) return;
    if (request) {
      ui("Meta").textContent = view.before ? tr("正在读取上一轮…") : tr("正在读取最近一轮…");
      return;
    }
    if (!view.ready) {
      ui("Refresh").textContent = tr("重试");
      return;
    }
    ui("Meta").textContent = view.before ? tr("历史消息") : view.earlier ? "" : tr("最近一轮");
    if (note) showNote(note = tr("本轮有部分内容未显示，可打开原会话查看。"));
    for (const card of list.querySelectorAll(".entry")) {
      const role = Object.keys(names).find((name) => card.classList.contains(name));
      if (role) card.querySelector(".entryMeta b").textContent = tr(names[role]);
      const stamp = card.querySelector(".entryMeta time");
      stamp.textContent = timeLabel(stamp.dataset.at);
    }
    for (const group of list.querySelectorAll(".progressGroup")) {
      group.querySelector("summary").textContent = tr("查看 {n} 条进度", { n: group.dataset.count });
    }
    const empty = list.querySelector(".empty");
    if (empty) empty.textContent = tr("这一轮还没有可显示的消息。");
  }
  function refresh() {
    if (view) load(view.before);
  }
  function current(id, context) {
    return (
      !view ||
      view.id !== id ||
      (view.ready && !view.before && !view.newer && view.context === context)
    );
  }
  dialog.addEventListener("cancel", (event) => {
    event.preventDefault();
    close();
  });
  dialog.addEventListener("close", () => {
    if (!dialog.open) release();
  });
  ui("Close").onclick = close;
  ui("Native").onclick = () => view && SessionHubRefs.native(view.id);
  ui("Earlier").onclick = () => view?.start && load(view.start);
  ui("Latest").onclick = () => load();
  ui("Refresh").onclick = refresh;
  return { open, close, feedback, sync, refresh, current, relabel };
})();
