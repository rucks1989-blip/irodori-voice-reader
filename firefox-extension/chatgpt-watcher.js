"use strict";
// Speak only an answer produced by a user turn submitted after this conversation
// was already on screen. ChatGPT and Gemini share this watcher because both
// append optimistic user turns and stream a new response into the transcript.
globalThis.IvrChatgptWatcher = (() => {
  const normalize = (value) => String(value || "").normalize("NFC").replace(/\s+/gu, " ").trim();
  const SITES = {
    chatgpt: {
      editors: '#prompt-textarea, textarea[data-mobile-composer-prompt], textarea[name="prompt-textarea"], [contenteditable="true"][data-lexical-editor], [contenteditable="true"][data-composer-markdown]',
      composer: 'form, [data-composer-root], [data-testid="composer"]',
      sendButtons: '[data-testid="send-button"], [data-composer-submit], #composer-submit-button',
      sendLabels: /^(?:send(?: message| prompt)?|submit|送信(?:する)?|メッセージを送信(?:する)?)$/iu
    },
    gemini: {
      editors: 'rich-textarea [contenteditable="true"], rich-textarea textarea, .ql-editor[contenteditable="true"], textarea[aria-label*="prompt" i], textarea[placeholder*="Gemini" i], [contenteditable="true"][aria-label*="Gemini" i], [contenteditable="true"][aria-label*="プロンプト"], [contenteditable="true"][role="textbox"], user-query textarea, [data-test-id="user-query"] textarea, .user-query-container textarea',
      composer: 'form, rich-textarea, .input-area, .input-area-container, .text-input-field, input-container, [data-test-id="composer"], [data-testid="composer"]',
      sendButtons: '.send-button, button.submit, .send-button-container button, [data-test-id="send-button"], [data-testid="send-button"], button[aria-label*="プロンプトを送信"], button[aria-label*="Submit prompt" i], button[aria-label*="Send message" i], button[aria-label*="Send" i]',
      sendLabels: /^(?:send(?: message| prompt)?|submit(?: prompt)?|ask gemini|送信(?:する)?|メッセージを送信(?:する)?|プロンプトを送信(?:する)?)(?:\s*[\(（][^\)）]{1,24}[\)）])?$/iu,
      regenerateButtons: 'button[aria-label*="再生成"], button[aria-label*="やり直す"], button[aria-label*="再試行"], button[aria-label*="もう一度試す"], button[aria-label*="回答を修正"], button[aria-label*="Regenerate" i], button[aria-label*="Try again" i], button[aria-label*="Retry" i], button[aria-label*="Redo" i]',
      regenerateLabels: /^(?:回答を再生成|再生成|やり直す|回答をやり直す|再試行|もう一度試す|別の回答案|別のモデルでやり直す|回答を修正|regenerate(?: response)?|try again|retry|redo)(?:\s*[\(（][^\)）]{1,24}[\)）])?$/iu,
      editUpdateLabels: /^(?:更新|保存して送信|update|save(?:\s*&\s*submit)?)$/iu
    }
  };
  const IGNORED_INTERACTION_KEYS = /^(?:Shift|Control|Alt|Meta|Escape|Tab|ArrowUp|ArrowDown|ArrowLeft|ArrowRight|PageUp|PageDown|Home|End|F\d+)$/;
  const GEMINI_STOP_SELECTORS = 'button[aria-label*="Stop response" i], button[aria-label*="Stop generating" i], button[aria-label*="Stop streaming" i], button[aria-label*="回答を停止"], button[aria-label*="応答を停止"], button[aria-label*="生成を停止"], button[aria-label*="生成を中止"], button[aria-label*="回答の生成を停止"], button.stop, [data-test-id="stop-button"], [data-testid="stop-button"]';
  function start({
    api, doc, win, getAdapter, request, hash, toast,
    settleMs = 1200, scanMs = 100, baselineQuietMs = 2400, inferredGuardMs = 5000
  }) {
    let settings = { chatgptEnabled: false, geminiEnabled: false, readCodeBlocks: false, timingDebug: false };
    let siteName = "", route = "", chatPath = "", routeChangedAt = 0;
    let pending = null, draft = null, serial = 0, timer = 0, scanTimer = 0, baselineTimer = 0;
    let baselineReady = false, observer = null, interval = 0, stopped = false, lastDiagKey = "", lastDiag = null, lastEnabledPressAt = 0, lastTrustedInteractionAt = 0;
    const fallbackIds = new WeakMap();
    const knownUsers = new Set();
    const knownUserPositions = new Set();
    const knownAnswers = new Set();
    const seenAnswers = new Set();
    let fallbackSequence = 0;
    const adapter = () => getAdapter(settings);
    const siteConfig = () => SITES[adapter()?.name] || SITES.chatgpt;
    const enabled = () => {
      const a = adapter();
      return Boolean(a && settings[a.enabledKey]);
    };
    function trace(event, fields = {}) {
      if (!settings.timingDebug) return;
      request("timing-log-event", {
        event: { event, timestamp: new Date().toISOString(), site: siteName || adapter()?.name || "", ...fields }
      }).catch(() => {});
    }
    function diag(phase, detail = {}) {
      const site = siteName || adapter()?.name || "";
      if (!site) return;
      const reason = String(detail.reason || "");
      const key = `${site}|${pending?.serial || 0}|${phase}|${reason}`;
      if (key === lastDiagKey) return;
      lastDiagKey = key;
      lastDiag = { phase, reason, ...detail };
      if (typeof console !== "undefined" && typeof console.info === "function") {
        console.info("[Irodori][watcher]", { site, attempt: pending?.serial || 0, phase, ...detail });
      }
      if (phase === "waiting_user" || phase === "waiting_answer" || phase === "waiting_stream") {
        trace(`${site}_watcher_diag`, { attempt: pending?.serial || 0, phase, ...detail });
      }
    }
    function userTextMatches(expected, actual, site) {
      if (!expected) return true;
      if (actual === expected) return true;
      if (site !== "gemini" || !actual) return false;
      const cleaned = actual.replace(/^(?:あなたのプロンプト|you said)\s*[:：]?\s*/iu, "").trim();
      if (cleaned === expected) return true;
      if (expected.length >= 2 && cleaned.length >= 2) {
        return cleaned.includes(expected) || expected.includes(cleaned);
      }
      return false;
    }
    function visible(node) {
      if (!node || !node.isConnected) return false;
      if (node.closest?.('[hidden], [aria-hidden="true"]')) return false;
      const rects = typeof node.getClientRects === "function" ? node.getClientRects() : null;
      return !rects || rects.length > 0;
    }
    function nodeId(a, node) {
      const id = a.messageId(node);
      if (id) return id;
      if (!fallbackIds.has(node)) fallbackIds.set(node, `node-${++fallbackSequence}`);
      return fallbackIds.get(node);
    }
    function userSignature(a, node, index) {
      return `${index}|${normalize(a.userText(node))}`;
    }
    function answerIdentity(a, node, userIndex) {
      const id = a.messageId(node);
      if (id) return id;
      // Gemini can re-render a response without a stable message ID. The turn
      // position is stable across re-renders, unlike a per-node fallback ID.
      return `turn-${userIndex}`;
    }
    function resetPending() {
      serial += 1;
      pending = null;
      lastDiag = null;
      win.clearTimeout(timer);
      timer = 0;
    }
    function rememberUser(a, node, index) {
      knownUsers.add(nodeId(a, node));
      knownUserPositions.add(userSignature(a, node, index));
    }
    function markCurrentKnown(a) {
      if (!a) return;
      a.userMessages().forEach((node, index) => rememberUser(a, node, index));
      a.candidates().forEach((node) => knownAnswers.add(nodeId(a, node)));
    }
    function snapshotKnown() {
      if (pending) return;
      const a = adapter();
      if (!a) return;
      a.userMessages().forEach((node, index) => rememberUser(a, node, index));
      a.candidates().forEach((node) => knownAnswers.add(nodeId(a, node)));
    }
    function beginBaseline() {
      win.clearTimeout(baselineTimer);
      baselineTimer = 0;
      knownUsers.clear();
      knownUserPositions.clear();
      knownAnswers.clear();
      baselineReady = false;
      routeChangedAt = Date.now();
      lastTrustedInteractionAt = 0;
      snapshotKnown();
      baselineTimer = win.setTimeout(() => {
        baselineTimer = 0;
        if (stopped) return;
        snapshotKnown();
        baselineReady = true;
        trace(`${siteName}_baseline_ready`, { conversation_id: route, path: chatPath });
        queueScan();
      }, baselineQuietMs);
    }
    function routeContinuesNewConversation(previousPath, path) {
      if (!pending || Date.now() - pending.sentAt > 2 * 60 * 1000) return false;
      if (siteName === "chatgpt") {
        // Chrome's current renderer first assigns /c/local-chatgpt%3A<uuid>,
        // then replaces it with the server conversation ID. Both transitions
        // belong to the send we are already tracking, not a history navigation.
        const provisional = /^\/c\/local-chatgpt(?::|%3a)[^/?#]+\/?$/i.test(previousPath);
        return (provisional || !/\/(?:c|uc)\/[^/?#]+/.test(previousPath)) &&
          /\/(?:c|uc)\/[^/?#]+/.test(path);
      }
      if (siteName === "gemini") {
        const gemPrev = previousPath.match(/^(?:\/u\/\d+)?\/gem\/([^/?#]+)\/?$/);
        const gemCurr = path.match(/^(?:\/u\/\d+)?\/gem\/([^/?#]+)\/[^/?#]+/);
        if (gemPrev && gemCurr && gemPrev[1] === gemCurr[1]) return true;
        return !/\/app\/[^/?#]+/.test(previousPath) && /\/app\/[^/?#]+/.test(path);
      }
      return false;
    }
    function context() {
      const a = adapter();
      if (!a) return;
      if (siteName !== a.name) {
        siteName = a.name;
        route = a.conversationId() || "";
        chatPath = win.location.pathname;
        resetPending();
        draft = null;
        beginBaseline();
        return;
      }
      const current = a.conversationId() || "";
      const path = win.location.pathname;
      if (current === route && path === chatPath) return;
      const previousPath = chatPath;
      const preserve = routeContinuesNewConversation(previousPath, path) ||
        Boolean(pending && !route && current && path === previousPath);
      route = current;
      chatPath = path;
      if (preserve) {
        pending.conversation = current;
        pending.routeTransition = true;
        diag("route_preserved", { conversation_id: current, path });
        trace(`${siteName}_route_transition_preserved`, {
          attempt: pending.serial, conversation_id: current, path
        });
      } else {
        diag("route_reset", { conversation_id: current, path });
        resetPending();
        draft = null;
        trace(`${siteName}_context_reset`, { conversation_id: current, path });
      }
      beginBaseline();
    }
    function targetElement(target) {
      if (!target) return null;
      return typeof target.closest === "function" ? target : (target.parentElement || null);
    }
    function eventTargetElement(event) {
      const raw = typeof event?.composedPath === "function"
        ? (event.composedPath()[0] || event.target)
        : event?.target;
      return targetElement(raw);
    }
    function readEditor(editor) {
      if (!editor) return "";
      const raw = typeof editor.value === "string" && editor.value.trim()
        ? editor.value
        : (editor.innerText || editor.textContent || editor.value || "");
      return normalize(raw);
    }
    function editorFor(target, explicitSend = false) {
      const el = targetElement(target);
      const config = siteConfig();
      if (el?.matches?.(config.editors)) return el;
      const root = el?.closest?.(config.composer);
      const within = root?.querySelector?.(config.editors);
      if (within) return within;
      const editors = [...doc.querySelectorAll(config.editors)].filter(visible);
      return explicitSend ? editors.at(-1) || null : null;
    }
    function begin(editor, trigger, explicitSend = false) {
      context();
      const a = adapter();
      if (!a || !enabled() || (!editor && !explicitSend)) return;
      let text = trigger === "regenerate" ? "" : readEditor(editor);
      if (!text && explicitSend && trigger !== "regenerate" && draft && Date.now() - draft.at < 3000) {
        text = draft.text;
      }
      if (!text && !explicitSend) return;
      // A single send can emit pointerdown, keydown, click and submit in quick succession.
      if (pending && Date.now() - pending.sentAt < 2500 &&
          (pending.text === text || (!text && trigger !== "regenerate") || (!pending.text && pending.trigger !== "regenerate"))) {
        return;
      }
      const users = a.userMessages();
      const answers = a.candidates();
      resetPending();
      pending = {
        text,
        sentAt: Date.now(),
        started: Date.now(),
        conversation: a.conversationId() || route,
        beforeUsers: new Set(users.map((node) => nodeId(a, node))),
        beforeAnswers: new Set(answers.map((node) => nodeId(a, node))),
        beforeAnswerNodes: new WeakSet(answers),
        beforeLastAnswerText: answers.length ? a.text(answers.at(-1)) : "",
        userId: "",
        userNode: null,
        userIndex: -1,
        userText: "",
        answerId: "",
        sawStreaming: false,
        signature: "",
        serial: ++serial,
        trigger,
        inferred: false
      };
      if (text) draft = { text, at: Date.now() };
      diag("send_armed", { trigger, textLength: text.length, beforeUsers: users.length, beforeAnswers: answers.length });
      trace(`${siteName}_prompt_sent`, { attempt: pending.serial, trigger, text_length: text.length });
      queueScan();
    }
    function isSendButton(a, config, button, editor, attrLabel, textLabel = "") {
      if (button.matches?.(config.sendButtons)) return true;
      if (a.name === "gemini") {
        const hasSendIcon = Boolean(button.querySelector?.('mat-icon[fonticon="send"], [data-mat-icon-name="send"], .send-button-icon, [data-icon="send"]'));
        const combinedLabel = `${attrLabel} ${textLabel}`.trim();
        if (hasSendIcon && !/feedback|フィードバック|report|問題/iu.test(combinedLabel)) return true;
        if (attrLabel && config.sendLabels.test(attrLabel) && !/feedback|フィードバック/iu.test(attrLabel)) return true;
        if (textLabel && textLabel.length <= 48 && config.sendLabels.test(textLabel) && !/feedback|フィードバック/iu.test(textLabel)) return true;
      } else if ((attrLabel && config.sendLabels.test(attrLabel)) ||
          (textLabel && textLabel.length <= 48 && config.sendLabels.test(textLabel))) {
        return true;
      }
      return Boolean(button.matches?.('button[type="submit"], input[type="submit"]') && editor &&
        (button.form?.contains?.(editor) || button.closest?.("form")?.contains?.(editor)));
    }
    function isRegenerateButton(a, config, button, attrLabel, textLabel = "") {
      if (a.name !== "gemini") return false;
      if (config.regenerateButtons && button.matches?.(config.regenerateButtons)) return true;
      if (attrLabel && config.regenerateLabels?.test(attrLabel)) return true;
      if (textLabel && textLabel.length <= 48 && config.regenerateLabels?.test(textLabel)) return true;
      const hasRefreshIcon = Boolean(button.querySelector?.('mat-icon[fonticon="refresh"], mat-icon[fonticon="autorenew"], mat-icon[fonticon="replay"], [data-mat-icon-name="refresh"], [data-mat-icon-name="autorenew"], [data-mat-icon-name="replay"]'));
      return Boolean(hasRefreshIcon && /再生成|再試行|やり直す|redo|regenerate|try again|retry/iu.test(`${attrLabel} ${textLabel}`));
    }
    function isEditUpdateButton(a, config, button, attrLabel, textLabel = "") {
      if (a.name !== "gemini") return false;
      if (!button.closest?.('user-query, [data-test-id="user-query"], .user-query-container')) return false;
      if (attrLabel && config.editUpdateLabels?.test(attrLabel)) return true;
      return Boolean(textLabel && textLabel.length <= 32 && config.editUpdateLabels?.test(textLabel));
    }
    function traceIgnoredSend(a, trigger, node, textLen = 0, labelText = "") {
      if (a?.name !== "gemini") return;
      const inComposer = Boolean(node?.closest?.(siteConfig().composer));
      const shortLabel = labelText ? String(labelText).slice(0, 40) : "";
      diag("send_ignored", { trigger, tag: String(node?.tagName || "").toLowerCase(), disabled: Boolean(node?.disabled), inComposer, ...(shortLabel ? { label: shortLabel } : {}), textLength: textLen });
      trace("gemini_send_ignored", { trigger, tag: String(node?.tagName || "").toLowerCase(), disabled: Boolean(node?.disabled), in_composer: inComposer, ...(shortLabel ? { label: shortLabel } : {}), text_length: textLen });
    }
    function handleButtonPress(event, trigger) {
      if (!event.isTrusted) return;
      if (typeof event.button === "number" && event.button !== 0) return;
      lastTrustedInteractionAt = Date.now();
      const a = adapter();
      if (!a || !enabled()) return;
      const button = eventTargetElement(event)?.closest?.('button, [role="button"], [role="menuitem"], [role="option"]');
      if (!button) return;
      const disabled = Boolean(button.disabled) || button.getAttribute?.("aria-disabled") === "true";
      const config = siteConfig();
      const attrLabel = `${button.getAttribute?.("aria-label") || ""} ${button.getAttribute?.("title") || ""}`.trim();
      const textLabel = normalize(button.innerText || button.textContent || "").slice(0, 64);
      const label = attrLabel || textLabel;
      const editor = editorFor(button, true);
      if (isRegenerateButton(a, config, button, attrLabel, textLabel) ||
          isEditUpdateButton(a, config, button, attrLabel, textLabel)) {
        if (disabled && !(trigger === "click" && Date.now() - lastEnabledPressAt < 1000)) {
          traceIgnoredSend(a, `${trigger}_regen`, button, 0, label);
          return;
        }
        if (trigger === "pointerdown") lastEnabledPressAt = Date.now();
        begin(editor, "regenerate", true);
        return;
      }
      if (!isSendButton(a, config, button, editor, attrLabel, textLabel)) {
        if (a.name === "gemini" && button.closest?.(config.composer)) {
          traceIgnoredSend(a, `${trigger}_non_send`, button, readEditor(editor).length, label);
        }
        return;
      }
      if (disabled && !(trigger === "click" && Date.now() - lastEnabledPressAt < 1000)) {
        traceIgnoredSend(a, trigger, button, readEditor(editor).length, label);
        return;
      }
      if (trigger === "pointerdown") lastEnabledPressAt = Date.now();
      begin(editor, trigger, true);
    }
    function pointerdown(event) {
      handleButtonPress(event, "pointerdown");
    }
    function clicked(event) {
      handleButtonPress(event, "click");
    }
    function keydown(event) {
      if (!event.isTrusted) return;
      if (!event.isComposing && !IGNORED_INTERACTION_KEYS.test(String(event.key || ""))) {
        lastTrustedInteractionAt = Date.now();
      }
      if (event.key !== "Enter" || event.isComposing || event.shiftKey || event.altKey) return;
      const el = eventTargetElement(event);
      const config = siteConfig();
      const editor = el?.closest?.(config.editors) || editorFor(el, false);
      const a = adapter();
      if (!editor) {
        if (a?.name === "gemini" && enabled() && el?.matches?.('textarea, [contenteditable="true"], [role="textbox"]')) {
          traceIgnoredSend(a, "enter_unmatched_editor", el, 0);
        }
        return;
      }
      const text = readEditor(editor);
      const hasDraft = Boolean(draft && Date.now() - draft.at < 3000);
      const composer = editor.closest?.(config.composer);
      const hasAttachment = Boolean(composer?.querySelector?.('user-query-file-carousel, [data-test-id*="file-preview"], [data-test-id*="attachment"], .file-preview-container, img'));
      if (!text && !hasDraft && !hasAttachment) {
        traceIgnoredSend(a, "enter_empty", editor, 0);
        return;
      }
      begin(editor, "enter", a?.name === "gemini");
    }
    function submit(event) {
      if (!event.isTrusted) return;
      begin(editorFor(eventTargetElement(event)), "submit");
    }
    function input(event) {
      if (!event.isTrusted) return;
      const el = eventTargetElement(event);
      const editor = el?.closest?.(siteConfig().editors);
      if (!editor) return;
      const text = readEditor(editor);
      draft = text ? { text, at: Date.now() } : null;
    }
    function hasNewAnswerAfter(a, user) {
      if (a.userMessages().at(-1) !== user) return false;
      for (const node of a.candidates()) {
        if (node === user || user.contains(node) || node.contains(user)) continue;
        if (!(user.compareDocumentPosition(node) & 4)) continue;
        if (!pending.beforeAnswers.has(nodeId(a, node))) return true;
      }
      return false;
    }
    function pendingUser(a) {
      const users = a.userMessages();
      if (!users.length) {
        diag("waiting_user", { reason: "no_users" });
        return null;
      }
      if (pending.userId) {
        const byId = users.find((node) => nodeId(a, node) === pending.userId);
        if (byId) return { node: byId, index: users.indexOf(byId) };
      }
      if (pending.userIndex >= 0 && users[pending.userIndex]) {
        const samePosition = users[pending.userIndex];
        if (!pending.beforeUsers.has(nodeId(a, samePosition)) &&
            userTextMatches(pending.userText, normalize(a.userText(samePosition)), a.name)) {
          return { node: samePosition, index: pending.userIndex };
        }
      }
      const latest = users.at(-1);
      if (!latest || pending.beforeUsers.has(nodeId(a, latest))) {
        diag("waiting_user", { reason: "still_before_user", userCount: users.length });
        return null;
      }
      const latestText = normalize(a.userText(latest));
      if (!userTextMatches(pending.text, latestText, a.name)) {
        if (a.name === "gemini" && !pending.inferred && !latestText && hasNewAnswerAfter(a, latest)) {
          diag("user_matched_empty_fallback", { reason: "empty_user_text_with_new_answer", expectedLen: pending.text.length, userCount: users.length });
          trace(`${a.name}_user_matched_fallback`, { attempt: pending.serial, reason: "empty_user_text_with_new_answer", expected_len: pending.text.length });
          return { node: latest, index: users.length - 1 };
        }
        diag("waiting_user", { reason: "text_mismatch", expectedLen: pending.text.length, actualLen: latestText.length });
        return null;
      }
      // Without a re-render ID, accept the newest turn.  An already matched
      // turn must still match its text so an unrelated later turn is ignored.
      if (pending.userId && !userTextMatches(pending.userText, latestText, a.name)) return null;
      return { node: latest, index: users.length - 1 };
    }
    function answerAfter(a, user) {
      // A later question must never donate its answer to an older pending send.
      if (a.userMessages().at(-1) !== user) return null;
      let answer = null;
      for (const node of a.candidates()) {
        if (node === user || user.contains(node) || node.contains(user)) continue;
        if (user.compareDocumentPosition(node) & 4) answer = node;
      }
      return answer;
    }
    function rememberAnswer(key) {
      seenAnswers.add(key);
      api.storage.local.get({ irodoriSeenTurnAnswers: [] }).then((stored) => {
        const previous = Array.isArray(stored.irodoriSeenTurnAnswers) ? stored.irodoriSeenTurnAnswers : [];
        return api.storage.local.set({
          irodoriSeenTurnAnswers: [key, ...previous.filter((value) => value !== key)].slice(0, 300)
        });
      }).catch(() => {});
    }
    function armFromUser(a, node, index) {
      const users = a.userMessages();
      const text = normalize(a.userText(node));
      resetPending();
      pending = {
        text,
        sentAt: Date.now(),
        started: Date.now(),
        conversation: a.conversationId() || route,
        beforeUsers: new Set(users.filter((item) => item !== node).map((item) => nodeId(a, item))),
        beforeAnswers: new Set(a.candidates().map((item) => nodeId(a, item))),
        userId: nodeId(a, node),
        userNode: node,
        userIndex: index,
        userText: text,
        signature: "",
        serial: ++serial,
        trigger: "new_user_turn",
        inferred: true
      };
      rememberUser(a, node, index);
      trace(`${siteName}_user_inferred`, { attempt: pending.serial, user_text_length: text.length, index });
    }
    function considerNewUserTurn() {
      if (!baselineReady || pending) return;
      const a = adapter();
      if (!a) return;
      // Gemini virtualizes/recreates historical user-query/model-response nodes
      // on scroll. A newly inserted node (even with a loading indicator) is not
      // evidence of a send. Only trusted composer Enter/click/submit arms it.
      // Keep ChatGPT's existing fallback unchanged.
      if (a.name === "gemini") return;
      const users = a.userMessages();
      if (!users.length) return;
      const unknown = [];
      users.forEach((node, index) => {
        const id = nodeId(a, node);
        const signature = userSignature(a, node, index);
        if (!knownUsers.has(id) && !knownUserPositions.has(signature)) unknown.push({ node, index, id, signature });
      });
      if (!unknown.length) return;
      if (unknown.length !== 1 || unknown[0].index !== users.length - 1) {
        for (const item of unknown) {
          knownUsers.add(item.id);
          knownUserPositions.add(item.signature);
        }
        trace(`${siteName}_history_batch_ignored`, {
          new_user_count: unknown.length, conversation_id: route
        });
        return;
      }
      const candidate = unknown[0];
      const recentDraft = draft && Date.now() - draft.at < 2 * 60 * 1000;
      if (!recentDraft && Date.now() - routeChangedAt < inferredGuardMs) {
        knownUsers.add(candidate.id);
        knownUserPositions.add(candidate.signature);
        return;
      }
      // A lazy history turn normally arrives with an already completed answer.
      // Do not infer a send merely because one old turn was appended late.
      const liveAnswer = a.candidates().some((node) => {
        if (!(candidate.node.compareDocumentPosition(node) & 4)) return false;
        return !a.text(node) || a.streaming(node);
      });
      if (!recentDraft && !liveAnswer) {
        markCurrentKnown(a);
        trace(`${siteName}_history_turn_ignored`, { conversation_id: route, index: candidate.index });
        return;
      }
      armFromUser(a, candidate.node, candidate.index);
      queueScan();
    }
    function hasGeminiStopButton(a, latest) {
      if (latest && typeof a.streamingReason === "function" && a.streamingReason(latest) === "stop_button") {
        return true;
      }
      const byAttr = [...doc.querySelectorAll(GEMINI_STOP_SELECTORS)].some((btn) =>
        Boolean(btn?.matches?.(GEMINI_STOP_SELECTORS)) &&
        !btn.disabled &&
        btn.getAttribute?.("aria-disabled") !== "true" &&
        visible(btn)
      );
      if (byAttr) return true;
      return [...doc.querySelectorAll("button")].some((btn) =>
        Boolean(btn?.querySelector?.('mat-icon[fonticon="stop"], [data-mat-icon-name="stop"], .stop-icon')) &&
        !btn.disabled &&
        btn.getAttribute?.("aria-disabled") !== "true" &&
        visible(btn)
      );
    }
    function considerGeminiLiveGeneration(a) {
      if (a.name !== "gemini" || !baselineReady || pending) return;
      if (!(lastTrustedInteractionAt > routeChangedAt && Date.now() - lastTrustedInteractionAt <= 20000)) return;
      const candidates = a.candidates();
      const latest = candidates.at(-1) || null;
      const latestId = latest ? nodeId(a, latest) : "";
      const isNewStreaming = Boolean(latest && !knownAnswers.has(latestId) && a.streaming(latest));
      const stopActive = hasGeminiStopButton(a, latest);
      if (!isNewStreaming && !stopActive) return;
      const users = a.userMessages();
      const lastUser = users.at(-1) || null;
      const userAfterLatest = Boolean(latest && lastUser && latest !== lastUser &&
        !latest.contains?.(lastUser) && !lastUser.contains?.(latest) &&
        (latest.compareDocumentPosition(lastUser) & 4));
      const prior = isNewStreaming ? candidates.slice(0, -1) : candidates;
      const allowSameNodeUpdate = !isNewStreaming && !userAfterLatest && Boolean(latest);
      resetPending();
      pending = {
        text: "",
        sentAt: Date.now(),
        started: Date.now(),
        conversation: a.conversationId() || route,
        beforeUsers: new Set(users.map((node) => nodeId(a, node))),
        beforeAnswers: new Set(prior.map((node) => nodeId(a, node))),
        beforeAnswerNodes: new WeakSet(prior),
        beforeLastAnswerText: latest ? a.text(latest) : "",
        userId: "",
        userNode: null,
        userIndex: -1,
        userText: "",
        answerId: "",
        sawStreaming: false,
        allowSameNodeUpdate,
        matchedSameNode: false,
        signature: "",
        serial: ++serial,
        trigger: "live_generation",
        inferred: true
      };
      diag("live_generation_armed", { isNewStreaming, stopActive, allowSameNodeUpdate, candidateCount: candidates.length });
      trace("gemini_live_generation_armed", {
        attempt: pending.serial,
        is_new_streaming: isNewStreaming,
        stop_active: stopActive,
        allow_same_node_update: allowSameNodeUpdate,
        candidate_count: candidates.length
      });
    }
    function pendingGeminiAnswer(a) {
      const candidates = a.candidates();
      if (!candidates.length) {
        diag("waiting_answer", { reason: "no_candidates", candidateCount: 0 });
        return null;
      }
      const latest = candidates.at(-1);
      const latestId = nodeId(a, latest);
      if (pending.answerId && latestId === pending.answerId) {
        return { node: latest, index: candidates.length - 1 };
      }
      const lastUser = a.userMessages().at(-1);
      if (lastUser && latest !== lastUser && !latest.contains?.(lastUser) && !lastUser.contains?.(latest) &&
          (latest.compareDocumentPosition(lastUser) & 4)) {
        diag("waiting_answer", { reason: "waiting_answer_after_latest_user", candidateCount: candidates.length });
        return null;
      }
      const isNew = !pending.beforeAnswers.has(latestId) &&
        !(pending.beforeAnswerNodes && pending.beforeAnswerNodes.has(latest)) &&
        !knownAnswers.has(latestId);
      if (pending.trigger === "regenerate") {
        const streamingNow = Boolean(a.streaming(latest));
        if (streamingNow) pending.sawStreaming = true;
        const currentText = a.text(latest);
        const changedText = Boolean(currentText && currentText !== pending.beforeLastAnswerText);
        if (!isNew && !streamingNow && !pending.sawStreaming && !changedText) {
          diag("waiting_answer", { reason: "waiting_regenerate_update", candidateCount: candidates.length });
          return null;
        }
        if (!isNew) pending.matchedSameNode = true;
      } else if (pending.trigger === "live_generation" && pending.allowSameNodeUpdate) {
        const currentText = a.text(latest);
        const changedText = Boolean(currentText && currentText !== pending.beforeLastAnswerText);
        if (!isNew && !changedText) {
          diag("waiting_answer", { reason: "still_before_answer", candidateCount: candidates.length });
          return null;
        }
        if (!isNew) pending.matchedSameNode = true;
      } else if (!isNew) {
        diag("waiting_answer", { reason: "still_before_answer", candidateCount: candidates.length });
        return null;
      }
      if (!pending.answerId) {
        pending.answerId = latestId;
        diag("answer_locked", { candidateIndex: candidates.length - 1 });
        trace(`${a.name}_answer_locked`, { attempt: pending.serial, candidate_count: candidates.length });
      }
      return { node: latest, index: candidates.length - 1 };
    }
    function resolvePendingAnswer(a) {
      if (a.name === "gemini") {
        const answerInfo = pendingGeminiAnswer(a);
        return answerInfo ? { answer: answerInfo.node, turnIndex: answerInfo.index } : null;
      }
      const user = pendingUser(a);
      if (!user) return null;
      if (!pending.userId) {
        pending.userId = nodeId(a, user.node);
        pending.userIndex = user.index;
        pending.userText = normalize(a.userText(user.node));
        pending.userNode = user.node;
        diag("user_matched", { userIndex: user.index });
        trace(`${siteName}_user_matched`, { attempt: pending.serial });
      }
      const answer = answerAfter(a, user.node);
      if (!answer) {
        diag("waiting_answer", { reason: "no_answer_after_user", candidateCount: a.candidates().length });
        return null;
      }
      return { answer, turnIndex: user.index };
    }
    function scan() {
      context();
      const a = adapter();
      if (stopped || !a || !enabled()) return;
      considerGeminiLiveGeneration(a);
      if (!pending && a.name === "gemini" && baselineReady) {
        a.candidates().forEach((node) => {
          if (!a.streaming(node)) knownAnswers.add(nodeId(a, node));
        });
      }
      if (pending) {
        if (Date.now() - pending.started > 5 * 60 * 1000) {
          const prevDiag = lastDiag;
          diag("timeout", { matchedUser: Boolean(pending.userId || pending.answerId), last_phase: prevDiag?.phase || "", last_reason: prevDiag?.reason || "" });
          trace(`${siteName}_detection_timeout`, { attempt: pending.serial, matchedUser: Boolean(pending.userId || pending.answerId), last_phase: prevDiag?.phase || "", last_reason: prevDiag?.reason || "" });
          resetPending();
          markCurrentKnown(a);
          return;
        }
        if (pending.finalizing) return;
        const resolved = resolvePendingAnswer(a);
        if (!resolved) {
          if (timer) {
            win.clearTimeout(timer);
            timer = 0;
          }
          pending.signature = "";
          return;
        }
        const { answer, turnIndex } = resolved;
        const text = a.text(answer);
        const streamReason = typeof a.streamingReason === "function"
          ? a.streamingReason(answer)
          : (a.streaming(answer) ? "streaming" : "");
        if (!text || streamReason) {
          diag("waiting_stream", { reason: streamReason || "empty_text", textLength: text.length });
          if (timer) {
            win.clearTimeout(timer);
            timer = 0;
          }
          pending.signature = "";
          return;
        }
        const signature = `${answerIdentity(a, answer, turnIndex)}|${text}`;
        if (timer && pending.signature === signature) return;
        win.clearTimeout(timer);
        pending.signature = signature;
        const token = pending.serial;
        timer = win.setTimeout(() => finalize(token, signature), settleMs);
        return;
      }
      considerNewUserTurn();
    }
    async function finalize(token, expectedSignature) {
      timer = 0;
      context();
      if (stopped || !enabled() || !pending || pending.serial !== token) return;
      pending.finalizing = true;
      const retry = () => {
        if (pending && pending.serial === token) {
          pending.finalizing = false;
          pending.signature = "";
        }
        queueScan();
      };
      const a = adapter();
      if (!a) return retry();
      const first = resolvePendingAnswer(a);
      if (!first) return retry();
      const { answer, turnIndex } = first;
      const text = a.text(answer);
      const signature = `${answerIdentity(a, answer, turnIndex)}|${text}`;
      if (!text || a.streaming(answer) || signature !== expectedSignature) return retry();
      try {
        const textHash = await hash(text);
        context();
        if (stopped || !enabled() || !pending || pending.serial !== token) return;
        const refreshed = adapter();
        if (!refreshed) return retry();
        const second = resolvePendingAnswer(refreshed);
        if (!second) return retry();
        const { answer: refreshedAnswer, turnIndex: refreshedTurnIndex } = second;
        const refreshedText = refreshed.text(refreshedAnswer);
        const refreshedSignature = `${answerIdentity(refreshed, refreshedAnswer, refreshedTurnIndex)}|${refreshedText}`;
        if (refreshedText !== text || refreshedSignature !== expectedSignature || refreshed.streaming(refreshedAnswer)) return retry();
        const conversation = pending.conversation || refreshed.conversationId() || route;
        const messageId = answerIdentity(refreshed, refreshedAnswer, refreshedTurnIndex);
        const answerKey = (pending.trigger === "regenerate" || pending.matchedSameNode)
          ? `${siteName}|${conversation}|${messageId}|regen|${textHash.slice(0, 12)}`
          : `${siteName}|${conversation}|${messageId}`;
        if (seenAnswers.has(answerKey)) {
          trace(`${siteName}_duplicate_skip`, { attempt: token, answer_key: answerKey });
          resetPending();
          markCurrentKnown(refreshed);
          return;
        }
        trace(`${siteName}_answer_detected`, { attempt: token, conversation_id: conversation, message_id: messageId });
        diag("enqueue_sent", { conversation_id: conversation, message_id: messageId, textLength: text.length });
        const answerPayload = { conversationId: conversation, messageId, textHash };
        const result = await request("enqueue", { text, source: siteName, answer: answerPayload });
        rememberAnswer(answerKey);
        knownAnswers.add(nodeId(refreshed, refreshedAnswer));
        // Engine startup can delay enqueue. Do not erase a newer user turn
        // submitted while this answer was waiting for the background reply.
        if (pending && pending.serial === token) {
          pending = null;
          draft = null;
          lastTrustedInteractionAt = 0;
          markCurrentKnown(refreshed);
        }
        diag("enqueue_result", { queued: Boolean(result?.queued), ignored: Boolean(result?.ignored), duplicate: Boolean(result?.duplicate) });
        trace(`${siteName}_enqueue_result`, {
          attempt: token, queued: Boolean(result?.queued), ignored: Boolean(result?.ignored), duplicate: Boolean(result?.duplicate)
        });
        if (result?.queued) toast(`${siteName === "gemini" ? "Gemini" : "ChatGPT"}の最新回答を読み上げます。`);
      } catch (error) {
        retry();
        trace(`${siteName}_enqueue_error`, { attempt: token, error: String(error?.message || error) });
        toast(error.message || "Irodori読み上げに失敗しました。", true);
      }
    }
    function queueScan() {
      if (!stopped && !scanTimer) scanTimer = win.setTimeout(() => { scanTimer = 0; scan(); }, scanMs);
    }
    function changed(changes, area) {
      if (area !== "local") return;
      if (changes.timingDebug) settings.timingDebug = Boolean(changes.timingDebug.newValue);
      if (changes.readCodeBlocks) settings.readCodeBlocks = Boolean(changes.readCodeBlocks.newValue);
      let reset = false;
      const activeKey = adapter()?.enabledKey;
      for (const key of ["chatgptEnabled", "geminiEnabled"]) {
        if (!changes[key]) continue;
        const nextVal = Boolean(changes[key].newValue);
        if (nextVal !== settings[key]) {
          settings[key] = nextVal;
          if (key === activeKey) reset = true;
        }
      }
      if (reset) {
        resetPending();
        draft = null;
        beginBaseline();
      }
      queueScan();
    }
    doc.addEventListener("input", input, true);
    doc.addEventListener("pointerdown", pointerdown, true);
    doc.addEventListener("click", clicked, true);
    doc.addEventListener("keydown", keydown, true);
    doc.addEventListener("submit", submit, true);
    win.addEventListener("popstate", queueScan);
    api.storage.onChanged.addListener(changed);
    api.storage.local.get({
      chatgptEnabled: false, geminiEnabled: false, readCodeBlocks: false, timingDebug: false, irodoriSeenTurnAnswers: []
    }).then((value) => {
      if (stopped) return;
      settings = { ...settings, ...value };
      for (const key of Array.isArray(value.irodoriSeenTurnAnswers) ? value.irodoriSeenTurnAnswers : []) seenAnswers.add(key);
      const a = adapter();
      siteName = a?.name || "";
      route = a?.conversationId() || "";
      chatPath = win.location.pathname;
      beginBaseline();
      observer = new win.MutationObserver(queueScan);
      observer.observe(doc.documentElement, {
        childList: true, subtree: true, characterData: true, attributes: true,
        attributeFilter: ["id", "data-message-id", "data-turn-id", "data-response-id", "data-message-role",
          "data-message-author-role", "data-conversation-role", "data-message-streaming", "data-message-complete",
          "data-talvt-turn-state", "data-is-streaming", "data-conversation-id", "aria-busy", "aria-hidden",
          "aria-label", "hidden", "disabled", "class", "style"]
      });
      interval = win.setInterval(queueScan, 1500);
      queueScan();
    }).catch((error) => toast(error.message, true));
    return { stop() {
      stopped = true;
      resetPending();
      win.clearTimeout(scanTimer); win.clearTimeout(baselineTimer); win.clearInterval(interval);
      observer?.disconnect();
      doc.removeEventListener("input", input, true);
      doc.removeEventListener("pointerdown", pointerdown, true);
      doc.removeEventListener("click", clicked, true);
      doc.removeEventListener("keydown", keydown, true);
      doc.removeEventListener("submit", submit, true);
      win.removeEventListener("popstate", queueScan);
      api.storage.onChanged.removeListener(changed);
    } };
  }
  return { start };
})();
