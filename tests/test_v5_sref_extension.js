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
  assert.equal(Processor.normalizeEngine("v5-pdd4-gpu"), "v5_pdd4_gpu");
  assert.equal(Processor.normalizeEngine("v5-pdd4-cpu"), "v5_pdd4_cpu");
  assert.equal(Processor.normalizeEngine("v5-pdd2-gpu"), "v5_pdd2_gpu");
  assert.equal(Processor.normalizeEngine("v5-pdd2-cpu"), "v5_pdd2_cpu");
  assert.equal(Processor.engineFamily("standard"), "v3");
  assert.equal(Processor.engineFamily("voice_stable"), "v3");
  assert.equal(Processor.engineFamily("v5_sref"), "v5_sref");
  assert.equal(Processor.engineFamily("v5_sref_stable"), "v5_sref");
  assert.equal(Processor.engineFamily("v5_pdd4_gpu"), "v5_pdd4");
  assert.equal(Processor.engineFamily("v5_pdd4_cpu"), "v5_pdd4");
  assert.equal(Processor.engineFamily("v5_pdd2_gpu"), "v5_pdd2");
  assert.equal(Processor.engineFamily("v5_pdd2_cpu"), "v5_pdd2");
  assert.equal(Processor.composeEngine("v3", false), "standard");
  assert.equal(Processor.composeEngine("v3", true), "voice_stable");
  assert.equal(Processor.composeEngine("v5_sref", false), "v5_sref");
  assert.equal(Processor.composeEngine("v5_sref", true), "v5_sref_stable");
  assert.equal(Processor.composeEngine("v5_pdd4", "gpu"), "v5_pdd4_gpu");
  assert.equal(Processor.composeEngine("v5_pdd4", "cpu"), "v5_pdd4_cpu");
  assert.equal(Processor.composeEngine("v5_pdd2", "gpu"), "v5_pdd2_gpu");
  assert.equal(Processor.composeEngine("v5_pdd2", "cpu"), "v5_pdd2_cpu");
  assert.equal(Processor.isPddEngine("v5_pdd4_gpu"), true);
  assert.equal(Processor.isPddEngine("v5_sref"), false);
  assert.equal(Processor.isPddCpuEngine("v5_pdd2_cpu"), true);
  assert.equal(Processor.isPddCpuEngine("v5_pdd2_gpu"), false);
  assert.equal(Processor.splitStrategyForEngine("v5_pdd4_cpu"), "v5_pdd_cpu");
  assert.equal(Processor.splitStrategyForEngine("v5_pdd4_gpu"), "v5_pdd");

  const v3Defaults = Processor.mergedSettings({ engine: "standard" });
  assert.equal(v3Defaults.longTextMaxCharsV3, 120);
  assert.equal(v3Defaults.longTextMaxCharsV5Sref, 240);
  assert.equal(v3Defaults.longTextMaxCharsV5PddGpu, 240);
  assert.equal(v3Defaults.longTextMaxCharsV5PddCpu, 80);
  assert.equal(Processor.effectiveLongTextMaxChars(v3Defaults, "standard"), 120);
  assert.equal(Processor.effectiveLongTextMaxChars(v3Defaults, "v5_sref"), 240);
  assert.equal(Processor.effectiveLongTextMaxChars(v3Defaults, "v5_pdd4_gpu"), 240);
  assert.equal(Processor.effectiveLongTextMaxChars(v3Defaults, "v5_pdd2_cpu"), 80);

  const custom = Processor.mergedSettings({
    engine: "v5_sref_stable",
    longTextMaxCharsV3: 90,
    longTextMaxCharsV5Sref: 180,
    longTextMaxCharsV5PddGpu: 200,
    longTextMaxCharsV5PddCpu: 70
  });
  assert.equal(custom.longTextMaxChars, 180);
  assert.equal(Processor.effectiveLongTextMaxChars(custom, "standard"), 90);
  assert.equal(Processor.effectiveLongTextMaxChars(custom, "v5_sref_stable"), 180);
  assert.equal(Processor.effectiveLongTextMaxChars(custom, "v5_pdd2_gpu"), 200);
  assert.equal(Processor.effectiveLongTextMaxChars(custom, "v5_pdd4_cpu"), 70);

  const exported = Processor.settingsExport(custom);
  assert.equal(exported.longTextMaxCharsV3, 90);
  assert.equal(exported.longTextMaxCharsV5Sref, 180);
  assert.equal(exported.longTextMaxCharsV5PddGpu, 200);
  assert.equal(exported.longTextMaxCharsV5PddCpu, 70);

  assert.equal(ApiState.label("v5_sref"), "v5-sref (通常)");
  assert.equal(ApiState.label("v5_sref_stable"), "v5-sref (声質安定)");
  assert.equal(ApiState.label("v5_pdd4_gpu"), "v5-pdd4 (GPU)");
  assert.equal(ApiState.label("v5_pdd4_cpu"), "v5-pdd4 (CPU)");
  assert.equal(ApiState.label("v5_pdd2_gpu"), "v5-pdd2 (GPU)");
  assert.equal(ApiState.label("v5_pdd2_cpu"), "v5-pdd2 (CPU)");
  assert.equal(Processor.normalizeVoiceCaption("  落ち着いた女性\nゆっくり "), "落ち着いた女性 ゆっくり");
  assert.equal(Processor.normalizeVoiceCaption("   "), "");

  // sref input normalization & history cap (5) + HTML contract + v1.2.33 check
  assert.equal(Processor.normalizePddCodecDecoder("w768-48k"), "w768-48k");
  assert.equal(Processor.normalizePddCodecDecoder("ORIGINAL"), "original");
  assert.equal(Processor.normalizePddCodecDecoder("invalid"), "auto");
  assert.equal(Processor.DEFAULT_SETTINGS.v5PddCodecDecoder, "auto");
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
  assert.equal(manifest.version, "1.2.33");
  const optionsHtml = fs.readFileSync(path.join(folder, "options.html"), "utf8");
  const sidebarHtml = fs.readFileSync(path.join(folder, "sidebar.html"), "utf8");
  for (const id of [
    "srefGachaPanel", "srefPreviewEngineBadge", "srefPreviewV3Notice", "switchToV5SrefForPreview",
    "srefPreviewText", "srefPreviewInput", "srefGachaRoll", "srefPreviewPlay",
    "srefPreviewStop", "srefPreviewApplyToForm", "srefPreviewStatus", "srefPreviewHistory",
    "voiceStableSubControl", "pddDeviceSubControl", "voiceCaptionRow", "voiceCaption",
    "voiceCaptionPresets", "captionPreviewEngineBadge", "captionPreviewPddNotice",
    "switchToV5PddForPreview", "captionPreviewPlay", "captionPreviewStop", "captionPreviewStatus",
    "longTextMaxCharsV5PddGpu", "longTextMaxCharsV5PddCpu", "v5PddCodecDecoder", "pdd4Health", "pdd2Health"
  ]) {
    assert.ok(optionsHtml.includes(`id="${id}"`), `${directory} options.html missing #${id}`);
  }
  for (const id of ["voiceStableSubControl", "pddDeviceSubControl", "pdd4Health", "pdd2Health"]) {
    assert.ok(sidebarHtml.includes(`id="${id}"`), `${directory} sidebar.html missing #${id}`);
  }
  console.log(`${directory}: 8-engine normalization, split limits, sref/caption/decoder helpers, DOM contract and 1.2.33 passed`);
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

  // CPU PDD engine defaults to 80-char split_options and prepare-caption-preview rejects non-PDD without switching
  const cpuStore = { ...store, engine: "v5_pdd4_cpu" };
  await context.__bg.requestPlan("CPUテスト文章", "cap1", cpuStore);
  const cpuPlanReq = fetches.find((f) => f.path === "/v1/plan" && f.body && f.body.text === "CPUテスト文章");
  assert.ok(cpuPlanReq, "missing /v1/plan request for CPUテスト文章");
  assert.equal(cpuPlanReq.body.engine, "v5_pdd4_cpu");
  assert.equal(cpuPlanReq.body.split_options.max_chars, 80);
  assert.equal(cpuPlanReq.body.split_options.strategy, "v5_pdd_cpu");

  const capPrep = await onMessage({ type: "prepare-caption-preview" });
  assert.equal(capPrep.ok, false);
  assert.equal(capPrep.needsV5Pdd, true);
  assert.equal(capPrep.engine, "v5_sref_stable");

  // PDD /tts forwards codec_decoder when configured
  store.engine = "v5_pdd2_gpu";
  store.v5PddCodecDecoder = "original";
  await context.__bg.enqueueText("デコーダ確認テスト。", "selection", 1);
  for (let i = 0; i < 6; i++) await new Promise((r) => setTimeout(r, 15));
  const pddTtsReq = fetches.find((f) => f.path === "/tts" && f.body && f.body.text === "デコーダ確認テスト。");
  assert.ok(pddTtsReq, "missing /tts request for v5_pdd2_gpu");
  assert.equal(pddTtsReq.body.codec_decoder, "original");
  console.log(`${directory}: selection re-read (3x), v5_sref/v5_pdd_cpu split_options, codec_decoder /tts forwarding, and prepare-caption-preview passed`);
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
