"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

function testProcessorAndApiState(directory) {
  const folder = path.join(__dirname, "..", directory);
  const Processor = require(path.join(folder, "text-processor.js"));
  const ApiState = require(path.join(folder, "api-state.js"));

  assert.equal(Processor.normalizeEngine("v5-sref"), "v5_sref");
  assert.equal(Processor.normalizeEngine("v5_sref_stable"), "v5_sref_stable");
  assert.equal(Processor.engineFamily("standard"), "v3");
  assert.equal(Processor.engineFamily("voice_stable"), "v3");
  assert.equal(Processor.engineFamily("v5_sref"), "v5_sref");
  assert.equal(Processor.engineFamily("v5_sref_stable"), "v5_sref");
  assert.equal(Processor.composeEngine("v3", false), "standard");
  assert.equal(Processor.composeEngine("v3", true), "voice_stable");
  assert.equal(Processor.composeEngine("v5_sref", false), "v5_sref");
  assert.equal(Processor.composeEngine("v5_sref", true), "v5_sref_stable");

  const v3Defaults = Processor.mergedSettings({ engine: "standard" });
  assert.equal(v3Defaults.longTextMaxCharsV3, 120);
  assert.equal(v3Defaults.longTextMaxCharsV5Sref, 240);
  assert.equal(Processor.effectiveLongTextMaxChars(v3Defaults, "standard"), 120);
  assert.equal(Processor.effectiveLongTextMaxChars(v3Defaults, "v5_sref"), 240);

  const custom = Processor.mergedSettings({
    engine: "v5_sref_stable",
    longTextMaxCharsV3: 90,
    longTextMaxCharsV5Sref: 180
  });
  assert.equal(custom.longTextMaxChars, 180);
  assert.equal(Processor.effectiveLongTextMaxChars(custom, "standard"), 90);
  assert.equal(Processor.effectiveLongTextMaxChars(custom, "v5_sref_stable"), 180);

  const exported = Processor.settingsExport(custom);
  assert.equal(exported.longTextMaxCharsV3, 90);
  assert.equal(exported.longTextMaxCharsV5Sref, 180);

  assert.equal(ApiState.label("v5_sref"), "v5-sref (通常)");
  assert.equal(ApiState.label("v5_sref_stable"), "v5-sref (声質安定)");

  // sref input normalization & history cap (5) + HTML contract + v1.2.29 check
  assert.equal(Processor.normalizeSrefInput("123456"), "sref:123456");
  assert.equal(Processor.normalizeSrefInput("SREF: 999999999 "), "sref:999999999");
  assert.equal(Processor.normalizeSrefInput("12345:0.6, 67890:0.4?t=0.8"), "sref:12345:0.6,67890:0.4?t=0.8");
  assert.equal(Processor.normalizeSrefInput("bad_input"), "");

  let hist = [];
  for (const s of ["1", "2", "3", "4", "5", "6", "3"]) {
    hist = Processor.pushSrefPreviewHistory(hist, s, 5);
  }
  assert.deepEqual(hist, ["sref:3", "sref:6", "sref:5", "sref:4", "sref:2"]);

  const manifest = JSON.parse(fs.readFileSync(path.join(folder, "manifest.json"), "utf8"));
  assert.equal(manifest.version, "1.2.29");
  const optionsHtml = fs.readFileSync(path.join(folder, "options.html"), "utf8");
  for (const id of [
    "srefGachaPanel", "srefPreviewEngineBadge", "srefPreviewV3Notice", "switchToV5SrefForPreview",
    "srefPreviewText", "srefPreviewInput", "srefGachaRoll", "srefPreviewPlay",
    "srefPreviewStop", "srefPreviewApplyToForm", "srefPreviewStatus", "srefPreviewHistory"
  ]) {
    assert.ok(optionsHtml.includes(`id="${id}"`), `${directory} options.html missing #${id}`);
  }
  console.log(`${directory}: 4-engine normalization, split limits, sref gacha helpers, options DOM contract and 1.2.29 passed`);
}

