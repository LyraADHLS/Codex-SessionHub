"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const language = require("../web/i18n.js");
const labels = require("../web/en.json");
const input = require("../web/input.js");
const shortcuts = require("../web/shortcuts.js");

test("an explicit choice may match the system language", () => {
  language.init(labels, { mode: "auto", locale: "en" });
  assert.equal(language.tr("任务完成"), "Done");
  assert.equal(language.sync({ mode: "en", locale: "en" }), true);
  assert.equal(language.mode, "en");
  assert.equal(language.sync({ mode: "en", locale: "en" }), false);
  assert.equal(language.sync({ mode: "fr", locale: "fr" }), false);
  assert.equal(language.mode, "en");
  assert.equal(language.sync({ mode: "zh-CN", locale: "zh-CN" }), true);
  assert.equal(language.tr("任务完成"), "任务完成");
});

test("formatting is single-pass and leaves user-supplied words intact", () => {
  language.init(labels, { mode: "en", locale: "en" });
  const title = "发送 · 任务完成 {title} $&";
  assert.equal(language.tr("{title} 的通知方式", { title }), "Alerts for " + title);
  assert.equal(language.tr("toString"), "toString");
  assert.equal(language.tr("查看 {n} 条进度", { n: 8 }), "Progress updates (8)");
});

test("existing input and shortcut handlers follow the current selection", () => {
  const conflict = () => shortcuts.conflict(
    { a: "Alt+X", b: "Alt+X" }, { a: "任务完成", b: "Workspace" },
  );
  language.init(labels, { mode: "en", locale: "en" });
  assert.match(input.check([{ type: "image/png", size: 0 }], 0, 0), /Choose/);
  assert.match(conflict(), /assigned twice.*任务完成.*Workspace/);
  language.sync({ mode: "zh-CN", locale: "zh-CN" });
  assert.match(input.check([{ type: "image/png", size: 0 }], 0, 0), /请使用/);
  assert.match(conflict(), /重复了.*任务完成.*Workspace/);
});
