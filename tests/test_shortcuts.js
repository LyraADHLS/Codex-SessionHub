"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { chord, conflict, fillNumbers } = require("../web/shortcuts.js");
test("normalizes keyboard order and skips composition and modifier-only events", () => {
  assert.equal(chord({ key: "p", altKey: true, ctrlKey: true }), "Ctrl+Alt+P");
  assert.equal(
    chord({ key: "F10", ctrlKey: true, shiftKey: true }),
    "Ctrl+Shift+F10",
  );
  for (const event of [
    { key: "Enter", isComposing: true },
    { key: "Enter", keyCode: 229 },
    { key: "Control" },
    { key: "Tab" },
    { key: "F12" },
    { key: "r", metaKey: true },
  ])
    assert.equal(chord(event), "");
});
test("collisions are named while cleared shortcuts can coexist", () => {
  assert.equal(conflict({ board: "", news: "", keys: "Alt+K" }), "");
  assert.match(conflict({ news: "Alt+4", results: "Alt+4" }), /本次完成.*有链接/);
});
test("number assignment respects prior assignments, filters and function keys", () => {
  const map = { board: "Ctrl+Alt+2", t0: "Ctrl+Alt+3", t1: "Alt+G", t2: "" };
  assert.equal(fillNumbers(map, ["t1", "t2", "t3"]), 2);
  assert.equal(map.t1, "Alt+G");
  assert.equal(map.t2, "Ctrl+Alt+1");
  assert.equal(map.t3, "Ctrl+Alt+4");
  assert.equal(
    fillNumbers(
      map,
      Array.from({ length: 12 }, (_, i) => "x" + i),
    ),
    5,
  );
  assert.equal(map.x4, "Ctrl+Alt+9");
  assert.equal(map.x5, undefined);
  assert.equal(conflict(map), "");
  assert.match(
    conflict({ ...map, t3: map.board }, { board: "看板", t3: "设计图" }),
    /看板.*设计图/,
  );
});
test("digits with Shift match the Windows number row", () => {
  assert.equal(
    chord({ key: "!", code: "Digit1", ctrlKey: true, shiftKey: true }),
    "Ctrl+Shift+1",
  );
  assert.equal(chord({ key: "1", code: "Numpad1", ctrlKey: true }), "");
});
