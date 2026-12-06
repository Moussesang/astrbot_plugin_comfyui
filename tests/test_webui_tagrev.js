// WebUI 三页导航（文生图 / 图生图 / 反推）交互测试
// 运行：node tests/test_webui_tagrev.js
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");

class Element {
  constructor(tag = "div") {
    this.tagName = tag.toUpperCase();
    this.children = [];
    this.dataset = {};
    this.style = {};
    this.attributes = {};
    this.listeners = {};
    this.classList = {
      _set: new Set(),
      add: (c) => { this.classList._set.add(c); },
      remove: (c) => { this.classList._set.delete(c); },
      contains: (c) => this.classList._set.has(c),
      toggle: (c, force) => {
        const on = force === undefined ? !this.classList._set.has(c) : !!force;
        if (on) this.classList._set.add(c); else this.classList._set.delete(c);
        return on;
      },
    };
    this.hidden = false;
    this.disabled = false;
    this.value = "";
    this.checked = false;
    this._text = "";
    this._html = "";
    this._className = "";
  }
  set className(v) { this._className = String(v || ""); }
  get className() { return this._className; }
  set textContent(value) { this._text = String(value ?? ""); this._html = ""; this.children = []; }
  get textContent() { return this._text + this.children.map((x) => x.textContent).join(""); }
  set innerHTML(value) { this._html = String(value); this._text = ""; this.children = []; }
  get innerHTML() { return this._html; }
  appendChild(child) { this.children.push(child); child.parentNode = this; return child; }
  setAttribute(k, v) { this.attributes[k] = String(v); }
  getAttribute(k) { return this.attributes[k]; }
  removeAttribute(k) { delete this.attributes[k]; }
  addEventListener(k, fn) { (this.listeners[k] ||= []).push(fn); }
  async click() {
    let result;
    for (const fn of this.listeners.click || []) result = fn({ target: this });
    if (result && typeof result.then === "function") await result;
    await new Promise((resolve) => setImmediate(resolve));
  }
  matchesClass(cls) { return this.className.split(/\s+/).includes(cls); }
  querySelectorAll(selector) {
    const parts = String(selector).trim().split(/\s+/);
    const cls = parts[parts.length - 1].replace(/^\./, "");
    const found = [];
    const walk = (node) => {
      for (const child of node.children) {
        if (child.matchesClass(cls)) found.push(child);
        walk(child);
      }
    };
    walk(this);
    return found;
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  scrollIntoView() { this.scrolled = true; }
  focus() { this.focused = true; if (typeof document !== 'undefined' && document.activeElement !== undefined) document.activeElement = this; }
  blur() { this.focused = false; }
  get options() { return this.children; }
  set src(v) { this._src = v; }
  get src() { return this._src || ""; }
}

const elements = new Map();
function el(id) {
  if (!elements.has(id)) elements.set(id, new Element());
  return elements.get(id);
}
const document = {
  readyState: "loading",
  getElementById: el,
  createElement: (tag) => new Element(tag),
  addEventListener() {},
  documentElement: new Element("html"),
  body: new Element("body"),
  querySelectorAll(selector) {
    const parts = String(selector).trim().split(/\s+/);
    if (parts.length === 2 && parts[0].startsWith("#")) {
      return el(parts[0].slice(1)).querySelectorAll(parts[1]);
    }
    if (parts.length === 1 && parts[0].startsWith("#")) {
      return [el(parts[0].slice(1))];
    }
    const cls = parts[parts.length - 1].replace(/^\./, "");
    const out = [];
    for (const node of elements.values()) {
      if (node.matchesClass(cls)) out.push(node);
      for (const child of node.querySelectorAll(parts[parts.length - 1])) out.push(child);
    }
    return out;
  },
};

const store = new Map();
const window = {
  setTimeout: (fn, ms) => setTimeout(fn, ms),
  clearTimeout: (h) => clearTimeout(h),
  localStorage: {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, String(v)),
  },
  confirm: () => true,
  scrollTo() {},
};

