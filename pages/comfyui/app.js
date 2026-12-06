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
      if (loader.filtered && loader.unknown_count) {
        var note = document.createElement("div");
        note.className = "hint model-note";
        note.textContent = "按工作流/模型名称过滤；另有 " + loader.unknown_count + " 个名称无法分类的候选未列出。";
        box.appendChild(note);
      } else if (loader.family === "unknown") {
        var unknown = document.createElement("div");
        unknown.className = "hint model-note";
        unknown.textContent = "未识别工作流类型，显示 ComfyUI 为此加载器提供的全部候选。";
        box.appendChild(unknown);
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
    var selected = [];
    document.querySelectorAll(".lora-row").forEach(function (row) {
      var enabled = row.querySelector(".lora-enabled");
      if (!enabled || !enabled.checked) return;
      selected.push({
        name: state.loras[Number(row.dataset.loraIndex)].name,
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
    box.className = "generation-result " + (result.status === "failed" ? "state-error" : result.status === "completed" ? "state-success" : "state-pending");
    var text = document.createElement("span");
    text.textContent = result.message || result.status || "";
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
      if (result.status === "queued" || result.status === "generating") {
        state.generationTimer = window.setTimeout(function () { pollGeneration(taskId); }, 1200);
      } else {
        state.generationBusy = false;
        $("generateBtn").disabled = false;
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
    });
  }

  function resetDrawSelection() {
    $("drawPrompt").value = "";
    document.querySelectorAll(".lora-row").forEach(function (row) {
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
      loadAll();
    }).catch(function (e) {
      toast("初始化超时：" + (e.message || e));
      loadAll();
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", start);
  } else {
    start();
  }
})();
