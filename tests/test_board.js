"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const board = require("../web/board.js");

test("manual decisions and failures surface ahead of ordinary updates", () => {
  const items = [
    { status: "completed" },
    { status: "running", completed: true },
    { status: "completed", completed: true },
    { status: "completed", flag: "ask" },
    { status: "error" },
  ];
  for (let i = 1; i < items.length; i++)
    assert.ok(board.rank(items[i]) < board.rank(items[i - 1]));
  assert.equal(board.attention(items[0]), false);
  assert.equal(board.attention(items[1]), false);
  assert.equal(board.attention(items[2]), false);
  assert.equal(board.attention(items[3]), true);
  assert.equal(board.attention({ status: "aborted" }), true);
  assert.equal(board.attention({ status: "stale" }), true);
});
test("plain preview keeps link labels and reduces Markdown for scanning", () => {
  assert.equal(
    board.plain("**已完成**\n[演示](sample/demo.txt)"),
    "已完成 演示",
  );
  assert.equal(board.plain(""), "");
});

test("only this run’s completed tasks contribute to the dashboard total", () => {
  assert.equal(board.completedTotal([
    { status: "running", completed: 0, unread: 17 },
    { status: "completed", completed: 3 },
    { status: "running", completed: 2 },
    { status: "completed" },
  ]), 5);
  assert.equal(board.completedTotal([]), 0);
  assert.equal(board.completedTotal([{completed: 100}, {completed: 23}]), 123);
});

test("native reads remove the highlight without lowering the session total", () => {
  const row = { status: "completed", completed: 3, signals: 1 };
  assert.equal(board.signals(row), 1);
  assert.equal(board.rank(row), 2);
  row.signals = 0;
  assert.equal(board.signals(row), 0);
  assert.equal(board.rank(row), board.rank({ status: "completed" }));
  assert.equal(board.completedTotal([row]), 3);
});

test("a new question is visible without becoming a completion", () => {
  const row = { status: "running", activity: "有新提问", completed: 0, signals: 0 };
  assert.equal(board.attention(row), true);
  assert.equal(board.completedTotal([row]), 0);
  assert.equal(board.signals(row), 0);
  row.activity = "";
  assert.equal(board.attention(row), false);
});
