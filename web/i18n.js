"use strict";

// Chinese interface literals are the source keys. The server supplies only the
// bundled catalogue and language selection, never any conversation text.
const SessionHubLanguage = (() => {
  let english = Object.create(null);
  let mode = "auto", locale = "zh-CN";
  const bindings = [];
  function tr(source, values) {
    const text = locale === "en" && Object.hasOwn(english, source)
      ? english[source] : source;
    return values ? text.replace(/\{(\w+)\}/g, (_, name) => String(values[name])) : text;
  }
  function bindPage() {
    // Capture only the labels that shipped in index.html, before any user
    // content is mounted. Never traverse live cards, transcripts or drafts.
    for (const el of document.querySelectorAll("body *")) {
      for (const attr of ["title", "placeholder", "aria-label"]) {
        const original = el.getAttribute(attr);
        if (original && Object.hasOwn(english, original))
          bindings.push(() => el.setAttribute(attr, tr(original)));
      }
      if (["readerTitle", "targetTitle", "targetOpen", "readerRefresh"].includes(el.id))
        continue;
      for (const node of el.childNodes) {
        if (node.nodeType !== 3) continue;
        const raw = node.nodeValue, key = raw.trim();
        if (key && Object.hasOwn(english, key))
          bindings.push(() => { node.nodeValue = raw.replace(key, () => tr(key)); });
      }
    }
  }
  function sync(setting, initial = false) {
    if (!setting || !["auto", "zh-CN", "en"].includes(setting.mode) ||
        !["zh-CN", "en"].includes(setting.locale)) return false;
    const changed = locale !== setting.locale || mode !== setting.mode;
    if (!initial && !changed) return false;
    mode = setting.mode;
    locale = setting.locale;
    if (typeof document !== "undefined") {
      document.documentElement.lang = locale;
      document.title = tr("Codex SessionHub · 会话中枢");
      for (const update of bindings) update();
    }
    return true;
  }
  function init(catalog, setting) {
    english = catalog;
    if (typeof document !== "undefined") bindPage();
    sync(setting, true);
  }
  return { init, sync, tr, get mode() { return mode; }, get locale() { return locale; } };
})();
const tr = SessionHubLanguage.tr;
if (typeof module === "object" && module.exports) module.exports = SessionHubLanguage;
