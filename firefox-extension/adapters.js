"use strict";
globalThis.IvrAdapters = (() => {
  const CHAT_BODY = '[data-assistant-markdown-root], [data-chatgpt-selection-message-id], [data-markdown-text-style="assistant-message"], .markdown, [class*="prose"]';
  const MODERN_UNIT = '[data-chatgpt-search-unit-key], [data-content-search-unit-key], [data-talvt-turn-id], [data-talvt-turn-state], article[data-testid^="conversation-turn-"]';
  const GEMINI_USER = 'user-query, [data-test-id="user-query"], [data-test-id="user-query-content"], .user-query-container, .user-query-text, .query-text';
  const GEMINI_USER_CONTENT = '.query-text, .query-content, .user-query-text, [data-test-id="user-query-content"], .user-query-bubble-with-background, message-content';
  const GEMINI_THOUGHT = 'model-thoughts, .thoughts-container, [data-test-id*="thought"], [data-testid*="thought"], [data-test-id*="reasoning"]';
  const GEMINI_USER_NOISE = 'user-query-file-carousel, [data-test-id*="file-preview"], [data-test-id*="attachment"], .file-preview-container, button, .cdk-visually-hidden, .sr-only';
  const GEMINI_USER_FALLBACK_NOISE = 'nav, script, style, mat-icon, svg, [hidden], user-query-file-carousel, [data-test-id*="file-preview"], [data-test-id*="attachment"], .file-preview-container, .cdk-visually-hidden, .sr-only, .visually-hidden';
  const GEMINI_USER_PREFIX = /^(?:あなたのプロンプト|you said)\s*[:：]?\s*/iu;
  function cleanBody(node, readCodeBlocks = false, extraExcluded = "") {
    if (!node) return "";
    const clone = node.cloneNode(true);
    clone.querySelectorAll('button, nav, script, style, [hidden], [aria-hidden="true"], .sr-only, .visually-hidden, .cdk-visually-hidden, [data-testid*="thought"], [data-testid*="reasoning"], [data-message-attribution], [data-assistant-placeholder-slot], [data-streaming-placeholder-dot], [role="status"], model-thoughts, .thoughts-container').forEach((element) => element.remove());
    if (extraExcluded) clone.querySelectorAll(extraExcluded).forEach((element) => element.remove());
    // Preserve block boundaries without attaching clones to (and mutating) the site.
    clone.querySelectorAll("br").forEach((element) => element.replaceWith("\n"));
    clone.querySelectorAll("pre").forEach((element) => {
      element.replaceWith(readCodeBlocks ? `\n${element.textContent}\n` : "\n");
    });
    clone.querySelectorAll("p, div, li, h1, h2, h3, h4, blockquote, tr").forEach((element) => element.append("\n"));
    return (clone.textContent || "").replace(/[ \t]+/g, " ").replace(/\n[ \t]+/g, "\n").replace(/\n{3,}/g, "\n\n").trim();
  }
  function cleanUserFallbackText(node) {
    if (!node) return "";
    if (typeof node.cloneNode === "function") {
      const clone = node.cloneNode(true);
      clone.querySelectorAll(GEMINI_USER_FALLBACK_NOISE).forEach((element) => element.remove());
      clone.querySelectorAll("br").forEach((element) => element.replaceWith("\n"));
      clone.querySelectorAll("p, div, li, h1, h2, h3, h4, blockquote, tr").forEach((element) => element.append("\n"));
      const extracted = (clone.textContent || "")
        .replace(/[ \t]+/g, " ")
        .replace(/\n[ \t]+/g, "\n")
        .replace(/\n{3,}/g, "\n\n")
        .trim()
        .replace(GEMINI_USER_PREFIX, "")
        .trim();
      if (extracted) return extracted;
    }
    const raw = String(node.innerText || node.textContent || "").replace(/\s+/gu, " ").trim();
    return raw.replace(GEMINI_USER_PREFIX, "").trim() || raw;
  }
  function geminiUserText(node) {
    if (!node) return "";
    const body = (typeof node.matches === "function" && node.matches(GEMINI_USER))
      ? node
      : (node.querySelector?.(GEMINI_USER) || node);
    const allSubNodes = typeof body.querySelectorAll === "function"
      ? [...body.querySelectorAll(GEMINI_USER_CONTENT)]
      : [];
    if (allSubNodes.length) {
      const topDown = documentOrder(allSubNodes)
        .map((el) => cleanBody(el, true, GEMINI_USER_NOISE))
        .filter(Boolean)
        .join("\n");
      if (topDown) return topDown;
      const individual = allSubNodes
        .map((el) => cleanBody(el, true, GEMINI_USER_NOISE))
        .filter(Boolean)
        .join("\n");
      if (individual) return individual;
    }
    const bodyText = cleanBody(body, true, GEMINI_USER_NOISE);
    if (bodyText) return bodyText;
    if (body !== node) {
      const nodeText = cleanBody(node, true, GEMINI_USER_NOISE);
      if (nodeText) return nodeText;
    }
    for (const candidate of [...allSubNodes, body, ...(body !== node ? [node] : [])]) {
      const fallback = cleanUserFallbackText(candidate);
      if (fallback) return fallback;
    }
    return "";
  }
  function elementStyle(node) {
    if (!node || node.nodeType !== 1) return null;
    const view = node.ownerDocument?.defaultView || (typeof getComputedStyle === "function" ? globalThis : null);
    if (!view || typeof view.getComputedStyle !== "function") return null;
    try {
      return view.getComputedStyle(node);
    } catch {
      return null;
    }
  }
  function hasBox(node) {
    const rects = typeof node.getClientRects === "function" ? node.getClientRects() : null;
    if (rects && rects.length === 0) return false;
    if (typeof node.getBoundingClientRect === "function") {
      const rect = node.getBoundingClientRect();
      if (rect && rect.width === 0 && rect.height === 0) return false;
    }
    return true;
  }
  function visible(node, depth = 0) {
    if (!node || !node.isConnected) return false;
    if (node.closest?.('[hidden], [aria-hidden="true"]')) return false;
    const style = elementStyle(node);
    if (style && (style.display === "none" || style.visibility === "hidden" || style.opacity === "0")) return false;
    if (style && style.display === "contents") return true;
    if (hasBox(node)) return true;
    if (depth < 2 && node.children && node.children.length > 0) {
      for (const child of node.children) {
        if (visible(child, depth + 1)) return true;
      }
    }
    return false;
  }
  function documentOrder(nodes) {
    return [...nodes].filter(Boolean)
      .filter((node) => ![...nodes].some((other) => other !== node && other && other.contains(node)))
      .sort((a, b) => a.compareDocumentPosition(b) & 4 ? -1 : 1);
  }
  function chatRoot(node, role) {
    if (node.getAttribute("data-message-role") === role) return node;
    const root = node.closest(MODERN_UNIT) || node.closest("article");
    const opposite = role === "user" ? "assistant" : "user";
    // data-talvt-turn-state now wraps BOTH sides of a turn. In particular the
    // user heading is a sibling of its search unit, not a child of that unit.
    // Returning the common turn makes user.contains(answer) true and can even
    // assign the assistant's message ID to the user.
    const otherRole = `[data-message-role="${opposite}"], [data-message-author-role="${opposite}"], [data-conversation-role="${opposite}"]`;
    const sibling = node.nextElementSibling;
    if (sibling?.matches('[data-chatgpt-search-unit-key], [data-content-search-unit-key]') &&
        !sibling.matches(otherRole) && !sibling.querySelector(otherRole)) return sibling;
    if (root && !root.matches(otherRole) && !root.querySelector(otherRole)) return root;
    return node.parentElement || node;
  }
  function chatCandidates(doc) {
    const roots = new Set();
    // The current transcript UI marks both roles directly on the message item.
    for (const node of doc.querySelectorAll('[data-message-role="assistant"]')) roots.add(node);
    for (const role of doc.querySelectorAll('[data-message-author-role="assistant"], [data-conversation-role="assistant"]')) {
      const root = chatRoot(role, "assistant");
      if (root && !root.matches('[data-message-role="user"], [data-message-author-role="user"], [data-conversation-role="user"]') &&
          !root.querySelector('[data-message-role="user"], [data-message-author-role="user"], [data-conversation-role="user"]')) roots.add(root);
    }
    // New renderers can omit the role attribute on the content itself. Only an
    // explicit assistant-body attribute is safe; never guess from .markdown alone.
    for (const body of doc.querySelectorAll('[data-markdown-text-style="assistant-message"], [data-chatgpt-selection-message-id]')) {
      const root = body.closest(MODERN_UNIT) || body.closest('[data-message-author-role="assistant"]') || body;
      if (root.matches('[data-message-role="user"], [data-message-author-role="user"], [data-conversation-role="user"]') ||
          root.querySelector('[data-message-role="user"], [data-message-author-role="user"], [data-conversation-role="user"]')) continue;
      roots.add(root);
    }
    return documentOrder([...roots].filter(visible));
  }
  function chatUsers(doc) {
    const roots = new Set();
    for (const node of doc.querySelectorAll('[data-message-role="user"]')) roots.add(node);
    for (const role of doc.querySelectorAll('[data-message-author-role="user"], [data-conversation-role="user"]')) {
      const root = chatRoot(role, "user");
      if (root && !root.matches('[data-message-role="assistant"], [data-message-author-role="assistant"], [data-conversation-role="assistant"]')) roots.add(root);
    }
    for (const body of doc.querySelectorAll('[data-user-message-copy], [data-markdown-text-style="user-message"]')) {
      const root = body.closest('[data-message-role="user"]') || chatRoot(body, "user");
      if (!root.matches("[data-message-role='assistant']")) roots.add(root);
    }
    return documentOrder([...roots].filter(visible));
  }
  function geminiUserMessages(doc) {
    const roots = new Set();
    for (const node of doc.querySelectorAll(GEMINI_USER)) {
      if (node.closest("model-response")) continue;
      const root = node.matches("user-query, [data-test-id='user-query'], .user-query-container")
        ? node
        : (node.closest("user-query, [data-test-id='user-query'], .user-query-container") || node);
      roots.add(root);
    }
    return documentOrder([...roots].filter(visible));
  }
  function geminiCandidates(doc) {
    const roots = [...doc.querySelectorAll('model-response, [data-test-id="model-response"]')];
    let list = roots;
    if (!list.length) {
      list = [...doc.querySelectorAll(".model-response-text, .response-container .markdown-main-panel")]
        .filter((node) => !node.closest?.(GEMINI_THOUGHT) && !node.closest?.(GEMINI_USER));
    }
    if (!list.length) {
      list = [...doc.querySelectorAll('response-container, [data-response-id]')]
        .filter((node) => !node.closest?.(GEMINI_USER) && !node.closest?.(GEMINI_THOUGHT) && !node.querySelector?.(GEMINI_USER));
    }
    return documentOrder(list.filter(visible));
  }
  function conversationId(loc, doc) {
    // The route changes as soon as a new chat is submitted. Prefer it over an
    // older transcript marker that can remain in the DOM during the transition.
    const routeId = loc.pathname.match(/\/(?:c|uc|app)\/([^/?#]+)/)?.[1]
      || loc.pathname.match(/\/gem\/[^/?#]+\/([^/?#]+)/)?.[1] || "";
    if (routeId) return routeId;
    return [...doc.querySelectorAll("[data-conversation-id]")]
      .map((node) => node.getAttribute("data-conversation-id") || "")
      .filter(Boolean).at(-1) || "";
  }
  function forPage(loc = location, doc = document, options = {}) {
    if (["muse.ai", "www.muse.ai"].includes(loc.hostname)) {
      const route = () => {
        const routes = [...doc.querySelectorAll('[data-hatch-chat-content] [data-hatch-route-key]')]
          .filter((node) => !node.closest('[hidden], [aria-hidden="true"], [data-hatch-hidden="true"]'));
        return routes.findLast((node) => node.getClientRects().length) || routes.at(-1) || doc.querySelector('[data-hatch-chat-content]');
      };
      return {
        name: "muse", enabledKey: "museEnabled",
        candidates() { return [...(route()?.querySelectorAll('[data-message-item][data-message-role="assistant"]') || [])]; },
        userMessages() { return [...(route()?.querySelectorAll('[data-message-item][data-message-role="user"]') || [])]; },
        messageId(node) { return node.getAttribute("data-message-id") || ""; },
        conversationId() { return route()?.getAttribute("data-hatch-route-key") || `${loc.pathname}${loc.search || ""}`; },
        userText(node) { return cleanBody(node.querySelector('.hatch-chat-groupable-bubble') || node, true, '[data-copy-exclude], .hidden'); },
        text(node) {
          const body = node.querySelector('[data-hatch-assistant-message-body]');
          if (!body) return "";
          const roots = [...body.querySelectorAll('[data-hatch-plain-text], [data-hatch-markdown-streaming]')];
          return roots.filter((item) => !roots.some((other) => other !== item && other.contains(item)))
            .map((item) => cleanBody(item, options.readCodeBlocks, '[data-copy-exclude], .hidden')).filter(Boolean).join("\n");
        },
        streaming(node) {
          return node.matches('[aria-busy="true"]') || Boolean(node.querySelector('[aria-busy="true"], [data-hatch-markdown-streaming="true"]'));
        }
      };
    }
    if (["chatgpt.com", "chat.openai.com"].includes(loc.hostname)) {
      let candidates = [];
      return {
        name: "chatgpt", enabledKey: "chatgptEnabled",
        candidates() { candidates = chatCandidates(doc); return candidates; },
        userMessages() { return chatUsers(doc); },
        userText(node) {
          const role = node.matches('[data-message-author-role="user"]') ? node : node.querySelector('[data-message-author-role="user"]');
          const bubble = '[data-user-message-copy], [data-markdown-text-style="user-message"], .whitespace-pre-wrap';
          const owner = role || node;
          const body = (owner.matches(bubble) ? owner : owner.querySelector(bubble)) ||
            owner.querySelector('[data-chatgpt-selection-message-id]') || owner;
          return cleanBody(body, true);
        },
        text(node) {
          const role = node.matches('[data-message-author-role="assistant"]') ? node : node.querySelector('[data-message-author-role="assistant"]');
          const owner = role || node;
          const explicit = '[data-assistant-markdown-root], [data-markdown-text-style="assistant-message"], [data-chatgpt-selection-message-id]';
          const fallback = [...owner.querySelectorAll('.markdown, [class*="prose"]')].find((element) => !element.closest('[data-testid*="thought"], [data-testid*="reasoning"]'));
          const body = node.matches(CHAT_BODY) ? node : (owner.querySelector(explicit) || fallback || owner);
          return cleanBody(body, options.readCodeBlocks);
        },
        messageId(node) {
          const inner = node.querySelector('[data-message-id], [data-chatgpt-selection-message-id], [data-chatgpt-search-message-ids]');
          return node.getAttribute("data-message-id") || node.getAttribute("data-chatgpt-selection-message-id") ||
            inner?.getAttribute("data-message-id") || inner?.getAttribute("data-chatgpt-selection-message-id") ||
            (node.getAttribute("data-chatgpt-search-message-ids") || inner?.getAttribute("data-chatgpt-search-message-ids"))?.trim().split(/\s+/)[0] ||
            node.getAttribute("data-turn-id") || node.getAttribute("data-talvt-turn-id") ||
            node.getAttribute("data-chatgpt-search-unit-key") || node.getAttribute("data-content-search-unit-key") ||
            node.id || node.getAttribute("data-testid") || "";
        },
        conversationId() { return conversationId(loc, doc); },
        streaming(node) {
          const role = node.matches('[data-message-role="assistant"]') ? node : node.querySelector('[data-message-role="assistant"]');
          if (role) {
            if (role.hasAttribute("data-message-streaming")) return true;
            if (role.id.startsWith("pending-")) return true;
            if (role.hasAttribute("data-message-complete")) return false;
          }
          if (node.matches('[aria-busy="true"], [data-is-streaming="true"]') ||
              node.querySelector('[aria-busy="true"], [data-is-streaming="true"], .result-streaming')) return true;
          const state = node.closest('[data-talvt-turn-state]')?.getAttribute("data-talvt-turn-state");
          if (state && !["complete", "completed", "done", "idle"].includes(state)) return true;
          const stop = doc.querySelector('[data-testid="stop-button"], [data-testid="stop-generating-button"], button[aria-label*="Stop generating" i], button[aria-label*="Stop streaming" i], button[aria-label*="生成を停止"], button[aria-label*="応答を停止"]');
          return Boolean(stop && candidates.at(-1) === node);
        }
      };
    }
    if (loc.hostname === "gemini.google.com") {
      let candidates = [];
      return {
        name: "gemini", enabledKey: "geminiEnabled",
        candidates() { candidates = geminiCandidates(doc); return candidates; },
        userMessages() { return geminiUserMessages(doc); },
        userText(node) {
          return geminiUserText(node);
        },
        text(node) {
          const panels = [...node.querySelectorAll("message-content, .markdown-main-panel, .model-response-text, .response-content, .markdown")]
            .filter((el) => !el.closest?.(GEMINI_THOUGHT));
          const targets = panels.length ? documentOrder(panels) : [node];
          return targets
            .map((target) => cleanBody(target, options.readCodeBlocks, GEMINI_THOUGHT))
            .filter(Boolean)
            .join("\n");
        },
        messageId(node) {
          const inner = node.querySelector('[data-message-id], [data-turn-id], [data-response-id]');
          // Gemini's live DOM puts the stable turn ID on the shared container,
          // not on user-query/model-response. Prefix each role so the two sides
          // cannot share an ID, and rerender/virtualization cannot change it.
          const turn = node.closest('.conversation-container[id]')?.id;
          const turnId = turn && /^[a-z0-9_-]{8,}$/i.test(turn) && !/^(chat-history|conversation-container)$/i.test(turn)
            ? `gemini-${node.matches(GEMINI_USER) ? "user" : "answer"}-${turn}` : "";
          return node.getAttribute("data-message-id") || node.getAttribute("data-turn-id") ||
            node.getAttribute("data-response-id") || node.id || turnId || inner?.getAttribute("data-message-id") ||
            inner?.getAttribute("data-turn-id") || inner?.getAttribute("data-response-id") || "";
        },
        conversationId() { return conversationId(loc, doc); },
        streamingReason(node) {
          if (node.matches('[aria-busy="true"], [data-is-streaming="true"]')) return "node_busy_attr";
          const busyDescendant = [...node.querySelectorAll('mat-progress-spinner, .loading, .response-loading, [aria-busy="true"], [data-is-streaming="true"]')]
            .find((el) => !el.closest?.(GEMINI_THOUGHT) && visible(el));
          if (busyDescendant) return "descendant_busy";
          const list = candidates.length ? candidates : geminiCandidates(doc);
          if (list.at(-1) !== node) return "";
          const stop = [...doc.querySelectorAll(
            'button[aria-label*="Stop response" i], button[aria-label*="Stop generating" i], button[aria-label*="Stop streaming" i], button[aria-label*="回答を停止"], button[aria-label*="応答を停止"], button[aria-label*="生成を停止"], button[aria-label*="生成を中止"], button[aria-label*="回答の生成を停止"], button.stop, [data-test-id="stop-button"], [data-testid="stop-button"]'
          ), ...[...doc.querySelectorAll("button")].filter((btn) => Boolean(btn.querySelector?.('mat-icon[fonticon="stop"], [data-mat-icon-name="stop"], .stop-icon')))]
            .find((btn) => !btn.disabled && btn.getAttribute("aria-disabled") !== "true" && visible(btn));
          return stop ? "stop_button" : "";
        },
        streaming(node) {
          return Boolean(this.streamingReason(node));
        }
      };
    }
    return null;
  }
  return { forPage, cleanBody, chatCandidates, conversationId };
})();
