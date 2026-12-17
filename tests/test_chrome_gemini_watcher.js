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

  // v1.2.32 regressions: answer-first tracking, send capture hardening, storage.onChanged preservation, regenerate, and guards
  const storageListeners = [];
  const gemEvents = [];
  const fEnqueued = [];
  const fUsers = [];
  const fAnswers = [];
  const fTimers = new Map();
  const fHandlers = new Map();
  let fNow = 0, fNext = 0, fMutation;
  let fStopButtons = [];
  const fPath = { pathname: "/app/rootfix" };
  const fNode = (id, text, order) => ({
    id, text, order, isConnected: true,
    contains: () => false,
    compareDocumentPosition: (other) => (order < other.order ? 4 : 2)
  });
  const fAdapter = {
    name: "gemini",
    enabledKey: "geminiEnabled",
    userMessages: () => fUsers,
    candidates: () => fAnswers,
    messageId: (n) => n.id,
    userText: (n) => n.text,
    text: (n) => n.text,
    streaming: (n) => Boolean(n.streaming),
    streamingReason: (n) => (n.streaming ? "stop_button" : ""),
    conversationId: () => fPath.pathname.match(/\/app\/([^/]+)/)?.[1] || ""
  };
  const fEditor = {
    value: "", innerText: "", textContent: "", isConnected: true,
    matches: (s) => s.includes("rich-textarea"),
    closest(s) { return this.matches(s) ? this : null; },
    querySelector: () => null
  };
  const fSendIconBtn = {
    disabled: false,
    getAttribute: (k) => (k === "aria-label" ? "プロンプトを送信 (Enter)" : ""),
    matches: () => false,
    querySelector: (s) => (s.includes('fonticon="send"') ? {} : null),
    closest(s) { return s.includes("button") ? this : (s.includes("rich-textarea") ? fEditor : null); }
  };
  const fTextTargetInsideBtn = { nodeType: 3, parentElement: fSendIconBtn };
  const fRegenBtn = {
    disabled: false,
    getAttribute: (k) => (k === "aria-label" ? "回答を再生成" : ""),
    matches: (s) => s.includes("再生成"),
    querySelector: () => null,
    closest(s) { return s.includes("button") ? this : null; }
  };
  const fWin = {
    location: fPath,
    setTimeout: (fn, ms) => { fTimers.set(++fNext, { at: fNow + ms, fn }); return fNext; },
    clearTimeout: (id) => fTimers.delete(id),
    setInterval: () => 0, clearInterval() {},
    addEventListener() {}, removeEventListener() {},
    MutationObserver: class { constructor(fn) { fMutation = fn; } observe() {} disconnect() {} }
  };
  const fDoc = {
    documentElement: {},
    querySelectorAll: (s) => (s && s.includes("Stop") ? fStopButtons : [fEditor]),
    addEventListener: (t, fn) => fHandlers.set(t, fn),
    removeEventListener() {}
  };
  const fCtx = vm.createContext({ Date: class extends Date { static now() { return fNow; } }, console: { info() {}, warn() {} } });
  vm.runInContext(fs.readFileSync(require.resolve("../chrome-extension/chatgpt-watcher.js"), "utf8"), fCtx);
  const fCtrl = fCtx.IvrChatgptWatcher.start({
    doc: fDoc, win: fWin,
    api: {
      storage: {
        local: { get: async (d) => ({ ...d, geminiEnabled: true, timingDebug: true }), set: async () => {} },
        onChanged: { addListener(fn) { storageListeners.push(fn); }, removeListener() {} }
      }
    },
    getAdapter: () => fAdapter,
    hash: async (t) => `h:${t}`,
    toast() {},
    request: async (type, payload) => {
      if (type === "enqueue") { fEnqueued.push(payload); return { queued: true }; }
      if (type === "timing-log-event") gemEvents.push(payload.event);
    },
    baselineQuietMs: 20, scanMs: 1, settleMs: 10
  });
  const fTick = async (ms) => {
    for (let i = 0; i < 12; i++) await Promise.resolve();
    const end = fNow + ms;
    while (true) {
      const entry = [...fTimers].filter(([, t]) => t.at <= end).sort((a, b) => a[1].at - b[1].at)[0];
      if (!entry) break;
      const [id, task] = entry; fNow = task.at; fTimers.delete(id); await task.fn();
      for (let i = 0; i < 12; i++) await Promise.resolve();
    }
    fNow = end;
  };
  await fTick(30);

  // Case 1: user-query text mismatch (e.g. attachment noise) must STILL enqueue new model-response
  fEditor.value = "";
  fEditor.innerText = "正しい質問";
  fHandlers.get("keydown")({ isTrusted: true, key: "Enter", target: fEditor });
  await fTick(5);
  fUsers.push(fNode("gu2", "添付ファイル.pdf\nまったく違う表示", 3));
  fAnswers.push(fNode("ga2", "添付付き質問への新回答です。", 4));
  fMutation();
  await fTick(30);
  assert.equal(fEnqueued.length, 1, "answer-first Gemini must enqueue new model-response regardless of user-query text");

  // Case 2: scroll-loaded history prepended while idle must NOT enqueue
  fUsers.unshift(fNode("hist-u0", "スクロール復元質問", 1));
  fAnswers.unshift(fNode("hist-a0", "スクロール復元回答", 2));
  fMutation();
  await fTick(30);
  assert.equal(fEnqueued.length, 1, "scroll-prepended history must never enqueue");

  // Case 3 & 4: pointerdown + click disabled + Text node + mid-wait unrelated storage.onChanged must preserve pending and enqueue
  fNow += 3000;
  fEditor.value = "";
  fEditor.innerText = "クリック送信質問";
  fSendIconBtn.disabled = false;
  fHandlers.get("pointerdown")({ isTrusted: true, button: 0, target: fTextTargetInsideBtn });
  fSendIconBtn.disabled = true; // simulate Gemini disabling button before click fires
  fHandlers.get("click")({ isTrusted: true, button: 0, target: fTextTargetInsideBtn });
  await fTick(5);
  // Fire unrelated / same-value storage.onChanged mid-flight
  for (const listener of storageListeners) {
    listener({
      geminiEnabled: { oldValue: true, newValue: true },
      readCodeBlocks: { oldValue: false, newValue: true }
    }, "local");
  }
  await fTick(5);
  fUsers.push(fNode("gu3", "別文言", 5));
  fAnswers.push(fNode("ga3", "設定変更をまたいだ回答です。", 6));
  fMutation();
  await fTick(30);
  assert.equal(fEnqueued.length, 2, "pointerdown + Text node + same-value storage.onChanged must still enqueue");

  // Case 5: Regenerate button reuses answer node/ID and enqueues updated text
  fNow += 3000;
  fHandlers.get("click")({ isTrusted: true, target: fRegenBtn });
  await fTick(5);
  fAnswers.at(-1).streaming = true;
  fMutation();
  await fTick(10);
  fAnswers.at(-1).text = "再生成された新しい回答です。";
  fAnswers.at(-1).streaming = false;
  fMutation();
  await fTick(30);
  assert.equal(fEnqueued.length, 3, "regenerate must enqueue updated answer on same turn");

  // Case 6: Next-turn guard waits when lastUser is after latest answer, and timeout persists last_phase/last_reason
  fNow += 3000;
  fEditor.innerText = "タイムアウト質問";
  fHandlers.get("keydown")({ isTrusted: true, key: "Enter", target: fEditor });
  await fTick(5);
  fUsers.push(fNode("gu4", "タイムアウト質問", 7));
  fMutation();
  await fTick(10);
  assert.ok(gemEvents.some((e) => e.event === "gemini_watcher_diag" && e.phase === "waiting_answer" && e.reason === "waiting_answer_after_latest_user"));
  fNow += 5 * 60 * 1000 + 100;
  fMutation();
  await fTick(10);
  const timeoutEv = gemEvents.find((e) => e.event === "gemini_detection_timeout");
  assert.ok(timeoutEv, "timeout event recorded");
  assert.equal(timeoutEv.last_phase, "waiting_answer");
  assert.equal(timeoutEv.last_reason, "waiting_answer_after_latest_user");

  // Case 7 (v1.2.33): Suggestion chip / 3-choice button outside composer -> new streaming model-response -> enqueues once
  fNow += 3000;
  fAnswers.push(fNode("ga4-base", "選択肢提示の小説パートです。\n1. 遺跡の奥へ進む\n2. 引き返す", 8));
  fMutation();
  await fTick(10);
  const chipBtn = {
    disabled: false,
    innerText: "1. 遺跡の奥へ進む",
    textContent: "1. 遺跡の奥へ進む",
    getAttribute: () => "",
    matches: () => false,
    querySelector: () => null,
    closest(s) { return s.includes("button") ? this : null; }
  };
  const prevLen7 = fEnqueued.length;
  const prevArmed7 = gemEvents.filter((e) => e.event === "gemini_live_generation_armed").length;
  fHandlers.get("pointerdown")({ isTrusted: true, button: 0, target: chipBtn });
  fHandlers.get("click")({ isTrusted: true, button: 0, target: chipBtn });
  await fTick(5);
  fUsers.push(fNode("gu5", "1. 遺跡の奥へ進む", 9));
  const chipAnswer = fNode("ga5", "遺跡の奥から足音が聞こえてきました。", 10);
  chipAnswer.streaming = true;
  fAnswers.push(chipAnswer);
  fMutation();
  await fTick(5);
  assert.equal(gemEvents.filter((e) => e.event === "gemini_live_generation_armed").length, prevArmed7 + 1, "chip click must arm live generation");
  assert.equal(fEnqueued.length, prevLen7, "must wait while chip answer is still streaming");
  chipAnswer.text = "遺跡の奥からかすかな灯りと足音が近づいてきました。";
  chipAnswer.streaming = false;
  fMutation();
  await fTick(30);
  assert.equal(fEnqueued.length, prevLen7 + 1, "completed chip response must enqueue once");
  assert.equal(fEnqueued.at(-1).text, chipAnswer.text);
  fMutation();
  await fTick(30);
  assert.equal(fEnqueued.length, prevLen7 + 1, "chip response must not enqueue twice");

  // Case 8 (v1.2.33): Suggestion chip where Stop button appears BEFORE new model-response is inserted
  fNow += 3000;
  fHandlers.get("click")({ isTrusted: true, button: 0, target: chipBtn });
  await fTick(5);
  const stopBtn = {
    disabled: false,
    isConnected: true,
    getAttribute: (k) => (k === "aria-label" ? "回答を停止" : ""),
    matches: (s) => s.includes("Stop"),
    querySelector: () => null,
    closest: () => null
  };
  fStopButtons = [stopBtn];
  fMutation();
  await fTick(10);
  assert.equal(fEnqueued.length, prevLen7 + 1, "visible stop button must not lock previous completed answer");
  fUsers.push(fNode("gu6", "2. 引き返す", 11));
  const chipAnswer2 = fNode("ga6", "引き返した先で新しい仲間と出会いました。", 12);
  chipAnswer2.streaming = true;
  fAnswers.push(chipAnswer2);
  fMutation();
  await fTick(10);
  fStopButtons = [];
  chipAnswer2.streaming = false;
  fMutation();
  await fTick(30);
  assert.equal(fEnqueued.length, prevLen7 + 2, "must lock and enqueue new answer when Stop button started early");
  assert.equal(fEnqueued.at(-1).text, chipAnswer2.text);

  // Case 9 (v1.2.33): Angular Material role="menuitem" with textContent="再試行" (no aria-label, outside composer)
  fNow += 3000;
  const retryMenuItem = {
    disabled: false,
    innerText: "再試行",
    textContent: "再試行",
    getAttribute: () => "",
    matches: () => false,
    querySelector: () => null,
    closest(s) { return s.includes('[role="menuitem"]') ? this : null; }
  };
  fHandlers.get("click")({ isTrusted: true, button: 0, target: retryMenuItem });
  await fTick(5);
  fAnswers.at(-1).streaming = true;
  fMutation();
  await fTick(10);
  fAnswers.at(-1).text = "再試行メニューから生成された回答です。";
  fAnswers.at(-1).streaming = false;
  fMutation();
  await fTick(30);
  assert.equal(fEnqueued.length, prevLen7 + 3, "role=menuitem retry must enqueue updated answer");
  assert.equal(fEnqueued.at(-1).text, "再試行メニューから生成された回答です。");

  // Case 10 (v1.2.33): Prompt edit <textarea> Enter and 「更新」 button inside <user-query>
  fNow += 3000;
  const editTextarea = {
    value: "編集後のプロンプト",
    isConnected: true,
    matches: (s) => s.includes("user-query textarea"),
    closest(s) { return this.matches(s) ? this : null; },
    querySelector: () => null
  };
  fHandlers.get("keydown")({ isTrusted: true, key: "Enter", target: editTextarea });
  await fTick(5);
  fAnswers.at(-1).streaming = true;
  fMutation();
  await fTick(10);
  fAnswers.push(fNode("ga7", "プロンプト編集後のEnterで生成された回答です。", 14));
  fMutation();
  await fTick(30);
  assert.equal(fEnqueued.length, prevLen7 + 4, "user-query edit textarea Enter must enqueue");

  fNow += 3000;
  const updateBtn = {
    disabled: false,
    innerText: "更新",
    textContent: "更新",
    getAttribute: () => "",
    matches: () => false,
    querySelector: () => null,
    closest(s) {
      if (s.includes("button")) return this;
      if (s.includes("user-query")) return {};
      return null;
    }
  };
  fHandlers.get("click")({ isTrusted: true, button: 0, target: updateBtn });
  await fTick(5);
  fAnswers.at(-1).streaming = true;
  fMutation();
  await fTick(10);
  fAnswers.at(-1).text = "更新ボタンから再生成された回答です。";
  fAnswers.at(-1).streaming = false;
  fMutation();
  await fTick(30);
  assert.equal(fEnqueued.length, prevLen7 + 5, "user-query update button must enqueue updated answer");

  // Case 11 (v1.2.33): Room switch clears lastTrustedInteractionAt; streaming history in new room must NOT arm
  fNow += 3000;
  fHandlers.get("click")({ isTrusted: true, button: 0, target: chipBtn }); // click sidebar/room nav
  fPath.pathname = "/app/novelroom";
  fUsers.splice(0, fUsers.length, fNode("nu1", "過去プロンプト", 1));
  const roomStreamingHistory = fNode("na1", "読込直後の古い回答", 2);
  roomStreamingHistory.streaming = true;
  fMutation();
  await fTick(30);
  fAnswers.splice(0, fAnswers.length, roomStreamingHistory);
  fMutation();
  await fTick(10);
  roomStreamingHistory.streaming = false;
  fMutation();
  await fTick(30);
  assert.equal(fEnqueued.length, prevLen7 + 5, "room switch must clear lastTrustedInteractionAt and ignore lazy history");
  fCtrl.stop();

  console.log("Chrome Gemini watcher: answer-first tracking, pointerdown/Text node, storage guard, regenerate, suggestion chips, menuitem/edit update, and room-switch guards passed");
})().catch(error => { console.error(error); process.exitCode = 1; });
