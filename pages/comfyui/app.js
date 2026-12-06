/* ComfyUI 画图视图页 —— AstrBotPluginPage bridge */
(function () {
  "use strict";

  var PAGE_SIZE = 24;
  var bridge = window.AstrBotPluginPage || window.AstrBotPluginView;

  var state = {
    history: [],
    shown: 0,
    total: 0,
    current: null,   // 当前详情条目
    status: null,
    models: [],
    modelRequestSeq: 0,
    loras: [],
    maxLoraCount: 4,
    loraStrengthMin: -2,
    loraStrengthMax: 2,
    lorasLoaded: false,
    generationTaskId: null,
    generationPollCount: 0,
    generationPollErrors: 0,
    generationTimer: null,
    generationBusy: false,
    submitting: false,
    generationCancelPending: false,
    i2iTaskId: null,
    i2iCancelPending: false,
    revTaskId: null,
    revCancelPending: false,
    panel: "txt2img",
    i2iLoras: [],
    i2iModels: [],
    i2iModelSeq: 0,
    i2iLorasLoaded: false,
    i2iBusy: false,
    i2iSource: null,
    revInfo: null,
    revBusy: false,
    revSource: null,
  };

  /* ---------- 基础工具 ---------- */
  function $(id) { return document.getElementById(id); }

  function withTimeout(promise, ms, message) {
    var timer;
    var timeout = new Promise(function (_, reject) {
      timer = window.setTimeout(function () { reject(new Error(message)); }, ms);
    });
    return Promise.race([promise, timeout]).finally(function () { window.clearTimeout(timer); });
  }

  function normalize(result, fallbackMessage) {
    if (result && typeof result === "object") {
      if (result.status === "error") throw new Error(result.message || fallbackMessage);
      if (Object.prototype.hasOwnProperty.call(result, "ok")) {
        if (!result.ok) throw new Error((result.error && result.error.message) || result.message || fallbackMessage);
        return result.data || {};
      }
    }
    return result || {};
  }

  function apiGet(endpoint, params) {
    return withTimeout(bridge.apiGet(endpoint, params || {}), 30000, "请求 AstrBot WebUI 超时，请刷新后重试。").then(function (r) {
      return normalize(r, "请求失败");
    });
  }

  function apiPost(endpoint, body) {
    return withTimeout(bridge.apiPost(endpoint, body || {}), 30000, "请求 AstrBot WebUI 超时，请刷新后重试。").then(function (r) {
      return normalize(r, "请求失败");
    });
  }

  var toastTimer = null;
  function toast(msg) {
    var el = $("toast");
    el.textContent = msg;
    el.hidden = false;
    window.clearTimeout(toastTimer);
    toastTimer = window.setTimeout(function () { el.hidden = true; }, 2400);
  }

  function fmtTime(ts) {
    var n = Number(ts || 0);
    if (!n) return "未知时间";
    var d = new Date(n * 1000);
    if (isNaN(d.getTime())) return "未知时间";
    function p(x) { return x < 10 ? "0" + x : "" + x; }
    return d.getFullYear() + "-" + p(d.getMonth() + 1) + "-" + p(d.getDate()) + " " + p(d.getHours()) + ":" + p(d.getMinutes());
  }

  /* ---------- 状态卡 ---------- */
  function renderStatus(st) {
    state.status = st || {};
    var badge = $("statusBadge");
    var alive = st && st.comfy_alive;
    badge.textContent = alive ? "ComfyUI 已连接" : (st && st.server ? "ComfyUI 未连接" : "未检测");
    badge.className = "badge " + (alive ? "badge-ok" : "badge-bad");
    $("stServer").textContent = (st && st.server) || "—";
    $("stWorkflow").textContent = (st && st.workflow) || "—";
    $("stSize").textContent = st && st.width && st.height ? st.width + " × " + st.height : "—";
    $("stCount").textContent = st ? String(st.total_images || 0) : "—";
  }

  /* ---------- 工作流 ---------- */
  function renderWorkflows(data) {
    var box = $("workflowList");
    var items = (data && data.items) || [];
    var current = (data && data.current) || "";
    if (!items.length) {
      box.innerHTML = '<div class="empty">工作流目录为空</div>';
      return;
    }
    box.innerHTML = "";
    items.forEach(function (wf) {
      var el = document.createElement("button");
      el.className = "wf-item" + (wf.file === current ? " active" : "");
      var name = document.createElement("div");
      name.className = "wf-name";
      name.textContent = wf.file;
      var meta = document.createElement("div");
      meta.className = "wf-meta";
      meta.textContent = fmtTime(wf.mtime) + " · " + fmtSize(wf.size);
      var cur = document.createElement("div");
      cur.className = "wf-current";
      cur.textContent = wf.file === current ? "● 当前使用" : "";
      el.appendChild(name);
      el.appendChild(meta);
      if (wf.file === current) el.appendChild(cur);
      el.addEventListener("click", function () { switchWorkflow(wf.file); });
      box.appendChild(el);
    });
  }

  function fmtSize(bytes) {
    var n = Number(bytes || 0);
    if (n > 1024 * 1024) return (n / 1024 / 1024).toFixed(1) + " MB";
    if (n > 1024) return (n / 1024).toFixed(0) + " KB";
    return n + " B";
  }

  function switchWorkflow(file) {
    if (!window.confirm("切换当前工作流为：" + file + " ？")) return;
    apiPost("page/switch-workflow", { file: file }).then(function (r) {
      toast(r.message || "已切换");
      loadStatus();
      loadWorkflows();
      loadSize();
      loadModels();
      loadLoras();
    }).catch(function (e) { toast("切换失败：" + (e.message || e)); });
  }

  /* ---------- 工作流模型选择 ---------- */
  function renderModels(data) {
    state.models = (data && data.loaders) || [];
    var box = $("modelControls");
    box.textContent = "";
    $("modelsMeta").textContent = "当前工作流：" + ((data && data.workflow) || "—");
    if (!state.models.length) {
      box.innerHTML = '<div class="empty">' + escapeHtml((data && data.error) || "当前工作流没有模型加载器") + '</div>';
      return;
    }
    state.models.forEach(function (loader) {
      var row = document.createElement("div");
      row.className = "model-row";
      var info = document.createElement("div");
      info.className = "model-info";
      var heading = document.createElement("strong");
      heading.textContent = (loader.title || loader.model_type || "模型加载器") + " · 节点 " + loader.node_id;
      var detail = document.createElement("div");
      detail.className = "hint";
      detail.textContent = (loader.model_type || "") + " / 类型推断：" + (loader.family || "unknown") + (loader.current ? " · 当前：" + loader.current : "");
      info.appendChild(heading);
      info.appendChild(detail);
      row.appendChild(info);
      if (loader.error) {
        var error = document.createElement("span");
        error.className = "hint error-text";
        error.textContent = loader.error;
        row.appendChild(error);
        box.appendChild(row);
        return;
      }
      var select = document.createElement("select");
      select.className = "model-select";
      select.setAttribute("aria-label", "选择" + (loader.model_type || "") + "模型");
      (loader.options || []).forEach(function (name) {
        var option = document.createElement("option");
        option.value = name;
        option.textContent = name + (name === loader.current ? "（当前）" : "");
        option.selected = name === loader.current;
        select.appendChild(option);
      });
      if (loader.current && (loader.options || []).includes(loader.current)) {
        select.value = loader.current;
      }
      if (loader.current && !(loader.options || []).includes(loader.current)) {
        var current = document.createElement("option");
        current.value = loader.current;
        current.textContent = loader.current + "（当前，未列入兼容候选）";
        current.selected = true;
        select.insertBefore(current, select.firstChild);
      }
      var save = document.createElement("button");
      save.className = "btn btn-primary";
      save.textContent = "保存模型";
      save.disabled = !(loader.options || []).length;
      select.addEventListener("change", function () { save.disabled = !select.value || select.value === loader.current; });
      save.addEventListener("click", function () {
        if (!select.value || select.value === loader.current) return;
        var selected = select.value;
        save.disabled = true;
        save.textContent = "保存中…";
        apiPost("page/set-model", { node_id: loader.node_id, model_name: selected }).then(function (r) {
          toast(r.message || "模型已保存");
          return loadModels();
        }).then(function () {
          loadStatus();
          loadSize();
        }).catch(function (e) {
          toast("模型保存失败：" + (e.message || e));
          save.disabled = false;
          save.textContent = "保存模型";
        });
      });
      row.appendChild(select);
      row.appendChild(save);
      box.appendChild(row);
      var note = document.createElement("div");
      note.className = "hint model-note";
      if (loader.family === "unknown") {
        note.textContent = "工作流名未识别出模型家族，显示 ComfyUI 为此加载器提供的全部候选（"
          + (loader.all_options_count || (loader.options || []).length) + " 个）。";
        box.appendChild(note);
      } else if (loader.filtered) {
        var group = (loader.family_group && loader.family_group.length) ? loader.family_group.join(" / ") : loader.family;
        note.textContent = "只列出 " + group + " 家族的兼容候选：" + (loader.options || []).length
          + " 个，已排除其它家族 " + (loader.excluded_count || 0) + " 个。";
        box.appendChild(note);
      }
    });
  }

  function loadModels() {
    var requestSeq = ++state.modelRequestSeq;
    $("modelsMeta").textContent = "读取模型候选…";
    return apiGet("page/models").then(function (data) {
      if (requestSeq === state.modelRequestSeq) renderModels(data);
      return data;
    }).catch(function (e) {
      if (requestSeq === state.modelRequestSeq) {
        $("modelsMeta").textContent = e.message || "模型读取失败";
        $("modelControls").innerHTML = '<div class="empty">模型读取失败，请稍后刷新。</div>';
      }
      return null;
    });
  }

  /* ---------- LoRA 单次生成面板 ---------- */
  function renderLoras(data) {
    state.loras = (data && data.items) || [];
    state.maxLoraCount = Number((data && data.max_lora_count) || 4);
    state.loraStrengthMin = Number.isFinite(Number(data && data.strength_min)) ? Number(data.strength_min) : -2;
    state.loraStrengthMax = Number.isFinite(Number(data && data.strength_max)) ? Number(data.strength_max) : 2;
    state.lorasLoaded = true;
    var box = $("loraControls");
    box.textContent = "";
    $("loraMeta").textContent = state.loras.length ? ((data.workflow || "当前工作流") + " · " + state.loras.length + " 个候选 · 本次最多 " + (data.max_lora_count || 4) + " 个") : (!data.enabled ? "LoRA 控制未启用；仍可直接输入提示词生成" : (!data.supported ? "当前工作流没有 LoRA 加载器；仍可直接输入提示词生成" : "当前工作流没有 LoRA 候选"));
    $("generateBtn").disabled = state.generationBusy || state.submitting;
    if (!state.loras.length) {
      box.innerHTML = '<div class="empty">无 LoRA 可选；仍可直接输入提示词生成。</div>';
      return;
    }
    state.loras.forEach(function (item, index) {
      var card = document.createElement("div");
      card.className = "lora-row";
      card.dataset.loraIndex = String(index);
      var head = document.createElement("div");
      head.className = "lora-head";
      var label = document.createElement("label");
      label.className = "lora-name";
      var check = document.createElement("input");
      check.type = "checkbox";
      check.className = "lora-enabled";
      check.checked = !!item.default_active;
      check.setAttribute("aria-label", "本次启用 LoRA " + (item.display_name || item.name));
      var name = document.createElement("span");
      name.textContent = item.display_name || item.name;
      label.appendChild(check);
      label.appendChild(name);
      head.appendChild(label);
      if (item.tags && item.tags.length) {
        var tag = document.createElement("span");
        tag.className = "lora-tag";
        tag.textContent = item.tags.slice(0, 2).join(" · ");
        head.appendChild(tag);
      }
      card.appendChild(head);
      if (item.description) {
        var desc = document.createElement("div");
        desc.className = "hint lora-description";
        desc.textContent = item.description;
        card.appendChild(desc);
      }
      var strength = makeStrengthControl("强度", item.default_strength, "lora-strength");
      var clip = makeStrengthControl("Clip strength", item.default_clip_strength, "lora-clip");
      card.appendChild(strength);
      card.appendChild(clip);
      var triggers = item.trigger_options || [];
      if (triggers.length) {
        var triggerWrap = document.createElement("div");
        triggerWrap.className = "trigger-list";
        var triggerTitle = document.createElement("div");
        triggerTitle.className = "hint";
        triggerTitle.textContent = "触发词（选中后本次注入提示词）";
        triggerWrap.appendChild(triggerTitle);
        triggers.forEach(function (trigger, triggerIndex) {
          var triggerLabel = document.createElement("label");
          triggerLabel.className = "trigger-option";
          var triggerCheck = document.createElement("input");
          triggerCheck.type = "checkbox";
          triggerCheck.className = "lora-trigger";
          triggerCheck.value = String(triggerIndex + 1);
          var triggerText = document.createElement("span");
          triggerText.textContent = trigger;
          triggerLabel.appendChild(triggerCheck);
          triggerLabel.appendChild(triggerText);
          triggerWrap.appendChild(triggerLabel);
        });
        card.appendChild(triggerWrap);
      }
      box.appendChild(card);
    });
  }

  function makeStrengthControl(labelText, value, className) {
    var wrap = document.createElement("label");
    wrap.className = "strength-control";
    var title = document.createElement("span");
    title.textContent = labelText;
    var low = Number(state.loraStrengthMin);
    var high = Number(state.loraStrengthMax);
    var initial = Number(value == null ? 1 : value);
    if (!Number.isFinite(initial)) initial = 1;
    initial = Math.max(low, Math.min(high, initial));
    var range = document.createElement("input");
    range.type = "range";
    range.min = String(low);
    range.max = String(high);
    range.step = "0.05";
    range.value = String(initial);
    range.className = className + "-range";
    range.setAttribute("aria-label", labelText + "滑杆");
    var number = document.createElement("input");
    number.type = "number";
    number.min = String(low);
    number.max = String(high);
    number.step = "0.05";
    number.value = range.value;
    number.className = className;
    number.setAttribute("aria-label", labelText + "数值");
    range.addEventListener("input", function () { number.value = range.value; });
    number.addEventListener("input", function () {
      var n = Number(number.value);
      if (Number.isFinite(n)) {
        var bounded = Math.max(state.loraStrengthMin, Math.min(state.loraStrengthMax, n));
        range.value = String(bounded);
      }
    });
    wrap.appendChild(title);
    wrap.appendChild(range);
    wrap.appendChild(number);
    return wrap;
  }

  function loadLoras() {
    $("loraMeta").textContent = "读取 LoRA 候选…";
    $("generateBtn").disabled = true;
    apiGet("page/loras").then(renderLoras).catch(function (e) {
      state.loras = [];
      state.lorasLoaded = false;
      $("loraMeta").textContent = e.message || "LoRA 列表读取失败";
      $("loraControls").innerHTML = '<div class="empty">' + escapeHtml(e.message || "LoRA 列表读取失败") + '</div>';
      $("generateBtn").disabled = true;
    });
  }

  function collectLoraSelection() {
    return collectLoraSelectionFrom("#loraControls .lora-row", state.loras);
  }

  function collectLoraSelectionFrom(selector, items) {
    var selected = [];
    document.querySelectorAll(selector).forEach(function (row) {
      var enabled = row.querySelector(".lora-enabled");
      if (!enabled || !enabled.checked) return;
      var item = (items || [])[Number(row.dataset.loraIndex)];
      if (!item) return;
      selected.push({
        name: item.name,
        strength: Number(row.querySelector(".lora-strength").value),
        clip_strength: Number(row.querySelector(".lora-clip").value),
        trigger_indexes: Array.from(row.querySelectorAll(".lora-trigger:checked")).map(function (el) { return Number(el.value); }),
      });
    });
    return selected;
  }

  function renderGenerationResult(result) {
    var box = $("generationResult");
    box.textContent = "";
    if (!result) return;
    box.className = "generation-result " + (result.status === "failed" ? "state-error" : result.status === "completed" ? "state-success" : result.status === "canceled" ? "state-warn" : "state-pending");
    var text = document.createElement("span");
    text.textContent = result.message || CANCEL_STATUS[result.status] || result.status || "";
    box.appendChild(text);
    if (result.status === "completed" && result.file) {
      var open = document.createElement("button");
      open.className = "btn btn-small";
      open.textContent = "在历史中查看";
      open.addEventListener("click", function () {
        open.disabled = true;
        loadHistory(result.file).then(function () { loadStatus(); }).catch(function (e) {
          toast("打开历史详情失败：" + (e.message || e));
        }).finally(function () { open.disabled = false; });
      });
      box.appendChild(open);
      if (result.loras && result.loras.length) {
        var meta = document.createElement("span");
        meta.className = "hint";
        meta.textContent = "LoRA：" + result.loras.join("、");
        box.appendChild(meta);
      }
    }
  }

  function pollGeneration(taskId) {
    window.clearTimeout(state.generationTimer);
    state.generationPollCount += 1;
    if (state.generationPollCount > 900) {
      state.generationBusy = false;
      $("generateBtn").disabled = false;
      renderGenerationResult({ status: "failed", message: "状态轮询已达 18 分钟上限；请先确认 ComfyUI 队列，再提交新任务。" });
      return;
    }
    apiGet("page/generation-status", { task_id: taskId }).then(function (result) {
      state.generationPollErrors = 0;
      renderGenerationResult(result);
      if (result.status === "queued" || result.status === "generating" || result.status === "canceling") {
        state.generationTimer = window.setTimeout(function () { pollGeneration(taskId); }, 1200);
      } else {
        state.generationBusy = false;
        state.generationCancelPending = false;
        state.generationTaskId = null;
        $("generateBtn").disabled = false;
        syncCancelButton("generateCancel", false, false);
        loadStatus();
        loadHistory();
      }
    }).catch(function (e) {
      state.generationPollErrors += 1;
      if (state.generationPollErrors < 3) {
        state.generationTimer = window.setTimeout(function () { pollGeneration(taskId); }, 1800);
        return;
      }
      state.generationBusy = false;
      $("generateBtn").disabled = false;
      renderGenerationResult({ status: "failed", message: (e.message || "读取生成状态失败") + "；本次任务状态未知，请先检查 ComfyUI 队列。" });
    });
  }

  function submitGeneration() {
    if (state.submitting || state.generationBusy) return;
    var prompt = $("drawPrompt").value.trim();
    if (!prompt) { toast("请先填写提示词"); $("drawPrompt").focus(); return; }
    if (prompt.length > 4000) { toast("提示词最多 4000 字符"); return; }
    if (!state.lorasLoaded) { toast("LoRA 候选尚未加载，请刷新后重试"); return; }
    var loras = collectLoraSelection();
    var max = state.maxLoraCount || 4;
    if (loras.length > max) { toast("最多选择 " + max + " 个 LoRA"); return; }
    if (loras.some(function (item) { return !Number.isFinite(item.strength) || !Number.isFinite(item.clip_strength) || item.strength < state.loraStrengthMin || item.strength > state.loraStrengthMax || item.clip_strength < state.loraStrengthMin || item.clip_strength > state.loraStrengthMax; })) {
      toast("LoRA 权重必须是有效数字，范围 " + state.loraStrengthMin + ".." + state.loraStrengthMax); return;
    }
    state.submitting = true;
    $("generateBtn").disabled = true;
    $("generateBtn").textContent = "提交中…";
    syncCancelButton("generateCancel", true, false);
    apiPost("page/generate", { prompt: prompt, loras: loras }).then(function (result) {
      state.generationTaskId = result.task_id;
      state.generationPollCount = 0;
      state.generationPollErrors = 0;
      state.generationBusy = true;
      renderGenerationResult(result);
      pollGeneration(result.task_id);
    }).catch(function (e) {
      renderGenerationResult({ status: "failed", message: e.message || "提交失败" });
      $("generateBtn").disabled = false;
    }).finally(function () {
      state.submitting = false;
      $("generateBtn").textContent = "生成图片";
      syncCancelButton("generateCancel", state.generationBusy, state.generationCancelPending);
    });
  }

  function resetDrawSelection() {
    $("drawPrompt").value = "";
    document.querySelectorAll("#loraControls .lora-row").forEach(function (row) {
      var item = state.loras[Number(row.dataset.loraIndex)] || {};
      row.querySelector(".lora-enabled").checked = !!item.default_active;
      row.querySelector(".lora-strength").value = String(Number(item.default_strength == null ? 1 : item.default_strength));
      row.querySelector(".lora-strength-range").value = row.querySelector(".lora-strength").value;
      row.querySelector(".lora-clip").value = String(Number(item.default_clip_strength == null ? 1 : item.default_clip_strength));
      row.querySelector(".lora-clip-range").value = row.querySelector(".lora-clip").value;
      row.querySelectorAll(".lora-trigger").forEach(function (check) { check.checked = false; });
    });
  }

  /* ---------- 出图尺寸编辑 ---------- */
  var RATIO_PRESETS = [
    { v: "1024x1024", a: 1, b: 1 },
    { v: "832x1248", a: 2, b: 3 },
    { v: "1248x832", a: 3, b: 2 },
    { v: "864x1152", a: 3, b: 4 },
    { v: "1152x864", a: 4, b: 3 },
    { v: "720x1280", a: 9, b: 16 },
    { v: "1280x720", a: 16, b: 9 },
    { v: "2688x1152", a: 21, b: 9 },
  ];

  function renderSize(d) {
    var saveBtn = $("saveSize");
    if (!d || d.width == null || d.height == null) {
      $("sizeMeta").textContent = "无法读取（当前工作流没有尺寸节点）";
      $("sizeW").value = "";
      $("sizeH").value = "";
      $("sizeRatio").value = "";
      saveBtn.disabled = true;
      return;
    }
    $("sizeMeta").textContent = (d.workflow || "当前工作流") + (d.aspect_ratio ? " · " + d.aspect_ratio : "");
    $("sizeW").value = d.width;
    $("sizeH").value = d.height;
    saveBtn.disabled = false;
    syncRatio(d.aspect_ratio || "");
  }

  function syncRatio(ar) {
    var w = parseInt($("sizeW").value, 10);
    var h = parseInt($("sizeH").value, 10);
    var sel = $("sizeRatio");
    sel.value = "";
    if (!w || !h) return;
    // 先按服务端返回的 aspect_ratio（如 "9:16 (Portrait Widescreen)"）匹配预设比例
    if (ar) {
      var m = String(ar).match(/^(\d+)\s*:\s*(\d+)/);
      if (m) {
        var a = Number(m[1]), b = Number(m[2]);
        for (var i = 0; i < RATIO_PRESETS.length; i++) {
          if (RATIO_PRESETS[i].a === a && RATIO_PRESETS[i].b === b) { sel.value = RATIO_PRESETS[i].v; return; }
        }
      }
    }
    // 否则按当前宽高精确匹配预设
    for (var j = 0; j < sel.options.length; j++) {
      var v = sel.options[j].value;
      if (!v) continue;
      var p = v.split("x");
      if (Number(p[0]) === w && Number(p[1]) === h) { sel.value = v; break; }
    }
  }

  function applyRatio() {
    var v = $("sizeRatio").value;
    if (!v) return;
    var p = v.split("x");
    $("sizeW").value = p[0];
    $("sizeH").value = p[1];
  }

  function saveSize() {
    var w = parseInt($("sizeW").value, 10);
    var h = parseInt($("sizeH").value, 10);
    if (!w || !h) { toast("请先填写宽和高"); return; }
    if (w < 64 || h < 64 || w > 4096 || h > 4096) { toast("宽高需在 64..4096 之间"); return; }
    apiPost("page/set-workflow-size", { width: w, height: h }).then(function (r) {
      toast(r.message || ("已保存 " + w + " × " + h));
      loadSize();
      loadStatus();
    }).catch(function (e) { toast("保存失败：" + (e.message || e)); });
  }

  function loadSize() {
    apiGet("page/workflow-size").then(renderSize).catch(function (e) {
      $("sizeMeta").textContent = e.message || "读取失败";
      $("saveSize").disabled = true;
    });
  }

  /* ---------- 历史 ---------- */
  function loadHistory(targetFile) {
    $("historyGrid").innerHTML = '<div class="empty">加载中…</div>';
    return apiGet("page/history", { limit: 600 }).then(function (data) {
      state.history = (data && data.items) || [];
      state.total = (data && data.total) || state.history.length;
      state.shown = 0;
      $("historyGrid").innerHTML = "";
      $("historyMeta").textContent = "共 " + state.total + " 张";
      if (!state.history.length) {
        $("historyGrid").innerHTML = '<div class="empty">暂无出图记录</div>';
        return;
      }
      renderMore();
      if (targetFile) {
        var targetIndex = state.history.findIndex(function (item) { return item.file === targetFile; });
        if (targetIndex < 0) {
          toast("已生成，但该图片未出现在当前历史列表中");
          return;
        }
        while (state.shown <= targetIndex && state.shown < state.history.length) renderMore();
        var cells = $("historyGrid").querySelectorAll(".h-cell");
        for (var i = 0; i < cells.length; i++) {
          if (cells[i].dataset.file === targetFile) {
            cells[i].scrollIntoView({ behavior: "smooth", block: "center" });
            openDrawer(state.history[targetIndex]);
            return;
          }
        }
        toast("历史已刷新，但未找到对应图片卡片");
      }
    }).catch(function (e) {
      $("historyGrid").innerHTML = '<div class="empty">加载失败：' + escapeHtml(e.message || e) + "</div>";
      throw e;
    });
  }

  function renderMore() {
    var grid = $("historyGrid");
    var slice = state.history.slice(state.shown, state.shown + PAGE_SIZE);
    slice.forEach(function (item) { grid.appendChild(historyCell(item)); });
    state.shown += slice.length;
    var btn = $("moreBtn");
    btn.hidden = state.shown >= state.history.length;
  }

  function historyCell(item) {
    var cell = document.createElement("div");
    cell.className = "h-cell";
    cell.dataset.file = item.file || "";
    var img = document.createElement("img");
    img.loading = "lazy";
    img.alt = item.file || "";
    cell.appendChild(img);
    if (!item.prompt) {
      var tag = document.createElement("span");
      tag.className = "h-tag";
      tag.textContent = "无记录";
      cell.appendChild(tag);
    }
    cell.addEventListener("click", function () { openDrawer(item); });
    // 缩略图
    apiGet("page/thumb", { file: item.file }).then(function (r) {
      if (r && r.data_url) img.src = r.data_url;
      else cell.style.opacity = "0.4";
    }).catch(function () { cell.style.opacity = "0.4"; });
    return cell;
  }

  /* ---------- 详情抽屉 ---------- */
  function openDrawer(item) {
    state.current = item;
    $("dTime").textContent = fmtTime(item.ts);
    $("dPrompt").textContent = item.prompt || "（未记录，历史遗留图片）";
    $("dWorkflow").textContent = item.workflow || "—";
    var models = Array.isArray(item.models) ? item.models : [];
    $("dModel").textContent = models.length ? models.map(function (model) {
      return (model.type ? model.type + "：" : "") + (model.name || "");
    }).filter(Boolean).join("、") : "未记录（旧历史或非标准加载器）";
    $("dLora").textContent = item.loras && item.loras.length ? item.loras.join("、") : "—";
    $("dSource").textContent = item.source || "—";
    $("dUser").textContent = item.user || "—";
    var img = $("dImg");
    img.src = "";
    img.alt = item.file || "";
    apiGet("page/image", { file: item.file }).then(function (r) {
      if (r && r.data_url) {
        img.src = r.data_url;
        $("dDownload").href = r.data_url;
        $("dDownload").download = item.file || "comfyui.png";
      }
    }).catch(function (e) { toast("读取原图失败：" + (e.message || e)); });
    $("drawerMask").hidden = false;
  }

  function closeDrawer() {
    $("drawerMask").hidden = true;
    $("dImg").src = "";
    state.current = null;
  }

  function fallbackCopy(text) {
    var ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.position = "fixed";
    ta.style.top = "-9999px";
    document.body.appendChild(ta);
    ta.focus();
    ta.setSelectionRange(0, ta.value.length);
    var ok = false;
    try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
    document.body.removeChild(ta);
    return ok;
  }

  function copyPrompt() {
    var text = state.current && state.current.prompt;
    if (!text) { toast("该图片没有记录提示词"); return; }
    var done = function () { toast("已复制"); };
    var fail = function () { toast("复制失败，请长按手动复制"); };
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(done).catch(function () {
        // iframe 失焦 / 非 https 等场景 Clipboard API 被拒时走兜底
        try { window.focus(); } catch (e) {}
        if (window.top && window.top !== window) { try { window.top.focus(); } catch (e) {} }
        fallbackCopy(text) ? done() : fail();
      });
    } else {
      fallbackCopy(text) ? done() : fail();
    }
  }

  function deleteCurrent() {
    var item = state.current;
    if (!item) return;
    if (!window.confirm("删除图片 " + (item.file || "") + " 及其记录？不可恢复。")) return;
    apiPost("page/delete", { file: item.file }).then(function () {
      toast("已删除");
      // 增量移除：不重置列表与「加载更多」状态，保持滚动位置
      var idx = -1;
      for (var i = 0; i < state.history.length; i++) {
        if (state.history[i].file === item.file) { idx = i; break; }
      }
      if (idx >= 0) {
        state.history.splice(idx, 1);
        state.total = Math.max(0, state.total - 1);
        state.shown = Math.max(0, state.shown - 1);
        var cells = $("historyGrid").querySelectorAll(".h-cell");
        if (cells[idx]) cells[idx].remove();
      }
      $("historyMeta").textContent = "共 " + state.total + " 张";
      if (!state.history.length) {
        $("historyGrid").innerHTML = '<div class="empty">暂无出图记录</div>';
        $("moreBtn").hidden = true;
      }
      closeDrawer();
      loadStatus();
    }).catch(function (e) { toast("删除失败：" + (e.message || e)); });
  }

  /* ---------- 全屏查看 ---------- */
  function ensureLightbox() {
    var lb = $("lightbox");
    if (lb) return lb;
    lb = document.createElement("div");
    lb.id = "lightbox";
    lb.hidden = true;
    lb.innerHTML = '<img alt="预览图" />';
    document.body.appendChild(lb);
    lb.addEventListener("click", function () {
      lb.hidden = true;
      lb.querySelector("img").src = "";
    });
    return lb;
  }

  function openLightbox() {
    var src = $("dImg").src;
    if (!src) return;
    var lb = ensureLightbox();
    lb.querySelector("img").src = src;
    lb.hidden = false;
  }

  function escapeHtml(s) {
    return String(s || "").replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }


  /* ================= 三页导航 ================= */
  var PANELS = ["txt2img", "img2img", "reverse"];
  var PANEL_TITLES = { txt2img: "文生图", img2img: "图生图", reverse: "反推" };

  function switchPanel(name) {
    if (PANELS.indexOf(name) < 0) name = "txt2img";
    state.panel = name;
    PANELS.forEach(function (p) {
      var panel = $("panel-" + p);
      if (panel) panel.hidden = (p !== name);
    });
    document.querySelectorAll(".nav-item").forEach(function (btn) {
      var active = btn.dataset.panel === name;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-selected", active ? "true" : "false");
    });
    try { window.localStorage.setItem("comfyui.panel", name); } catch (e) { /* ignore */ }
    if (name === "img2img") {
      loadI2iWorkflows().then(function () {
        return loadI2iModels();
      }).then(function () {
        if (!state.i2iLorasLoaded) return loadI2iLoras();
      });
    }
    if (name === "reverse") loadTagReverseInfo();
  }

  function restorePanel() {
    var saved = "";
    try { saved = window.localStorage.getItem("comfyui.panel") || ""; } catch (e) { saved = ""; }
    switchPanel(PANELS.indexOf(saved) >= 0 ? saved : "txt2img");
  }

  /* ================= 图片选择公共逻辑 ================= */
  function readFileAsDataUrl(file) {
    return new Promise(function (resolve, reject) {
      var reader = new FileReader();
      reader.onload = function () { resolve(String(reader.result || "")); };
      reader.onerror = function () { reject(new Error("读取本地图片失败")); };
      reader.readAsDataURL(file);
    });
  }

  function setSource(target, source) {
    state[target] = source || null;
    var isRev = target === "revSource";
    var preview = $(isRev ? "revPreview" : "i2iPreview");
    var img = $(isRev ? "revPreviewImg" : "i2iPreviewImg");
    var btn = $(isRev ? "revBtn" : "i2iBtn");
    if (!source) {
      preview.hidden = true;
      img.removeAttribute("src");
      if (btn) btn.disabled = true;
      if (isRev) $("revCopyAll").disabled = true;
      return;
    }
    preview.hidden = false;
    if (source.dataUrl) {
      img.src = source.dataUrl;
    } else {
      apiGet("page/thumb", { file: source.file, size: 512 }).then(function (data) {
        img.src = data.data_url;
      }).catch(function (e) {
        toast("预览加载失败：" + (e.message || e));
      });
    }
    if (btn) btn.disabled = false;
  }

  function loadPickerGrid(target) {
    var isRev = target === "revSource";
    var picker = $(isRev ? "revHistoryPicker" : "i2iHistoryPicker");
    var grid = $(isRev ? "revHistoryGrid" : "i2iHistoryGrid");
    picker.hidden = false;
    grid.innerHTML = '<div class="empty">加载历史…</div>';
    apiGet("page/history", { limit: 48 }).then(function (data) {
      var items = (data.items || []).slice(0, 48);
      grid.textContent = "";
      if (!items.length) {
        grid.innerHTML = '<div class="empty">还没有出图历史</div>';
        return;
      }
      items.forEach(function (item) {
        var cell = document.createElement("div");
        cell.className = "h-cell";
        cell.title = item.prompt || item.file;
        var img = document.createElement("img");
        img.alt = item.file;
        img.loading = "lazy";
        cell.appendChild(img);
        apiGet("page/thumb", { file: item.file, size: 256 }).then(function (thumb) {
          img.src = thumb.data_url;
        }).catch(function () { /* ignore */ });
        cell.addEventListener("click", function () {
          setSource(target, { file: item.file });
          picker.hidden = true;
        });
        grid.appendChild(cell);
      });
    }).catch(function (e) {
      grid.innerHTML = '<div class="empty">' + escapeHtml(e.message || "历史读取失败") + '</div>';
    });
  }

  function bindImagePicker(fileId, target, pickHistoryId, clearId, pickerId) {
    $(fileId).addEventListener("change", function (e) {
      var file = e.target.files && e.target.files[0];
      if (!file) return;
      if (file.size > 32 * 1024 * 1024) { toast("图片不能超过 32MB"); e.target.value = ""; return; }
      readFileAsDataUrl(file).then(function (dataUrl) {
        setSource(target, { dataUrl: dataUrl, name: file.name });
        $(pickerId).hidden = true;
      }).catch(function (err) {
        toast(err.message || "读取图片失败");
      }).finally(function () { e.target.value = ""; });
    });
    $(pickHistoryId).addEventListener("click", function () { loadPickerGrid(target); });
    $(clearId).addEventListener("click", function () {
      setSource(target, null);
      $(pickerId).hidden = true;
    });
  }

  /* ================= 停止任务 ================= */
  var CANCEL_STATUS = { canceled: "已停止", canceling: "正在停止…" };

  /** 让「停止」按钮跟随任务状态；busy 时才可点。 */
  function syncCancelButton(btnId, busy, pending) {
    var btn = $(btnId);
    if (!btn) return;
    btn.disabled = !busy || !!pending;
    if (!btn.dataset.idle) btn.dataset.idle = btn.textContent;
    btn.textContent = pending ? "正在停止…" : btn.dataset.idle;
  }

  /** 调后端 page/cancel；失败只 toast，不改状态（轮询会收敛）。 */
  function requestCancel(taskId, onPending, onError) {
    if (!taskId) { toast("当前没有正在执行的任务"); return Promise.resolve(null); }
    if (onPending) onPending();
    return apiPost("page/cancel", { task_id: taskId }).then(function (data) {
      var msg = (data && data.message) || "正在停止…";
      toast(msg);
      return data;
    }).catch(function (e) {
      toast(e.message || "停止请求失败");
      if (onError) onError();
      return null;
    });
  }

  function cancelDone(status, message) {
    return status === "canceled" ? (message || "已停止本次任务") : null;
  }

  /* ================= 通用任务轮询 ================= */
  function pollTask(taskId, onUpdate, opts) {
    opts = opts || {};
    var tries = 0;
    var errors = 0;
    function tick() {
      tries += 1;
      if (tries > (opts.maxTries || 900)) {
        onUpdate({ status: "failed", message: "状态轮询已达上限，请检查 ComfyUI 队列。" });
        return;
      }
      apiGet("page/generation-status", { task_id: taskId }).then(function (task) {
        errors = 0;
        if (task.status === "queued" || task.status === "generating" || task.status === "running" || task.status === "canceling") {
          onUpdate(task);
          window.setTimeout(tick, 1200);
          return;
        }
        onUpdate(task);
      }).catch(function (e) {
        errors += 1;
        if (errors < 3) { window.setTimeout(tick, 1800); return; }
        onUpdate({ status: "failed", message: (e.message || "读取任务状态失败") + "；请检查 ComfyUI 队列。" });
      });
    }
    tick();
  }

  /* ================= 图生图 ================= */
  function loadI2iWorkflows() {
    var meta = $("i2iWorkflowMeta");
    return apiGet("page/workflows").then(function (data) {
      var sel = $("i2iWorkflow");
      var keep = sel.value;
      sel.textContent = "";
      var head = document.createElement("option");
      head.value = "";
      head.textContent = "跟随当前工作流" + (data && data.current ? "（" + data.current + "）" : "");
      sel.appendChild(head);
      ((data && data.items) || []).forEach(function (item) {
        var opt = document.createElement("option");
        opt.value = item.file;
        opt.textContent = item.file;
        sel.appendChild(opt);
      });
      var exists = Array.prototype.some.call(sel.options, function (o) { return o.value === keep; });
      sel.value = exists ? keep : "";
      meta.textContent = sel.value ? ("本次使用 " + sel.value) : "本页不选则跟随当前工作流";
    }).catch(function (e) {
      meta.textContent = e.message || "工作流列表读取失败";
    });
  }

  function loadI2iModels(workflow) {
    var sel = $("i2iModel");
    var meta = $("i2iModelMeta");
    if (!sel || !meta) return Promise.resolve(null);
    var seq = ++state.i2iModelSeq;
    var keep = sel.value;
    var wf = typeof workflow === "string" ? workflow : ($("i2iWorkflow") ? $("i2iWorkflow").value : "");
    var params = {};
    if (wf) params.workflow = wf;
    meta.textContent = "读取模型候选中…";
    return apiGet("page/models", params).then(function (data) {
      if (seq !== state.i2iModelSeq) return null;
      state.i2iModels = (data && data.loaders) || [];
      sel.textContent = "";
      var head = document.createElement("option");
      head.value = "";
      head.textContent = "跟随工作流默认";
      sel.appendChild(head);
      var usable = 0;
      state.i2iModels.forEach(function (loader) {
        if (loader.error || !(loader.options || []).length) return;
        (loader.options || []).forEach(function (name) {
          var opt = document.createElement("option");
          opt.value = String(loader.node_id) + "||" + name;
          opt.textContent = name;
          sel.appendChild(opt);
          usable += 1;
        });
      });
      var exists = Array.prototype.some.call(sel.options, function (o) { return o.value === keep; });
      sel.value = exists ? keep : "";
      if (!usable) {
        meta.textContent = (data && data.error) || "当前工作流没有可选的 Checkpoint/UNet";
      } else if (sel.value) {
        meta.textContent = "本次使用 " + sel.value.split("||").slice(1).join("||");
      } else {
        var group = "";
        state.i2iModels.forEach(function (loader) {
          if (loader.error) return;
          if (loader.family_group && loader.family_group.length) group = loader.family_group.join(" / ");
          else if (loader.family) group = loader.family;
        });
        meta.textContent = "不选则用工作流里写好的模型（" + usable + " 个候选"
          + (group ? " · " + group + " 家族" : "") + "）";
      }
      return data;
    }).catch(function (e) {
      if (seq !== state.i2iModelSeq) return null;
      state.i2iModels = [];
      meta.textContent = e.message || "模型列表读取失败";
      return null;
    });
  }

  function currentI2iModel() {
    var sel = $("i2iModel");
    var raw = sel ? String(sel.value || "") : "";
    if (!raw) return null;
    var parts = raw.split("||");
    var nodeId = parts.shift() || "";
    var name = parts.join("||");
    if (!nodeId || !name) return null;
    return { node_id: nodeId, name: name };
  }

  function loadI2iLoras(workflow) {
    $("i2iLoraMeta").textContent = "读取 LoRA 候选…";
    var params = {};
    var wf = typeof workflow === "string" ? workflow : ($("i2iWorkflow") ? $("i2iWorkflow").value : "");
    if (wf) params.workflow = wf;
    return apiGet("page/loras", params).then(function (data) {
      state.i2iLoras = (data && data.items) || [];
      state.i2iLorasLoaded = true;
      if (data) {
        if (Number.isFinite(Number(data.strength_min))) state.loraStrengthMin = Number(data.strength_min);
        if (Number.isFinite(Number(data.strength_max))) state.loraStrengthMax = Number(data.strength_max);
      }
      renderLoraList("i2iLoraControls", "i2iLoraMeta", state.i2iLoras, data);
    }).catch(function (e) {
      state.i2iLoras = [];
      state.i2iLorasLoaded = false;
      $("i2iLoraMeta").textContent = e.message || "LoRA 列表读取失败";
      $("i2iLoraControls").innerHTML = '<div class="empty">' + escapeHtml(e.message || "LoRA 列表读取失败") + '</div>';
    });
  }

  function renderLoraList(boxId, metaId, items, data) {
    var box = $(boxId);
    var maxCount = Number((data && data.max_lora_count) || 4);
    box.textContent = "";
    if (data) {
      $(metaId).textContent = items.length
        ? ((data.workflow || "当前工作流") + " · " + items.length + " 个候选 · 本次最多 " + maxCount + " 个")
        : (!data.enabled ? "LoRA 控制未启用" : (!data.supported ? "当前工作流没有 LoRA 加载器" : "当前工作流没有 LoRA 候选"));
    }
    if (!items.length) {
      box.innerHTML = '<div class="empty">无 LoRA 可选。</div>';
      return;
    }
    items.forEach(function (item, index) {
      var card = document.createElement("div");
      card.className = "lora-row";
      card.dataset.loraIndex = String(index);
      var head = document.createElement("div");
      head.className = "lora-head";
      var label = document.createElement("label");
      label.className = "lora-name";
      var check = document.createElement("input");
      check.type = "checkbox";
      check.className = "lora-enabled";
      check.checked = !!item.default_active;
      check.setAttribute("aria-label", "本次启用 LoRA " + (item.display_name || item.name));
      var name = document.createElement("span");
      name.textContent = item.display_name || item.name;
      label.appendChild(check);
      label.appendChild(name);
      head.appendChild(label);
      card.appendChild(head);
      card.appendChild(makeStrengthControl("强度", item.default_strength, "lora-strength"));
      card.appendChild(makeStrengthControl("Clip strength", item.default_clip_strength, "lora-clip"));
      var triggers = item.trigger_options || [];
      if (triggers.length) {
        var wrap = document.createElement("div");
        wrap.className = "trigger-list";
        var title = document.createElement("div");
        title.className = "hint";
        title.textContent = "触发词（选中后本次注入提示词）";
        wrap.appendChild(title);
        triggers.forEach(function (trigger, triggerIndex) {
          var tl = document.createElement("label");
          tl.className = "trigger-option";
          var tc = document.createElement("input");
          tc.type = "checkbox";
          tc.className = "lora-trigger";
          tc.value = String(triggerIndex + 1);
          var ts = document.createElement("span");
          ts.textContent = trigger;
          tl.appendChild(tc);
          tl.appendChild(ts);
          wrap.appendChild(tl);
        });
        card.appendChild(wrap);
      }
      box.appendChild(card);
    });
  }

  function renderI2iResult(task) {
    var box = $("i2iResult");
    box.textContent = "";
    if (!task) return;
    box.className = "generation-result " + (task.status === "failed" ? "state-error" : task.status === "completed" ? "state-success" : task.status === "canceled" ? "state-warn" : "state-pending");
    var text = document.createElement("span");
    text.textContent = task.message || task.status || "";
    box.appendChild(text);
    if (task.status === "completed" && task.file) {
      var open = document.createElement("button");
      open.className = "btn btn-small";
      open.textContent = "在历史中查看";
      open.addEventListener("click", function () {
        open.disabled = true;
        switchPanel("txt2img");
        loadHistory(task.file).then(function () { loadStatus(); }).catch(function (e) {
          toast("打开历史详情失败：" + (e.message || e));
        }).finally(function () { open.disabled = false; });
      });
      box.appendChild(open);
    }
  }

  function submitImg2Img() {
    if (state.i2iBusy) return;
    var src = state.i2iSource;
    if (!src) { toast("请先选择源图片"); return; }
    if (!state.i2iLorasLoaded) { toast("LoRA 候选尚未加载，请稍候"); return; }
    // 描述可以留空：留空时沿用工作流自带的提示词，只按重绘力度改造原图。
    var prompt = $("i2iPrompt").value.trim();
    if (prompt.length > 4000) { toast("提示词最多 4000 字符"); return; }
    var denoiseRaw = $("i2iDenoise").value.trim();
    var denoise = Number(denoiseRaw);
    if (denoiseRaw === "" || !Number.isFinite(denoise)) { toast("请填写重绘力度（0–100）"); $("i2iDenoise").focus(); return; }
    if (denoise < 0 || denoise > 100) { toast("重绘力度范围 0%..100%：0 表示不重绘，100 表示完全重画"); $("i2iDenoise").focus(); return; }
    var width = $("i2iW").value.trim();
    var height = $("i2iH").value.trim();
    if (!!width !== !!height) { toast("宽高需同时填写，或都留空"); return; }
    var loras = collectLoraSelectionFrom("#i2iLoraControls .lora-row", state.i2iLoras);
    var maxCount = state.maxLoraCount || 4;
    if (loras.length > maxCount) { toast("最多选择 " + maxCount + " 个 LoRA"); return; }
    if (loras.some(function (item) {
      return !Number.isFinite(item.strength) || !Number.isFinite(item.clip_strength)
        || item.strength < state.loraStrengthMin || item.strength > state.loraStrengthMax
        || item.clip_strength < state.loraStrengthMin || item.clip_strength > state.loraStrengthMax;
    })) {
      toast("LoRA 权重必须是有效数字，范围 " + state.loraStrengthMin + ".." + state.loraStrengthMax);
      return;
    }
    var payload = { prompt: prompt, denoise: denoise, loras: loras };
    var wfSel = $("i2iWorkflow");
    var wf = wfSel ? String(wfSel.value || "") : "";
    if (wf) payload.workflow = wf;
    var modelSel = currentI2iModel();
    if (modelSel) payload.model = modelSel;
    if (src.file) payload.file = src.file;
    else payload.image = src.dataUrl;
    if (width && height) { payload.width = Number(width); payload.height = Number(height); }

    state.i2iBusy = true;
    state.i2iTaskId = null;
    state.i2iCancelPending = false;
    $("i2iBtn").disabled = true;
    $("i2iBtn").textContent = "提交中…";
    syncCancelButton("i2iCancel", true, false);
    renderI2iResult({ status: "pending", message: "已提交，正在重绘…" });
    apiPost("page/img2img", payload).then(function (result) {
      state.i2iTaskId = result.task_id || null;
      $("i2iBtn").textContent = "重绘中…";
      pollTask(result.task_id, function (task) {
        renderI2iResult(task);
        if (task.status !== "queued" && task.status !== "generating" && task.status !== "running" && task.status !== "canceling") {
          state.i2iBusy = false;
          state.i2iTaskId = null;
          state.i2iCancelPending = false;
          $("i2iBtn").disabled = !state.i2iSource;
          $("i2iBtn").textContent = "开始重绘";
          syncCancelButton("i2iCancel", false, false);
          loadStatus();
          loadHistory();
        }
      });
    }).catch(function (e) {
      state.i2iBusy = false;
      state.i2iTaskId = null;
      state.i2iCancelPending = false;
      $("i2iBtn").disabled = !state.i2iSource;
      $("i2iBtn").textContent = "开始重绘";
      syncCancelButton("i2iCancel", false, false);
      renderI2iResult({ status: "failed", message: e.message || "提交失败" });
    });
  }

  function resetImg2Img() {
    $("i2iPrompt").value = "";
    if ($("i2iModel")) $("i2iModel").value = "";
    if ($("i2iModelMeta")) $("i2iModelMeta").textContent = "不选则用工作流里写好的模型";
    $("i2iW").value = "";
    $("i2iH").value = "";
    $("i2iDenoise").value = "55";
    setSource("i2iSource", null);
    $("i2iResult").textContent = "";
    if (!state.i2iBusy) syncCancelButton("i2iCancel", false, false);
    $("i2iHistoryPicker").hidden = true;
    document.querySelectorAll("#i2iLoraControls .lora-row").forEach(function (row) {
      var item = state.i2iLoras[Number(row.dataset.loraIndex)] || {};
      row.querySelector(".lora-enabled").checked = !!item.default_active;
      row.querySelector(".lora-strength").value = String(Number(item.default_strength == null ? 1 : item.default_strength));
      row.querySelector(".lora-strength-range").value = row.querySelector(".lora-strength").value;
      row.querySelector(".lora-clip").value = String(Number(item.default_clip_strength == null ? 1 : item.default_clip_strength));
      row.querySelector(".lora-clip-range").value = row.querySelector(".lora-clip").value;
      row.querySelectorAll(".lora-trigger").forEach(function (c) { c.checked = false; });
    });
  }

  /* ================= 反推 ================= */
  function loadTagReverseInfo() {
    return apiGet("page/tag-reverse-info").then(function (data) {
      state.revInfo = data || {};
      var sel = $("revWorkflow");
      var keep = sel.value;
      sel.textContent = "";
      var opt0 = document.createElement("option");
      opt0.value = "";
      opt0.textContent = "内置 wd_reverse_api.json";
      sel.appendChild(opt0);
      (data.items || []).forEach(function (item) {
        var opt = document.createElement("option");
        opt.value = item.file;
        var suffix = item.missing ? "（缺失）" : (item.has_pause_node ? " · 自动剪枝" : "");
        opt.textContent = item.file + suffix;
        sel.appendChild(opt);
      });
      if (keep) sel.value = keep;
      else if (data.current && data.current !== "wd_reverse_api.json") sel.value = data.current;
      $("revApiQuery").checked = !!data.enable_api_query;
      $("revWorkflowMeta").textContent = (data.items || []).length + " 个工作流 · 超时 " + (data.timeout || 600) + " 秒";
    }).catch(function (e) {
      $("revWorkflowMeta").textContent = e.message || "反推工作流读取失败";
    });
  }

  function renderReverseResult(task) {
    var box = $("revResult");
    box.textContent = "";
    if (!task) return;
    box.className = "generation-result " + (task.status === "failed" ? "state-error" : task.status === "completed" ? "state-success" : task.status === "canceled" ? "state-warn" : "state-pending");
    var text = document.createElement("span");
    text.textContent = task.message || task.status || "";
    box.appendChild(text);
    if (task.status === "completed" && Number.isFinite(Number(task.elapsed))) {
      var meta = document.createElement("span");
      meta.className = "hint";
      meta.textContent = "耗时 " + task.elapsed + " 秒 · " + (task.workflow || "");
      box.appendChild(meta);
    }
  }

  function renderReverseCategories(task) {
    var card = $("revOutCard");
    var box = $("revCategories");
    var categories = (task && task.categories) || [];
    box.textContent = "";
    if (!categories.length) {
      card.hidden = true;
      $("revCopyAll").disabled = true;
      return;
    }
    card.hidden = false;
    var total = 0;
    categories.forEach(function (category) {
      var tags = category.tags || [];
      total += tags.length;
      var wrap = document.createElement("div");
      wrap.className = "tag-category";
      var head = document.createElement("div");
      head.className = "tag-category-head";
      var name = document.createElement("span");
      name.className = "tag-category-name";
      name.textContent = category.label || category.key;
      var count = document.createElement("span");
      count.className = "tag-category-count";
      count.textContent = tags.length + " 个";
      head.appendChild(name);
      head.appendChild(count);
      wrap.appendChild(head);
      if (!tags.length) {
        var empty = document.createElement("div");
        empty.className = "tag-empty";
        empty.textContent = "（无）";
        wrap.appendChild(empty);
      } else {
        var chips = document.createElement("div");
        chips.className = "tag-chips";
        tags.forEach(function (tag) {
          var chip = document.createElement("button");
          chip.type = "button";
          chip.className = "tag-chip";
          chip.textContent = tag;
          chip.title = "点击复制";
          chip.addEventListener("click", function () {
            var text = String(tag);
            fallbackCopy(text);
            chip.classList.add("copied");
            window.setTimeout(function () { chip.classList.remove("copied"); }, 900);
          });
          chips.appendChild(chip);
        });
        wrap.appendChild(chips);
      }
      box.appendChild(wrap);
    });
    $("revOutMeta").textContent = "共 " + total + " 个 tag · " + categories.length + " 个分类";
    $("revCopyAll").disabled = total === 0;
  }

  function submitTagReverse() {
    if (state.revBusy) return;
    var src = state.revSource;
    if (!src) { toast("请先选择要反推的图片"); return; }
    var payload = {
      workflow: $("revWorkflow").value || "",
      enable_api_query: $("revApiQuery").checked,
    };
    if (src.file) payload.file = src.file;
    else payload.image = src.dataUrl;

    state.revBusy = true;
    state.revTaskId = null;
    state.revCancelPending = false;
    $("revBtn").disabled = true;
    $("revBtn").textContent = "反推中…";
    syncCancelButton("revCancel", true, false);
    $("revOutCard").hidden = true;
    $("revCopyAll").disabled = true;
    renderReverseResult({ status: "pending", message: "已提交，正在反推…" });
    apiPost("page/tag-reverse", payload).then(function (result) {
      state.revTaskId = result.task_id || null;
      pollTask(result.task_id, function (task) {
        if (task.status === "queued" || task.status === "running" || task.status === "generating" || task.status === "canceling") {
          renderReverseResult(task);
          return;
        }
        state.revBusy = false;
        state.revTaskId = null;
        state.revCancelPending = false;
        $("revBtn").disabled = !state.revSource;
        $("revBtn").textContent = "开始反推";
        syncCancelButton("revCancel", false, false);
        renderReverseResult(task);
        if (task.status === "completed") {
          state.revLastTags = task.tags || [];
          renderReverseCategories(task);
        }
      });
    }).catch(function (e) {
      state.revBusy = false;
      state.revTaskId = null;
      state.revCancelPending = false;
      $("revBtn").disabled = !state.revSource;
      $("revBtn").textContent = "开始反推";
      syncCancelButton("revCancel", false, false);
      renderReverseResult({ status: "failed", message: e.message || "提交失败" });
    });
  }

  function copyAllReverseTags() {
    var tags = state.revLastTags || [];
    if (!tags.length) { toast("还没有可复制的 tag"); return; }
    fallbackCopy(tags.join(", "));
    toast("已复制 " + tags.length + " 个 tag");
  }

  /* ---------- 加载 ---------- */
  function loadStatus() {
    apiGet("page/status").then(renderStatus).catch(function () { renderStatus(null); });
  }
  function loadWorkflows() {
    apiGet("page/workflows").then(renderWorkflows).catch(function (e) {
      $("workflowList").innerHTML = '<div class="empty">加载失败</div>';
    });
  }
  function loadAll() {
    loadStatus();
    loadWorkflows();
    loadSize();
    loadModels();
    loadLoras();
    loadHistory();
    loadTagReverseInfo();
    loadI2iWorkflows().then(function () {
      return loadI2iModels();
    }).then(function () {
      state.i2iLorasLoaded = false;
      return loadI2iLoras();
    });
  }

  /* ---------- 启动 ---------- */
  function bindEvents() {
    $("refreshBtn").addEventListener("click", loadAll);
    $("moreBtn").addEventListener("click", renderMore);
    $("closeDrawer").addEventListener("click", closeDrawer);
    $("drawerMask").addEventListener("click", function (e) {
      if (e.target === $("drawerMask")) closeDrawer();
    });
    $("copyPrompt").addEventListener("click", copyPrompt);
    $("deleteImg").addEventListener("click", deleteCurrent);
    $("sizeRatio").addEventListener("change", applyRatio);
    $("sizeW").addEventListener("input", function () { syncRatio(""); });
    $("sizeH").addEventListener("input", function () { syncRatio(""); });
    $("saveSize").addEventListener("click", saveSize);
    $("generateBtn").addEventListener("click", submitGeneration);
    $("resetDrawBtn").addEventListener("click", resetDrawSelection);
    var dImg = $("dImg");
    dImg.title = "点击查看大图";
    dImg.addEventListener("click", openLightbox);

    document.querySelectorAll(".nav-item").forEach(function (btn) {
      btn.addEventListener("click", function () { switchPanel(btn.dataset.panel); });
    });

    bindImagePicker("i2iFile", "i2iSource", "i2iPickHistory", "i2iClear", "i2iHistoryPicker");
    bindImagePicker("revFile", "revSource", "revPickHistory", "revClear", "revHistoryPicker");
    $("generateCancel").addEventListener("click", function () {
      if (!state.generationTaskId || state.generationCancelPending) return;
      requestCancel(state.generationTaskId, function () {
        state.generationCancelPending = true;
        syncCancelButton("generateCancel", true, true);
      }, function () {
        state.generationCancelPending = false;
        syncCancelButton("generateCancel", state.generationBusy, false);
      });
    });
    $("i2iBtn").addEventListener("click", submitImg2Img);
    $("i2iCancel").addEventListener("click", function () {
      if (!state.i2iTaskId || state.i2iCancelPending) return;
      requestCancel(state.i2iTaskId, function () {
        state.i2iCancelPending = true;
        syncCancelButton("i2iCancel", true, true);
      }, function () {
        state.i2iCancelPending = false;
        syncCancelButton("i2iCancel", state.i2iBusy, false);
      });
    });
    $("i2iReset").addEventListener("click", resetImg2Img);
    $("revBtn").addEventListener("click", submitTagReverse);
    $("revCancel").addEventListener("click", function () {
      if (!state.revTaskId || state.revCancelPending) return;
      requestCancel(state.revTaskId, function () {
        state.revCancelPending = true;
        syncCancelButton("revCancel", true, true);
      }, function () {
        state.revCancelPending = false;
        syncCancelButton("revCancel", state.revBusy, false);
      });
    });
    $("revCopyAll").addEventListener("click", copyAllReverseTags);
    $("revWorkflow").addEventListener("change", function () {
      if ($("revWorkflow").value) { state.revInfo = state.revInfo || {}; }
    });
    $("i2iWorkflow").addEventListener("change", function () {
      var wf = String($("i2iWorkflow").value || "");
      $("i2iWorkflowMeta").textContent = wf ? ("本次使用 " + wf) : "本页不选则跟随当前工作流";
      state.i2iLorasLoaded = false;
      loadI2iModels(wf);
      loadI2iLoras(wf);
    });
    $("i2iModel").addEventListener("change", function () {
      var picked = currentI2iModel();
      var meta = $("i2iModelMeta");
      if (!meta) return;
      meta.textContent = picked ? ("本次使用 " + picked.name) : "不选则用工作流里写好的模型";
    });
  }

  function applyTheme(ctx) {
    var dark = !!(ctx && (ctx.isDark || (ctx.theme === "dark")));
    document.documentElement.setAttribute("data-theme", dark ? "dark" : "light");
  }

  function start() {
    if (!bridge) {
      document.body.innerHTML = '<div style="padding:24px">没有检测到 AstrBot Pages bridge，请从 AstrBot WebUI 插件页面进入。</div>';
      return;
    }
    bindEvents();
    var onCtx = bridge.onContext || bridge.onContextChange;
    if (typeof onCtx === "function") {
      try { onCtx(function (ctx) { applyTheme(ctx); }); } catch (e) { /* ignore */ }
    }
    bridge.ready().then(function (ctx) {
      if (ctx) { applyTheme(ctx); }
      restorePanel();
      loadAll();
    }).catch(function (e) {
      toast("初始化超时：" + (e.message || e));
      restorePanel();
      loadAll();
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", start);
  } else {
    start();
  }
})();