const calls = { post: [], get: [] };
let statusQueue = [];
const bridge = {
  apiGet(endpoint, params) {
    calls.get.push([endpoint, params]);
    if (endpoint === "page/status") return Promise.resolve({ server: "127.0.0.1:8188", workflow: "wf.json", width: 1024, height: 1024, total_images: 3, comfy_alive: true });
    if (endpoint === "page/workflows") return Promise.resolve({ current: "wf.json", items: [{ file: "alt_api.json", size: 100, mtime: 1 }] });
    if (endpoint === "page/loras") return Promise.resolve({ workflow: "wf.json", enabled: true, supported: true, max_lora_count: 2, strength_min: 0, strength_max: 1.5, items: [{ name: "a.safetensors", display_name: "A", default_active: false, default_strength: 0.8, default_clip_strength: 0.7, trigger_options: ["trig"], tags: [] }] });
    if (endpoint === "page/history") return Promise.resolve({ total: 1, items: [{ file: "h.png", ts: 1765000000, prompt: "p" }] });
    if (endpoint === "page/thumb") return Promise.resolve({ data_url: "data:image/png;base64,AA==" });
    if (endpoint === "page/tag-reverse-info") return Promise.resolve({ current: "wd_reverse_api.json", items: [{ file: "wd_reverse_api.json", size: 900, has_classifier: true, has_pause_node: false }, { file: "wd反推.json", size: 5414, has_classifier: true, has_pause_node: true }], enable_api_query: false, denoise: 0.55, timeout: 600, categories: [{ key: "all", label: "全部标签" }] });
    if (endpoint === "page/workflow-size") return Promise.resolve({ width: 1024, height: 1024, aspect_ratio: "1:1" });
    if (endpoint === "page/models") return Promise.resolve({ workflow: (params && params.workflow) || "wf.json", loaders: [{ node_id: "1", class_type: "UNETLoader", title: "UNet加载器", model_type: "UNet", input_key: "unet_name", current: "x.safetensors", family: "unknown", options: ["x.safetensors", "picked.safetensors"] }] });
    if (endpoint === "page/generation-status") {
      const next = statusQueue.shift();
      return Promise.resolve(next || { status: "completed", message: "反推完成", categories: [{ key: "all", label: "全部标签", tags: ["1girl", "solo"] }, { key: "pose", label: "姿势标签", tags: ["standing"] }], tags: ["1girl", "solo"], elapsed: 2.0, workflow: "wd_reverse_api.json" });
    }
    return Promise.resolve({});
  },
  apiPost(endpoint, body) {
    calls.post.push([endpoint, body]);
    if (endpoint === "page/generate") return Promise.resolve({ task_id: "t-gen", status: "queued", message: "已加入生成队列" });
    if (endpoint === "page/tag-reverse") return Promise.resolve({ task_id: "t-rev", status: "queued", message: "已加入反推队列" });
    if (endpoint === "page/img2img") return Promise.resolve({ task_id: "t-i2i", status: "queued", message: "已加入图生图队列" });
    return Promise.resolve({});
  },
  ready: () => Promise.resolve({}),
};
window.AstrBotPluginPage = bridge;

let source = fs.readFileSync(path.join(__dirname, "..", "pages", "comfyui", "app.js"), "utf8");const end = source.lastIndexOf("})();");
assert.notEqual(end, -1, "app IIFE terminator exists");
source = source.slice(0, end)
  + "window.__test={switchPanel,state,renderReverseCategories,submitTagReverse,submitImg2Img,submitGeneration,setSource,loadTagReverseInfo,loadI2iModels,fallbackCopy,bindEvents};\n"
  + source.slice(end);

const ctx = { window, document, console, Promise, Array, Number, String, Date, Error, Math, URL, JSON, Set, Map, setTimeout, clearTimeout, FileReader: class {} };
vm.runInNewContext(source, ctx);
const ui = window.__test;

// 伪造导航按钮
["txt2img", "img2img", "reverse"].forEach((p) => {
  const btn = new Element("button");
  btn.className = "nav-item";
  btn.dataset.panel = p;
  el("sideNav").appendChild(btn);
});
["txt2img", "img2img", "reverse"].forEach((p) => el("panel-" + p));
// 桩里 document.readyState 恒为 loading 且 addEventListener 是空实现，start() 不会跑，
// 所以手动绑定事件，让按钮点击能触发真实处理函数。
ui.bindEvents();