async function testSelectionReReadAndSplitPayload(directory) {
  const folder = path.join(__dirname, "..", directory);
  const store = {
    engine: "v5_sref_stable",
    chatgptEnabled: true,
    autoPlay: true,
    defaultVoice: "seed1",
    longTextEnabled: true,
    longTextMaxCharsV3: 120,
    longTextMaxCharsV5Sref: 180,
    cachedVoices: [{ id: "seed1", name: "Seed1", type: "sref" }]
  };
  const fetches = [];
  let onMessage;
  const event = { addListener() {} };
  const context = vm.createContext({
    console: { info() {}, warn() {}, error() {}, log() {} },
    setTimeout,
    clearTimeout,
    AbortController,
    URL,
    Blob,
    performance,
    fetch: async (url, options = {}) => {
      const parsedUrl = new URL(String(url));
      const body = options.body ? JSON.parse(options.body) : null;
      fetches.push({ path: parsedUrl.pathname + parsedUrl.search, body });
      if (parsedUrl.pathname === "/voices") {
        return { ok: true, json: async () => ({ voices: structuredClone(store.cachedVoices) }) };
      }
      if (parsedUrl.pathname === "/v1/plan") {
        return { ok: true, json: async () => ({ chunks: [{ text: body.text }] }) };
      }
      if (parsedUrl.pathname === "/tts") {
        return { ok: true, status: 200, headers: { get: () => null }, blob: async () => new Blob([Buffer.alloc(64)]) };
      }
      return { ok: true, json: async () => ({ status: "ok" }) };
    },
    browser: {
      storage: {
        onChanged: { addListener() {} },
        local: {
          async get(defaults) {
            if (defaults === null) return structuredClone(store);
            return Object.fromEntries(Object.entries(defaults).map(([k, v]) => [k, structuredClone(store[k] ?? v)]));
          },
          async set(updates) { Object.assign(store, structuredClone(updates)); }
        }
      },
      runtime: {
        onMessage: { addListener(fn) { onMessage = fn; } },
        sendMessage: async () => ({})
      },
      menus: { create() {}, onClicked: event },
      commands: { onCommand: event },
      browserAction: { setBadgeText: async () => {}, setBadgeBackgroundColor: async () => {}, onClicked: event },
      sidebarAction: { toggle: async () => {} },
      tabs: { query: async () => [], sendMessage: async () => {} },
      notifications: { create: async () => {} }
    }
  });
  context.IrodoriInstallConfig = { nativeHost: "io.github.irodori.voice_reader.firefox" };
  context.IrodoriFirefoxNativeMessage = async () => ({ ok: true });
  for (const file of ["text-processor.js", "voice-readiness.js", "api-state.js"]) {
    vm.runInContext(fs.readFileSync(path.join(folder, file), "utf8"), context);
  }
  const source = fs.readFileSync(path.join(folder, "background.js"), "utf8")
    .replace(/\nensureEngineReady\(\)\.catch\([\s\S]*$/, "");
  vm.runInContext(source + "\nglobalThis.__bg = { state, enqueueText, requestPlan, requestTts };", context);
  context.__bg.state.paused = true;
  context.__bg.state.engineReady = true;

  // Same exact selection text queued 3 times must NOT be deduplicated
  const r1 = await context.__bg.enqueueText("同じ範囲のテスト。", "selection", 1);
  const r2 = await context.__bg.enqueueText("同じ範囲のテスト。", "selection", 1);
  const r3 = await context.__bg.enqueueText("同じ範囲のテスト。", "selection", 1);
  assert.equal(r1.queued, true);
  assert.equal(r2.queued, true);
  assert.equal(r3.queued, true);
  assert.notEqual(r1.answerKey, r2.answerKey);
  assert.notEqual(r2.answerKey, r3.answerKey);

  // Automatic chatgpt answer with same messageId MUST still deduplicate
  const c1 = await context.__bg.enqueueText("自動回答テスト。", "chatgpt", 1, { messageId: "m1", conversationId: "c1" });
  const c2 = await context.__bg.enqueueText("自動回答テスト。", "chatgpt", 1, { messageId: "m1", conversationId: "c1" });
  assert.equal(c1.ignored, undefined);
  assert.equal(c2.duplicate, true);

  // Split options reflect v5_sref custom max_chars (180)
  await context.__bg.requestPlan("テスト文章", "seed1", store);
  const planReq = fetches.find((f) => f.path === "/v1/plan");
  assert.equal(planReq.body.engine, "v5_sref_stable");
  assert.equal(planReq.body.split_options.max_chars, 180);
  assert.equal(planReq.body.split_options.strategy, "v5_sref");
  console.log(`${directory}: selection re-read (3x) and v5_sref split_options passed`);
}

(async () => {
  for (const dir of ["chrome-extension", "firefox-extension"]) {
    testProcessorAndApiState(dir);
    await testSelectionReReadAndSplitPayload(dir);
  }
})().catch((err) => {
  console.error(err);
  process.exitCode = 1;
});
