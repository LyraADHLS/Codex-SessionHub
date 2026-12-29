"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { plainEnter, check } = require("../web/input.js");

test("only unmodified Enter requests submission", () => {
  assert.equal(plainEnter({ key: "Enter" }), true);
  assert.equal(plainEnter({ key: "Enter", code: "NumpadEnter" }), true);
  for (const change of [
    { key: "Tab" },
    { key: "Escape" },
    { shiftKey: true },
    { ctrlKey: true },
    { metaKey: true },
    { altKey: true },
    { keyCode: 229 },
    { isComposing: true },
    { defaultPrevented: true },
  ])
    assert.equal(plainEnter({ key: "Enter", ...change }), false);
});

test("supported clipboard and file formats", () => {
  for (const type of ["image/png", "image/webp", "image/jpeg"])
    assert.equal(check([{ type, size: 5 }], 0, 0), "");
  for (const type of ["image/svg+xml", "text/html", "", "application/pdf"])
    assert.match(check([{ type, size: 5 }], 0, 0), /PNG/);
  assert.match(check([{ type: "image/png", size: 0 }], 0, 0), /PNG/);
});

test("limits include existing pictures, also for multi-select", () => {
  const png = { type: "image/png", size: 1024 };
  const limit = 20 * 1024 * 1024;
  assert.equal(check([png, png], 4, limit - 2048), "");
  assert.match(check([png, png], 5, 0), /6 张/);
  assert.match(check([png, png], 4, limit - 2047), /20 MB/);
});
