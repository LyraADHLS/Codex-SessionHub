"use strict";

// A card owns its input element. Polling and filtering never copy text from
// one chat to another. No draft is written to disk or to browser storage.
const SessionHubBoard = (() => {
  const tr = typeof module === "object" && module.exports
    ? require("./i18n.js").tr : SessionHubLanguage.tr;
  const attention = (r) =>
    !!r.activity || !!r.flag || ["error", "aborted", "stale", "unknown"].includes(r.status);
  const signals = (r) => Number(r.signals ?? r.completed ?? 0);
  const rank = (r) => {
    if (r.status === "error" || r.status === "aborted") return 0;
    if (r.activity || r.flag) return 1;
    if (signals(r) && r.status === "completed") return 2;
    if (attention(r)) return 3;
    if (signals(r)) return 4;
    return r.status === "running" ? 5 : 6;
  };
  const filters = {
    all: ["全部", () => true],
    focus: ["有提示", attention],
    news: ["本次完成", (r) => r.completed],
    results: [
      "有链接",
      (r) =>
        r.preview_refs?.length ||
        r.prompt_refs?.length ||
        r.quote_refs?.length ||
        r.extra_refs?.length,
    ],
    drafts: ["草稿", (_, draft) => draft],
  };
  function plain(value) {
    return String(value || "")
      .replace(/!?\[([^\]\n]+)\]\([^)\n]+\)/g, "$1")
      .replace(/(?:^|\n)#{1,6}\s+|\*\*|\x60/g, "")
      .replace(/\s+/g, " ")
      .trim();
  }
  const completedTotal = (rows) =>
    rows.reduce((total, r) => total + Number(r.completed || 0), 0);
  function mount() {
    const tabs = $("#boardTabs"),
      grid = $("#cardGrid"),
      empty = $("#boardEmpty"),
      search = $("#boardSearch"),
      cards = new Map();
    let active = "all",
      rows = [],
      owner = null;
    const drafted = (id) => {
      const c = cards.get(id);
      return Boolean(c && (c.box.value.trim() || c.input.has));
    };
    const buttons = new Map();
    for (const id of Object.keys(filters)) {
      const b = document.createElement("button");
      b.dataset.filter = id;
      b.append(document.createTextNode(""), document.createElement("span"));
      b.onclick = () => {
        active = id;
        arrange();
      };
      tabs.append(b);
      buttons.set(id, b);
    }
    function relabel() {
      for (const [id, b] of buttons) b.firstChild.nodeValue = tr(filters[id][0]);
      buttons.get("news").title = tr("本次完成总数。在 Codex 或悬浮球里查看结果后，角标减少，这里保留统计。");
      buttons.get("focus").title = tr("按原会话提问、受阻提示或异常状态筛选。文字提示可能有误。");
      buttons.get("results").title = tr("查看有链接的对话。点对话标题查看最近一轮。");
      for (const c of cards.values()) c.relabel();
    }
    relabel();
    function counters() {
      for (const [id, b] of buttons) {
        const n = id === "news"
          ? completedTotal(rows)
          : rows.filter((r) => filters[id][1](r, drafted(r.id))).length;
        b.querySelector("span").textContent = n;
        b.setAttribute("aria-pressed", String(active === id));
        b.hidden = id === "drafts" && !n && active !== id;
      }
    }
    function arrange() {
      counters();
      grid.classList.toggle("linkMode", active === "results");
      const q = search.value.trim().toLocaleLowerCase();
      const matches = (r) =>
        filters[active][1](r, drafted(r.id)) &&
        (!q ||
          [
            r.title,
            r.prompt,
            r.preview,
            r.quote,
            SessionHubRefs.model(r),
            SessionHubRefs.describe(r),
            ...(r.extra_refs || []).flatMap((x) => [x.label, x.target]),
          ].some((s) => s?.toLocaleLowerCase().includes(q)));
      // Do not move a card out from under the user's cursor during editing.
      const keep =
        grid.contains(document.activeElement) ||
        !!document.querySelector("dialog[open]");
      const sorted = [...rows].sort(
        (a, b) => rank(a) - rank(b) || b.updated - a.updated,
      );
      let n = 0;
      for (const [i, r] of sorted.entries()) {
        const c = cards.get(r.id);
        if (!keep && grid.children[i] !== c.el)
          grid.insertBefore(c.el, grid.children[i] || null);
        if (!(keep && !c.el.hidden)) c.el.hidden = !matches(r);
        if (!c.el.hidden) n++;
      }
      empty.hidden = !!n;
      if (n) return;
      if (rows.length) {
        empty.innerHTML =
          (active === "news" && !q
            ? tr("本次启动后还没有完成的任务")
            : active === "focus" && !q
              ? tr("暂时没有需要处理的对话")
              : tr("没有符合条件的对话")) + '<button class="btn">' + tr("查看全部") + '</button>';
        empty.querySelector("button").onclick = () => {
          active = "all";
          search.value = "";
          arrange();
        };
      } else {
        empty.innerHTML =
          icon("chat") +
          "<div>" + tr("选几个正在做的项目，一起看进展。") + "</div>" +
          btn("manage", tr("接入对话"), "btn primary");
      }
    }
    async function submit(c) {
      if (!state || cards.get(c.id) !== c) return;
      const r = row(c.id);
      if (!r || c.sending || closed || !drafted(c.id)) return;
      if (busy) return c.feedback(tr("正在处理其他操作，请稍后再发。"));
      if (r.pending > 0) return c.feedback(tr("已有消息排队，草稿已保留。"));
      const expected = r.context,
        body = c.box.value,
        host = c.editor.parentElement;
      const current = () =>
        expected &&
        row(c.id)?.context === expected &&
        window.SessionHubReader.current(c.id, expected);
      if (!current()) return c.feedback(tr("对话已更新，请刷新后再发。"));
      c.sending = true;
      c.error = "";
      c.input.lock(true);
      c.updateDraft();
      try {
        const images = await c.input.collect();
        if (!images || cards.get(c.id) !== c) return;
        if (
          !current() ||
          c.editor.parentElement !== host ||
          c.editor.closest("[hidden]") ||
          modal.open ||
          c.editor.closest("[inert]") ||
          c.box.value !== body ||
          busy ||
          closed
        )
          return c.feedback(tr("未发送，草稿已保留。"));
        const reply = await call("send", {
          ids: [c.id],
          body,
          images,
          expected,
        });
        if (cards.get(c.id) !== c) return;
        if (reply?.result !== "已入队")
          return c.feedback(tr(reply?.result) || tr("未确认入队，请先查看原会话。"));
        if ($("#readerCompose").contains(c.editor)) window.SessionHubReader.close();
        c.box.value = "";
        c.input.clear();
        c.setOpen(false);
        arrange();
        toast(tr("已入队") + " · " + reply.title);
      } catch (err) {
        if (cards.get(c.id) === c) c.feedback(err.message);
        call();
      } finally {
        c.sending = false;
        c.input.lock(false);
        if (cards.get(c.id) === c) c.updateDraft();
      }
    }
    function create(id) {
      const el = document.createElement("article");
      el.className = "workCard";
      el.dataset.tid = id;
      el.innerHTML =
        '<div class="workHead"><div class="workIcon"></div>' +
        '<div class="workMeta"><h2 class="ellipsis"><button class="cardName" data-a="history" data-id="' +
        esc(id) +
        '"></button></h2><div class="modelText ellipsis"></div>' +
        btn("keys", "", "threadBadge", id) +
        '</div><span class="workStatus"></span><time></time></div>' +
        '<div class="workContent">' +
        '<div class="workPrompt"><span>' + tr("你") + '</span><p></p></div>' +
        '<div class="workReply"><span></span><p></p></div>' +
        '<div class="workSignal" hidden><b></b><p></p></div>' +
        '<div class="workRefs" hidden><span>' + tr("链接") + '</span><p></p></div></div>' +
        '<div class="workActions">' +
        btn("history", tr("查看"), "quietLink", id) +
        '<div class="grow"></div>' +
        '<small class="queued"></small>' +
        '<button class="replyToggle" aria-expanded="false"></button>' +
        btn("detail", "•••", "moreActions", id) +
        "</div>" +
        '<div class="cardEditor" hidden><div class="draft">' +
        '<textarea maxlength="6000" rows="3" autocomplete="off" ' +
        'placeholder="' + tr("输入回复，Enter 发送，Shift+Enter 换行") + '"></textarea></div>' +
        '<div class="pictures" hidden></div>' +
        '<div class="editFoot">' +
        '<input class="imagePicker" type="file" accept="image/png,image/jpeg,image/webp" multiple hidden>' +
        '<button type="button" class="addPicture" title="' + tr("添加图片，也可以粘贴或拖入") + '" aria-label="' + tr("添加图片") + '">' +
        icon("image") +
        "</button>" +
        '<small class="draftState" role="status"></small>' +
        '<button type="button" class="btn primary sendDraft">' +
        icon("send") +
        tr("发送") + "</button></div></div>";
      grid.append(el);
      const get = (s) => el.querySelector(s);
      const box = get("textarea"),
        editor = get(".cardEditor"),
        toggle = get(".replyToggle");
      const c = {
        id,
        el,
        box,
        editor,
        editedAt: null,
        error: "",
        sending: false,
      };
      const send = editor.querySelector(".sendDraft");
      const label = editor.querySelector(".draftState");
      c.feedback = (text) => {
        c.error = text;
        updateDraft();
      };
      function changed() {
        c.error = "";
        if (!c.editedAt) c.editedAt = row(id)?.context;
        updateDraft();
        counters();
      }
      c.input = SessionHubInput.mount(
        editor,
        box,
        changed,
        () => submit(c),
        c.feedback,
      );
      get(".moreActions").title = tr("更多操作");
      get(".moreActions").setAttribute("aria-label", tr("更多操作"));
      function updateDraft() {
        const r = row(id);
        if (!r) return;
        const any = drafted(id);
        if (!any) c.editedAt = null;
        toggle.innerHTML = editor.hidden
          ? icon("pen") + (any ? tr("继续草稿") : tr("回复"))
          : tr("收起");
        toggle.setAttribute("aria-expanded", String(!editor.hidden));
        send.disabled = c.sending || !any || r.pending > 0;
        const status = c.input.loading
          ? tr("正在读取图片…")
          : c.sending
            ? tr("发送中…")
            : r.pending > 0
              ? tr("已有消息排队")
              : any && c.editedAt !== r.context
                ? tr("对话有更新")
                : "";
        label.textContent = c.error || status;
        label.classList.toggle("bad", !!c.error);
      }
      c.setOpen = (open) => {
        editor.hidden = !open;
        updateDraft();
        if (open) {
          box.focus({ preventScroll: true });
          editor.scrollIntoView({ block: "nearest" });
        }
      };
      toggle.onclick = () => c.setOpen(editor.hidden);
      send.onclick = () => submit(c);
      c.updateDraft = updateDraft;
      box.addEventListener("input", changed);
      c.relabel = () => {
        // Keep the editor node, IME, image objects and unsent text intact.
        c.context = c.title = undefined;
        get(".workPrompt span").textContent = tr("你");
        get(".workRefs span").textContent = tr("链接");
        get(".moreActions").title = tr("更多操作");
        get(".moreActions").setAttribute("aria-label", tr("更多操作"));
        box.placeholder = tr("输入回复，Enter 发送，Shift+Enter 换行");
        const add = editor.querySelector(".addPicture");
        add.title = tr("添加图片，也可以粘贴或拖入");
        add.setAttribute("aria-label", tr("添加图片"));
        send.lastChild.nodeValue = tr("发送");
        c.input.relabel();
      };
      c.update = (r, s) => {
        const binding = s.threadKeys?.[id],
          badge = get(".threadBadge");
        badge.hidden = !binding;
        if (binding) {
          badge.textContent = binding.combo;
          badge.title =
            (binding.mode === "board" ? tr("看板最近对话") : tr("Codex 原会话")) +
            " · " + tr("修改快捷键");
          badge.setAttribute(
            "aria-label",
            r.title + tr("，") + binding.combo + tr("，") + badge.title,
          );
        }
        if (c.title !== r.title) {
          get(".workIcon").innerHTML = tile(r);
          get(".cardName").textContent = r.title;
          get(".cardName").title = r.title + " · " + tr("查看最近一轮");
          box.setAttribute("aria-label", tr("回复") + " " + r.title);
          c.title = r.title;
        }
        if (r.context !== c.context || c.context === undefined || c.activity !== r.activity) {
          c.activity = r.activity;
          get(".workStatus").innerHTML = r.activity
            ? '<span class="pill activity">' + esc(tr(r.activity)) + "</span>"
            : pill(r.status);
          get(".modelText").textContent = SessionHubRefs.model(r);
          get(".modelText").title = SessionHubRefs.describe(r);
          const show = (selector, field, text) =>
            SessionHubRefs.render(get(selector), text, r[field + "_refs"], id, {
              compact: true,
            });
          show(".workPrompt p", "prompt", r.prompt || tr("未找到最近的指令"));
          get(".workReply span").textContent =
            r.reply_kind === "progress" ? tr("进度") : tr("回复");
          const summary = r.preview || "",
            end = r.quote || "";
          const quoted = end && summary.trimEnd().endsWith(end);
          get(".workReply").hidden = !!quoted && end === summary.trim();
          show(
            ".workReply p",
            "preview",
            (quoted
              ? summary.trimEnd().slice(0, -end.length).trimEnd()
              : summary) ||
              (r.status === "running" ? tr("本轮还没有公开回复") : tr("暂无最近回复")),
          );
          get('[data-a="history"].quietLink').title = tr("查看最近一轮");
          get(".workRefs").hidden = !r.extra_refs?.length;
          SessionHubRefs.list(get(".workRefs p"), r.extra_refs, r.id);
          get(".workSignal").hidden = !r.quote;
          get(".workSignal b").textContent =
            r.flag === "ask" ? tr("提问摘录") : tr("可能受阻");
          show(".workSignal p", "quote", end);
          get(".workSignal").title = tr("从最新消息中摘录，可能误判。");
          el.classList.toggle("attention", attention(r));
          c.context = r.context;
        }
        get("time").textContent = r.elapsed ? tr(...r.elapsed) : when(r.updated);
        get("time").title = tr("本机记录最后更新于") + " " + time(r.updated, true);
        get(".queued").textContent = r.pending > 0 ? tr("排队") + " " + r.pending : "";
        const read = get('[data-a="history"].quietLink');
        read.textContent = tr("查看");
        read.classList.toggle("newLink", !!signals(r));
        el.classList.toggle("hasCompletions", !!signals(r));
        updateDraft();
      };
      return c;
    }
    function remove(id) {
      const c = cards.get(id);
      c.box.value = "";
      c.input.dispose();
      c.el.remove();
      cards.delete(id);
    }
    function reset() {
      for (const id of cards.keys()) remove(id);
      rows = [];
      owner = null;
      active = "all";
      search.value = "";
      empty.replaceChildren();
      counters();
    }
    function sync(s) {
      if (owner !== s.account.id) reset();
      owner = s.account.id;
      rows = s.rows;
      const ids = new Set(rows.map((r) => r.id));
      for (const id of cards.keys()) if (!ids.has(id)) remove(id);
      for (const r of rows) {
        if (!cards.has(r.id)) cards.set(r.id, create(r.id));
        cards.get(r.id).update(r, s);
      }
      arrange();
    }
    function reply(id) {
      const c = cards.get(id);
      if (!c) return;
      if (c.el.hidden) {
        active = "all";
        search.value = "";
        arrange();
      }
      c.setOpen(true);
    }
    // Move the actual editor, including unsent text and image previews.
    // Closing or changing the reading window puts it back on the same card.
    function borrow(id, host) {
      const c = cards.get(id);
      if (!c) return;
      const opened = !c.editor.hidden;
      host.append(c.editor);
      c.editor.hidden = false;
      c.updateDraft();
      return () => {
        if (cards.get(id) !== c) {
          c.editor.remove();
          return;
        }
        c.el.append(c.editor);
        c.editor.hidden = !opened || !drafted(id);
        c.updateDraft();
      };
    }
    search.oninput = arrange;
    function filter(id) {
      search.value = "";
      buttons.get(id)?.focus({ preventScroll: true });
      buttons.get(id)?.click();
    }
    return { sync, reset, reply, filter, borrow, relabel };
  }
  return { mount, rank, plain, attention, completedTotal, signals };
})();
if (typeof module === "object" && module.exports) module.exports = SessionHubBoard;
