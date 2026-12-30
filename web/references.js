"use strict";
// No chat text is ever inserted as HTML. Keep link labels separate from real targets.
const SessionHubRefs = (() => {
  function model(row) {
    const name = (row?.model || tr("模型未记录"))
      .replace(/^gpt-/i, "GPT-")
      .replace(/-astra$/i, " Astra");
    const effort = row?.reasoning_effort;
    const label =
      {
        persistent: tr("持续"),
        minimal: tr("最低"),
        low: tr("低"),
        medium: tr("中"),
        high: tr("高"),
        xhigh: tr("超高"),
        ultra: "Ultra",
        none: tr("无"),
      }[effort] || effort;
    return name + (label ? " · " + label : "");
  }
  function describe(row) {
    return [
      row?.model || tr("模型未记录"),
      row?.reasoning_effort,
      row?.model_provider,
    ]
      .filter(Boolean)
      .join(" · ");
  }

  let current = null;
  const opened = new Set();
  const href = (ref) =>
    ref.kind === "thread" ? "codex://threads/" + ref.target : ref.target;
  function close() {
    const win = $("#targetInfo");
    if (win.open) win.close();
    current = null;
    $("#targetPath").textContent = $("#targetMessage").textContent = "";
  }
  function info(ref, tid, msg = "") {
    const win = $("#targetInfo");
    current = { ref, tid };
    $("#targetTitle").textContent =
      ref.kind === "thread" ? tr("Codex 会话") : tr("本地文件");
    $("#targetPath").textContent = href(ref);
    $("#targetMessage").textContent = msg;
    $("#targetReveal").hidden = ref.kind !== "file";
    $("#targetOpen").textContent = ref.kind === "file" ? tr("打开") : tr("回到 Codex");
    if (!win.open) win.showModal();
  }
  function init() {
    $("#targetClose").onclick = close;
    $("#targetInfo").onclose = () => {
      if (!$("#targetInfo").open) close();
    };
    $("#targetOpen").onclick = () =>
      current && follow(current.ref, current.tid);
    $("#targetReveal").onclick = () =>
      current && follow(current.ref, current.tid, true);
    $("#targetCopy").onclick = async () => {
      if (!current) return;
      try {
        await navigator.clipboard.writeText(href(current.ref));
        $("#targetMessage").textContent = tr("已复制");
      } catch {
        const range = document.createRange();
        range.selectNodeContents($("#targetPath"));
        getSelection().removeAllRanges();
        getSelection().addRange(range);
        $("#targetMessage").textContent = tr("请按 Ctrl + C 复制");
      }
    };
  }
  function native(tid) {
    return follow({ kind: "thread", target: tid }, tid);
  }
  async function follow(ref, tid, reveal = false) {
    if (!state || closed || !$("#loading").hidden) return;
    const owner = state.account.id;
    const key = [owner, tid, ref.target, reveal].join("|");
    if (opened.has(key)) return;
    opened.add(key);
    const view = current;
    const valid = () =>
      state?.account.id === owner && current === view && !closed;
    try {
      const thread = ref.kind === "thread";
      const r = await fetch("/api", {
        method: "POST",
        cache: "no-store",
        headers: { "Content-Type": "application/json", "X-SessionHub": token || "" },
        body: JSON.stringify({
          action: "follow",
          owner,
          tid: thread ? ref.target : tid,
          what: thread ? "thread" : reveal ? "reveal" : "open",
          target: ref.target,
          ticket: ref.ticket,
        }),
      });
      const data = await r.json();
      if (!valid()) return;
      if (!r.ok)
        return info(ref, tid, data.message || tr("打开失败，请复制路径。"));
      if (view) $("#targetMessage").textContent = data.message;
      else if ($("#reader").open) window.SessionHubReader?.feedback(data.message);
      else if (modal.open) $("#err").textContent = data.message;
      else toast(data.message);
    } catch {
      if (valid()) info(ref, tid, tr("无法连接本机 Codex SessionHub。可直接复制地址。"));
    } finally {
      opened.delete(key);
    }
  }
  function highlight(parent, text, query) {
    if (!query) return parent.append(document.createTextNode(text));
    const pattern = new RegExp(
      query.replace(/[.*+?^$(){}|[\]\\]/g, "\\$&"),
      "giu",
    );
    let start = 0,
      n = 0;
    for (const hit of text.matchAll(pattern)) {
      const m = document.createElement("mark");
      m.textContent = hit[0];
      parent.append(text.slice(start, hit.index), m);
      start = hit.index + hit[0].length;
      if (++n >= 250) break;
    }
    parent.append(text.slice(start));
  }
  function node(ref, tid, query) {
    const web = ref.kind === "web";
    const link = document.createElement(web ? "a" : "button");
    link.className = "textRef";
    if (web) {
      link.href = ref.target;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.referrerPolicy = "no-referrer";
      link.title = link.href;
      link.dataset.kind = "web";
    } else {
      link.type = "button";
      link.title = href(ref) + "\n" + tr("右键查看地址和更多操作");
      link.dataset.kind = ref.kind;
      link.onclick = () => follow(ref, tid);
      link.oncontextmenu = (e) => {
        e.preventDefault();
        info(ref, tid);
      };
    }
    highlight(link, ref.label, query);
    if (
      query &&
      !link.querySelector("mark") &&
      href(ref).toLowerCase().includes(query.toLowerCase())
    ) {
      const address = document.createElement("small");
      highlight(address, "（" + href(ref) + "）", query);
      link.append(address);
    }
    return link;
  }
  function render(
    parent,
    text,
    refs,
    tid,
    { compact = false, query = "" } = {},
  ) {
    const content = document.createDocumentFragment();
    const clean = (s) =>
      compact
        ? s.replace(/(?:^|\n)#{1,6}\s+|\*\*|\x60/g, "").replace(/\s+/g, " ")
        : s;
    let start = 0;
    for (const ref of refs || []) {
      if (ref.start < start || ref.end > text.length) continue;
      highlight(content, clean(text.slice(start, ref.start)), query);
      content.append(node(ref, tid, query));
      start = ref.end;
    }
    highlight(content, clean(text.slice(start)), query);
    parent.replaceChildren(content);
  }
  function list(parent, refs, tid) {
    const content = document.createDocumentFragment();
    for (const ref of refs || []) {
      if (content.childNodes.length) content.append("　");
      content.append(node(ref, tid, ""));
    }
    parent.replaceChildren(content);
  }
  return { init, render, list, close, native, model, describe, linkNode: node };
})();
