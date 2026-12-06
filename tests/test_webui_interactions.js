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
    this.hidden = false;
    this.disabled = false;
    this.value = "";
    this._text = "";
    this._html = "";
    this.className = "";
  }
  set textContent(value) { this._text = String(value ?? ""); this._html = ""; this.children = []; }
  get textContent() { return this._text + this.children.map(x => x.textContent).join(""); }
  set innerHTML(value) { this._html = String(value); this._text = ""; this.children = []; }
  get innerHTML() { return this._html; }
  appendChild(child) {
    this.children.push(child); child.parentNode = this;
    if (this.tagName === "SELECT" && child.selected) this.value = child.value;
    else if (this.tagName === "SELECT" && !this.value) this.value = child.value;
    return child;
  }
  insertBefore(child, before) {
    const i = this.children.indexOf(before);
    if (i < 0) return this.appendChild(child);
    this.children.splice(i, 0, child); child.parentNode = this;
    if (this.tagName === "SELECT" && child.selected) this.value = child.value;
    return child;
  }
  get firstChild() { return this.children[0] || null; }
  get options() { return this.children.filter(x => x.tagName === "OPTION"); }
  setAttribute(k, v) { this.attributes[k] = String(v); }
  addEventListener(k, fn) { (this.listeners[k] ||= []).push(fn); }
  async click() {
    let result;
    for (const fn of this.listeners.click || []) result = fn({ target: this });
    if (result && typeof result.then === "function") await result;
    await new Promise(resolve => setImmediate(resolve));
  }
  querySelectorAll(selector) {
    const cls = selector.startsWith(".") ? selector.slice(1) : "";
    const found = [];
    const walk = node => { for (const child of node.children) { if (cls && child.className.split(/\s+/).includes(cls)) found.push(child); walk(child); } };
    walk(this); return found;
  }
  scrollIntoView() { this.scrolled = true; }
  set src(v) { this._src = v; }
  get src() { return this._src || ""; }
}

const elements = new Map();
const document = {
  readyState: "loading",
  getElementById(id) { if (!elements.has(id)) elements.set(id, new Element()); return elements.get(id); },
  createElement(tag) { return new Element(tag); },
  querySelectorAll(selector) { return new Element().querySelectorAll(selector); },
  addEventListener() {},
  documentElement: new Element("html"),
  body: new Element("body"),
};
let savedModel = "base.safetensors";
const modelQueue = [];
const historyItem = { file: "target.png", ts: 1765000000, prompt: "detail prompt", workflow: "wf.json", models: [{type:"Checkpoint",name:"target-model.safetensors"}], loras: [], source:"test", user:"tester" };
const bridge = {
  apiGet(endpoint) {
    if (endpoint === "page/models") return new Promise(resolve => modelQueue.push(resolve));
    if (endpoint === "page/history") return Promise.resolve({items:[historyItem],total:1});
    if (endpoint === "page/thumb") return Promise.resolve({data_url:"data:image/png;base64,AA=="});
    if (endpoint === "page/image") return Promise.resolve({data_url:"data:image/png;base64,AA=="});
    return Promise.resolve({});
  },
  apiPost(endpoint, body) { if (endpoint === "page/set-model") savedModel = body.model_name; return Promise.resolve({message:"saved"}); },
  ready() { return Promise.resolve({}); },
};
const window = { AstrBotPluginPage:bridge, setTimeout, clearTimeout, confirm:()=>true, scrollTo(){} };
let source = fs.readFileSync(path.join(__dirname,"..","pages","comfyui","app.js"),"utf8");
const end = source.lastIndexOf("})();");
assert.notEqual(end,-1,"app IIFE terminator exists");
source = source.slice(0,end) + "window.__test={renderModels,renderGenerationResult,loadHistory,loadModels,state};\n" + source.slice(end);
vm.runInNewContext(source,{window,document,console,Promise,Array,Number,String,Date,Error,Math,URL,JSON,Set,Map});
const ui = window.__test;

(async()=>{
  const modelData = current => ({workflow:"wf.json",loaders:[{node_id:"1",model_type:"Checkpoint",family:"unknown",current,options:["base.safetensors","target-model.safetensors"]}]});
  const firstRequest = ui.loadModels();
  const staleRequest = modelQueue.shift();
  const saveRequest = ui.loadModels();
  const latestRequest = modelQueue.shift();
  latestRequest(modelData("target-model.safetensors"));
  await saveRequest;
  staleRequest(modelData("base.safetensors"));
  await firstRequest;
  let select = elements.get("modelControls").querySelectorAll(".model-select")[0];
  assert.equal(select.value,"target-model.safetensors","stale model-list response does not overwrite newest saved selection");

  select.value = "base.safetensors";
  const saveButton = elements.get("modelControls").querySelectorAll(".btn-primary")[0];
  await saveButton.click();
  const postSaveRequest = modelQueue.shift();
  postSaveRequest(modelData("base.safetensors"));
  await new Promise(resolve => setImmediate(resolve));
  select = elements.get("modelControls").querySelectorAll(".model-select")[0];
  assert.equal(savedModel,"base.safetensors","save endpoint received selected model");
  assert.equal(select.value,"base.safetensors","refreshed picker reflects saved model");

  ui.renderGenerationResult({status:"completed",file:"target.png",message:"done"});
  const openButton = elements.get("generationResult").children.find(x=>x.textContent==="在历史中查看");
  assert.ok(openButton,"completed result exposes history button");
  await openButton.click();
  assert.equal(elements.get("drawerMask").hidden,false,"history button opens detail drawer");
  assert.equal(elements.get("dPrompt").textContent,"detail prompt");
  assert.equal(elements.get("dModel").textContent,"Checkpoint：target-model.safetensors");
  console.log("WebUI interactions OK: saved model selection and targeted history detail");
})().catch(e=>{console.error(e);process.exitCode=1;});
