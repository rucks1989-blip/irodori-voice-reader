"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

function splitSelectors(selectorList) {
  const out = [];
  let cur = "", depth = 0, quote = "";
  for (const ch of String(selectorList || "")) {
    if (quote) {
      cur += ch;
      if (ch === quote) quote = "";
    } else if (ch === "'" || ch === '"') {
      cur += ch;
      quote = ch;
    } else if (ch === "[") {
      depth++;
      cur += ch;
    } else if (ch === "]") {
      depth = Math.max(0, depth - 1);
      cur += ch;
    } else if (ch === "," && depth === 0) {
      if (cur.trim()) out.push(cur.trim());
      cur = "";
    } else {
      cur += ch;
    }
  }
  if (cur.trim()) out.push(cur.trim());
  return out;
}

function matchSimple(el, sel) {
  if (!el || el.nodeType !== 1) return false;
  let rest = sel.trim();
  if (!rest) return false;
  const tagMatch = rest.match(/^[a-zA-Z0-9_-]+/);
  if (tagMatch) {
    if (el.tagName.toLowerCase() !== tagMatch[0].toLowerCase()) return false;
    rest = rest.slice(tagMatch[0].length);
  }
  while (rest) {
    if (rest[0] === ".") {
      const m = rest.slice(1).match(/^[a-zA-Z0-9_-]+/);
      if (!m || !el.classList.includes(m[0])) return false;
      rest = rest.slice(1 + m[0].length);
    } else if (rest[0] === "#") {
      const m = rest.slice(1).match(/^[a-zA-Z0-9_-]+/);
      if (!m || el.id !== m[0]) return false;
      rest = rest.slice(1 + m[0].length);
    } else if (rest[0] === "[") {
      const end = rest.indexOf("]");
      if (end < 0) return false;
      const body = rest.slice(1, end).trim();
      rest = rest.slice(end + 1);
      const eqIdx = body.indexOf("=");
      if (eqIdx < 0) {
        if (!el.hasAttribute(body)) return false;
      } else {
        const op = body[eqIdx - 1] === "*" ? "*=" : (body[eqIdx - 1] === "^" ? "^=" : "=");
        const attr = body.slice(0, op === "=" ? eqIdx : eqIdx - 1).trim();
        let val = body.slice(eqIdx + 1).trim();
        let ci = false;
        if (/\s+i$/i.test(val)) { ci = true; val = val.replace(/\s+i$/i, "").trim(); }
        val = val.replace(/^['"]|['"]$/g, "");
        const actual = el.getAttribute(attr);
        if (actual === null) return false;
        const a = ci ? actual.toLowerCase() : actual;
        const b = ci ? val.toLowerCase() : val;
        if (op === "=" && a !== b) return false;
        if (op === "*=" && !a.includes(b)) return false;
        if (op === "^=" && !a.startsWith(b)) return false;
      }
    } else {
      return false;
    }
  }
  return true;
}

function matchSingleSelector(el, selector) {
  const parts = selector.trim().split(/\s+/);
  if (!matchSimple(el, parts.at(-1))) return false;
  let cursor = el.parentElement;
  for (let i = parts.length - 2; i >= 0; i--) {
    while (cursor && !matchSimple(cursor, parts[i])) cursor = cursor.parentElement;
    if (!cursor) return false;
    cursor = cursor.parentElement;
  }
  return true;
}

function makeDoc(styleOverrides = {}) {
  class MockElement {
    constructor(tag, { attrs = {}, text = "", style = {}, rect = { width: 100, height: 20 }, rects = null, crossRealm = false, innerText = null } = {}) {
      this.nodeType = 1;
      this.tagName = tag.toUpperCase();
      this.attrs = { ...attrs };
      this.id = this.attrs.id || "";
      this.className = this.attrs.class || "";
      this.classList = this.className.split(/\s+/).filter(Boolean);
      this.children = [];
      this.childNodes = [];
      this.parentElement = null;
      this.isConnected = true;
      this._style = { display: "block", visibility: "visible", opacity: "1", ...style };
      this._rect = rect;
      this._rects = rects;
      this._crossRealm = crossRealm;
      this._innerTextOverride = innerText;
      this.disabled = Boolean(this.attrs.disabled);
      this.ownerDocument = doc;
      if (text) this.childNodes.push({ nodeType: 3, textContent: text });
    }
    appendChild(child) {
      if (typeof child === "string") {
        this.childNodes.push({ nodeType: 3, textContent: child });
        return child;
      }
      child.parentElement = this;
      child.ownerDocument = this.ownerDocument;
      this.children.push(child);
      this.childNodes.push(child);
      return child;
    }
    append(...items) {
      for (const item of items) this.appendChild(item);
    }
    remove() {
      if (!this.parentElement) return;
      this.parentElement.children = this.parentElement.children.filter((c) => c !== this);
      this.parentElement.childNodes = this.parentElement.childNodes.filter((c) => c !== this);
      this.parentElement = null;
      this.isConnected = false;
    }
    replaceWith(node) {
      if (!this.parentElement) return;
      const parent = this.parentElement;
      const replacement = typeof node === "string" ? { nodeType: 3, textContent: node } : node;
      const idx = parent.childNodes.indexOf(this);
      if (idx >= 0) parent.childNodes.splice(idx, 1, replacement);
      parent.children = parent.children.filter((c) => c !== this);
      this.parentElement = null;
    }
    cloneNode(deep = false) {
      const copy = new MockElement(this.tagName, {
        attrs: { ...this.attrs },
        style: { ...this._style },
        rect: this._rect,
        rects: this._rects,
        crossRealm: this._crossRealm,
        innerText: this._innerTextOverride
      });
      if (deep) {
        for (const ch of this.childNodes) {
          if (ch.nodeType === 3) copy.childNodes.push({ nodeType: 3, textContent: ch.textContent });
          else copy.appendChild(ch.cloneNode(true));
        }
      }
      return copy;
    }
    get textContent() {
      return this.childNodes.map((c) => c.textContent || "").join("");
    }
    get innerText() {
      return this._innerTextOverride !== null ? this._innerTextOverride : this.textContent;
    }
    getAttribute(k) {
      if (k === "id") return this.id || null;
      if (k === "class") return this.className || null;
      return Object.prototype.hasOwnProperty.call(this.attrs, k) ? String(this.attrs[k]) : null;
    }
    hasAttribute(k) {
      return this.getAttribute(k) !== null;
    }
    matches(selList) {
      return splitSelectors(selList).some((s) => matchSingleSelector(this, s));
    }
    closest(selList) {
      let cur = this;
      while (cur) {
        if (cur.matches(selList)) return cur;
        cur = cur.parentElement;
      }
      return null;
    }
    querySelectorAll(selList) {
      const results = [];
      const walk = (node) => {
        for (const child of node.children) {
          if (child.matches(selList)) results.push(child);
          walk(child);
        }
      };
      walk(this);
      return results;
    }
    querySelector(selList) {
      return this.querySelectorAll(selList)[0] || null;
    }
    contains(other) {
      let cur = other;
      while (cur) {
        if (cur === this) return true;
        cur = cur.parentElement;
      }
      return false;
    }
    compareDocumentPosition(other) {
      const all = doc._allElements();
      const ia = all.indexOf(this);
      const ib = all.indexOf(other);
      return ia >= 0 && ib >= 0 && ia < ib ? 4 : 2;
    }
    getClientRects() {
      if (this._rects !== null) return this._rects;
      if (this._rect && (this._rect.width === 0 && this._rect.height === 0)) return [{ width: 0, height: 0 }];
      return [this._rect];
    }
    getBoundingClientRect() {
      return this._rect;
    }
  }
  const doc = {
    body: null,
    defaultView: {
      getComputedStyle: (el) => ({ ...el._style, ...(styleOverrides[el.id] || {}) })
    },
    _allElements() {
      const out = [];
      const walk = (n) => {
        out.push(n);
        for (const c of n.children) walk(c);
      };
      if (doc.body) walk(doc.body);
      return out;
    },
    querySelectorAll(selList) {
      return doc.body ? doc.body.querySelectorAll(selList) : [];
    },
    querySelector(selList) {
      return doc.body ? doc.body.querySelector(selList) : null;
    }
  };
  doc.body = new MockElement("body");
  doc.el = (tag, opts) => new MockElement(tag, opts);
  return doc;
}

function loadAdapter(directory, doc) {
  class FakeElement {}
  const ctx = vm.createContext({
    Element: FakeElement,
    getComputedStyle: doc.defaultView.getComputedStyle
  });
  vm.runInContext(fs.readFileSync(require.resolve(`../${directory}/adapters.js`), "utf8"), ctx);
  return ctx.IvrAdapters.forPage({ hostname: "gemini.google.com", pathname: "/app/test123" }, doc);
}

for (const directory of ["chrome-extension", "firefox-extension"]) {
  // Test 1: Empty first .query-text + populated second .query-text
  {
    const doc = makeDoc();
    const conv = doc.el("div", { attrs: { class: "conversation-container", id: "abcdef0123456789" } });
    const uq = doc.el("user-query");
    const q1 = doc.el("div", { attrs: { class: "query-text" }, text: "" });
    const q2 = doc.el("div", { attrs: { class: "query-text" }, text: "短い質問テストです。" });
    uq.append(q1, q2);
    conv.append(uq);
    doc.body.append(conv);
    const a = loadAdapter(directory, doc);
    assert.equal(a.userText(a.userMessages()[0]), "短い質問テストです。", `${directory}: skip empty first .query-text`);
  }

  // Test 2: Short prompt wrapped inside <button> inside .user-query-bubble-with-background
  {
    const doc = makeDoc();
    const conv = doc.el("div", { attrs: { class: "conversation-container", id: "abcdef0123456790" } });
    const uq = doc.el("user-query");
    const bubble = doc.el("div", { attrs: { class: "user-query-bubble-with-background" } });
    const btn = doc.el("button");
    const qt = doc.el("p", { attrs: { class: "query-text" }, text: "27文字の短いプロンプトテストです。" });
    btn.append(qt);
    bubble.append(btn);
    uq.append(bubble);
    conv.append(uq);
    doc.body.append(conv);
    const a = loadAdapter(directory, doc);
    assert.equal(a.userText(a.userMessages()[0]), "27文字の短いプロンプトテストです。", `${directory}: extract button-wrapped .query-text`);
  }

  // Test 3: Direct <button> without inner .query-text (fallback strips prefix and keeps text)
  {
    const doc = makeDoc();
    const conv = doc.el("div", { attrs: { class: "conversation-container", id: "abcdef0123456791" } });
    const uq = doc.el("user-query");
    const btn = doc.el("button", { text: "あなたのプロンプト こんにちは" });
    uq.append(btn);
    conv.append(uq);
    doc.body.append(conv);
    const a = loadAdapter(directory, doc);
    assert.equal(a.userText(a.userMessages()[0]), "こんにちは", `${directory}: fallback strips user prefix`);
  }

  // Test 4: display:inline 0x0 wrapper (<user-query> / <model-response>) with visible child
  {
    const doc = makeDoc();
    const conv = doc.el("div", { attrs: { class: "conversation-container", id: "abcdef0123456792" } });
    const uq = doc.el("user-query", { style: { display: "inline" }, rect: { width: 0, height: 0 } });
    uq.append(doc.el("div", { attrs: { class: "query-text" }, text: "ラッパーテスト" }));
    const mr = doc.el("model-response", { style: { display: "inline" }, rect: { width: 0, height: 0 } });
    const mc = doc.el("message-content");
    mc.append(doc.el("p", { text: "可視子要素ありの回答" }));
    mr.append(mc);
    conv.append(uq, mr);
    doc.body.append(conv);
    const a = loadAdapter(directory, doc);
    assert.equal(a.userMessages().length, 1, `${directory}: 0x0 user-query wrapper with visible child is visible`);
    assert.equal(a.candidates().length, 1, `${directory}: 0x0 model-response wrapper with visible child is visible`);
  }

  // Test 5: Cross-realm nodeType === 1 + display: contents with 0x0 rect stays visible
  {
    const doc = makeDoc();
    const uq = doc.el("user-query", { style: { display: "contents" }, rect: { width: 0, height: 0 }, crossRealm: true });
    uq.append(doc.el("div", { attrs: { class: "query-text" }, text: "contents要素", rect: { width: 0, height: 0 } }));
    doc.body.append(uq);
    const a = loadAdapter(directory, doc);
    assert.equal(a.userMessages().length, 1, `${directory}: display:contents cross-realm node stays visible`);
  }

  // Test 6: Hidden nodes and hidden spinners/stop buttons stay excluded
  {
    const doc = makeDoc();
    const uqHidden = doc.el("user-query", { style: { display: "none" } });
    uqHidden.append(doc.el("div", { attrs: { class: "query-text" }, text: "hidden query" }));
    const uqOpacity0 = doc.el("user-query", { style: { opacity: "0" } });
    uqOpacity0.append(doc.el("div", { attrs: { class: "query-text" }, text: "opacity 0 query" }));
    const uqAriaHidden = doc.el("user-query", { attrs: { "aria-hidden": "true" } });
    uqAriaHidden.append(doc.el("div", { attrs: { class: "query-text" }, text: "aria-hidden query" }));

    const mr = doc.el("model-response");
    const mc = doc.el("message-content");
    mc.append(doc.el("p", { text: "完了した回答" }));
    const spinner = doc.el("div", { attrs: { class: "loading" }, style: { visibility: "hidden" }, text: "loading" });
    mr.append(mc, spinner);
    const stopBtn = doc.el("button", { attrs: { "aria-label": "回答を停止" }, style: { display: "none" } });
    doc.body.append(uqHidden, uqOpacity0, uqAriaHidden, mr, stopBtn);
    const a = loadAdapter(directory, doc);
    assert.equal(a.userMessages().length, 0, `${directory}: hidden user queries excluded`);
    assert.equal(a.candidates().length, 1, `${directory}: completed answer included`);
    assert.equal(a.streaming(a.candidates()[0]), false, `${directory}: hidden spinner & stop button do not block completion`);
  }
}

console.log("Gemini adapter tests (chrome-extension & firefox-extension): userText fallback, 0x0 inline wrappers, display:contents cross-realm, hidden exclusions passed");