(async () => {
  // 1. 三页切换
  ui.switchPanel("reverse");
  assert.equal(ui.state.panel, "reverse", "state tracks active panel");
  assert.equal(el("panel-reverse").hidden, false, "reverse panel visible");
  assert.equal(el("panel-txt2img").hidden, true, "txt2img panel hidden");
  assert.equal(el("panel-img2img").hidden, true, "img2img panel hidden");
  const navButtons = el("sideNav").querySelectorAll(".nav-item");
  assert.equal(navButtons.filter((b) => b.classList.contains("active")).length, 1, "exactly one active nav item");
  assert.equal(store.get("comfyui.panel"), "reverse", "panel remembered");

  ui.switchPanel("img2img");
  assert.equal(el("panel-img2img").hidden, false, "img2img panel visible after switch");
  assert.equal(el("panel-reverse").hidden, true, "reverse panel hidden after switch");

  // 2. 反推信息加载
  await ui.loadTagReverseInfo();
  const sel = el("revWorkflow");
  assert.equal(sel.children.length, 3, "workflow select lists builtin + 2 candidates");
  assert.ok(sel.children[2].textContent.includes("自动剪枝"), "pause node workflow flagged");

  // 3. 反推：无图时提交被拒
  ui.state.revSource = null;
  ui.state.revBusy = false;
  el("revBtn").disabled = true;
  await ui.submitTagReverse();
  assert.equal(calls.post.filter((c) => c[0] === "page/tag-reverse").length, 0, "no request without image");

  // 4. 反推：有图提交 + 轮询完成 + 分类渲染
  ui.setSource("revSource", { dataUrl: "data:image/png;base64,QUJD" });
  assert.equal(el("revBtn").disabled, false, "button enabled once image chosen");
  el("revWorkflow").value = "";
  el("revApiQuery").checked = false;
  statusQueue = [{ status: "running", message: "正在反推…" }, { status: "completed", message: "反推完成", categories: [{ key: "all", label: "全部标签", tags: ["1girl", "solo"] }, { key: "pose", label: "姿势标签", tags: ["standing"] }], tags: ["1girl", "solo"], elapsed: 2.0, workflow: "wd_reverse_api.json" }];
  await ui.submitTagReverse();
  await new Promise((r) => setTimeout(r, 60));
  const revCall = calls.post.find((c) => c[0] === "page/tag-reverse");
  assert.ok(revCall, "tag-reverse request sent");
  assert.equal(revCall[1].image, "data:image/png;base64,QUJD", "image forwarded as data url");
  assert.equal(revCall[1].workflow, "", "empty workflow means builtin");
  assert.equal(revCall[1].enable_api_query, false, "api query off by default");
  await new Promise((r) => setTimeout(r, 1500));
  assert.equal(el("revBtn").textContent, "开始反推", "button label restored");
  assert.equal(el("revOutCard").hidden, false, "result card shown");
  const chips = el("revCategories").querySelectorAll(".tag-chip");
  assert.equal(chips.length, 3, "all tag chips rendered");
  assert.equal(chips[0].textContent, "1girl", "chip text is the tag");
  assert.equal(el("revCopyAll").disabled, false, "copy-all enabled with tags");

  // 5. 图生图：payload 组装
  ui.state.i2iLorasLoaded = true;
  ui.state.i2iLoras = [{ name: "a.safetensors", default_active: false, default_strength: 0.8, default_clip_strength: 0.7 }];
  ui.state.i2iBusy = false;
  ui.setSource("i2iSource", { file: "h.png" });
  el("i2iPrompt").value = "1girl, winter";
  el("i2iDenoise").value = "45";
  el("i2iW").value = "";
  el("i2iH").value = "";
  const row = new Element("div");
  row.className = "lora-row";
  row.dataset.loraIndex = "0";
  const chk = new Element("input");
  chk.className = "lora-enabled";
  chk.checked = true;
  const strength = new Element("input");
  strength.className = "lora-strength";
  strength.value = "0.8";
  const clip = new Element("input");
  clip.className = "lora-clip";
  clip.value = "0.7";
  const strengthRange = new Element("input");
  strengthRange.className = "lora-strength-range";
  const clipRange = new Element("input");
  clipRange.className = "lora-clip-range";
  row.appendChild(chk); row.appendChild(strengthRange); row.appendChild(strength);
  row.appendChild(clipRange); row.appendChild(clip);
  el("i2iLoraControls").appendChild(row);
  statusQueue = [{ status: "completed", message: "图生图完成", file: "out.png" }];
  await ui.submitImg2Img();
  await new Promise((r) => setTimeout(r, 60));
  const i2iCall = calls.post.find((c) => c[0] === "page/img2img");
  assert.ok(i2iCall, "img2img request sent");
  assert.equal(i2iCall[1].file, "h.png", "source forwarded as history file");
  assert.equal(i2iCall[1].denoise, 45, "denoise percent forwarded");
  assert.equal(i2iCall[1].prompt, "1girl, winter", "prompt forwarded");
  assert.equal(i2iCall[1].loras.length, 1, "enabled lora collected from i2i panel");
  assert.equal(i2iCall[1].loras[0].strength, 0.8, "lora strength forwarded");

  // 6. 图生图独立工作流：下拉列出候选、选中后随 payload 提交、LoRA 请求带 workflow
  const i2iWf = el("i2iWorkflow");
  assert.ok(i2iWf.children.length >= 2, "i2i workflow select populated");
  assert.equal(i2iWf.children[0].value, "", "first option follows global workflow");
  i2iWf.value = "alt_api.json";
  ui.state.i2iLorasLoaded = true;
  await ui.submitImg2Img();
  await new Promise((r) => setTimeout(r, 60));
  const wfCall = calls.post.filter((c) => c[0] === "page/img2img").pop();
  assert.equal(wfCall[1].workflow, "alt_api.json", "per-page workflow forwarded");
  const loraCall = calls.get.filter((c) => c[0] === "page/loras").pop();
  assert.ok(loraCall, "loras fetched for the page workflow");
  assert.equal(loraCall[1] && loraCall[1].workflow, undefined, "initial lora load still uses global workflow");

  // 7. 图生图模型下拉：候选来自所选工作流、选中后随 payload 提交、重置清空
  i2iWf.value = "alt_api.json";
  await ui.loadI2iModels("alt_api.json");
  const i2iModel = el("i2iModel");
  assert.ok(i2iModel.children.length >= 3, "i2i model select populated from page/models");
  assert.equal(i2iModel.children[0].value, "", "first option follows workflow default");
  const modelCall = calls.get.filter((c) => c[0] === "page/models").pop();
  assert.equal(modelCall[1] && modelCall[1].workflow, "alt_api.json", "models fetched for page workflow");
  i2iModel.value = "1||picked.safetensors";
  await ui.submitImg2Img();
  await new Promise((r) => setTimeout(r, 60));
  const modelPost = calls.post.filter((c) => c[0] === "page/img2img").pop();
  assert.ok(modelPost[1].model, "model override forwarded");
  assert.equal(modelPost[1].model.node_id, "1", "override loader node forwarded");
  assert.equal(modelPost[1].model.name, "picked.safetensors", "override model name forwarded");
  i2iModel.value = "";
  await ui.submitImg2Img();
  await new Promise((r) => setTimeout(r, 60));
  const noModelPost = calls.post.filter((c) => c[0] === "page/img2img").pop();
  assert.equal(noModelPost[1].model, undefined, "no override when left as default");
  ui.setSource("i2iSource", { file: "h.png" });
  el("i2iReset").click();
  assert.equal(el("i2iModel").value, "", "reset clears model override");

  // 8. 图生图描述可留空：空描述照常提交，空串原样发出
  ui.setSource("i2iSource", { file: "h.png" });
  ui.state.i2iBusy = false;
  ui.state.i2iLorasLoaded = true;
  const beforeBlank = calls.post.filter((c) => c[0] === "page/img2img").length;
  el("i2iPrompt").value = "   ";
  el("i2iDenoise").value = "45";
  await ui.submitImg2Img();
  await new Promise((r) => setTimeout(r, 60));
  const blankPosts = calls.post.filter((c) => c[0] === "page/img2img");
  assert.equal(blankPosts.length, beforeBlank + 1, "blank prompt still posts");
  assert.equal(blankPosts[blankPosts.length - 1][1].prompt, "", "blank prompt sent as empty string");
  ui.state.i2iBusy = false;

  // 9. 重绘力度只拦越界值，0 与 100 放行
  for (const bad of ["-1", "101", "150"]) {
    el("i2iPrompt").value = "1girl";
    el("i2iDenoise").value = bad;
    const before = calls.post.filter((c) => c[0] === "page/img2img").length;
    await ui.submitImg2Img();
    await new Promise((r) => setTimeout(r, 20));
    assert.equal(calls.post.filter((c) => c[0] === "page/img2img").length, before, "denoise " + bad + " rejected before posting");
  }
  for (const edge of ["0", "100"]) {
    el("i2iPrompt").value = "1girl";
    el("i2iDenoise").value = edge;
    const before = calls.post.filter((c) => c[0] === "page/img2img").length;
    await ui.submitImg2Img();
    await new Promise((r) => setTimeout(r, 20));
    const posts = calls.post.filter((c) => c[0] === "page/img2img");
    assert.equal(posts.length, before + 1, "denoise " + edge + " accepted");
    assert.equal(posts[posts.length - 1][1].denoise, Number(edge), "denoise " + edge + " forwarded");
    ui.state.i2iBusy = false;
  }
  el("i2iDenoise").value = "45";

  // 10. 停止按钮：图生图取消 → page/cancel + 终态 canceled
  el("i2iPrompt").value = "1girl, stop test";
  statusQueue = [{ status: "generating", message: "正在重绘…" }, { status: "canceled", message: "已停止本次重绘" }];
  await ui.submitImg2Img();
  await new Promise((r) => setTimeout(r, 60));
  assert.equal(ui.state.i2iTaskId, "t-i2i", "img2img task id tracked");
  assert.equal(el("i2iCancel").disabled, false, "stop button enabled while running");
  await el("i2iCancel").click();
  const cancelCall = calls.post.find((c) => c[0] === "page/cancel");
  assert.ok(cancelCall, "cancel request posted");
  assert.equal(cancelCall[1].task_id, "t-i2i", "cancel targets the running task");
  await new Promise((r) => setTimeout(r, 1600));
  assert.equal(ui.state.i2iBusy, false, "img2img busy flag cleared after cancel");
  assert.equal(ui.state.i2iTaskId, null, "task id cleared after cancel");
  assert.equal(el("i2iCancel").disabled, true, "stop button disabled when idle");
  assert.equal(el("i2iBtn").textContent, "开始重绘", "submit button restored after cancel");

  // 11. 停止按钮：反推取消
  ui.setSource("revSource", { dataUrl: "data:image/png;base64,QUJD" });
  ui.state.revBusy = false;
  statusQueue = [{ status: "running", message: "正在反推…" }, { status: "canceled", message: "已停止本次反推" }];
  await ui.submitTagReverse();
  await new Promise((r) => setTimeout(r, 60));
  assert.equal(ui.state.revTaskId, "t-rev", "tag reverse task id tracked");
  await el("revCancel").click();
  const revCancelCall = calls.post.filter((c) => c[0] === "page/cancel").pop();
  assert.equal(revCancelCall[1].task_id, "t-rev", "cancel targets the running tag reverse");
  await new Promise((r) => setTimeout(r, 1600));
  assert.equal(ui.state.revBusy, false, "reverse busy flag cleared after cancel");
  assert.equal(el("revBtn").textContent, "开始反推", "reverse button restored after cancel");

  // 12. 停止按钮：文生图取消
  ui.state.lorasLoaded = true;
  ui.state.submitting = false;
  ui.state.generationBusy = false;
  el("drawPrompt").value = "1girl, cancel test";
  statusQueue = [{ status: "generating", message: "正在生成…" }, { status: "canceled", message: "已停止本次生成" }];
  ui.submitGeneration();
  await new Promise((r) => setTimeout(r, 60));
  assert.equal(ui.state.generationTaskId, "t-gen", "generation task id tracked");
  await el("generateCancel").click();
  const genCancelCall = calls.post.filter((c) => c[0] === "page/cancel").pop();
  assert.equal(genCancelCall[1].task_id, "t-gen", "cancel targets the running generation");
  await new Promise((r) => setTimeout(r, 1600));
  assert.equal(ui.state.generationBusy, false, "generation busy flag cleared after cancel");
  assert.equal(el("generateBtn").disabled, false, "generate button re-enabled after cancel");

  // 13. 中间态 canceling 必须继续轮询（否则界面停在「正在停止…」）
  ui.state.i2iBusy = false;
  ui.state.i2iTaskId = null;
  ui.state.i2iCancelPending = false;
  ui.setSource("i2iSource", { dataUrl: "data:image/png;base64,QUJD" });
  ui.state.i2iLorasLoaded = true;
  el("i2iPrompt").value = "1girl, canceling poll test";
  el("i2iDenoise").value = "45";
  statusQueue = [
    { status: "generating", message: "正在重绘…" },
    { status: "canceling", message: "正在停止…" },
    { status: "canceling", message: "正在停止…" },
    { status: "canceled", message: "已停止本次重绘" },
  ];
  await ui.submitImg2Img();
  await new Promise((r) => setTimeout(r, 60));
  await el("i2iCancel").click();
  await new Promise((r) => setTimeout(r, 5200));
  assert.equal(ui.state.i2iBusy, false, "canceling keeps polling until canceled (busy cleared)");
  assert.equal(ui.state.i2iTaskId, null, "canceling keeps polling until canceled (task id cleared)");
  assert.equal(el("i2iCancel").disabled, true, "canceling converges; stop button disabled");
  assert.equal(el("i2iBtn").textContent, "开始重绘", "canceling converges; submit button restored");
  assert.ok(String(el("i2iResult").className).indexOf("state-warn") >= 0, "canceled result uses warn tone");

  console.log("WebUI three-panel interactions OK: nav switch, tag reverse submit/render, img2img payload, per-page workflow, model override, optional prompt, denoise 0-100, cancel buttons, canceling poll");
})().catch((e) => { console.error(e); process.exitCode = 1; });
