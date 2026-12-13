"use strict";
const assert = require("node:assert/strict");
const { fixture } = require("./test_chrome_chatgpt_watcher.js");
(async () => {
  const f = await fixture("/app/history", true, "gemini");
  await f.advance(6000);
  // A lazy historical turn arriving with a spinner used to infer a new send.
  f.users.push(f.node("lazy-user", "old question", 3));
  const lazy = f.node("lazy-answer", "old answer", 4); lazy.streaming = true;
  f.answers.push(lazy); await f.scan();
  lazy.streaming = false; await f.scan(); await f.advance(30);
  assert.equal(f.enqueued.length, 0, "scroll/lazy history must never arm Gemini");
  await f.send("new question\nsecond line");
  f.users.push(f.node("new-user", "new question second line", 5));
  const answer = f.node("new-answer", "first line", 6); answer.streaming = true;
  f.answers.push(answer); await f.scan(); await f.advance(50);
  assert.equal(f.enqueued.length, 0, "wait for completion");
  answer.text = "同じ回答です。\n二行目です。"; answer.streaming = false;
  await f.scan(); await f.advance(30);
  assert.equal(f.enqueued.length, 1);
  // Recreated nodes with new IDs must not replay a completed answer.
  f.users.splice(0, f.users.length, f.node("rerender-user", "new question second line", 1));
  f.answers.splice(0, f.answers.length, f.node("rerender-answer", answer.text, 2));
  await f.scan(); await f.advance(50);
  assert.equal(f.enqueued.length, 1, "rerender must not enqueue");
  await f.send("another question");
  f.users.push(f.node("next-user", "another question", 3));
  f.answers.push(f.node("next-answer", answer.text, 4));
  await f.scan(); await f.advance(30);
  assert.equal(f.enqueued.length, 2, "identical text on a different turn must play");
  assert.notEqual(f.enqueued[0].answer.messageId, f.enqueued[1].answer.messageId);
  await f.send("pending question");
  await f.route("/app/different-chat"); await f.advance(30);
  assert.equal(f.enqueued.length, 2, "switching chats cancels pending send");
  f.control.stop();
  const reload = await fixture("/app/history", true, "gemini");
  await reload.advance(6000); await reload.scan();
  assert.equal(reload.enqueued.length, 0, "reload ignores history"); reload.control.stop();

  // v1.2.29 regressions: click with "プロンプトを送信", prefixed user text, Gem URL transition, and thought exclusion
  const pathHolder = { pathname: "/gem/mygem" };
  let gemNow = 0, gemNext = 0, gemMutation;
  const gemTimers = new Map(), gemHandlers = new Map(), gemEnqueued = [];
  const gemUsers = [], gemAnswers = [];
  const gemNode = (id, text, order, extra = {}) => ({
    id, text, order, isConnected: true, ...extra,
    contains: () => false,
    compareDocumentPosition: (other) => (order < other.order ? 4 : 2)
  });
  const gemAdapter = {
    name: "gemini",
    enabledKey: "geminiEnabled",
    userMessages: () => gemUsers,
    candidates: () => gemAnswers,
    messageId: (n) => n.id,
    userText: (n) => n.text,
    text: (n) => n.text,
    streaming: (n) => Boolean(n.streaming),
    streamingReason: (n) => (n.streaming ? "stop_button" : ""),
    conversationId: () => pathHolder.pathname.match(/\/(?:app|gem\/[^/]+)\/([^/]+)/)?.[1] || ""
  };
  const gemEditor = {
    value: "",
    isConnected: true,
    matches: (s) => s.includes("rich-textarea"),
    closest(s) { return this.matches(s) ? this : null; }
  };
  const sendBtn = {
    disabled: false,
    getAttribute: (k) => (k === "aria-label" ? "プロンプトを送信" : ""),
    matches: (s) => s.includes("プロンプトを送信"),
    closest(s) { return s.includes("button") ? this : (s.includes("rich-textarea") ? gemEditor : null); }
  };
  const gemWin = {
    location: pathHolder,
    setTimeout: (fn, ms) => { gemTimers.set(++gemNext, { at: gemNow + ms, fn }); return gemNext; },
    clearTimeout: (id) => gemTimers.delete(id),
    setInterval: () => 0,
    clearInterval() {},
    addEventListener() {},
    removeEventListener() {},
    MutationObserver: class { constructor(fn) { gemMutation = fn; } observe() {} disconnect() {} }
  };
  const gemDoc = {
    documentElement: {},
    querySelectorAll: () => [gemEditor],
    addEventListener: (type, fn) => gemHandlers.set(type, fn),
    removeEventListener() {}
  };
  const vm = require("node:vm");
  const fs = require("node:fs");
  const ctx = vm.createContext({ Date: class extends Date { static now() { return gemNow; } }, console });
  vm.runInContext(fs.readFileSync(require.resolve("../chrome-extension/chatgpt-watcher.js"), "utf8"), ctx);
  const gemCtrl = ctx.IvrChatgptWatcher.start({
    doc: gemDoc,
    win: gemWin,
    api: {
      storage: {
        local: { get: async (d) => ({ ...d, geminiEnabled: true }), set: async () => {} },
        onChanged: { addListener() {}, removeListener() {} }
      }
    },
    getAdapter: () => gemAdapter,
    hash: async (t) => `h:${t}`,
    toast() {},
    request: async (type, payload) => {
      if (type === "enqueue") { gemEnqueued.push(payload); return { queued: true }; }
    },
    baselineQuietMs: 20,
    scanMs: 1,
    settleMs: 10
  });
  const gemTick = async (ms) => {
    for (let i = 0; i < 12; i++) await Promise.resolve();
    const end = gemNow + ms;
    while (true) {
      const entry = [...gemTimers].filter(([, t]) => t.at <= end).sort((a, b) => a[1].at - b[1].at)[0];
      if (!entry) break;
      const [id, task] = entry; gemNow = task.at; gemTimers.delete(id); await task.fn();
      for (let i = 0; i < 12; i++) await Promise.resolve();
    }
    gemNow = end;
  };
  await gemTick(30);
  gemEditor.value = "Gemでの質問";
  gemHandlers.get("click")({ isTrusted: true, target: sendBtn });
  await gemTick(5);
  pathHolder.pathname = "/gem/mygem/chat999";
  gemMutation();
  await gemTick(5);
  gemUsers.push(gemNode("gu1", "あなたのプロンプト\nGemでの質問", 1));
  gemAnswers.push(gemNode("ga1", "Gemの回答です。", 2));
  gemMutation();
  await gemTick(30);
  assert.equal(gemEnqueued.length, 1, "プロンプトを送信 click + prefixed user-query + Gem route transition must enqueue");
  assert.equal(gemEnqueued[0].answer.conversationId, "chat999");

  // Unrelated user text must still NOT match pending prompt
  gemEditor.value = "正しい質問";
  gemHandlers.get("click")({ isTrusted: true, target: sendBtn });
  await gemTick(5);
  gemUsers.push(gemNode("gu2", "まったく無関係な入力", 3));
  gemAnswers.push(gemNode("ga2", "読んではいけない回答", 4));
  gemMutation();
  await gemTick(30);
  assert.equal(gemEnqueued.length, 1, "unrelated user turn text must still be ignored");
  gemCtrl.stop();

  console.log("Chrome Gemini watcher: explicit sends, lazy history, rerender, same-text new turns, multiline, completion, Gem transition and click labels passed");
})().catch(error => { console.error(error); process.exitCode = 1; });
