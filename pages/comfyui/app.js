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
    // v4.0.1 扩展状态
    workflowsData: null,
    generationDefaults: null,
    genDefaultsWorkflow: "",
    i2iDefaults: null,
    i2iDefaultsWorkflow: "",
    genDefaultsSeq: 0,
    i2iDefaultsSeq: 0,
    isAdmin: false,
    nativeStrictMode: true,
    nativeStrictReady: false,
    nativeStrictSaving: false,
    queueReqSeq: 0,
    queueRefreshing: false,
    queuePollTimer: null,
    queueData: null,
    histSelected: {},
    histSeq: 0,
    histLoading: false,
    histMoreLoading: false,
    histExporting: false,
    histBatchDeleting: false,
    filterDebounceTimer: null,
    revEdit: null,
    revFilter: "*",
    revLastTags: [],
    wfValidating: false,
    wfUploading: false,
    wfItemBusy: {},
    wfReturnFocus: null,
    dFavBusy: false,
    dMetaBusy: false,
    dRerunBusy: false,
    wfSwitching: false,
    genDefaultsInFlight: "",
    i2iDefaultsInFlight: "",
    drawerSeq: 0,
    favPending: {},
    // ComfyUI 本机进程启停
    comfyProcess: null,
    comfyProcessLoaded: false,
    comfyProcessError: "",
    comfyProcessBusy: "",
    comfyProcessSeq: 0,
    pollTimers: {},
    presets: [],
    activePresetNeg: "",
    freeVramBusy: false,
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

  function isPreflightData(value) {
    return !!(value && typeof value === "object" && !Array.isArray(value)
      && (Object.prototype.hasOwnProperty.call(value, "blocking")
        || Object.prototype.hasOwnProperty.call(value, "server_online")
        || Array.isArray(value.errors)
        || Array.isArray(value.warnings)));
  }

  function normalize(result, fallbackMessage) {
    if (result && typeof result === "object") {
      if (result.status === "error") throw new Error(result.message || fallbackMessage);
      if (result.status === "ok" && Object.prototype.hasOwnProperty.call(result, "data")) return result.data || {};
      // 旧式 bridge 包装 {ok:true,data}/{ok:false,error}；预检数据本身也带 ok 字段，必须排除。
      if (Object.prototype.hasOwnProperty.call(result, "ok") && !isPreflightData(result)) {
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

  function apiPost(endpoint, body, timeoutMs) {
    var limit = Number(timeoutMs) > 0 ? Number(timeoutMs) : 30000;
    return withTimeout(bridge.apiPost(endpoint, body || {}), limit, "请求 AstrBot WebUI 超时，请刷新后重试。").then(function (r) {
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
    var hasStatus = !!(st && typeof st === "object" && Object.keys(st).length);
    var badge = $("statusBadge");
    var alive = false;
    if (hasStatus) {
      alive = typeof st.online === "boolean" ? st.online : !!st.comfy_alive;
    }
    if (!hasStatus) {
      badge.textContent = "未检测";
      badge.className = "badge badge-unknown";
    } else if (alive) {
      badge.textContent = "ComfyUI 已连接";
      badge.className = "badge badge-ok";
    } else {
      badge.textContent = st && st.server ? "ComfyUI 未连接" : "未检测";
      badge.className = "badge badge-bad";
    }
    $("stServer").textContent = (st && st.server) || "—";
    $("stWorkflow").textContent = (st && st.workflow) || "—";
    $("stSize").textContent = st && st.width && st.height ? st.width + " × " + st.height : "—";
    $("stCount").textContent = st ? String(st.total_images || 0) : "—";
    state.isAdmin = !!(st && st.is_admin === true);
    var allWrap = $("queueAllWrap");
    if (allWrap) allWrap.hidden = !state.isAdmin;
    if ($("comfyFreeVramBtn")) $("comfyFreeVramBtn").hidden = !state.isAdmin;
    if ($("presetSaveBtn")) $("presetSaveBtn").hidden = !state.isAdmin;
    if ($("presetDelBtn")) $("presetDelBtn").hidden = !state.isAdmin;
    if ($("presetImportWrap")) $("presetImportWrap").hidden = !state.isAdmin;
    if ($("presetResetBtn")) $("presetResetBtn").hidden = !state.isAdmin;
    if ($("presetRoleHint")) $("presetRoleHint").hidden = state.isAdmin;
    if (!state.isAdmin && $("queueAll")) $("queueAll").checked = false;
    renderMonitor(st);
    syncStrictModeFromStatus(st, hasStatus);
    renderComfyProcess();
  }

  /* ---------- 严格原生图生图模式开关 ---------- */
  function renderStrictModeControls() {
    var cb = $("strictModeToggle");
    if (!cb) return;
    var enabled = state.nativeStrictMode !== false;
    cb.checked = enabled;
    cb.setAttribute("aria-checked", enabled ? "true" : "false");
    var editable = state.isAdmin && state.nativeStrictReady && !state.nativeStrictSaving;
    cb.disabled = !editable;
    var wrap = $("strictModeToggleWrap");
    if (wrap) {
      wrap.classList.toggle("is-disabled", !editable);
      if (!state.isAdmin) wrap.title = "当前账号仅可查看严格模式状态";
      else if (!state.nativeStrictReady) wrap.title = "正在读取当前配置…";
      else if (state.nativeStrictSaving) wrap.title = "正在保存严格模式开关…";
      else wrap.title = "切换严格原生图生图模式";
    }
    var txt = $("strictModeToggleText");
    if (txt) txt.textContent = state.nativeStrictSaving ? "保存中…" : (enabled ? "已开启" : "已关闭");
    var badge = $("strictModeBadge");
    if (badge) {
      badge.textContent = enabled ? "已开启" : "已关闭";
      badge.className = "badge " + (enabled ? "badge-ok" : "badge-unknown");
    }
  }

  function syncStrictModeFromStatus(st, hasStatus) {
    if (state.nativeStrictSaving) return;
    var meta = $("strictModeMeta");
    if (!hasStatus) {
      state.nativeStrictReady = false;
      renderStrictModeControls();
      if (meta) meta.textContent = "状态读取失败，严格模式开关暂不可用。";
      return;
    }
    if (typeof st.native_img2img_strict === "boolean") {
      state.nativeStrictMode = st.native_img2img_strict === true;
      state.nativeStrictReady = true;
      renderStrictModeControls();
      if (meta) {
        meta.textContent = state.isAdmin
          ? "当前值已保存到插件配置 workflow_settings.native_img2img_strict，切换后立即生效。"
          : "当前账号仅可查看；管理员可以修改严格模式开关。";
      }
      return;
    }
    state.nativeStrictReady = false;
    renderStrictModeControls();
    if (meta) meta.textContent = "后端未返回严格模式状态，请重载插件后重试。";
  }

  function toggleStrictMode() {
    var cb = $("strictModeToggle");
    if (!cb || state.nativeStrictSaving) return;
    if (!state.isAdmin || !state.nativeStrictReady) {
      cb.checked = state.nativeStrictMode !== false;
      return;
    }
    var previous = state.nativeStrictMode !== false;
    var desired = !!cb.checked;
    if (desired === previous) return;
    var meta = $("strictModeMeta");
    state.nativeStrictSaving = true;
    state.nativeStrictMode = desired;
    renderStrictModeControls();
    if (meta) meta.textContent = "正在保存到插件配置…";
    apiPost("page/set-strict-mode", { enabled: desired }).then(function (data) {
      state.nativeStrictSaving = false;
      state.nativeStrictReady = true;
      state.nativeStrictMode = (data && typeof data.native_img2img_strict === "boolean") ? data.native_img2img_strict : desired;
      renderStrictModeControls();
      if (meta) meta.textContent = "已保存到插件配置 workflow_settings.native_img2img_strict，立即生效。";
      toast(state.nativeStrictMode ? "严格原生图生图模式已开启" : "严格原生图生图模式已关闭（恢复旧版行为）");
    }).catch(function (err) {
      state.nativeStrictSaving = false;
      state.nativeStrictMode = previous;
      renderStrictModeControls();
      var msg = err && err.message ? err.message : String(err);
      if (meta) meta.textContent = "保存失败：" + msg;
      toast("严格模式开关保存失败：" + msg);
    });
  }

  /* ---------- 工作流 ---------- */
  function renderWorkflows(data) {
    state.workflowsData = data || {};
    var box = $("workflowList");
    var items = (data && data.items) || [];
    var current = (data && data.current) || "";
    if (!current) {
      for (var ci = 0; ci < items.length; ci++) {
        if (items[ci] && items[ci].is_current) { current = items[ci].file || ""; break; }
      }
    }
    renderWfModalList(data || {});
    if (!items.length) {
      box.innerHTML = '<div class="empty">工作流目录为空</div>';
      return;
    }
    box.innerHTML = "";
    items.forEach(function (wf) {
      var el = document.createElement("button");
      el.type = "button";
      el.className = "wf-item" + (wf.file === current ? " active" : "");
      el.dataset.file = wf.file || "";
      var name = document.createElement("div");
      name.className = "wf-name";
      name.textContent = wf.file;
      var meta = document.createElement("div");
      meta.className = "wf-meta";
      var parts = [fmtTime(wf.mtime), fmtSize(wf.size)];
      if (wf.node_count !== undefined && wf.node_count !== null) parts.push(wf.node_count + " 节点");
      if (wf.stage_count !== undefined && wf.stage_count !== null) parts.push(wf.stage_count + " 阶段");
      if (wf.valid === false || wf.error) {
        parts.push("无效：" + (wf.error || "解析失败"));
        meta.className = "wf-meta wf-invalid";
      }
      meta.textContent = parts.join(" · ");
      var cur = document.createElement("div");
      cur.className = "wf-current";
      cur.textContent = wf.file === current ? "● 当前使用" : "";
      el.appendChild(name);
      el.appendChild(meta);
      if (wf.file === current) el.appendChild(cur);
      if (wf.summary) el.title = String(wf.summary);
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
    if (state.wfSwitching) { toast("正在切换工作流，请稍候"); return Promise.resolve(false); }
    if (!window.confirm("切换当前工作流为：" + file + " ？")) return Promise.resolve(false);
    state.wfSwitching = true;
    return apiPost("page/switch-workflow", { file: file }).then(function (r) {
      toast(r.message || "已切换");
      setCurrentWorkflowIdentity(file);
      state.genDefaultsWorkflow = file;
      state.generationDefaults = null;
      loadGenerationDefaults(file);
      loadStatus();
      loadWorkflows({ skipDefaults: true });
      loadSize();
      loadModels();
      loadLoras();
      loadI2iWorkflows().then(function () {
        if (state.panel === "img2img") {
          state.i2iLorasLoaded = false;
          loadI2iModels();
          loadI2iLoras();
        }
        if (!i2iWorkflowValue()) loadI2iDefaults();
      });
      return true;
    }).catch(function (e) {
      toast("切换失败：" + (e.message || e));
      return false;
    }).finally(function () {
      state.wfSwitching = false;
    });
  }

  /* ---------- 队列 / 系统监控（v4.0.1） ---------- */
  var QUEUE_STATUS_TEXT = { queued: "排队中", generating: "生成中", running: "生成中", canceling: "正在取消", completed: "已完成", failed: "失败", canceled: "已取消" };
  function isActiveQueueStatus(status) {
    return status === "queued" || status === "generating" || status === "running" || status === "canceling";
  }
  function queueStatusClass(status) {
    if (status === "completed") return "q-status q-status-ok";
    if (status === "failed") return "q-status q-status-bad";
    if (status === "canceled") return "q-status q-status-warn";
    if (status === "canceling") return "q-status q-status-warn";
    if (status === "queued" || status === "generating" || status === "running") return "q-status q-status-active";
    return "q-status";
  }
  function finiteNumber(v) {
    if (v === null || v === undefined || v === "") return null;
    var n = Number(v);
    return isFinite(n) ? n : null;
  }
  function formatByteSize(bytes) {
    var n = finiteNumber(bytes);
    if (n === null || n < 0) return "—";
    if (n < 1024) return n + " B";
    var units = ["KB", "MB", "GB", "TB"];
    var i = -1;
    do { n = n / 1024; i++; } while (n >= 1024 && i < units.length - 1);
    return (n >= 100 ? n.toFixed(0) : n.toFixed(1)) + " " + units[i];
  }
  function formatDuration(seconds) {
    var n = finiteNumber(seconds);
    if (n === null || n < 0) return "—";
    n = Math.floor(n);
    if (n < 60) return n + " 秒";
    var m = Math.floor(n / 60);
    if (m < 60) return m + " 分 " + (n % 60) + " 秒";
    var h = Math.floor(m / 60);
    return h + " 小时 " + (m % 60) + " 分";
  }
  function freeTotalText(free, total) {
    var t = finiteNumber(total);
    var f = finiteNumber(free);
    if (t === null && f === null) return "—";
    return formatByteSize(f) + " / " + formatByteSize(t);
  }

  function paintRemote(remote) {
    var remoteBox = $("queueRemote");
    var ownBox = $("queueOwnRemote");
    if (!remote || typeof remote !== "object") {
      if (remoteBox) { remoteBox.textContent = "—"; remoteBox.title = ""; }
      if (ownBox) { ownBox.textContent = "—"; ownBox.title = ""; }
      return;
    }
    if (remote.online === false) {
      if (remoteBox) {
        remoteBox.textContent = "离线 / 不可用";
        remoteBox.title = remote.error ? String(remote.error) : "";
      }
      if (ownBox) { ownBox.textContent = "离线"; ownBox.title = remote.error ? String(remote.error) : ""; }
      return;
    }
    var running = finiteNumber(remote.running);
    var pending = finiteNumber(remote.pending);
    if (remoteBox) {
      remoteBox.textContent = (running === null ? 0 : running) + " / " + (pending === null ? 0 : pending);
      remoteBox.title = remote.error ? String(remote.error) : "";
    }
    var ownRunning = finiteNumber(remote.own_running);
    var ownPending = finiteNumber(remote.own_pending);
    if (ownBox) {
      ownBox.textContent = ownRunning === null && ownPending === null ? "—" : (ownRunning === null ? 0 : ownRunning) + " / " + (ownPending === null ? 0 : ownPending);
      ownBox.title = "";
    }
  }

  function pluginVersionText(st) {
    var v = st && st.version;
    if (typeof v === "string" || typeof v === "number") return String(v) || "—";
    if (v && typeof v === "object") {
      var pick = v.plugin !== undefined ? v.plugin : (v.plugin_version !== undefined ? v.plugin_version : (v.version !== undefined ? v.version : v.name));
      return pick === undefined || pick === null || pick === "" ? "—" : String(pick);
    }
    if (st && st.plugin_version !== undefined) return String(st.plugin_version);
    return "—";
  }

  function renderMonitorErrors(st) {
    var box = $("queueErrors");
    if (!box) return;
    var errors = [];
    if (st && Array.isArray(st.recent_errors)) {
      st.recent_errors.forEach(function (item) {
        if (item === null || item === undefined || item === "") return;
        if (typeof item === "string") errors.push(item);
        else if (typeof item === "object") {
          var time = item.time || item.ts || item.created_at || "";
          var msg = item.message || item.error || item.detail || JSON.stringify(item);
          errors.push((time ? "[" + fmtTime(time) + "] " : "") + msg);
        } else errors.push(String(item));
      });
    }
    if (st && st.remote_error) errors.push("远程队列：" + st.remote_error);
    if (st && st.error) errors.push(String(st.error));
    box.textContent = "";
    if (!errors.length) {
      box.textContent = "暂无错误";
      return;
    }
    var shown = errors.slice(-10);
    shown.forEach(function (text) {
      var div = document.createElement("div");
      div.className = "queue-error-item";
      div.textContent = text;
      box.appendChild(div);
    });
  }

  function renderMonitor(st) {
    var onlineBox = $("queueOnline");
    var has = !!(st && typeof st === "object");
    var online = has ? (typeof st.online === "boolean" ? st.online : (typeof st.comfy_alive === "boolean" ? st.comfy_alive : null)) : null;
    if (onlineBox) {
      onlineBox.textContent = online === true ? "在线" : (online === false ? "离线" : "未检测");
      onlineBox.className = "value " + (online === true ? "mon-online" : (online === false ? "mon-offline" : ""));
    }
    var versionBox = $("queueVersion");
    if (versionBox) versionBox.textContent = has ? pluginVersionText(st) : "—";
    var sys = has && st.system && typeof st.system === "object" ? st.system : {};
    var ramBox = $("queueRam");
    if (ramBox) ramBox.textContent = has ? freeTotalText(sys.ram_free, sys.ram_total) : "—";
    var devices = has && Array.isArray(st.devices) ? st.devices : [];
    var vramFree = null;
    var vramTotal = null;
    var deviceTexts = [];
    devices.forEach(function (d) {
      if (!d || typeof d !== "object") return;
      var f = finiteNumber(d.vram_free);
      var t = finiteNumber(d.vram_total);
      if (f !== null) vramFree = (vramFree === null ? 0 : vramFree) + f;
      if (t !== null) vramTotal = (vramTotal === null ? 0 : vramTotal) + t;
      var label = (d.index !== undefined && d.index !== null ? "#" + d.index + " " : "") + (d.name || d.type || "设备");
      deviceTexts.push(label + "：" + (f === null && t === null ? "显存 —" : "空闲 " + formatByteSize(f) + " / 总量 " + formatByteSize(t)) + (d.type ? "（" + d.type + "）" : ""));
    });
    if (vramFree === null && vramTotal === null) {
      vramFree = finiteNumber(sys.vram_free);
      vramTotal = finiteNumber(sys.vram_total);
    }
    var vramBox = $("queueVram");
    if (vramBox) {
      vramBox.textContent = has ? freeTotalText(vramFree, vramTotal) : "—";
      vramBox.title = deviceTexts.join("；");
    }
    var devBox = $("monDevices");
    if (devBox) {
      devBox.textContent = "";
      if (!deviceTexts.length) devBox.textContent = has ? "未检测到可用设备" : "设备信息尚未加载";
      else deviceTexts.forEach(function (text) {
        var line = document.createElement("div");
        line.textContent = text;
        devBox.appendChild(line);
      });
    }
    var queueObj = has ? (st.queue && typeof st.queue === "object" ? st.queue : st.remote) : null;
    paintRemote(queueObj);
    var activeBox = $("queuePluginActive");
    if (activeBox) {
      var plugin = has && st.plugin_tasks && typeof st.plugin_tasks === "object" ? st.plugin_tasks : null;
      var active = plugin ? plugin.active : null;
      if (typeof active === "number" || typeof active === "string") activeBox.textContent = active + " 个";
      else if (Array.isArray(active)) activeBox.textContent = active.length + " 个";
      else if (active === true) activeBox.textContent = "有任务运行";
      else if (active === false) activeBox.textContent = "0 个";
      else activeBox.textContent = "—";
    }
    var comfyBox = $("queueComfyVersion");
    if (comfyBox) {
      var cv = sys.comfyui_version || (has && st.comfyui_version) || (has && st.version && typeof st.version === "object" ? (st.version.comfyui || st.version.comfyui_version) : "");
      comfyBox.textContent = cv ? String(cv) : "—";
    }
    renderMonitorErrors(st);
  }

  function renderQueue(data) {
    data = data || {};
    var items = Array.isArray(data.items) ? data.items : [];
    var remote = data.remote && typeof data.remote === "object" ? data.remote : null;
    if (remote) paintRemote(remote);
    var limits = data.limits && typeof data.limits === "object" ? data.limits : {};
    var activeCount = finiteNumber(data.active);
    if (activeCount === null) {
      activeCount = 0;
      items.forEach(function (t) { if (t && isActiveQueueStatus(t.status)) activeCount++; });
    }
    var metaParts = ["进行中 " + activeCount];
    var per = finiteNumber(limits.max_per_user);
    var total = finiteNumber(limits.max_total);
    if (per !== null) metaParts.push("每人上限 " + per);
    if (total !== null) metaParts.push("总上限 " + total);
    var showAll = state.isAdmin === true && $("queueAll") && $("queueAll").checked;
    metaParts.push(showAll ? "范围：全部用户" : "范围：仅我的任务");
    var meta = $("queueMeta");
    if (meta) meta.textContent = metaParts.join(" · ");

    var list = $("queueList");
    if (!list) return;
    list.textContent = "";
    if (!items.length) {
      list.innerHTML = '<div class="empty">暂无任务</div>';
      return;
    }
    items.forEach(function (task) {
      if (!task || typeof task !== "object") return;
      var taskId = task.task_id !== undefined && task.task_id !== null && task.task_id !== "" ? String(task.task_id) : (task.id !== undefined && task.id !== null ? String(task.id) : "");
      var status = typeof task.status === "string" ? task.status : "";
      var item = document.createElement("div");
      item.className = "queue-item";
      item.dataset.taskId = taskId;

      var head = document.createElement("div");
      head.className = "queue-item-head";
      var idEl = document.createElement("span");
      idEl.className = "queue-id";
      idEl.textContent = taskId || "（无任务 ID）";
      var stEl = document.createElement("span");
      stEl.className = queueStatusClass(status);
      stEl.textContent = QUEUE_STATUS_TEXT[status] || status || "未知";
      head.appendChild(idEl);
      head.appendChild(stEl);
      item.appendChild(head);

      var fields = document.createElement("div");
      fields.className = "queue-fields";
      function addField(text) {
        if (!text) return;
        var f = document.createElement("span");
        f.className = "queue-field";
        f.textContent = text;
        fields.appendChild(f);
      }
      addField("类型：" + (task.kind || "—"));
      var ownerText = task.owner !== undefined && task.owner !== null && task.owner !== "" ? String(task.owner) : (state.isAdmin ? "未提供" : "本人");
      addField("任务所有者：" + ownerText);
      var pos = finiteNumber(task.queue_position);
      if (pos !== null) addField("排队位置：" + pos);
      addField("耗时：" + formatDuration(task.elapsed_seconds));
      if (task.created_at !== undefined && task.created_at !== null && task.created_at !== "") addField("创建：" + fmtTime(task.created_at));
      if (task.started_at !== undefined && task.started_at !== null && task.started_at !== "") addField("开始：" + fmtTime(task.started_at));
      item.appendChild(fields);

      if (task.message !== undefined && task.message !== null && String(task.message) !== "") {
        var msg = document.createElement("div");
        msg.className = "queue-msg";
        msg.textContent = String(task.message);
        item.appendChild(msg);
      }
      if (task.prompt) {
        var pr = document.createElement("div");
        pr.className = "queue-prompt hint";
        pr.textContent = "提示词：" + String(task.prompt).slice(0, 160) + (String(task.prompt).length > 160 ? "…" : "");
        item.appendChild(pr);
      }

      if (isActiveQueueStatus(status)) {
        var actions = document.createElement("div");
        actions.className = "queue-actions";
        var cancelBtn = document.createElement("button");
        cancelBtn.type = "button";
        cancelBtn.className = "btn btn-small btn-danger queue-cancel-btn";
        var canceling = status === "canceling";
        var busyCancel = !!(state.queueCancelBusy && state.queueCancelBusy[taskId]);
        cancelBtn.disabled = canceling || busyCancel;
        cancelBtn.textContent = canceling || busyCancel ? "正在停止…" : "停止任务";
        if (taskId) cancelBtn.addEventListener("click", function () { cancelQueueTask(task, cancelBtn); });
        actions.appendChild(cancelBtn);
        item.appendChild(actions);
      }
      list.appendChild(item);
    });
  }

  function renderQueueError(e) {
    var list = $("queueList");
    if (list && !state.queueData) list.innerHTML = '<div class="empty">队列读取失败：' + escapeHtml(e && e.message ? e.message : String(e)) + "</div>";
  }

  function queuePollingNeeded() {
    return state.panel === "queue" || state.generationBusy === true || state.i2iBusy === true || state.revBusy === true;
  }

  function stopQueuePollIfIdle() {
    if (!queuePollingNeeded() && state.queuePollTimer) {
      window.clearTimeout(state.queuePollTimer);
      state.queuePollTimer = null;
    }
  }

  function scheduleQueuePoll() {
    if (state.queuePollTimer) window.clearTimeout(state.queuePollTimer);
    state.queuePollTimer = window.setTimeout(function () {
      state.queuePollTimer = null;
      if (!queuePollingNeeded()) return;
      loadQueue(false).then(function () {
        if (queuePollingNeeded()) scheduleQueuePoll();
        else stopQueuePollIfIdle();
      });
    }, 5000);
  }

  function ensureQueuePoll() {
    if (!queuePollingNeeded()) return;
    if (state.queuePollTimer) return;
    loadQueue(false);
    scheduleQueuePoll();
  }

  function loadQueue(manual) {
    if (state.queueRefreshing) return Promise.resolve(state.queueData);
    state.queueRefreshing = true;
    var seq = ++state.queueReqSeq;
    var btn = $("queueRefresh");
    if (btn) { btn.disabled = true; btn.setAttribute("aria-busy", "true"); }
    var params = {};
    if (state.isAdmin === true && $("queueAll") && $("queueAll").checked) params.all = 1;
    return apiGet("page/queue", params).then(function (data) {
      if (seq !== state.queueReqSeq) return null;
      state.queueData = data || {};
      renderQueue(state.queueData);
      return data;
    }).catch(function (e) {
      if (seq === state.queueReqSeq) {
        if (manual) toast("刷新队列失败：" + (e.message || e));
        renderQueueError(e);
      }
    }).finally(function () {
      if (seq === state.queueReqSeq) {
        state.queueRefreshing = false;
        if (btn) { btn.disabled = false; btn.removeAttribute("aria-busy"); }
      }
    });
  }

  function refreshQueuePanel() {
    loadStatus();
    return loadQueue(true);
  }

  function cancelQueueTask(task, btn) {
    var taskId = task && (task.task_id !== undefined && task.task_id !== null && task.task_id !== "" ? task.task_id : task.id);
    if (!taskId) { toast("该任务缺少任务 ID，无法停止"); return; }
    if (!state.queueCancelBusy) state.queueCancelBusy = {};
    if (state.queueCancelBusy[taskId]) return;
    state.queueCancelBusy[taskId] = true;
    if (btn) {
      btn.disabled = true;
      btn.textContent = "正在停止…";
    }
    apiPost("page/cancel", { task_id: taskId }).then(function (r) {
      toast((r && r.message) || "已发送停止请求");
    }).catch(function (e) {
      toast("停止任务失败：" + (e.message || e));
    }).finally(function () {
      delete state.queueCancelBusy[taskId];
      if (state.panel === "queue" || queuePollingNeeded()) loadQueue(false);
      else if (btn && btn.parentNode) {
        var stillActive = isActiveQueueStatus(task.status) && task.status !== "canceling";
        if (stillActive) { btn.disabled = false; btn.textContent = "停止任务"; }
      }
    });
  }

  /* ---------- 工作流管理弹窗（v4.0.1） ---------- */
  function wfIssueText(item) {
    if (item === null || item === undefined) return "";
    if (typeof item === "string" || typeof item === "number") return String(item);
    if (typeof item === "object") {
      if (item.message) return String(item.message);
      if (item.error) return String(item.error);
      try { return JSON.stringify(item); } catch (e) { return String(item); }
    }
    return String(item);
  }
  function wfKeyBusy(key) {
    return !!(state.wfItemBusy && state.wfItemBusy[key]);
  }
  function wfIsBusy() {
    if (state.wfUploading === true || state.wfValidating === true) return true;
    var map = state.wfItemBusy || {};
    for (var k in map) {
      if (Object.prototype.hasOwnProperty.call(map, k) && map[k]) return true;
    }
    return false;
  }
  function syncWfFormButtons() {
    var busy = wfIsBusy();
    var ids = ["wfValidateBtn", "wfUploadBtn", "wfCloseBtn"];
    ids.forEach(function (id) {
      var el = $(id);
      if (el) el.disabled = busy;
    });
  }
  function workflowCurrentFile(data) {
    if (data && data.current) return String(data.current);
    if (data && Array.isArray(data.items)) {
      for (var i = 0; i < data.items.length; i++) {
        if (data.items[i] && data.items[i].is_current) return String(data.items[i].file || "");
      }
    }
    return currentWorkflowName();
  }
  function setWfMessage(text, kind) {
    var box = $("wfMsg");
    if (!box) return;
    if (!text) {
      box.hidden = true;
      box.textContent = "";
      box.className = "wf-msg hint";
      box.setAttribute("role", "status");
      return;
    }
    box.hidden = false;
    var cls = kind === "error" ? "state-error" : (kind === "ok" ? "state-ok" : (kind === "warn" ? "state-warn" : "state-pending"));
    box.className = "wf-msg " + cls;
    box.textContent = String(text);
    box.setAttribute("role", kind === "error" ? "alert" : "status");
  }
  function wfAnalysisInfo(data) {
    var raw = data && typeof data === "object" ? data : {};
    var analysis = raw.analysis && typeof raw.analysis === "object" ? raw.analysis : raw;
    var warnings = [];
    function addWarning(item) {
      var t = wfIssueText(item).trim();
      if (t && warnings.indexOf(t) < 0) warnings.push(t);
    }
    if (Array.isArray(raw.warnings)) raw.warnings.forEach(addWarning);
    if (analysis !== raw && Array.isArray(analysis.warnings)) analysis.warnings.forEach(addWarning);
    var invalid = raw.valid === false || raw.ok === false || analysis.valid === false;
    var errorText = "";
    if (analysis.error) { errorText = wfIssueText(analysis.error); invalid = true; }
    if (!errorText && raw.error) { errorText = wfIssueText(raw.error); invalid = true; }
    var parts = [];
    if (analysis.valid === true) parts.push("校验通过");
    else if (invalid) parts.push("校验未通过" + (errorText ? "：" + errorText : ""));
    if (invalid && analysis.valid === true && errorText) parts.push("错误：" + errorText);
    if (!invalid && errorText) parts.push("错误：" + errorText);
    var nc = analysis.node_count !== undefined ? analysis.node_count : (raw.node_count !== undefined ? raw.node_count : null);
    if (nc === null && Array.isArray(analysis.nodes)) nc = analysis.nodes.length;
    if (nc !== null && nc !== undefined) parts.push(nc + " 个节点");
    var sc = analysis.stage_count !== undefined ? analysis.stage_count : (raw.stage_count !== undefined ? raw.stage_count : null);
    if (sc === null && Array.isArray(analysis.stages)) sc = analysis.stages.length;
    if (sc !== null && sc !== undefined) parts.push(sc + " 个阶段");
    if (!parts.length) {
      if (typeof raw.summary === "string" && raw.summary.trim()) parts.push(raw.summary.trim().slice(0, 400));
      else parts.push(invalid ? "校验未通过" : "校验完成（服务端未返回详细分析）");
    }
    return { analysis: analysis, warnings: warnings, invalid: invalid || warnings.length > 0 && invalid, summary: parts.join(" · ") };
  }

  function renderWfModalList(data) {
    var box = $("wfList");
    if (!box) return;
    data = data || {};
    var items = Array.isArray(data.items) ? data.items : [];
    var current = workflowCurrentFile(data);
    var busy = wfIsBusy();
    box.textContent = "";
    if (!items.length) {
      box.innerHTML = '<div class="empty">暂无工作流，可在上方填写名称并上传 API 格式 JSON。</div>';
      return;
    }
    items.forEach(function (wf) {
      if (!wf || typeof wf !== "object") return;
      var file = wf.file || "";
      var row = document.createElement("div");
      row.className = "wf-row";
      row.dataset.file = file;
      var info = document.createElement("div");
      info.className = "wf-row-info";
      var name = document.createElement("div");
      name.className = "wf-name";
      name.textContent = file;
      info.appendChild(name);
      var meta = document.createElement("div");
      meta.className = "wf-meta hint";
      var parts = [];
      if (wf.mtime) parts.push(fmtTime(wf.mtime));
      if (wf.size !== undefined && wf.size !== null) parts.push(fmtSize(wf.size));
      if (wf.node_count !== undefined && wf.node_count !== null) parts.push(wf.node_count + " 个节点");
      if (wf.stage_count !== undefined && wf.stage_count !== null) parts.push(wf.stage_count + " 个阶段");
      if (wf.valid === true) parts.push("校验通过");
      if (wf.valid === false) parts.push("校验未通过");
      meta.textContent = parts.join(" · ") || "无附加信息";
      info.appendChild(meta);
      if (wf.error) {
        var err = document.createElement("div");
        err.className = "wf-meta wf-invalid";
        err.textContent = "无效：" + wfIssueText(wf.error);
        info.appendChild(err);
      }
      if (wf.summary) meta.title = String(wf.summary);
      var isCurrent = wf.is_current === true || (current && file === current);
      if (isCurrent) {
        var cur = document.createElement("div");
        cur.className = "wf-current-tag";
        cur.textContent = "● 当前使用";
        info.appendChild(cur);
      }
      row.appendChild(info);

      var actions = document.createElement("div");
      actions.className = "wf-row-actions";
      var vBtn = document.createElement("button");
      vBtn.type = "button";
      vBtn.className = "btn btn-small btn-ghost";
      vBtn.textContent = "校验";
      vBtn.title = "仅校验，不写入磁盘";
      vBtn.disabled = busy;
      vBtn.addEventListener("click", function () { validateWorkflowModal(wf, vBtn); });
      var rBtn = document.createElement("button");
      rBtn.type = "button";
      rBtn.className = "btn btn-small btn-ghost";
      rBtn.textContent = "重命名";
      rBtn.disabled = busy;
      rBtn.addEventListener("click", function () { renameWorkflowModal(wf, rBtn); });
      var dBtn = document.createElement("button");
      dBtn.type = "button";
      dBtn.className = "btn btn-small btn-danger";
      dBtn.textContent = "删除";
      dBtn.disabled = busy;
      if (isCurrent) dBtn.title = "当前工作流不可删除，请先切换到其他工作流";
      dBtn.addEventListener("click", function () { deleteWorkflowModal(wf, dBtn); });
      actions.appendChild(vBtn);
      actions.appendChild(rBtn);
      actions.appendChild(dBtn);
      row.appendChild(actions);
      box.appendChild(row);
    });
  }

  function openWfModal() {
    try { state.wfReturnFocus = document.activeElement || null; } catch (e) { state.wfReturnFocus = null; }
    $("wfModal").hidden = false;
    setWfMessage("", "");
    syncWfFormButtons();
    renderWfModalList(state.workflowsData || {});
    if (state.isAdmin !== true) setWfMessage("当前账号未标记为管理员；上传、重命名、删除等操作将由服务端鉴权，拒绝时在此显示原因。", "warn");
    var nameInput = $("wfName");
    if (nameInput && typeof nameInput.focus === "function") { try { nameInput.focus(); } catch (e) { /* ignore */ } }
    loadWorkflows({ skipDefaults: true });
  }

  function closeWfModal() {
    if (wfIsBusy()) { toast("工作流操作进行中，请稍候再关闭"); return; }
    if (!$("wfModal").hidden) $("wfModal").hidden = true;
    var target = state.wfReturnFocus;
    state.wfReturnFocus = null;
    if (target && typeof target.focus === "function") { try { target.focus(); } catch (e) { /* ignore */ } }
  }

  function readWfJsonFile(file) {
    if (!file) return;
    if (typeof FileReader === "undefined") {
      setWfMessage("当前浏览器不支持读取本地文件，请直接粘贴 JSON 文本。", "error");
      toast("浏览器不支持读取本地文件，请粘贴 JSON");
      return;
    }
    var reader = new FileReader();
    reader.onload = function () {
      $("wfJsonText").value = String(reader.result === undefined || reader.result === null ? "" : reader.result);
      var nameInput = $("wfName");
      if (nameInput && !String(nameInput.value || "").trim() && file.name) nameInput.value = file.name;
      setWfMessage("已读取 " + (file.name || "JSON 文件") + " 到文本框，可先校验或直接上传。", "ok");
    };
    reader.onerror = function () {
      var msg = "读取文件失败：" + (file.name || "未知文件");
      setWfMessage(msg, "error");
      toast(msg);
    };
    try { reader.readAsText(file); } catch (e) {
      var errMsg = "读取文件失败：" + (e.message || e);
      setWfMessage(errMsg, "error");
      toast(errMsg);
    }
  }

  function parseWfJsonText() {
    var text = String(($("wfJsonText") && $("wfJsonText").value) || "").trim();
    if (!text) throw new Error("请先粘贴工作流 JSON 文本或选择 JSON 文件");
    var parsed;
    try { parsed = JSON.parse(text); } catch (e) { throw new Error("JSON 解析失败：" + (e.message || e)); }
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) throw new Error("工作流 JSON 顶层需为对象（节点映射）");
    return parsed;
  }

  function validateWorkflowFromForm() {
    if (wfIsBusy()) { toast("已有工作流操作进行中，请稍候"); return; }
    var parsed;
    try { parsed = parseWfJsonText(); } catch (e) {
      setWfMessage(e.message, "error");
      toast(e.message);
      return;
    }
    state.wfValidating = true;
    var btn = $("wfValidateBtn");
    if (btn) btn.textContent = "校验中…";
    syncWfFormButtons();
    setWfMessage("正在校验工作流 JSON…", "pending");
    apiPost("page/workflow-validate", { workflow: parsed }).then(function (data) {
      var info = wfAnalysisInfo(data);
      var msg = "校验完成：" + info.summary;
      if (info.warnings.length) msg += "；警告：" + info.warnings.join("；");
      var kind = info.invalid ? "error" : (info.warnings.length ? "warn" : "ok");
      setWfMessage(msg, kind);
      toast(info.invalid ? "工作流校验未通过" : "工作流校验通过");
    }).catch(function (e) {
      setWfMessage("校验失败：" + (e.message || e), "error");
      toast("校验失败：" + (e.message || e));
    }).finally(function () {
      state.wfValidating = false;
      if (btn) btn.textContent = "校验 JSON";
      syncWfFormButtons();
    });
  }

  function uploadWorkflowFromForm() {
    if (wfIsBusy()) { toast("已有工作流操作进行中，请稍候"); return; }
    var name = String(($("wfName") && $("wfName").value) || "").trim();
    if (!name) {
      setWfMessage("请填写工作流文件名（例如 my_workflow.json）。", "error");
      toast("请填写工作流文件名");
      return;
    }
    if (name.indexOf("/") >= 0 || name.indexOf("\\") >= 0 || name.indexOf("..") >= 0) {
      setWfMessage("工作流文件名不能包含路径分隔符或 ..。", "error");
      toast("工作流文件名不合法");
      return;
    }
    var parsed;
    try { parsed = parseWfJsonText(); } catch (e) {
      setWfMessage(e.message, "error");
      toast(e.message);
      return;
    }
    var overwrite = !!($("wfUploadOverwrite") && $("wfUploadOverwrite").checked);
    var currentBefore = currentWorkflowName();
    state.wfUploading = true;
    var btn = $("wfUploadBtn");
    if (btn) btn.textContent = "上传中…";
    syncWfFormButtons();
    setWfMessage("正在上传工作流 " + name + "…", "pending");
    apiPost("page/workflow-upload", { name: name, workflow: parsed, overwrite: overwrite }).then(function (data) {
      var info = wfAnalysisInfo(data);
      var savedFile = data && data.file ? data.file : name;
      var msg = "已上传工作流：" + savedFile;
      if (data && data.backup) msg += "（旧文件备份：" + data.backup + "）";
      if (info.summary) msg += "；" + info.summary;
      if (info.warnings.length) msg += "；警告：" + info.warnings.join("；");
      setWfMessage(msg, info.invalid ? "error" : (info.warnings.length ? "warn" : "ok"));
      toast("工作流已上传：" + savedFile);
      $("wfName").value = "";
      $("wfJsonText").value = "";
      if ($("wfJsonFile")) $("wfJsonFile").value = "";
      if ($("wfUploadOverwrite")) $("wfUploadOverwrite").checked = false;
      var reloadDefaults = savedFile === currentBefore || name === currentBefore;
      refreshAfterWorkflowMutation(reloadDefaults);
    }).catch(function (e) {
      var msg = "上传失败：" + (e.message || e);
      setWfMessage(msg, "error");
      toast(msg);
    }).finally(function () {
      state.wfUploading = false;
      if (btn) btn.textContent = "上传工作流";
      syncWfFormButtons();
      if (!$("wfModal").hidden) renderWfModalList(state.workflowsData || {});
    });
  }

  function validateWorkflowModal(wf, btn) {
    if (!wf || !wf.file) return;
    if (wfIsBusy()) { toast("已有工作流操作进行中，请稍候"); return; }
    var file = wf.file;
    var key = "validate:" + file;
    if (!state.wfItemBusy) state.wfItemBusy = {};
    state.wfItemBusy[key] = true;
    renderWfModalList(state.workflowsData || {});
    setWfMessage("正在校验工作流 " + file + "…", "pending");
    apiPost("page/workflow-validate", { file: file }).then(function (data) {
      var info = wfAnalysisInfo(data);
      var msg = "校验结果（" + file + "）：" + info.summary;
      if (info.warnings.length) msg += "；警告：" + info.warnings.join("；");
      setWfMessage(msg, info.invalid ? "error" : (info.warnings.length ? "warn" : "ok"));
      toast(info.invalid ? "工作流校验未通过：" + file : "工作流校验通过：" + file);
      if (state.workflowsData && Array.isArray(state.workflowsData.items)) {
        var a = info.analysis || {};
        for (var i = 0; i < state.workflowsData.items.length; i++) {
          var item = state.workflowsData.items[i];
          if (!item || item.file !== file) continue;
          if (a.valid === true) { item.valid = true; delete item.error; }
          else if (a.valid === false) { item.valid = false; item.error = wfIssueText(a.error || a.message || "校验未通过"); }
          if (a.node_count !== undefined) item.node_count = a.node_count;
          else if (Array.isArray(a.nodes)) item.node_count = a.nodes.length;
          if (a.stage_count !== undefined) item.stage_count = a.stage_count;
          else if (Array.isArray(a.stages)) item.stage_count = a.stages.length;
          break;
        }
      }
      renderWorkflows(state.workflowsData || {});
    }).catch(function (e) {
      setWfMessage("校验失败（" + file + "）：" + (e.message || e), "error");
      toast("校验失败：" + (e.message || e));
    }).finally(function () {
      delete state.wfItemBusy[key];
      if (!$("wfModal").hidden) renderWfModalList(state.workflowsData || {});
    });
  }

  function renameWorkflowModal(wf, btn) {
    if (!wf || !wf.file) return;
    if (wfIsBusy()) { toast("已有工作流操作进行中，请稍候"); return; }
    if (typeof window.prompt !== "function") { toast("当前环境不支持输入重命名"); return; }
    var from = wf.file;
    var to = window.prompt("新的工作流文件名（含 .json）：", from);
    if (to === null) return;
    to = String(to).trim();
    if (!to || to === from) return;
    if (to.indexOf("/") >= 0 || to.indexOf("\\") >= 0 || to.indexOf("..") >= 0) {
      setWfMessage("工作流文件名不能包含路径分隔符或 ..。", "error");
      toast("工作流文件名不合法");
      return;
    }
    var key = "rename:" + from;
    var wasCurrent = workflowCurrentFile(state.workflowsData || {}) === from || !!(state.status && state.status.workflow === from);
    if (!state.wfItemBusy) state.wfItemBusy = {};
    state.wfItemBusy[key] = true;
    renderWfModalList(state.workflowsData || {});
    setWfMessage("正在重命名 " + from + " → " + to + "…", "pending");
    apiPost("page/workflow-rename", { from: from, to: to }).then(function (data) {
      var renamedTo = data && data.to ? data.to : to;
      var msg = "已重命名：" + (data && data.from ? data.from : from) + " → " + renamedTo;
      setWfMessage(msg, "ok");
      toast(msg);
      var reloadDefaults = wasCurrent || !!(data && data.current === true);
      if (reloadDefaults) setCurrentWorkflowIdentity(renamedTo);
      return refreshAfterWorkflowMutation(reloadDefaults);
    }).catch(function (e) {
      var msg = "重命名失败：" + (e.message || e);
      setWfMessage(msg, "error");
      toast(msg);
    }).finally(function () {
      delete state.wfItemBusy[key];
      syncWfFormButtons();
      if (!$("wfModal").hidden) renderWfModalList(state.workflowsData || {});
    });
  }

  function deleteWorkflowModal(wf, btn) {
    if (!wf || !wf.file) return;
    if (wfIsBusy()) { toast("已有工作流操作进行中，请稍候"); return; }
    var file = wf.file;
    var current = workflowCurrentFile(state.workflowsData || {});
    if ((current && file === current) || (state.status && state.status.workflow === file)) {
      var curMsg = "当前工作流不可删除：" + file + "，请先切换到其他工作流。";
      setWfMessage(curMsg, "warn");
      toast("当前工作流不可删除，请先切换");
      return;
    }
    if (!window.confirm("删除工作流 " + file + " ？服务端会保留一份备份。")) return;
    var key = "delete:" + file;
    if (!state.wfItemBusy) state.wfItemBusy = {};
    state.wfItemBusy[key] = true;
    renderWfModalList(state.workflowsData || {});
    setWfMessage("正在删除工作流 " + file + "…", "pending");
    apiPost("page/workflow-delete", { file: file }).then(function (data) {
      var msg = "已删除工作流：" + (data && data.file ? data.file : file);
      if (data && data.backup) msg += "（备份：" + data.backup + "）";
      setWfMessage(msg, "ok");
      toast(msg);
      return refreshAfterWorkflowMutation(false);
    }).catch(function (e) {
      var msg = "删除失败：" + (e.message || e);
      setWfMessage(msg, "error");
      toast(msg);
    }).finally(function () {
      delete state.wfItemBusy[key];
      syncWfFormButtons();
      if (!$("wfModal").hidden) renderWfModalList(state.workflowsData || {});
    });
  }

  function refreshAfterWorkflowMutation(reloadDefaults) {
    if (reloadDefaults) {
      state.genDefaultsWorkflow = currentWorkflowName();
      state.generationDefaults = null;
    }
    return loadWorkflows({ skipDefaults: true }).catch(function () {}).then(function () {
      var tasks = [loadStatus(), loadSize(), loadModels(), loadLoras(), loadI2iWorkflows()];
      if (reloadDefaults) tasks.push(loadGenerationDefaults(currentWorkflowName()));
      return Promise.all(tasks.map(function (p) {
        return p && typeof p.then === "function" ? p.catch(function () {}) : Promise.resolve();
      }));
    }).then(function () {
      if (reloadDefaults) maybeLoadGenerationDefaults();
      else if (currentWorkflowName()) maybeLoadGenerationDefaults();
      if (state.panel === "img2img") {
        state.i2iLorasLoaded = false;
        loadI2iModels();
        loadI2iLoras();
      }
      if (!i2iWorkflowValue()) maybeLoadI2iDefaults();
    });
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

  /* ---------- 参数覆盖（v4.0.1） ---------- */
  var PARAM_IDS = {
    gen: { seed: "genSeed", seedRandom: "genSeedRandom", steps: "genSteps", cfg: "genCfg", sampler: "genSampler", scheduler: "genScheduler", reset: "genParamReset", meta: "genParamMeta" },
    i2i: { seed: "i2iSeed", seedRandom: "i2iSeedRandom", steps: "i2iSteps", cfg: "i2iCfg", sampler: "i2iSampler", scheduler: "i2iScheduler", reset: "i2iParamReset", meta: "i2iParamMeta" }
  };

  function currentWorkflowName() {
    if (state.workflowsData && state.workflowsData.current) return String(state.workflowsData.current);
    if (state.status && state.status.workflow) return String(state.status.workflow);
    return "";
  }

  function setCurrentWorkflowIdentity(file) {
    var name = file ? String(file) : "";
    if (!state.workflowsData || typeof state.workflowsData !== "object") state.workflowsData = { current: name, items: [] };
    state.workflowsData.current = name;
    if (Array.isArray(state.workflowsData.items)) {
      state.workflowsData.items.forEach(function (item) {
        if (item && typeof item === "object") item.is_current = item.file === name;
      });
    }
    if (state.status && typeof state.status === "object") state.status.workflow = name;
  }

  function i2iWorkflowValue() {
    var sel = $("i2iWorkflow");
    return sel && typeof sel.value === "string" ? sel.value.trim() : "";
  }

  function fillParamSelect(sel, optionsList, currentValue, enabled) {
    if (!sel) return;
    sel.textContent = "";
    if (!enabled) {
      sel.disabled = true;
      sel.value = "";
      return;
    }
    sel.disabled = false;
    var list = Array.isArray(optionsList) ? optionsList.map(function (x) { return String(x); }) : [];
    var cur = currentValue === undefined || currentValue === null ? "" : String(currentValue);
    if (cur && list.indexOf(cur) < 0) list.unshift(cur);
    list.forEach(function (name) {
      var opt = document.createElement("option");
      opt.value = name;
      opt.textContent = name;
      sel.appendChild(opt);
    });
    sel.value = cur;
  }

  function applyParamDefaults(prefix, data) {
    var ids = PARAM_IDS[prefix];
    var meta = $(ids.meta);
    if (!data || typeof data !== "object" || (!data.params && !data.controls && !data.options)) {
      if (meta) meta.textContent = "未读取到工作流参数默认值（沿用工作流自身设置）";
      return false;
    }
    var controls = data.controls && typeof data.controls === "object" ? data.controls : {};
    var params = data.params && typeof data.params === "object" ? data.params : {};
    var options = data.options && typeof data.options === "object" ? data.options : {};
    function supported(key) { return controls[key] !== false; }
    var seedOk = supported("seed");
    var stepsOk = supported("steps");
    var cfgOk = supported("cfg");
    var samplerOk = supported("sampler_name");
    var schedOk = supported("scheduler");
    var seedEl = $(ids.seed);
    var stepsEl = $(ids.steps);
    var cfgEl = $(ids.cfg);
    seedEl.disabled = !seedOk;
    seedEl.value = !seedOk || params.seed === null || params.seed === undefined ? "" : String(params.seed);
    stepsEl.disabled = !stepsOk;
    stepsEl.value = !stepsOk || params.steps === null || params.steps === undefined ? "" : String(params.steps);
    cfgEl.disabled = !cfgOk;
    cfgEl.value = !cfgOk || params.cfg === null || params.cfg === undefined ? "" : String(params.cfg);
    $(ids.seedRandom).disabled = !seedOk;
    fillParamSelect($(ids.sampler), options.sampler_names, params.sampler_name, samplerOk);
    fillParamSelect($(ids.scheduler), options.schedulers, params.scheduler, schedOk);
    if (meta) {
      var wf = data.workflow || (prefix === "i2i" ? (i2iWorkflowValue() || currentWorkflowName()) : currentWorkflowName()) || "当前工作流";
      meta.textContent = wf + " · 已应用工作流默认参数（种子留空=随机）";
    }
    return true;
  }

  function invalidateParamControls(prefix, message) {
    var ids = PARAM_IDS[prefix];
    ["seed", "steps", "cfg"].forEach(function (key) {
      var el = $(ids[key]);
      if (!el) return;
      el.value = "";
      el.disabled = true;
    });
    ["sampler", "scheduler"].forEach(function (key) {
      var sel = $(ids[key]);
      if (!sel) return;
      sel.textContent = "";
      sel.value = "";
      sel.disabled = true;
    });
    if ($(ids.seedRandom)) $(ids.seedRandom).disabled = true;
    if ($(ids.meta)) $(ids.meta).textContent = message;
  }

  function loadGenerationDefaults(workflow) {
    var seq = ++state.genDefaultsSeq;
    var wf = typeof workflow === "string" ? workflow : currentWorkflowName();
    state.genDefaultsWorkflow = wf;
    state.genDefaultsInFlight = wf;
    if ($("genParamMeta")) $("genParamMeta").textContent = "读取当前工作流默认参数…";
    var params = wf ? { workflow: wf } : {};
    return apiGet("page/generation-defaults", params).then(function (data) {
      if (seq !== state.genDefaultsSeq) return null;
      state.genDefaultsInFlight = "";
      state.generationDefaults = data || {};
      applyParamDefaults("gen", data);
      return data;
    }).catch(function (e) {
      if (seq !== state.genDefaultsSeq) return null;
      state.genDefaultsInFlight = "";
      state.generationDefaults = null;
      invalidateParamControls("gen", "参数默认值读取失败：" + (e.message || e));
      return null;
    });
  }

  function maybeLoadGenerationDefaults() {
    var wf = currentWorkflowName();
    if (!wf) return;
    if (state.genDefaultsInFlight === wf && wf === state.genDefaultsWorkflow) return;
    if (wf !== state.genDefaultsWorkflow || !state.generationDefaults) loadGenerationDefaults(wf);
  }

  function loadI2iDefaults(workflow) {
    var seq = ++state.i2iDefaultsSeq;
    var wf = typeof workflow === "string" ? workflow : i2iWorkflowValue();
    state.i2iDefaultsWorkflow = wf;
    state.i2iDefaultsInFlight = wf;
    if ($("i2iParamMeta")) $("i2iParamMeta").textContent = "读取所选工作流默认参数…";
    var params = wf ? { workflow: wf } : {};
    return apiGet("page/generation-defaults", params).then(function (data) {
      if (seq !== state.i2iDefaultsSeq) return null;
      if (wf !== state.i2iDefaultsWorkflow) return null;
      state.i2iDefaultsInFlight = "";
      state.i2iDefaults = data || {};
      applyParamDefaults("i2i", data);
      return data;
    }).catch(function (e) {
      if (seq !== state.i2iDefaultsSeq) return null;
      state.i2iDefaultsInFlight = "";
      state.i2iDefaults = null;
      invalidateParamControls("i2i", "参数默认值读取失败：" + (e.message || e));
      return null;
    });
  }

  function maybeLoadI2iDefaults() {
    var wf = i2iWorkflowValue();
    if (state.i2iDefaultsInFlight === wf && wf === state.i2iDefaultsWorkflow) return;
    if (wf !== state.i2iDefaultsWorkflow || !state.i2iDefaults) loadI2iDefaults(wf);
  }

  function collectGenerationParams(prefix) {
    var ids = PARAM_IDS[prefix];
    var out = {};
    var seedEl = $(ids.seed);
    if (seedEl && !seedEl.disabled) {
      var rawSeed = String(seedEl.value == null ? "" : seedEl.value).trim();
      if (rawSeed === "") {
        out.seed = null;
      } else {
        if (!/^\d+$/.test(rawSeed)) throw new Error("种子需为 0 或正整数（留空表示随机）");
        var seed = Number(rawSeed);
        if (!Number.isFinite(seed) || seed < 0 || seed > 9007199254740991) throw new Error("种子超出可用范围（0..9007199254740991）");
        out.seed = seed;
      }
    }
    var stepsEl = $(ids.steps);
    if (stepsEl && !stepsEl.disabled) {
      var rawSteps = String(stepsEl.value == null ? "" : stepsEl.value).trim();
      if (rawSteps !== "") {
        if (!/^\d+$/.test(rawSteps)) throw new Error("步数需为整数");
        var steps = Number(rawSteps);
        if (steps < 1 || steps > 200) throw new Error("步数需在 1..200 之间");
        out.steps = steps;
      }
    }
    var cfgEl = $(ids.cfg);
    if (cfgEl && !cfgEl.disabled) {
      var rawCfg = String(cfgEl.value == null ? "" : cfgEl.value).trim();
      if (rawCfg !== "") {
        var cfg = Number(rawCfg);
        if (!Number.isFinite(cfg) || cfg < 0 || cfg > 50) throw new Error("CFG 需为 0..50 之间的数字");
        out.cfg = cfg;
      }
    }
    var samplerEl = $(ids.sampler);
    if (samplerEl && !samplerEl.disabled) {
      var sampler = String(samplerEl.value == null ? "" : samplerEl.value).trim();
      if (sampler) out.sampler_name = sampler;
    }
    var schedEl = $(ids.scheduler);
    if (schedEl && !schedEl.disabled) {
      var scheduler = String(schedEl.value == null ? "" : schedEl.value).trim();
      if (scheduler) out.scheduler = scheduler;
    }
    return out;
  }

  function randomSeedFor(prefix) {
    var ids = PARAM_IDS[prefix];
    var seedEl = $(ids.seed);
    if (!seedEl) return;
    if (seedEl.disabled) {
      toast("当前工作流不支持覆盖种子参数");
      return;
    }
    seedEl.value = "";
    toast("种子已留空：每次生成随机");
    try { if (seedEl.focus) seedEl.focus(); } catch (e) { /* ignore */ }
  }

  function resetParamsFor(prefix) {
    var data = prefix === "gen" ? state.generationDefaults : state.i2iDefaults;
    if (!data) {
      toast("工作流默认参数尚未加载，请稍后重试");
      return;
    }
    if (applyParamDefaults(prefix, data)) toast("已恢复工作流默认参数");
  }

  /* ---------- 预检（v4.0.1） ---------- */
  function formatPreflightItem(item) {
    if (item === null || item === undefined) return "";
    if (typeof item === "string") return item;
    if (typeof item === "number" || typeof item === "boolean") return String(item);
    if (typeof item === "object") {
      if (item.message) return String(item.message);
      if (item.error) return String(item.error);
      if (item.class_type || item.node_id !== undefined) {
        return "节点 " + (item.node_id !== undefined ? item.node_id : "?") + (item.class_type ? "（" + item.class_type + "）" : "") + "：" + (item.detail || item.reason || "错误");
      }
      try { return JSON.stringify(item); } catch (e) { return String(item); }
    }
    return String(item);
  }

  function pushUniqueText(list, text) {
    var s = String(text || "").trim();
    if (s && list.indexOf(s) < 0) list.push(s);
  }

  function collectNodeErrorTexts(nodeErrors) {
    var out = [];
    if (!nodeErrors) return out;
    if (Array.isArray(nodeErrors)) {
      nodeErrors.forEach(function (x) { pushUniqueText(out, formatPreflightItem(x)); });
      return out;
    }
    if (typeof nodeErrors === "object") {
      Object.keys(nodeErrors).forEach(function (nodeId) {
        var v = nodeErrors[nodeId];
        if (v === null || v === undefined) return;
        if (Array.isArray(v)) {
          v.forEach(function (m) { pushUniqueText(out, "节点 " + nodeId + "：" + formatPreflightItem(m)); });
        } else if (Array.isArray(v.errors)) {
          v.errors.forEach(function (m) { pushUniqueText(out, "节点 " + nodeId + (v.class_type ? "（" + v.class_type + "）" : "") + "：" + formatPreflightItem(m)); });
        } else {
          pushUniqueText(out, "节点 " + nodeId + (v.class_type ? "（" + v.class_type + "）" : "") + "：" + formatPreflightItem(v));
        }
      });
    }
    return out;
  }

  function buildPreflightGate(data) {
    var gate = { supported: isPreflightData(data), blocking: false, errors: [], warnings: [], message: "" };
    if (!gate.supported) return gate;
    var d = data || {};
    var hardErrors = [];
    var softWarnings = [];
    if (Array.isArray(d.errors)) d.errors.forEach(function (x) { pushUniqueText(hardErrors, formatPreflightItem(x)); });
    if (Array.isArray(d.warnings)) d.warnings.forEach(function (x) { pushUniqueText(softWarnings, formatPreflightItem(x)); });
    var extra = [];
    if (Array.isArray(d.missing_nodes)) d.missing_nodes.forEach(function (x) { pushUniqueText(extra, "缺失节点：" + formatPreflightItem(x)); });
    if (Array.isArray(d.missing_models)) d.missing_models.forEach(function (x) { pushUniqueText(extra, "缺失模型：" + formatPreflightItem(x)); });
    collectNodeErrorTexts(d.node_errors).forEach(function (x) { pushUniqueText(extra, x); });
    var blocking = d.blocking === true || d.ok === false || hardErrors.length > 0;
    if (blocking) {
      extra.forEach(function (x) { pushUniqueText(hardErrors, x); });
      if (!hardErrors.length) pushUniqueText(hardErrors, String(d.message || d.error || "预检未通过"));
    } else {
      extra.forEach(function (x) { pushUniqueText(softWarnings, x); });
    }
    gate.blocking = blocking;
    gate.errors = hardErrors;
    gate.warnings = softWarnings;
    gate.message = hardErrors[0] || softWarnings[0] || (blocking ? "预检未通过" : "");
    return gate;
  }

  function makePreflightList(items, className) {
    var ul = document.createElement("ul");
    ul.className = className;
    items.forEach(function (text) {
      var li = document.createElement("li");
      li.textContent = text;
      ul.appendChild(li);
    });
    return ul;
  }

  function renderPreflight(data, label) {
    var box = $("preflightBox");
    var gate = buildPreflightGate(data);
    if (!box) return gate;
    box.textContent = "";
    if (!gate.supported) {
      box.hidden = true;
      box.className = "preflight-box";
      return gate;
    }
    box.hidden = false;
    box.className = "preflight-box " + (gate.blocking ? "state-error" : (gate.warnings.length ? "state-warn" : "state-ok"));
    var title = document.createElement("div");
    title.className = "preflight-title";
    title.textContent = (label ? label + " · " : "") + (gate.blocking ? "预检未通过，未提交" : (gate.warnings.length ? "预检通过（有警告）" : "预检通过"));
    box.appendChild(title);
    if (gate.errors.length) box.appendChild(makePreflightList(gate.errors, "preflight-list preflight-errors"));
    if (gate.warnings.length) box.appendChild(makePreflightList(gate.warnings, "preflight-list preflight-warnings"));
    return gate;
  }

  function resetPreflightBox() {
    var box = $("preflightBox");
    if (box) {
      box.hidden = true;
      box.textContent = "";
      box.className = "preflight-box";
    }
  }

  function buildTxt2imgPreflight(prompt, loras, params) {
    var body = { prompt: prompt, loras: loras, params: params, img2img: false };
    var wf = currentWorkflowName();
    if (wf) body.workflow = wf;
    return body;
  }

  function buildI2iPreflight(payload) {
    var body = { prompt: payload.prompt, loras: payload.loras, params: payload.params, img2img: true };
    if (payload.workflow) body.workflow = payload.workflow;
    if (payload.denoise !== undefined) body.denoise = payload.denoise;
    if (payload.width !== undefined) body.width = payload.width;
    if (payload.height !== undefined) body.height = payload.height;
    return body;
  }

  function renderLiveProgress(prefix, task) {
    var wrap = $(prefix + "ProgressWrap"), fill = $(prefix + "ProgressFill"), text = $(prefix + "ProgressText"), prev = $(prefix + "ProgressPreview");
    if (!wrap) return;
    var active = task && (task.status === "queued" || task.status === "generating" || task.status === "running");
    var prog = task && task.progress && typeof task.progress === "object" ? task.progress : null;
    if (!active || !prog || (!prog.node_id && !prog.max_steps && !prog.preview)) {
      wrap.hidden = true;
      if (prev) { prev.hidden = true; prev.removeAttribute("src"); }
      return;
    }
    wrap.hidden = false;
    var pct = Number(prog.percent || 0);
    if (fill) fill.style.width = Math.max(0, Math.min(100, pct)) + "%";
    if (text) {
      var label = prog.node_title || prog.node_id || "执行中";
      text.textContent = prog.max_steps > 0 ? (label + " · " + prog.step + "/" + prog.max_steps + " (" + pct + "%)") : ("正在执行：" + label);
    }
    if (prev) {
      if (prog.preview) { prev.src = prog.preview; prev.hidden = false; }
      else { prev.hidden = true; }
    }
  }

  function renderBatchResults(files) {
    var grid = $("batchResultGrid");
    if (!grid) return;
    grid.textContent = "";
    if (!Array.isArray(files) || files.length < 1) { grid.hidden = true; return; }
    grid.hidden = false;
    files.forEach(function (file, idx) {
      var card = document.createElement("div"); card.className = "batch-card";
      var img = document.createElement("img"); img.alt = "结果 " + (idx + 1);
      apiGet("page/thumb", { file: file, size: 512 }).then(function (r) { if (r && r.data_url) img.src = r.data_url; }).catch(function () {});
      img.addEventListener("click", function () { loadHistory(file).catch(function () {}); });
      var acts = document.createElement("div"); acts.className = "batch-card-actions";
      var bI2i = document.createElement("button"); bI2i.type = "button"; bI2i.className = "btn btn-ghost"; bI2i.textContent = "图生图";
      bI2i.addEventListener("click", function () { setSource("i2iSource", { file: file }); switchPanel("img2img"); toast("已载入到图生图"); });
      var bRev = document.createElement("button"); bRev.type = "button"; bRev.className = "btn btn-ghost"; bRev.textContent = "反推";
      bRev.addEventListener("click", function () { setSource("revSource", { file: file }); switchPanel("reverse"); toast("已载入到反推页"); });
      var bView = document.createElement("button"); bView.type = "button"; bView.className = "btn btn-ghost"; bView.textContent = "详情";
      bView.addEventListener("click", function () { loadHistory(file).catch(function () {}); });
      acts.appendChild(bI2i); acts.appendChild(bRev); acts.appendChild(bView);
      card.appendChild(img); card.appendChild(acts); grid.appendChild(card);
    });
  }

  function renderGenerationResult(result) {
    renderLiveProgress("gen", result);
    if (result && Array.isArray(result.files) && result.files.length > 0 && (result.status === "completed" || result.status === "canceled")) {
      renderBatchResults(result.files);
    }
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
      state.generationTaskId = null;
      state.generationCancelPending = false;
      $("generateBtn").disabled = false;
      syncCancelButton("generateCancel", false, false);
      renderGenerationResult({ status: "failed", message: "状态轮询已达 18 分钟上限；请先确认 ComfyUI 队列，再提交新任务。" });
      stopQueuePollIfIdle();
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
        loadHistory().catch(function () { /* 历史刷新失败不影响生成结果 */ });
        stopQueuePollIfIdle();
      }
    }).catch(function (e) {
      state.generationPollErrors += 1;
      if (state.generationPollErrors < 3) {
        state.generationTimer = window.setTimeout(function () { pollGeneration(taskId); }, 1800);
        return;
      }
      state.generationBusy = false;
      state.generationCancelPending = false;
      state.generationTaskId = null;
      $("generateBtn").disabled = false;
      syncCancelButton("generateCancel", false, false);
      renderGenerationResult({ status: "failed", message: (e.message || "读取生成状态失败") + "；本次任务状态未知，请先检查 ComfyUI 队列。" });
      stopQueuePollIfIdle();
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
    var params;
    try {
      params = collectGenerationParams("gen");
    } catch (e) {
      toast("参数无效：" + (e.message || e));
      return;
    }
    var batchSel = $("genBatchCount");
    var batchCount = batchSel ? Math.max(1, Math.min(4, parseInt(batchSel.value, 10) || 1)) : 1;
    var payload = { prompt: prompt, loras: loras, params: params, batch_count: batchCount };
    if (state.activePresetNeg) payload.negative_extra = state.activePresetNeg;
    if ($("batchResultGrid")) { $("batchResultGrid").hidden = true; $("batchResultGrid").textContent = ""; }
    var preBody = buildTxt2imgPreflight(prompt, loras, params);
    var btn = $("generateBtn");
    state.submitting = true;
    state.generationCancelPending = false;
    btn.disabled = true;
    btn.textContent = "预检中…";
    syncCancelButton("generateCancel", false, false);
    ensureQueuePoll();
    apiPost("page/preflight", preBody).then(function (pre) {
      var gate = renderPreflight(pre, "文生图预检");
      if (gate.blocking) {
        var err = new Error(gate.message || "预检未通过，请根据提示修正后再提交。");
        err.preflightBlocked = true;
        throw err;
      }
      btn.textContent = "提交中…";
      syncCancelButton("generateCancel", true, false);
      return apiPost("page/generate", payload);
    }, function (e) {
      var pe = new Error("预检请求失败：" + (e.message || e));
      pe.preflightBlocked = true;
      throw pe;
    }).then(function (result) {
      if (!result || !result.task_id) throw new Error((result && result.message) || "服务端未返回任务 ID");
      state.generationTaskId = result.task_id;
      state.generationPollCount = 0;
      state.generationPollErrors = 0;
      state.generationCancelPending = false;
      state.generationBusy = true;
      syncCancelButton("generateCancel", true, false);
      renderGenerationResult(result);
      ensureQueuePoll();
      pollGeneration(result.task_id);
    }).catch(function (e) {
      renderGenerationResult({ status: "failed", message: e.message || "提交失败" });
      toast(e.message || "提交失败");
      state.generationTaskId = null;
      state.generationCancelPending = false;
      if (!state.generationBusy) stopQueuePollIfIdle();
    }).finally(function () {
      state.submitting = false;
      btn.textContent = "生成图片";
      btn.disabled = state.generationBusy;
      syncCancelButton("generateCancel", state.generationBusy, state.generationCancelPending);
    });
  }

  function resetDrawSelection() {
    $("drawPrompt").value = "";
    state.activePresetNeg = "";
    document.querySelectorAll("#loraControls .lora-row").forEach(function (row) {
      var item = state.loras[Number(row.dataset.loraIndex)] || {};
      row.querySelector(".lora-enabled").checked = !!item.default_active;
      row.querySelector(".lora-strength").value = String(Number(item.default_strength == null ? 1 : item.default_strength));
      row.querySelector(".lora-strength-range").value = row.querySelector(".lora-strength").value;
      row.querySelector(".lora-clip").value = String(Number(item.default_clip_strength == null ? 1 : item.default_clip_strength));
      row.querySelector(".lora-clip-range").value = row.querySelector(".lora-clip").value;
      row.querySelectorAll(".lora-trigger").forEach(function (check) { check.checked = false; });
    });
    if (state.generationDefaults) applyParamDefaults("gen", state.generationDefaults);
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

  /* ---------- 历史（v4.0.1 筛选 / 收藏 / 批量 / 导出） ---------- */
  function valueOfField(el, fallback) {
    if (!el) return fallback;
    return el.value === undefined || el.value === null ? fallback : String(el.value);
  }

  function historyParams(offset, limit) {
    var params = { limit: limit || PAGE_SIZE, offset: offset || 0 };
    var sort = valueOfField($("histSort"), "newest");
    params.sort = sort === "oldest" ? "oldest" : "newest";
    var q = valueOfField($("histQ"), "").trim();
    if (q) params.q = q;
    var wf = valueOfField($("histWorkflow"), "").trim();
    if (wf) params.workflow = wf;
    var model = valueOfField($("histModel"), "").trim();
    if (model) params.model = model;
    var source = valueOfField($("histSource"), "").trim();
    if (source) params.source = source;
    if ($("histFav") && $("histFav").checked) params.favorite = 1;
    return params;
  }

  function facetValue(item) {
    if (item === null || item === undefined) return "";
    if (typeof item === "string" || typeof item === "number") return String(item);
    if (typeof item === "object") {
      if (item.value !== undefined && item.value !== null) return String(item.value);
      if (item.name !== undefined && item.name !== null) return String(item.name);
      if (item.label !== undefined && item.label !== null) return String(item.label);
      if (item.file !== undefined && item.file !== null) return String(item.file);
    }
    return "";
  }

  var HISTORY_COMBO_DEFS = [
    { inputId: "histWorkflow", menuId: "histWorkflowMenu", toggleId: "histWorkflowToggle", key: "workflows" },
    { inputId: "histModel", menuId: "histModelMenu", toggleId: "histModelToggle", key: "models" },
    { inputId: "histSource", menuId: "histSourceMenu", toggleId: "histSourceToggle", key: "sources" }
  ];
  var historyCombos = {};
  var historyCombosDocBound = false;

  function getHistoryComboState(def) {
    var combo = historyCombos[def.inputId];
    if (!combo) {
      combo = {
        def: def,
        input: null,
        menu: null,
        toggle: null,
        values: [],
        shown: [],
        open: false,
        query: null,
        activeIndex: -1,
        typed: false,
        ignoreNextChange: false,
        bound: false
      };
      historyCombos[def.inputId] = combo;
    }
    if (!combo.input) combo.input = $(def.inputId);
    if (!combo.menu) combo.menu = $(def.menuId);
    if (!combo.toggle) combo.toggle = $(def.toggleId);
    return combo;
  }

  function historyComboField(combo) {
    var node = combo && combo.input;
    var fallback = node && node.parentNode ? node.parentNode : null;
    while (node && node.parentNode) {
      node = node.parentNode;
      if (node.classList && typeof node.classList.contains === "function" && node.classList.contains("hist-field")) return node;
    }
    return fallback;
  }

  function historyComboContains(combo, node) {
    if (!combo || !node) return false;
    if (node === combo.input || node === combo.menu || node === combo.toggle) return true;
    var field = historyComboField(combo);
    if (!field) return false;
    if (field === node) return true;
    if (typeof field.contains === "function") return field.contains(node);
    while (node) {
      if (node === field) return true;
      node = node.parentNode;
    }
    return false;
  }

  function updateHistoryComboAria(combo) {
    if (combo.input) {
      combo.input.setAttribute("aria-expanded", combo.open ? "true" : "false");
      if (combo.open && combo.activeIndex >= 0 && combo.shown[combo.activeIndex] !== undefined) {
        combo.input.setAttribute("aria-activedescendant", combo.def.menuId + "-option-" + combo.activeIndex);
      } else {
        combo.input.removeAttribute("aria-activedescendant");
      }
    }
    if (combo.toggle) combo.toggle.setAttribute("aria-expanded", combo.open ? "true" : "false");
  }

  function renderHistoryCombo(combo) {
    var menu = combo.menu;
    var q = combo.query === null || combo.query === undefined ? "" : String(combo.query).trim().toLowerCase();
    var shown = [];
    (combo.values || []).forEach(function (val) {
      if (q && String(val).toLowerCase().indexOf(q) === -1) return;
      shown.push(val);
    });
    combo.shown = shown;
    if (combo.activeIndex >= shown.length) combo.activeIndex = shown.length ? shown.length - 1 : -1;
    var current = combo.input ? String(combo.input.value || "").trim() : "";
    if (menu) {
      menu.textContent = "";
      menu.hidden = !combo.open;
      shown.forEach(function (val, idx) {
        var opt = document.createElement("button");
        opt.type = "button";
        opt.className = "hist-combo-option" + (idx === combo.activeIndex ? " is-active" : "");
        opt.id = combo.def.menuId + "-option-" + idx;
        opt.tabIndex = -1;
        opt.setAttribute("role", "option");
        opt.setAttribute("data-value", val);
        opt.setAttribute("aria-selected", val === current ? "true" : "false");
        opt.title = String(val);
        opt.textContent = val;
        menu.appendChild(opt);
      });
      if (!shown.length) {
        var empty = document.createElement("div");
        empty.className = "hist-combo-empty";
        empty.textContent = q ? "无匹配选项" : "暂无可选项";
        menu.appendChild(empty);
      }
    }
    updateHistoryComboAria(combo);
    if (combo.open && menu && !menu.hidden) positionHistoryComboMenu(combo);
  }

  function positionHistoryComboMenu(combo) {
    var menu = combo && combo.menu;
    if (!menu || menu.hidden) return;
    var docEl = document.documentElement || {};
    var viewportW = window.innerWidth || docEl.clientWidth || 0;
    var viewportH = window.innerHeight || docEl.clientHeight || 0;
    if (!viewportW) return;
    var margin = 12;
    menu.style.left = "";
    menu.style.right = "auto";
    menu.style.top = "";
    menu.style.bottom = "";
    menu.style.maxHeight = "";
    var rect = menu.getBoundingClientRect();
    if (!rect || !rect.width) return;
    var anchorEl = menu.parentNode;
    var anchor = anchorEl && anchorEl.getBoundingClientRect ? anchorEl.getBoundingClientRect() : rect;
    var offset = 0;
    if (rect.right > viewportW - margin) offset -= rect.right - (viewportW - margin);
    if (anchor.left + offset < margin) offset += margin - (anchor.left + offset);
    if (offset) menu.style.left = Math.round(offset) + "px";
    if (viewportH) {
      var belowSpace = viewportH - margin - anchor.bottom - 4;
      var aboveSpace = anchor.top - 4 - margin;
      if (rect.height > belowSpace && aboveSpace > belowSpace) {
        menu.style.top = "auto";
        menu.style.bottom = "calc(100% + 4px)";
        if (rect.height > aboveSpace) menu.style.maxHeight = Math.min(320, Math.max(96, Math.floor(aboveSpace))) + "px";
      } else if (rect.height > belowSpace) {
        menu.style.maxHeight = Math.min(320, Math.max(96, Math.floor(belowSpace))) + "px";
      }
    }
  }

  function closeHistoryCombo(combo) {
    if (!combo) return;
    combo.open = false;
    combo.activeIndex = -1;
    if (combo.menu) combo.menu.hidden = true;
    updateHistoryComboAria(combo);
  }

  function closeHistoryCombosExcept(except) {
    Object.keys(historyCombos).forEach(function (id) {
      var combo = historyCombos[id];
      if (combo && combo !== except && combo.open) closeHistoryCombo(combo);
    });
  }

  function openHistoryCombo(combo, mode) {
    if (!combo || !combo.input || !combo.menu) return;
    if (mode === "all") {
      combo.query = null;
      combo.typed = false;
      combo.activeIndex = -1;
    } else if (mode === "filter") {
      combo.query = String(combo.input.value || "");
      combo.typed = true;
      combo.activeIndex = -1;
    } else if (mode === "keep") {
      combo.activeIndex = -1;
    }
    closeHistoryCombosExcept(combo);
    combo.open = true;
    combo.menu.hidden = false;
    renderHistoryCombo(combo);
  }

  function moveHistoryComboActive(combo, delta) {
    var count = combo.shown.length;
    if (!count) {
      combo.activeIndex = -1;
      renderHistoryCombo(combo);
      return;
    }
    var idx = combo.activeIndex;
    if (idx < 0) idx = delta > 0 ? 0 : count - 1;
    else idx = (idx + delta + count) % count;
    combo.activeIndex = idx;
    renderHistoryCombo(combo);
    var opt = combo.menu && combo.menu.children ? combo.menu.children[idx] : null;
    if (opt && typeof opt.scrollIntoView === "function") {
      try { opt.scrollIntoView({ block: "nearest" }); } catch (e) { /* ignore */ }
    }
  }

  function commitHistoryFilterNow() {
    if (state.filterDebounceTimer) {
      window.clearTimeout(state.filterDebounceTimer);
      state.filterDebounceTimer = null;
    }
    reloadHistoryFromFilters();
  }

  function selectHistoryComboValue(combo, value) {
    if (!combo || !combo.input) return;
    combo.input.value = value;
    combo.query = null;
    combo.typed = false;
    combo.activeIndex = -1;
    combo.ignoreNextChange = true;
    closeHistoryCombo(combo);
    commitHistoryFilterNow();
  }

  function historyComboOptionFromEvent(e) {
    var node = e && e.target;
    while (node) {
      if (node.classList && typeof node.classList.contains === "function" && node.classList.contains("hist-combo-option")) return node;
      node = node.parentNode;
    }
    return null;
  }

  function historyComboOptionValue(opt) {
    if (!opt) return "";
    if (typeof opt.getAttribute === "function") {
      var attr = opt.getAttribute("data-value");
      if (attr !== null && attr !== undefined) return attr;
    }
    return opt.dataset && opt.dataset.value !== undefined ? opt.dataset.value : "";
  }

  function bindHistoryCombos() {
    HISTORY_COMBO_DEFS.forEach(function (def) {
      var combo = getHistoryComboState(def);
      if (!combo || combo.bound) return;
      combo.bound = true;
      combo.open = false;
      combo.activeIndex = -1;
      if (combo.menu) combo.menu.hidden = true;
      var input = combo.input;
      var menu = combo.menu;
      var toggle = combo.toggle;
      if (input) {
        input.setAttribute("role", "combobox");
        input.setAttribute("aria-autocomplete", "list");
        input.setAttribute("aria-haspopup", "listbox");
        input.setAttribute("aria-controls", def.menuId);
        input.addEventListener("focus", function () {
          combo.ignoreNextChange = false;
          openHistoryCombo(combo, "all");
        });
        input.addEventListener("click", function () {
          if (combo.typed) {
            if (!combo.open) openHistoryCombo(combo, "keep");
          } else {
            openHistoryCombo(combo, "all");
          }
        });
        input.addEventListener("input", function () {
          combo.typed = true;
          combo.ignoreNextChange = false;
          combo.query = String(input.value || "");
          combo.activeIndex = -1;
          if (!combo.open) openHistoryCombo(combo, "keep");
          else renderHistoryCombo(combo);
        });
        input.addEventListener("keydown", function (e) {
          var key = e && e.key;
          var code = e && e.keyCode;
          if (key === "ArrowDown" || code === 40) {
            if (e && typeof e.preventDefault === "function") e.preventDefault();
            if (!combo.open) openHistoryCombo(combo, combo.typed ? "keep" : "all");
            moveHistoryComboActive(combo, 1);
            return;
          }
          if (key === "ArrowUp" || code === 38) {
            if (e && typeof e.preventDefault === "function") e.preventDefault();
            if (!combo.open) openHistoryCombo(combo, combo.typed ? "keep" : "all");
            moveHistoryComboActive(combo, -1);
            return;
          }
          if (key === "Enter" || code === 13) {
            if (!combo.open) return;
            if (e && typeof e.preventDefault === "function") e.preventDefault();
            if (combo.activeIndex >= 0 && combo.activeIndex < combo.shown.length) {
              selectHistoryComboValue(combo, combo.shown[combo.activeIndex]);
            } else {
              closeHistoryCombo(combo);
            }
            return;
          }
          if (key === "Escape" || key === "Esc" || code === 27) {
            if (combo.open) {
              if (e && typeof e.preventDefault === "function") e.preventDefault();
              closeHistoryCombo(combo);
            }
          }
        });
        input.addEventListener("blur", function (e) {
          var next = e && e.relatedTarget;
          if (next && historyComboContains(combo, next)) return;
          closeHistoryCombo(combo);
        });
      }
      if (toggle) {
        toggle.addEventListener("click", function () {
          if (combo.open) {
            closeHistoryCombo(combo);
            return;
          }
          if (input && typeof input.focus === "function") input.focus();
          openHistoryCombo(combo, "all");
        });
      }
      if (menu) {
        menu.addEventListener("mousedown", function (e) {
          if (e && typeof e.preventDefault === "function") e.preventDefault();
        });
        menu.addEventListener("click", function (e) {
          var opt = historyComboOptionFromEvent(e);
          if (!opt) return;
          selectHistoryComboValue(combo, historyComboOptionValue(opt));
        });
      }
    });
    if (!historyCombosDocBound && document && typeof document.addEventListener === "function") {
      historyCombosDocBound = true;
      document.addEventListener("click", function (e) {
        Object.keys(historyCombos).forEach(function (id) {
          var combo = historyCombos[id];
          if (combo && combo.open && !historyComboContains(combo, e && e.target)) closeHistoryCombo(combo);
        });
      });
    }
  }

  function populateHistoryFacets(facets) {
    HISTORY_COMBO_DEFS.forEach(function (def) {
      var combo = getHistoryComboState(def);
      var f = facets && typeof facets === "object" && Array.isArray(facets[def.key]) ? facets[def.key] : [];
      var values = [];
      var seen = {};
      f.forEach(function (item) {
        var val = facetValue(item).trim();
        if (!val || seen[val]) return;
        seen[val] = true;
        values.push(val);
      });
      combo.values = values;
      renderHistoryCombo(combo);
    });
  }

  function resetHistoryCombos() {
    Object.keys(historyCombos).forEach(function (id) {
      var combo = historyCombos[id];
      if (!combo) return;
      combo.query = null;
      combo.typed = false;
      combo.activeIndex = -1;
      combo.ignoreNextChange = false;
      closeHistoryCombo(combo);
      renderHistoryCombo(combo);
    });
  }

  function selectedHistoryFiles() {
    var out = [];
    Object.keys(state.histSelected || {}).forEach(function (file) {
      if (state.histSelected[file]) out.push(file);
    });
    return out;
  }

  function updateHistorySelectionUI() {
    var files = selectedHistoryFiles();
    var selMeta = $("histSelMeta");
    if (selMeta) selMeta.textContent = files.length ? "已选 " + files.length + " 项" : "未选择";
    var delBtn = $("histBatchDelete");
    if (delBtn) delBtn.disabled = files.length === 0 || state.histBatchDeleting;
    var expBtn = $("histExport");
    if (expBtn) expBtn.disabled = state.histExporting || (files.length === 0 && state.history.length === 0);
  }

  function appendHistoryCells(items) {
    var grid = $("historyGrid");
    (items || []).forEach(function (item) { grid.appendChild(historyCell(item)); });
  }

  function removeNode(node) {
    if (!node) return;
    if (typeof node.remove === "function") node.remove();
    else if (node.parentNode && typeof node.parentNode.removeChild === "function") node.parentNode.removeChild(node);
  }

  function findHistoryTarget(targetFile, seq) {
    return new Promise(function (resolve) {
      function searchLoaded() {
        if (seq !== state.histSeq) { resolve(false); return; }
        var idx = -1;
        for (var i = 0; i < state.history.length; i++) {
          if (state.history[i].file === targetFile) { idx = i; break; }
        }
        if (idx >= 0) {
          var cells = $("historyGrid").querySelectorAll(".h-cell");
          var cell = null;
          for (var j = 0; j < cells.length; j++) {
            if (cells[j].dataset.file === targetFile) { cell = cells[j]; break; }
          }
          if (cell && typeof cell.scrollIntoView === "function") {
            try { cell.scrollIntoView({ behavior: "smooth", block: "center" }); } catch (e) { /* ignore */ }
          }
          openDrawer(state.history[idx]);
          resolve(true);
          return;
        }
        if (state.shown >= state.total || state.history.length >= 2000) {
          toast("已生成，但该图片未出现在当前历史筛选结果中");
          resolve(false);
          return;
        }
        apiGet("page/history", historyParams(state.history.length, PAGE_SIZE)).then(function (data) {
          if (seq !== state.histSeq) { resolve(false); return; }
          var more = data && Array.isArray(data.items) ? data.items : [];
          if (more.length) {
            state.history = state.history.concat(more);
            appendHistoryCells(more);
            state.shown = state.history.length;
          }
          var total = Number(data && data.total);
          if (Number.isFinite(total)) state.total = total;
          populateHistoryFacets(data && data.facets);
          $("historyMeta").textContent = "共 " + state.total + " 张";
          $("moreBtn").hidden = state.shown >= state.total || !more.length;
          if (!more.length) {
            toast("已生成，但该图片未出现在当前历史筛选结果中");
            resolve(false);
            return;
          }
          searchLoaded();
        }).catch(function (e) {
          toast("查找历史详情失败：" + (e.message || e));
          resolve(false);
        });
      }
      searchLoaded();
    });
  }

  function loadHistory(targetFile) {
    var seq = ++state.histSeq;
    state.histLoading = true;
    state.histMoreLoading = false;
    state.histSelected = {};
    var grid = $("historyGrid");
    grid.innerHTML = '<div class="empty">加载中…</div>';
    $("moreBtn").hidden = true;
    return apiGet("page/history", historyParams(0, PAGE_SIZE)).then(function (data) {
      if (seq !== state.histSeq) return null;
      state.history = data && Array.isArray(data.items) ? data.items : [];
      var total = Number(data && data.total);
      state.total = Number.isFinite(total) ? total : state.history.length;
      state.shown = state.history.length;
      populateHistoryFacets(data && data.facets);
      grid.textContent = "";
      $("historyMeta").textContent = "共 " + state.total + " 张";
      if (!state.history.length) {
        grid.innerHTML = '<div class="empty">暂无出图记录</div>';
        updateHistorySelectionUI();
        $("moreBtn").hidden = true;
        state.histLoading = false;
        return data;
      }
      appendHistoryCells(state.history);
      updateHistorySelectionUI();
      $("moreBtn").hidden = state.shown >= state.total;
      if (targetFile) {
        return findHistoryTarget(targetFile, seq).then(function (found) {
          state.histLoading = false;
          return found;
        }, function (e) {
          state.histLoading = false;
          throw e;
        });
      }
      state.histLoading = false;
      return data;
    }).catch(function (e) {
      if (seq === state.histSeq) {
        state.histLoading = false;
        state.histMoreLoading = false;
        state.history = [];
        state.total = 0;
        state.shown = 0;
        state.histSelected = {};
        if ($("historyMeta")) $("historyMeta").textContent = "加载失败";
        if ($("moreBtn")) $("moreBtn").hidden = true;
        grid.innerHTML = '<div class="empty">加载失败：' + escapeHtml(e.message || e) + "</div>";
        updateHistorySelectionUI();
      }
      throw e;
    });
  }

  function loadMoreHistory() {
    if (state.histLoading || state.histMoreLoading) return;
    if (state.shown >= state.total || state.history.length >= 2000) {
      $("moreBtn").hidden = true;
      return;
    }
    var seq = state.histSeq;
    state.histMoreLoading = true;
    var btn = $("moreBtn");
    btn.disabled = true;
    return apiGet("page/history", historyParams(state.history.length, PAGE_SIZE)).then(function (data) {
      if (seq !== state.histSeq) return null;
      var items = data && Array.isArray(data.items) ? data.items : [];
      if (items.length) {
        state.history = state.history.concat(items);
        appendHistoryCells(items);
        state.shown = state.history.length;
      }
      var total = Number(data && data.total);
      if (Number.isFinite(total)) state.total = total;
      populateHistoryFacets(data && data.facets);
      $("historyMeta").textContent = "共 " + state.total + " 张";
      $("moreBtn").hidden = state.shown >= state.total || !items.length;
      return data;
    }).catch(function (e) {
      toast("加载更多失败：" + (e.message || e));
    }).finally(function () {
      if (seq === state.histSeq) {
        state.histMoreLoading = false;
        btn.disabled = false;
      }
    });
  }

  function reloadHistoryFromFilters() {
    updateHistorySelectionUI();
    loadHistory().catch(function (e) { toast("筛选历史失败：" + (e.message || e)); });
  }

  function resetHistoryFilters() {
    if (state.filterDebounceTimer) window.clearTimeout(state.filterDebounceTimer);
    $("histQ").value = "";
    $("histWorkflow").value = "";
    $("histModel").value = "";
    $("histSource").value = "";
    resetHistoryCombos();
    $("histFav").checked = false;
    $("histSort").value = "newest";
    reloadHistoryFromFilters();
  }

  function paintFavButton(btn, fav) {
    if (!btn) return;
    btn.className = "hist-fav" + (fav ? " is-fav" : "");
    btn.textContent = fav ? "★" : "☆";
    btn.title = fav ? "取消收藏" : "收藏";
    btn.setAttribute("aria-label", fav ? "取消收藏" : "收藏");
    btn.setAttribute("aria-pressed", fav ? "true" : "false");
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

    var check = document.createElement("input");
    check.type = "checkbox";
    check.className = "hist-select";
    check.dataset.file = item.file || "";
    check.setAttribute("aria-label", "选择图片 " + (item.file || ""));
    check.title = "选择用于批量操作";
    check.checked = !!(state.histSelected && state.histSelected[item.file]);
    check.addEventListener("click", function (e) { if (e && e.stopPropagation) e.stopPropagation(); });
    check.addEventListener("change", function () {
      if (!state.histSelected) state.histSelected = {};
      if (check.checked) state.histSelected[item.file] = true;
      else delete state.histSelected[item.file];
      updateHistorySelectionUI();
    });
    cell.appendChild(check);

    var favBtn = document.createElement("button");
    favBtn.type = "button";
    favBtn.dataset.file = item.file || "";
    paintFavButton(favBtn, !!item.favorite);
    favBtn.addEventListener("click", function (e) {
      if (e && e.stopPropagation) e.stopPropagation();
      if (favBtn.disabled) return;
      toggleFavorite(item.file, !item.favorite, favBtn).catch(function () {});
    });
    cell.appendChild(favBtn);

    cell.addEventListener("click", function () { openDrawer(item); });
    // 缩略图
    apiGet("page/thumb", { file: item.file }).then(function (r) {
      if (r && r.data_url) img.src = r.data_url;
      else cell.style.opacity = "0.4";
    }).catch(function () { cell.style.opacity = "0.4"; });
    return cell;
  }

  function applyFavoriteState(file, fav) {
    (state.history || []).forEach(function (item) {
      if (item && item.file === file) item.favorite = !!fav;
    });
    if (state.current && state.current.file === file) state.current.favorite = !!fav;
    var favBtns = $("historyGrid").querySelectorAll(".hist-fav");
    for (var i = 0; i < favBtns.length; i++) {
      if (favBtns[i].dataset && favBtns[i].dataset.file === file) paintFavButton(favBtns[i], !!fav);
    }
    paintDrawerFavorite();
  }

  function toggleFavorite(file, next, sourceBtn) {
    if (!file) return Promise.resolve(null);
    if (!state.favPending || typeof state.favPending !== "object") state.favPending = {};
    if (state.favPending[file]) return state.favPending[file];
    if (sourceBtn) sourceBtn.disabled = true;
    var request = apiPost("page/favorite", { file: file, favorite: !!next }).then(function (data) {
      var fav = data && typeof data.favorite === "boolean" ? data.favorite : !!next;
      applyFavoriteState(file, fav);
      toast(fav ? "已收藏" : "已取消收藏");
      return data;
    }).catch(function (e) {
      toast("收藏操作失败：" + (e.message || e));
      throw e;
    }).finally(function () {
      if (state.favPending[file] === request) delete state.favPending[file];
      if (sourceBtn) sourceBtn.disabled = false;
    });
    state.favPending[file] = request;
    return request;
  }

  /* ---------- 详情抽屉（v4.0.1 参数 / 收藏 / 元数据 / 重跑） ---------- */
  function formatParamsText(params) {
    if (!params || typeof params !== "object") return "—";
    var parts = [];
    if (Object.prototype.hasOwnProperty.call(params, "seed")) {
      parts.push("seed=" + (params.seed === null || params.seed === undefined || params.seed === "" ? "随机" : params.seed));
    }
    if (params.steps !== undefined && params.steps !== null && params.steps !== "") parts.push("steps=" + params.steps);
    if (params.cfg !== undefined && params.cfg !== null && params.cfg !== "") parts.push("cfg=" + params.cfg);
    if (params.sampler_name) parts.push("采样器=" + params.sampler_name);
    if (params.scheduler) parts.push("调度器=" + params.scheduler);
    return parts.length ? parts.join(" · ") : "—";
  }

  function paintDrawerFavorite() {
    var btn = $("dFavorite");
    if (!btn) return;
    var item = state.current;
    var fav = !!(item && item.favorite);
    btn.disabled = !item || state.dFavBusy;
    btn.textContent = fav ? "★ 已收藏（点击取消）" : "☆ 收藏";
    btn.setAttribute("aria-pressed", fav ? "true" : "false");
  }

  function paintDrawerActionButtons() {
    var hasFile = !!(state.current && state.current.file);
    var metaBtn = $("dMeta");
    if (metaBtn) {
      metaBtn.disabled = !hasFile || state.dMetaBusy;
      metaBtn.textContent = state.dMetaBusy ? "准备元数据…" : "下载元数据 PNG";
    }
    var rerunBtn = $("dRerun");
    if (rerunBtn) {
      rerunBtn.disabled = !state.current || state.dRerunBusy;
      rerunBtn.textContent = state.dRerunBusy ? "处理中…" : "重跑（填入文生图）";
    }
  }

  function timestampStamp() {
    var d = new Date();
    function p(n) { return (n < 10 ? "0" : "") + n; }
    return String(d.getFullYear()) + p(d.getMonth() + 1) + p(d.getDate()) + "-" + p(d.getHours()) + p(d.getMinutes()) + p(d.getSeconds());
  }

  function triggerAnchorDownload(href, filename, revokeAfter) {
    var a = document.createElement("a");
    a.href = href;
    a.download = filename;
    a.style.display = "none";
    document.body.appendChild(a);
    a.click();
    removeNode(a);
    if (revokeAfter && typeof URL !== "undefined" && typeof URL.revokeObjectURL === "function") {
      window.setTimeout(function () { try { URL.revokeObjectURL(href); } catch (e) { /* ignore */ } }, 60000);
    }
  }

  function downloadDataUrl(filename, dataUrl) {
    triggerAnchorDownload(dataUrl, filename, false);
  }

  function downloadText(filename, text, mime) {
    var blob = null;
    try { blob = new Blob([text], { type: mime || "application/json;charset=utf-8" }); } catch (e) { blob = null; }
    if (blob && typeof URL !== "undefined" && typeof URL.createObjectURL === "function") {
      triggerAnchorDownload(URL.createObjectURL(blob), filename, true);
      return;
    }
    triggerAnchorDownload("data:" + (mime || "application/json") + ";charset=utf-8," + encodeURIComponent(text), filename, false);
  }

  function setParamSelectValue(sel, val) {
    if (!sel) return;
    var v = val === undefined || val === null ? "" : String(val);
    if (!v) return;
    var exists = false;
    var opts = sel.options || sel.children || [];
    for (var i = 0; i < opts.length; i++) {
      if (opts[i] && String(opts[i].value) === v) { exists = true; break; }
    }
    if (!exists) {
      var opt = document.createElement("option");
      opt.value = v;
      opt.textContent = v + "（历史）";
      sel.appendChild(opt);
    }
    sel.value = v;
  }

  function applyHistoryParamsToTxt2img(item) {
    var p = item.params && typeof item.params === "object" ? item.params : {};
    var ids = PARAM_IDS.gen;
    var hasDefaults = !!(state.generationDefaults && typeof state.generationDefaults === "object");
    var baselined = hasDefaults ? applyParamDefaults("gen", state.generationDefaults) : false;
    if (!baselined) {
      // 没有可用默认值时先清空旧编辑，避免缺失字段沿用上一张图/上一个工作流的参数
      invalidateParamControls("gen", "");
    }
    function has(key) { return Object.prototype.hasOwnProperty.call(p, key); }
    var seedEl = $(ids.seed);
    if (seedEl && has("seed")) {
      seedEl.disabled = false;
      seedEl.value = (p.seed !== undefined && p.seed !== null && p.seed !== "") ? String(p.seed) : "";
    }
    var stepsEl = $(ids.steps);
    if (stepsEl && p.steps !== undefined && p.steps !== null && p.steps !== "") {
      stepsEl.disabled = false;
      stepsEl.value = String(p.steps);
    }
    var cfgEl = $(ids.cfg);
    if (cfgEl && p.cfg !== undefined && p.cfg !== null && p.cfg !== "") {
      cfgEl.disabled = false;
      cfgEl.value = String(p.cfg);
    }
    var samplerEl = $(ids.sampler);
    var samplerVal = p.sampler_name || p.sampler || "";
    if (samplerEl && samplerVal) {
      samplerEl.disabled = false;
      setParamSelectValue(samplerEl, samplerVal);
    }
    var schedulerEl = $(ids.scheduler);
    var schedulerVal = p.scheduler || p.scheduler_name || "";
    if (schedulerEl && schedulerVal) {
      schedulerEl.disabled = false;
      setParamSelectValue(schedulerEl, schedulerVal);
    }
    var seedRandom = $(ids.seedRandom);
    if (seedRandom && seedEl) seedRandom.disabled = seedEl.disabled;
    $("drawPrompt").value = item.prompt || "";
    var meta = $(ids.meta);
    if (meta) meta.textContent = "已填入历史参数（" + (item.file || "历史记录") + "）" + (hasDefaults ? "" : "；工作流默认参数未就绪，仅填入历史参数") + "；LoRA 沿用当前选择，请确认后生成";
    resetPreflightBox();
  }

  function toggleCurrentFavorite() {
    var item = state.current;
    if (!item || !item.file || state.dFavBusy) return;
    state.dFavBusy = true;
    paintDrawerFavorite();
    toggleFavorite(item.file, !item.favorite, null).catch(function () {}).finally(function () {
      state.dFavBusy = false;
      paintDrawerFavorite();
    });
  }

  function downloadCurrentMetaPng() {
    if (state.dMetaBusy) return;
    var item = state.current;
    if (!item || !item.file) { toast("当前记录缺少文件名，无法导出元数据"); return; }
    state.dMetaBusy = true;
    paintDrawerActionButtons();
    apiPost("page/export-metadata", { file: item.file, format: "png" }).then(function (data) {
      var url = data && (data.data_url || data.dataUrl);
      if (!url) throw new Error((data && (data.message || data.error)) || "服务端未返回 PNG 元数据");
      var base = String(item.file || "comfyui").replace(/\.[^.]+$/, "");
      var filename = (base || "comfyui") + ".meta.png";
      downloadDataUrl(filename, url);
      toast("已下载元数据 PNG：" + filename);
    }).catch(function (e) {
      toast("下载元数据 PNG 失败：" + (e.message || e));
    }).finally(function () {
      state.dMetaBusy = false;
      paintDrawerActionButtons();
    });
  }

  function rerunCurrent() {
    if (state.dRerunBusy) return;
    var item = state.current;
    if (!item) return;
    var targetWorkflow = item.workflow || "";
    var current = currentWorkflowName();
    var needSwitch = !!(targetWorkflow && targetWorkflow !== current);
    var isAdmin = state.isAdmin === true;
    if (needSwitch && !isAdmin) {
      applyHistoryParamsToTxt2img(item);
      switchPanel("txt2img");
      if (typeof toast === "function") toast("已填入历史参数；该图片工作流为 " + targetWorkflow + "，当前为 " + current + "。普通用户不自动切换，请联系管理员切换后再生成");
      return;
    }
    if (!needSwitch) {
      applyHistoryParamsToTxt2img(item);
      switchPanel("txt2img");
      toast("已按历史记录填入文生图参数，请确认后生成");
      return;
    }
    if (!window.confirm("该图片使用工作流 " + targetWorkflow + "，当前为 " + current + "。先切换到 " + targetWorkflow + " 并填入参数？")) return;
    state.dRerunBusy = true;
    paintDrawerActionButtons();
    apiPost("page/switch-workflow", { file: targetWorkflow }).then(function (r) {
      toast((r && (r.message || r.data && r.data.message)) || ("已切换到工作流 " + targetWorkflow));
      setCurrentWorkflowIdentity(targetWorkflow);
      state.genDefaultsWorkflow = targetWorkflow;
      state.generationDefaults = null;
      // 等默认参数基线就绪后再写入历史参数，避免默认响应覆盖历史值
      return loadGenerationDefaults(targetWorkflow).then(function () {
        applyHistoryParamsToTxt2img(item);
        switchPanel("txt2img");
        toast("已切换到工作流 " + targetWorkflow + " 并填入历史参数，请确认后生成");
        loadStatus();
        loadWorkflows({ skipDefaults: true });
        loadSize();
        loadModels();
        loadLoras();
        loadI2iWorkflows().then(function () {
          if (state.panel === "img2img") {
            state.i2iLorasLoaded = false;
            loadI2iModels();
            loadI2iLoras();
          }
          if (!i2iWorkflowValue()) loadI2iDefaults();
        });
      });
    }).catch(function (e) {
      toast("切换工作流失败：" + (e.message || e));
    }).finally(function () {
      state.dRerunBusy = false;
      paintDrawerActionButtons();
    });
  }

  function openDrawer(item) {
    var seq = ++state.drawerSeq;
    state.current = item;
    state.dFavBusy = false;
    state.dMetaBusy = false;
    state.dRerunBusy = false;
    if ($("deleteImg")) $("deleteImg").disabled = false;
    var downloadLink = $("dDownload");
    if (downloadLink) {
      if (typeof downloadLink.removeAttribute === "function") downloadLink.removeAttribute("href");
      else downloadLink.href = "";
      downloadLink.download = item.file || "comfyui.png";
    }
    $("dTime").textContent = fmtTime(item.ts);
    $("dPrompt").textContent = item.prompt || "（未记录，历史遗留图片）";
    $("dWorkflow").textContent = item.workflow || "—";
    var models = Array.isArray(item.models) ? item.models : [];
    $("dModel").textContent = models.length ? models.map(function (model) {
      return (model.type ? model.type + "：" : "") + (model.name || "");
    }).filter(Boolean).join("、") : "未记录（旧历史或非标准加载器）";
    $("dLora").textContent = item.loras && item.loras.length ? (Array.isArray(item.loras) ? item.loras.join("、") : String(item.loras)) : "—";
    $("dSource").textContent = item.source || "—";
    $("dUser").textContent = item.user || "—";
    if ($("dParams")) $("dParams").textContent = formatParamsText(item.params);
    paintDrawerFavorite();
    paintDrawerActionButtons();
    var img = $("dImg");
    img.src = "";
    img.alt = item.file || "";
    if (item.file) {
      apiGet("page/image", { file: item.file }).then(function (r) {
        if (seq !== state.drawerSeq || state.current !== item) return;
        if (r && r.data_url) {
          img.src = r.data_url;
          $("dDownload").href = r.data_url;
          $("dDownload").download = item.file || "comfyui.png";
        } else {
          toast("读取原图失败：服务端未返回图片数据");
        }
      }).catch(function (e) {
        if (seq !== state.drawerSeq || state.current !== item) return;
        toast("读取原图失败：" + (e.message || e));
      });
    } else {
      toast("当前记录缺少文件名，无法读取原图");
    }
    $("drawerMask").hidden = false;
  }

  function closeDrawer() {
    state.drawerSeq++;
    $("drawerMask").hidden = true;
    $("dImg").src = "";
    state.current = null;
    paintDrawerFavorite();
    paintDrawerActionButtons();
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

  function writeClipboard(text, done, fail) {
    var okCb = function () { if (done) done(); };
    var failCb = function () { if (fail) fail(); };
    try {
      if (typeof navigator !== "undefined" && navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
        navigator.clipboard.writeText(text).then(okCb).catch(function () {
          // iframe 失焦 / 非 https 等场景 Clipboard API 被拒时走兜底
          try { window.focus(); } catch (e) {}
          if (window.top && window.top !== window) { try { window.top.focus(); } catch (e) {} }
          var ok = false;
          try { ok = fallbackCopy(text); } catch (e) { ok = false; }
          ok ? okCb() : failCb();
        });
        return;
      }
    } catch (e) { /* fall through */ }
    var okFallback = false;
    try { okFallback = fallbackCopy(text); } catch (e) { okFallback = false; }
    okFallback ? okCb() : failCb();
  }

  function copyPrompt() {
    var text = state.current && state.current.prompt;
    if (!text) { toast("该图片没有记录提示词"); return; }
    writeClipboard(text, function () { toast("已复制"); }, function () { toast("复制失败，请长按手动复制"); });
  }

  function historyEntryLabel(entry) {
    if (typeof entry === "string") return entry;
    if (entry && typeof entry === "object") {
      if (entry.file) return String(entry.file) + (entry.message ? "：" + entry.message : (entry.reason ? "：" + entry.reason : ""));
      if (entry.message) return String(entry.message);
    }
    return "未知错误";
  }

  function historyEntryFile(entry) {
    if (typeof entry === "string") return entry;
    if (entry && typeof entry === "object" && entry.file !== undefined && entry.file !== null) return String(entry.file);
    return "";
  }

  function normalizeDeletedFiles(data) {
    var raw = data && data.deleted;
    var out = [];
    function add(value) {
      if (Array.isArray(value)) { value.forEach(add); return; }
      var file = historyEntryFile(value);
      if (file && out.indexOf(file) < 0) out.push(file);
    }
    if (raw !== undefined && raw !== null && raw !== true) add(raw);
    return out;
  }

  function removeHistoryFile(file) {
    var idx = -1;
    for (var i = 0; i < state.history.length; i++) {
      if (state.history[i] && state.history[i].file === file) { idx = i; break; }
    }
    if (state.histSelected) delete state.histSelected[file];
    if (idx < 0) {
      if (state.current && state.current.file === file) closeDrawer();
      return false;
    }
    state.history.splice(idx, 1);
    state.total = Math.max(0, state.total - 1);
    state.shown = Math.max(0, state.shown - 1);
    var cells = $("historyGrid").querySelectorAll(".h-cell");
    var targetCell = null;
    for (var j = 0; j < cells.length; j++) {
      if (cells[j] && cells[j].dataset && cells[j].dataset.file === file) { targetCell = cells[j]; break; }
    }
    if (!targetCell && cells[idx]) targetCell = cells[idx];
    removeNode(targetCell);
    if (state.current && state.current.file === file) closeDrawer();
    $("historyMeta").textContent = "共 " + state.total + " 张";
    if (!state.history.length) {
      $("historyGrid").innerHTML = state.total > 0
        ? '<div class="empty">已加载的记录已删除，点击“加载更多”获取其余记录</div>'
        : '<div class="empty">暂无出图记录</div>';
    }
    $("moreBtn").hidden = state.shown >= state.total || state.total <= 0;
    return true;
  }

  function deleteSelectedHistory() {
    if (state.histBatchDeleting) return;
    var files = selectedHistoryFiles();
    if (!files.length) { toast("请先勾选要删除的图片"); return; }
    if (!window.confirm("删除选中的 " + files.length + " 张图片及其记录？不可恢复。")) return;
    state.histBatchDeleting = true;
    var btn = $("histBatchDelete");
    var oldText = btn.textContent || "批量删除";
    btn.textContent = "删除中…";
    updateHistorySelectionUI();
    apiPost("page/delete", { files: files, batch: true }).then(function (data) {
      var deletedFiles = normalizeDeletedFiles(data);
      var failed = data && Array.isArray(data.failed) ? data.failed : [];
      var skipped = data && Array.isArray(data.skipped) ? data.skipped : [];
      var msg;
      if (deletedFiles.length || failed.length || skipped.length) {
        msg = "已删除 " + deletedFiles.length + " 张";
        if (failed.length) msg += "，失败 " + failed.length + " 张（" + historyEntryLabel(failed[0]) + "）";
        if (skipped.length) msg += "，跳过 " + skipped.length + " 张" + (!failed.length ? "（" + historyEntryLabel(skipped[0]) + "）" : "");
      } else {
        msg = "批量删除未完成：" + ((data && (data.message || data.error)) || "服务端未确认删除，请刷新后重试");
      }
      toast(msg);
      // 只移除服务端明确确认删除的文件；失败/跳过的条目保留勾选和卡片
      deletedFiles.forEach(function (file) { removeHistoryFile(file); });
      updateHistorySelectionUI();
      if (deletedFiles.length) loadStatus();
    }).catch(function (e) {
      toast("批量删除失败：" + (e.message || e));
    }).finally(function () {
      state.histBatchDeleting = false;
      btn.textContent = oldText;
      updateHistorySelectionUI();
    });
  }

  function exportHistoryMetadata() {
    if (state.histExporting) return;
    var files = selectedHistoryFiles();
    if (!files.length) {
      files = (state.history || []).map(function (x) { return x.file; }).filter(Boolean);
    }
    if (!files.length) { toast("没有可导出的历史记录"); return; }
    state.histExporting = true;
    var btn = $("histExport");
    var oldText = btn.textContent || "导出元数据 JSON";
    btn.textContent = "导出中…";
    updateHistorySelectionUI();
    apiPost("page/export-metadata", { files: files, format: "json" }).then(function (data) {
      var items = data && Array.isArray(data.items) ? data.items : [];
      var filename = "comfyui-metadata-" + timestampStamp() + ".json";
      downloadText(filename, JSON.stringify({ items: items }, null, 2), "application/json;charset=utf-8");
      toast("已导出 " + items.length + " 条元数据：" + filename);
    }).catch(function (e) {
      toast("导出元数据失败：" + (e.message || e));
    }).finally(function () {
      state.histExporting = false;
      btn.textContent = oldText;
      updateHistorySelectionUI();
    });
  }

  function deleteCurrent() {
    var item = state.current;
    if (!item || !item.file) return;
    var btn = $("deleteImg");
    if (btn && btn.disabled) return;
    if (!window.confirm("删除图片 " + (item.file || "") + " 及其记录？不可恢复。")) return;
    if (btn) btn.disabled = true;
    apiPost("page/delete", { file: item.file }).then(function (data) {
      var deletedFiles = normalizeDeletedFiles(data);
      if (data && data.deleted === true) deletedFiles.push(item.file);
      var failed = data && Array.isArray(data.failed) ? data.failed : [];
      var skipped = data && Array.isArray(data.skipped) ? data.skipped : [];
      if (deletedFiles.indexOf(item.file) < 0) {
        var related = failed.concat(skipped).filter(function (entry) { return historyEntryFile(entry) === item.file; });
        var reason = related.length ? historyEntryLabel(related[0]) : ((data && (data.message || data.error)) || "服务端未确认删除该图片");
        toast("删除失败：" + reason);
        return;
      }
      // 增量移除：不重置列表与「加载更多」状态，保持滚动位置
      removeHistoryFile(item.file);
      updateHistorySelectionUI();
      toast("已删除");
      loadStatus();
    }).catch(function (e) { toast("删除失败：" + (e.message || e)); }).finally(function () {
      if (btn) btn.disabled = false;
    });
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
  var PANELS = ["txt2img", "img2img", "reverse", "queue"];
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
        maybeLoadI2iDefaults();
        return loadI2iModels();
      }).then(function () {
        if (!state.i2iLorasLoaded) return loadI2iLoras();
      });
    }
    if (name === "reverse") loadTagReverseInfo();
    if (name === "queue") {
      loadStatus();
      ensureQueuePoll();
    } else {
      stopQueuePollIfIdle();
    }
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
      if (isRev) {
        syncReverseActionButtons();
      }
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
    if (isRev) {
      if ($("revAddTagBtn")) $("revAddTagBtn").disabled = false;
      syncReverseActionButtons();
    }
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
  function clearPollTimer(key) {
    if (state.pollTimers && state.pollTimers[key]) {
      window.clearTimeout(state.pollTimers[key]);
      delete state.pollTimers[key];
    }
  }

  function pollTask(taskId, onUpdate, opts) {
    opts = opts || {};
    var key = opts.key || String(taskId);
    clearPollTimer(key);
    var tries = 0, errors = 0, stopped = false;
    function tick() {
      if (stopped) return;
      tries += 1;
      if (tries > (opts.maxTries || 900)) {
        clearPollTimer(key);
        onUpdate({ status: "failed", message: "状态轮询已达上限，请检查 ComfyUI 队列。" });
        stopQueuePollIfIdle();
        return;
      }
      apiGet("page/generation-status", { task_id: taskId }).then(function (task) {
        if (stopped) return;
        errors = 0;
        if (task.status === "queued" || task.status === "generating" || task.status === "running" || task.status === "canceling") {
          onUpdate(task);
          ensureQueuePoll();
          state.pollTimers[key] = window.setTimeout(tick, 1200);
          return;
        }
        clearPollTimer(key);
        onUpdate(task);
        stopQueuePollIfIdle();
      }).catch(function (e) {
        if (stopped) return;
        errors += 1;
        if (errors < 3) { state.pollTimers[key] = window.setTimeout(tick, 1800); return; }
        clearPollTimer(key);
        onUpdate({ status: "failed", message: (e.message || "读取任务状态失败") + "；请检查 ComfyUI 队列。" });
        stopQueuePollIfIdle();
      });
    }
    tick();
    return function cancelPoll() { stopped = true; clearPollTimer(key); };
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
    renderLiveProgress("i2i", task);
    var box = $("i2iResult");
    box.textContent = "";
    if (!task) return;
    box.className = "generation-result " + (task.status === "failed" ? "state-error" : task.status === "completed" ? "state-success" : (task.status === "canceled" || task.status === "canceling") ? "state-warn" : "state-pending");
    var text = document.createElement("span");
    text.textContent = task.message || CANCEL_STATUS[task.status] || task.status || "";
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
    var params;
    try { params = collectGenerationParams("i2i"); } catch (err) {
      toast("参数无效：" + (err.message || err));
      return;
    }
    var payload = { prompt: prompt, denoise: denoise, loras: loras, params: params };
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
    $("i2iBtn").textContent = "预检中…";
    syncCancelButton("i2iCancel", false, false);
    ensureQueuePoll();
    apiPost("page/preflight", buildI2iPreflight(payload)).then(function (preflight) {
      var gate = renderPreflight(preflight, "图生图预检");
      if (gate.blocking) {
        var blocked = new Error(gate.message || "预检未通过");
        blocked.preflightBlocked = true;
        throw blocked;
      }
      $("i2iBtn").textContent = "提交中…";
      syncCancelButton("i2iCancel", true, false);
      renderI2iResult({ status: "pending", message: "已提交，正在重绘…" });
      return apiPost("page/img2img", payload);
    }, function (err) {
      var failed = new Error("预检请求失败：" + (err.message || err));
      failed.preflightBlocked = true;
      throw failed;
    }).then(function (result) {
      var taskId = result && (result.task_id || result.id);
      if (!taskId) throw new Error((result && result.message) || "服务端未返回任务 ID");
      state.i2iTaskId = taskId;
      state.i2iCancelPending = false;
      $("i2iBtn").textContent = "重绘中…";
      syncCancelButton("i2iCancel", true, false);
      pollTask(taskId, function (task) {
        renderI2iResult(task);
        if (task.status === "queued" || task.status === "generating" || task.status === "running" || task.status === "canceling") return;
        state.i2iBusy = false;
        state.i2iTaskId = null;
        state.i2iCancelPending = false;
        $("i2iBtn").disabled = !state.i2iSource;
        $("i2iBtn").textContent = "开始重绘";
        syncCancelButton("i2iCancel", false, false);
        loadStatus();
        loadHistory();
        stopQueuePollIfIdle();
      });
    }).catch(function (e) {
      state.i2iBusy = false;
      state.i2iTaskId = null;
      state.i2iCancelPending = false;
      $("i2iBtn").disabled = !state.i2iSource;
      $("i2iBtn").textContent = "开始重绘";
      syncCancelButton("i2iCancel", false, false);
      renderI2iResult({ status: "failed", message: e.message || "提交失败" });
      toast(e.message || "提交失败");
      stopQueuePollIfIdle();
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
    resetPreflightBox();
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
  function cleanRevTag(tag) {
    return String(tag == null ? "" : tag).replace(/\s+/g, " ").trim();
  }

  function reverseCategoryTags(category) {
    var raw = [];
    if (category && Array.isArray(category.tags)) raw = category.tags;
    else if (category && Array.isArray(category.text)) raw = category.text;
    else if (category && typeof category.text === "string") raw = category.text.split(/[,，]+/);
    var out = [];
    raw.forEach(function (tag) {
      var text = cleanRevTag(tag);
      if (!text) return;
      var lc = text.toLowerCase();
      if (!out.some(function (x) { return x.toLowerCase() === lc; })) out.push(text);
    });
    return out;
  }

  function initReverseEditFromTask(task) {
    var rawCats = task && Array.isArray(task.categories) ? task.categories : [];
    var allRaw = null;
    rawCats.forEach(function (c) { if (c && c.key === "all") allRaw = c; });
    var specific = rawCats.filter(function (c) { return c && c.key !== "all"; });
    var allTags = [];
    function pushUnique(tag) {
      var text = cleanRevTag(tag);
      if (!text) return;
      var lc = text.toLowerCase();
      if (!allTags.some(function (t) { return t.toLowerCase() === lc; })) allTags.push(text);
    }
    if (allRaw) reverseCategoryTags(allRaw).forEach(pushUnique);
    else if (task && Array.isArray(task.tags)) task.tags.forEach(pushUnique);
    specific.forEach(function (c) { reverseCategoryTags(c).forEach(pushUnique); });

    var groups = [];
    if (!specific.length) {
      if (!allTags.length) {
        rawCats.forEach(function (c) { reverseCategoryTags(c).forEach(pushUnique); });
      }
      var onlyLabel = (allRaw && (allRaw.label || allRaw.key)) || "全部标签";
      groups.push({ key: (allRaw && allRaw.key) || "all", label: onlyLabel, tags: allTags.slice() });
    } else {
      specific.forEach(function (c, index) {
        var key = c.key == null ? "cat_" + index : String(c.key);
        groups.push({ key: key, label: c.label || c.key || ("分类 " + (index + 1)), tags: [] });
      });
      var fallbackLabel = "未分类";
      rawCats.forEach(function (c) {
        if (!c || c.key === "all") return;
        if ((c.key === "uncategorized" || c.key === "other") && c.label) fallbackLabel = c.label;
      });
      var fallback = { key: "__uncategorized__", label: fallbackLabel, tags: [] };
      var lowerSets = specific.map(function (c) {
        var set = {};
        reverseCategoryTags(c).forEach(function (t) { set[t.toLowerCase()] = true; });
        return set;
      });
      allTags.forEach(function (tag) {
        var lc = tag.toLowerCase();
        var placed = false;
        for (var i = 0; i < groups.length; i++) {
          if (lowerSets[i][lc]) { groups[i].tags.push(tag); placed = true; break; }
        }
        if (!placed) fallback.tags.push(tag);
      });
      if (fallback.tags.length) groups.push(fallback);
      // 保持后端 all 列表里的 tag 顺序；分类仍显示后端 label。
      groups.forEach(function (g) {
        var best = Number.MAX_SAFE_INTEGER;
        g.tags.forEach(function (t) {
          var lc = t.toLowerCase();
          var idx = -1;
          for (var i = 0; i < allTags.length; i++) { if (allTags[i].toLowerCase() === lc) { idx = i; break; } }
          if (idx >= 0 && idx < best) best = idx;
        });
        g._order = best;
      });
      groups.sort(function (a, b) { return a._order - b._order; });
      groups.forEach(function (g) { delete g._order; });
    }
    state.revEdit = { groups: groups, filter: "*" };
    state.revFilter = "*";
    state.revLastTags = getEditedTags();
  }

  function getEditedTags() {
    var out = [];
    if (!state.revEdit || !Array.isArray(state.revEdit.groups)) return out;
    state.revEdit.groups.forEach(function (g) {
      (g.tags || []).forEach(function (tag) {
        var text = cleanRevTag(tag);
        if (!text) return;
        var lc = text.toLowerCase();
        if (!out.some(function (x) { return x.toLowerCase() === lc; })) out.push(text);
      });
    });
    return out;
  }

  function syncReverseActionButtons() {
    var busy = !!state.revBusy;
    var src = !!state.revSource;
    var edit = !!state.revEdit;
    var count = getEditedTags().length;
    var canUse = src && edit && !busy && count > 0;
    var canAdd = src && edit && !busy;
    if ($("revCopyAll")) $("revCopyAll").disabled = !canUse;
    if ($("revToTxt2img")) $("revToTxt2img").disabled = !canUse;
    if ($("revToImg2img")) $("revToImg2img").disabled = !canUse;
    if ($("revAddTag")) $("revAddTag").disabled = !canAdd;
    if ($("revAddTagBtn")) $("revAddTagBtn").disabled = !canAdd;
  }

  function renderReverseFilterBar() {
    var bar = $("revFilterBar");
    if (!bar) return;
    bar.textContent = "";
    var edit = state.revEdit;
    if (!edit || !edit.groups.length) return;
    var filter = edit.filter || "*";
    var filterOk = filter === "*" || edit.groups.some(function (g) { return g.key === filter; });
    if (!filterOk) { filter = "*"; edit.filter = "*"; }
    function addFilter(value, label, count) {
      var btn = document.createElement("button");
      btn.type = "button";
      btn.className = "tag-filter-btn" + (filter === value ? " active" : "");
      btn.setAttribute("data-filter", value);
      btn.setAttribute("aria-pressed", filter === value ? "true" : "false");
      btn.textContent = label + " (" + count + ")";
      btn.addEventListener("click", function () { setReverseFilter(value); });
      bar.appendChild(btn);
    }
    addFilter("*", "全部", getEditedTags().length);
    edit.groups.forEach(function (g) { addFilter(g.key, g.label, (g.tags || []).length); });
  }

  function renderReverseCategories(task) {
    if (task && (Array.isArray(task.categories) || Array.isArray(task.tags))) initReverseEditFromTask(task);
    var card = $("revOutCard");
    var box = $("revCategories");
    box.textContent = "";
    var edit = state.revEdit;
    if (!edit || !Array.isArray(edit.groups) || !edit.groups.length) {
      card.hidden = true;
      $("revOutMeta").textContent = "";
      renderReverseFilterBar();
      syncReverseActionButtons();
      return;
    }
    var filter = edit.filter || "*";
    var filterOk = filter === "*" || edit.groups.some(function (g) { return g.key === filter; });
    if (!filterOk) { filter = "*"; edit.filter = "*"; }
    renderReverseFilterBar();
    var total = getEditedTags().length;
    edit.groups.forEach(function (group) {
      if (filter !== "*" && group.key !== filter) return;
      var wrap = document.createElement("div");
      wrap.className = "tag-category";
      wrap.setAttribute("data-category-key", group.key);
      var head = document.createElement("div");
      head.className = "tag-category-head";
      var name = document.createElement("span");
      name.className = "tag-category-name";
      name.textContent = group.label;
      var count = document.createElement("span");
      count.className = "tag-category-count";
      count.textContent = (group.tags || []).length + " 个";
      head.appendChild(name);
      head.appendChild(count);
      wrap.appendChild(head);
      if (!group.tags || !group.tags.length) {
        var empty = document.createElement("div");
        empty.className = "tag-empty";
        empty.textContent = "（无）";
        wrap.appendChild(empty);
      } else {
        var chips = document.createElement("div");
        chips.className = "tag-chips";
        group.tags.forEach(function (tag) {
          var slot = document.createElement("span");
          slot.className = "tag-chip-wrap";
          var chip = document.createElement("button");
          chip.type = "button";
          chip.className = "tag-chip";
          chip.textContent = tag;
          chip.title = "点击复制此 tag";
          chip.setAttribute("data-tag", tag);
          chip.addEventListener("click", function () {
            writeClipboard(tag, function () {
              if (chip.classList) chip.classList.add("copied");
              window.setTimeout(function () { if (chip.classList) chip.classList.remove("copied"); }, 900);
              toast("已复制 tag：" + tag);
            }, function () { toast("复制失败，请手动复制：" + tag); });
          });
          var remove = document.createElement("button");
          remove.type = "button";
          remove.className = "tag-remove";
          remove.textContent = "×";
          remove.title = "删除此 tag";
          remove.setAttribute("aria-label", "删除 tag " + tag);
          remove.setAttribute("data-tag", tag);
          remove.addEventListener("click", function () { removeReverseTag(group.key, tag); });
          slot.appendChild(chip);
          slot.appendChild(remove);
          chips.appendChild(slot);
        });
        wrap.appendChild(chips);
      }
      box.appendChild(wrap);
    });
    card.hidden = false;
    var filterLabel = "";
    if (filter !== "*") {
      edit.groups.forEach(function (g) { if (g.key === filter) filterLabel = g.label; });
    }
    $("revOutMeta").textContent = "共 " + total + " 个 tag · " + edit.groups.length + " 个分类"
      + (filterLabel ? " · 当前筛选：" + filterLabel : "");
    syncReverseActionButtons();
  }

  function setReverseFilter(filter) {
    if (!state.revEdit) return;
    var value = String(filter || "*");
    var exists = value === "*" || state.revEdit.groups.some(function (g) { return g.key === value; });
    state.revEdit.filter = exists ? value : "*";
    state.revFilter = state.revEdit.filter;
    renderReverseCategories();
  }

  function removeReverseTag(categoryKey, tag) {
    if (!state.revEdit) return;
    var lc = cleanRevTag(tag).toLowerCase();
    var removed = 0;
    state.revEdit.groups.forEach(function (group) {
      if (group.key !== categoryKey) return;
      var before = group.tags.length;
      group.tags = group.tags.filter(function (t) { return String(t).toLowerCase() !== lc; });
      removed += before - group.tags.length;
    });
    if (removed) {
      state.revLastTags = getEditedTags();
      renderReverseCategories();
      toast("已移除 tag：" + tag);
    }
  }

  function addReverseTagsFromInput() {
    var input = $("revAddTag");
    if (!input) return;
    if (!state.revEdit || !state.revEdit.groups.length) {
      toast("请先完成一次反推，再编辑结果");
      return;
    }
    var raw = String(input.value || "").trim();
    if (!raw) { toast("请输入要添加的 tag"); return; }
    var candidates = raw.split(/[,，、;；\n]+/).map(cleanRevTag).filter(Boolean);
    var groups = state.revEdit.groups;
    var filter = state.revEdit.filter || "*";
    var target = groups[0];
    if (filter !== "*") {
      groups.forEach(function (g) { if (g.key === filter) target = g; });
    }
    var existing = getEditedTags().map(function (t) { return t.toLowerCase(); });
    var added = 0;
    candidates.forEach(function (tag) {
      var lc = tag.toLowerCase();
      if (existing.indexOf(lc) >= 0) return;
      target.tags.push(tag);
      existing.push(lc);
      added += 1;
    });
    if (!added) { toast("没有新增 tag（可能已在列表中）"); return; }
    input.value = "";
    state.revLastTags = getEditedTags();
    renderReverseCategories();
    toast("已添加 " + added + " 个 tag");
  }

  function writeReverseTagsTo(target) {
    var tags = getEditedTags();
    if (!tags.length) { toast("还没有可写入的 tag"); return; }
    var text = tags.join(", ");
    if (target === "img2img") {
      if ($("i2iPrompt")) $("i2iPrompt").value = text;
      switchPanel("img2img");
      toast("已写入图生图描述（未自动提交）");
      return;
    }
    if ($("drawPrompt")) $("drawPrompt").value = text;
    switchPanel("txt2img");
    toast("已写入文生图提示词（未自动提交）");
  }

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
      var apiEnable = Object.prototype.hasOwnProperty.call(data, "api_query")
        ? !!data.api_query : !!data.enable_api_query;
      $("revApiQuery").checked = apiEnable;
      $("revWorkflowMeta").textContent = (data.items || []).length + " 个工作流 · 超时 " + (data.timeout || 600) + " 秒";
    }).catch(function (e) {
      $("revWorkflowMeta").textContent = e.message || "反推工作流读取失败";
    });
  }

  function renderReverseResult(task) {
    var box = $("revResult");
    box.textContent = "";
    if (!task) return;
    box.className = "generation-result " + (task.status === "failed" ? "state-error" : task.status === "completed" ? "state-success" : (task.status === "canceled" || task.status === "canceling") ? "state-warn" : "state-pending");
    var text = document.createElement("span");
    text.textContent = task.message || CANCEL_STATUS[task.status] || task.status || "";
    box.appendChild(text);
    if (task.status === "completed" && Number.isFinite(Number(task.elapsed))) {
      var meta = document.createElement("span");
      meta.className = "hint";
      meta.textContent = "耗时 " + task.elapsed + " 秒 · " + (task.workflow || "");
      box.appendChild(meta);
    }
  }

  function submitTagReverse() {
    if (state.revBusy) return;
    var src = state.revSource;
    if (!src) { toast("请先选择要反推的图片"); return; }
    var apiQuery = !!$("revApiQuery").checked;
    var payload = {
      workflow: $("revWorkflow").value || "",
      api_query: apiQuery,
      enable_api_query: apiQuery
    };
    if (src.file) payload.file = src.file;
    else payload.image = src.dataUrl;

    state.revBusy = true;
    state.revTaskId = null;
    state.revCancelPending = false;
    state.revEdit = null;
    state.revLastTags = [];
    state.revFilter = "*";
    $("revBtn").disabled = true;
    $("revBtn").textContent = "反推中…";
    syncCancelButton("revCancel", true, false);
    $("revOutCard").hidden = true;
    if ($("revCategories")) $("revCategories").textContent = "";
    if ($("revFilterBar")) $("revFilterBar").textContent = "";
    if ($("revOutMeta")) $("revOutMeta").textContent = "";
    if ($("revAddTag")) $("revAddTag").value = "";
    syncReverseActionButtons();
    renderReverseResult({ status: "pending", message: "已提交，正在反推…" });
    ensureQueuePoll();
    apiPost("page/tag-reverse", payload).then(function (result) {
      var taskId = result && (result.task_id || result.id);
      if (!taskId) throw new Error((result && result.message) || "服务端未返回任务 ID");
      state.revTaskId = taskId;
      state.revCancelPending = false;
      pollTask(taskId, function (task) {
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
          initReverseEditFromTask(task);
          renderReverseCategories();
          toast("反推完成，共 " + getEditedTags().length + " 个 tag");
        } else {
          state.revEdit = null;
          state.revLastTags = [];
          syncReverseActionButtons();
        }
        stopQueuePollIfIdle();
      });
    }).catch(function (e) {
      state.revBusy = false;
      state.revTaskId = null;
      state.revCancelPending = false;
      $("revBtn").disabled = !state.revSource;
      $("revBtn").textContent = "开始反推";
      syncCancelButton("revCancel", false, false);
      renderReverseResult({ status: "failed", message: e.message || "提交失败" });
      toast(e.message || "提交失败");
      syncReverseActionButtons();
      stopQueuePollIfIdle();
    });
  }

  function copyAllReverseTags() {
    var tags = getEditedTags();
    if (!tags.length) { toast("还没有可复制的 tag"); return; }
    writeClipboard(tags.join(", "), function () {
      toast("已复制 " + tags.length + " 个 tag");
    }, function () {
      toast("复制失败，请手动选择内容复制");
    });
  }

  /* ---------- ComfyUI 本机进程启停（与 QQ 指令共用插件进程管理器） ---------- */
  function comfyProcessPath(p) {
    if (!p) return "";
    var host = String(p.host || "").trim();
    var port = String(p.port || "").trim();
    return host && port ? host + ":" + port : "";
  }

  function hideComfyProcessNotice() {
    var box = $("comfyProcessNotice");
    var text = $("comfyProcessNoticeText");
    if (box) {
      box.hidden = true;
      box.className = "process-notice";
    }
    if (text) text.textContent = "";
  }

  function showComfyProcessNotice(message, tone) {
    var box = $("comfyProcessNotice");
    var text = $("comfyProcessNoticeText");
    if (!box || !text) return;
    text.textContent = String(message || "").trim() || "操作完成";
    box.className = "process-notice state-" + (tone || "success");
    box.hidden = false;
  }

  function renderComfyProcess() {
    var badge = $("comfyProcessBadge");
    var startBtn = $("comfyStartBtn");
    var stopBtn = $("comfyStopBtn");
    if (!badge && !startBtn && !stopBtn) return;
    var p = state.comfyProcessLoaded === true ? state.comfyProcess : null;
    if (!p || typeof p !== "object") p = null;
    var busy = String(state.comfyProcessBusy || "");
    var running = !!(p && p.running === true);
    var owned = !!(p && p.owned === true);
    var canManage = !!(p && p.can_manage === true);
    var enabled = !!(p && p.enabled !== false);
    var local = !!(p && p.is_local !== false);
    var path = comfyProcessPath(p);
    var pid = p && p.owned_pid ? String(p.owned_pid) : "";
    var configError = p && p.config_error ? String(p.config_error) : "";
    var text = "进程：检测中…";
    var cls = "badge badge-unknown";
    var title = "正在读取本机 ComfyUI 进程状态";
    if (!p) {
      if (state.comfyProcessError) {
        text = "进程：状态读取失败";
        cls = "badge badge-bad";
        title = String(state.comfyProcessError);
      }
    } else if (busy === "start") {
      text = "进程：启动中…";
      title = "正在启动 ComfyUI，等待端口监听（" + (path || "本机") + "）";
    } else if (busy === "stop") {
      text = "进程：停止中…";
      title = "正在停止本插件启动的 ComfyUI 进程";
    } else if (!enabled) {
      text = "进程：启停已关闭";
      title = "ComfyUI 启停功能已在插件配置 comfyui_process.enabled 中关闭";
    } else if (!local) {
      text = "进程：远程实例";
      title = "当前地址 " + (path || "（未知）") + " 不是本机地址；WebUI 仅支持启停本机 ComfyUI";
    } else if (running && owned) {
      text = "进程：运行中（插件）";
      cls = "badge badge-ok";
      title = "本插件启动的 ComfyUI 正在运行" + (path ? "（" + path + "）" : "") + (pid ? "，PID：" + pid : "");
    } else if (running) {
      text = "进程：运行中（外部）";
      cls = "badge badge-ok";
      title = (path ? "端口 " + path + " " : "") + "有进程在监听，但不是本插件启动的进程，不能通过本页面停止";
    } else if (owned) {
      text = "进程：待停止";
      title = "插件记录了自有进程" + (pid ? " PID " + pid : "") + "，但端口当前未监听；请先停止后重新启动";
    } else if (configError) {
      text = "进程：配置异常";
      cls = "badge badge-bad";
      title = "ComfyUI 启动配置异常：" + configError;
    } else {
      text = "进程：未运行";
      title = "ComfyUI " + (path || "") + " 当前未监听";
    }
    if (badge) {
      badge.textContent = text;
      badge.className = cls + " comfy-process-badge";
      badge.title = title;
    }
    var blocked = "";
    if (busy) blocked = "正在执行 ComfyUI " + (busy === "start" ? "启动" : "停止") + "操作，请稍候";
    else if (!p) blocked = state.comfyProcessError ? "进程状态读取失败，请刷新后重试" : "正在读取本机 ComfyUI 进程状态";
    else if (!canManage) blocked = "仅 WebUI 管理员可启停 ComfyUI";
    else if (!enabled) blocked = "ComfyUI 启停功能已在插件配置 comfyui_process.enabled 中关闭";
    else if (!local) blocked = "当前 server_address 不是本机地址，仅支持启停本机 ComfyUI";
    var startReason = blocked;
    if (!startReason) {
      if (running) startReason = owned ? "ComfyUI 已在运行，无需重复启动" : "端口已被非本插件启动的进程占用，不能重复启动";
      else if (owned) startReason = "插件自有进程尚未退出，请先停止 ComfyUI";
    }
    var stopReason = blocked;
    if (!stopReason && !owned) {
      stopReason = running ? "当前 ComfyUI 不是本插件启动的进程，不能通过本页面停止" : "ComfyUI 当前未运行";
    }
    if (startBtn) {
      startBtn.disabled = !!startReason;
      startBtn.title = startReason || "启动本机 ComfyUI（与 QQ 指令共用进程管理器）";
      startBtn.textContent = busy === "start" ? "启动中…" : "▶ 启动 ComfyUI";
    }
    if (stopBtn) {
      stopBtn.disabled = !!stopReason;
      stopBtn.title = stopReason || "停止本插件启动的 ComfyUI 进程（与 QQ 指令共用进程管理器）";
      stopBtn.textContent = busy === "stop" ? "停止中…" : "■ 停止 ComfyUI";
    }
  }

  function loadComfyProcess() {
    var seq = ++state.comfyProcessSeq;
    return apiGet("page/comfy-process-status").then(function (data) {
      if (seq !== state.comfyProcessSeq) return data;
      state.comfyProcess = data && typeof data === "object" ? data : {};
      state.comfyProcessLoaded = true;
      state.comfyProcessError = "";
      renderComfyProcess();
      return data;
    }).catch(function (e) {
      if (seq !== state.comfyProcessSeq) return null;
      state.comfyProcess = null;
      state.comfyProcessLoaded = false;
      state.comfyProcessError = e && e.message ? String(e.message) : String(e || "读取失败");
      renderComfyProcess();
      return null;
    });
  }

  function runComfyProcessAction(action) {
    if (action !== "start" && action !== "stop") return Promise.resolve(null);
    if (state.comfyProcessBusy) return Promise.resolve(null);
    var p = state.comfyProcessLoaded === true ? state.comfyProcess : null;
    if (!p || typeof p !== "object") {
      toast("进程状态尚未读取，请稍后重试");
      return Promise.resolve(null);
    }
    if (p.can_manage !== true) {
      toast("仅 WebUI 管理员可启停 ComfyUI");
      return Promise.resolve(null);
    }
    var isStart = action === "start";
    var verb = isStart ? "启动" : "停止";
    state.comfyProcessBusy = action;
    renderComfyProcess();
    showComfyProcessNotice("正在" + verb + " ComfyUI，请稍候…", "pending");
    var configured = Number(isStart ? p.startup_timeout : p.stop_timeout);
    if (!(configured > 0)) configured = isStart ? 120 : 20;
    var timeoutMs = Math.max(30000, (configured + 30) * 1000);
    var endpoint = isStart ? "page/comfy-process-start" : "page/comfy-process-stop";
    return apiPost(endpoint, {}, timeoutMs).then(function (data) {
      var message = data && data.message ? String(data.message) : ("ComfyUI " + verb + "请求已完成");
      if (data && data.process && typeof data.process === "object") {
        state.comfyProcess = data.process;
        state.comfyProcessLoaded = true;
        state.comfyProcessError = "";
      }
      state.comfyProcessBusy = "";
      showComfyProcessNotice(message, "success");
      toast(message.split("\n")[0].slice(0, 90));
      renderComfyProcess();
      loadComfyProcess();
      loadStatus();
      return data;
    }).catch(function (e) {
      var message = e && e.message ? String(e.message) : String(e || "操作失败");
      state.comfyProcessBusy = "";
      showComfyProcessNotice(message, "error");
      toast(message.split("\n")[0].slice(0, 90));
      renderComfyProcess();
      loadComfyProcess();
      loadStatus();
      return null;
    });
  }

  /* ---------- 加载 ---------- */
  function loadStatus() {
    return apiGet("page/status").then(function (st) {
      renderStatus(st);
      return st;
    }).catch(function () {
      renderStatus(null);
      return null;
    });
  }
  function loadWorkflows(opts) {
    var skipDefaults = !!(opts && opts.skipDefaults);
    return apiGet("page/workflows").then(function (data) {
      renderWorkflows(data);
      if (!skipDefaults) maybeLoadGenerationDefaults();
      return data;
    }).catch(function (e) {
      $("workflowList").innerHTML = '<div class="empty">加载失败：' + escapeHtml(e && e.message ? e.message : String(e)) + '</div>';
      if ($("wfModal") && !$("wfModal").hidden) setWfMessage("工作流列表读取失败：" + (e.message || e), "error");
      return null;
    });
  }
  function loadPresets() {
    var sel = $("presetSelect");
    if (!sel) return Promise.resolve([]);
    return apiGet("page/presets", { mode: "txt2img" }).then(function (data) {
      state.presets = (data && Array.isArray(data.items)) ? data.items : [];
      var keep = sel.value;
      sel.textContent = "";
      var head = document.createElement("option");
      head.value = "";
      head.textContent = state.presets.length ? "选择风格预设…" : "暂无风格预设";
      sel.appendChild(head);
      state.presets.forEach(function (p) {
        var opt = document.createElement("option");
        opt.value = p.name;
        opt.textContent = "#" + p.name + (p.description ? " — " + p.description : "");
        sel.appendChild(opt);
      });
      if (keep && state.presets.some(function (p) { return p.name === keep; })) sel.value = keep;
      syncPresetButtons();
      return state.presets;
    }).catch(function () { state.presets = []; syncPresetButtons(); return []; });
  }
  function syncPresetButtons() {
    var sel = $("presetSelect");
    var hasPick = !!(sel && sel.value);
    if ($("presetApplyBtn")) $("presetApplyBtn").disabled = !hasPick;
    if ($("presetDelBtn")) $("presetDelBtn").disabled = !hasPick || !state.isAdmin;
  }
  function applySelectedPreset() {
    var sel = $("presetSelect");
    if (!sel || !sel.value) return;
    var preset = state.presets.find(function (p) { return p.name === sel.value; });
    if (!preset) return;
    var parts = [];
    if (preset.positive_prefix) parts.push(preset.positive_prefix);
    var cur = ($("drawPrompt") && $("drawPrompt").value || "").trim();
    if (cur) parts.push(cur);
    if (preset.positive_suffix) parts.push(preset.positive_suffix);
    if ($("drawPrompt") && parts.length) $("drawPrompt").value = parts.join(", ");
    if (preset.width && preset.height) {
      if ($("sizeW")) $("sizeW").value = String(preset.width);
      if ($("sizeH")) $("sizeH").value = String(preset.height);
      syncRatio("");
    }
    if (preset.params && typeof preset.params === "object") {
      var p = preset.params;
      if (p.steps != null && $("genSteps") && !$("genSteps").disabled) $("genSteps").value = String(p.steps);
      if (p.cfg != null && $("genCfg") && !$("genCfg").disabled) $("genCfg").value = String(p.cfg);
      if (p.sampler_name && $("genSampler") && !$("genSampler").disabled) setParamSelectValue($("genSampler"), p.sampler_name);
      if (p.scheduler && $("genScheduler") && !$("genScheduler").disabled) setParamSelectValue($("genScheduler"), p.scheduler);
    }
    if (preset.denoise != null && $("i2iDenoise")) {
      var dv = Number(preset.denoise);
      if (Number.isFinite(dv)) $("i2iDenoise").value = String(dv <= 1 ? Math.round(dv * 100) : Math.round(dv));
    }
    state.activePresetNeg = String(preset.negative_extra || "").trim();
    var notes = [];
    if (preset.workflow && preset.workflow !== currentWorkflowName()) notes.push("预设绑定工作流：" + preset.workflow);
    if (preset.negative_extra) notes.push("含额外负面词");
    if (Array.isArray(preset.loras) && preset.loras.length) notes.push("含 " + preset.loras.length + " 个 LoRA 记录");
    toast("已应用风格预设：#" + preset.name + (notes.length ? "（" + notes.join(" · ") + "）" : ""));
  }
  var presetDelArmed = "";
  var presetDelTimer = null;

  function setPresetMsg(text, kind) {
    var box = $("presetMsg");
    if (!box) return;
    if (!text) { box.hidden = true; box.textContent = ""; box.className = "wf-msg hint"; return; }
    box.hidden = false;
    box.className = "wf-msg " + (kind === "error" ? "state-error" : (kind === "ok" ? "state-ok" : "state-pending"));
    box.textContent = String(text);
  }

  function openPresetModal() {
    if (!state.isAdmin) { toast("仅管理员可新建或编辑风格预设"); return; }
    var modal = $("presetModal");
    if (!modal) return;
    setPresetMsg("", "");
    var sel = $("presetSelect");
    var pickedName = sel && sel.value ? sel.value : "";
    var existing = pickedName ? state.presets.find(function (p) { return p.name === pickedName; }) : null;
    if (existing) {
      $("presetNameInput").value = existing.name || "";
      $("presetDescInput").value = existing.description || "";
      $("presetPrefixInput").value = existing.positive_prefix || "";
      $("presetSuffixInput").value = existing.positive_suffix || "";
      if ($("presetNegInput")) $("presetNegInput").value = existing.negative_extra || "";
      if ($("presetModeSelect")) $("presetModeSelect").value = existing.mode || "all";
      if ($("presetDenoiseInput")) {
        var ed = existing.denoise;
        $("presetDenoiseInput").value = (ed != null && ed !== "") ? String(Number(ed) <= 1 ? Math.round(Number(ed) * 100) : Math.round(Number(ed))) : "";
      }
      $("presetWInput").value = existing.width ? String(existing.width) : "";
      $("presetHInput").value = existing.height ? String(existing.height) : "";
      if ($("presetIncludeParams")) $("presetIncludeParams").checked = false;
    } else {
      $("presetNameInput").value = "";
      $("presetDescInput").value = "";
      $("presetPrefixInput").value = ($("drawPrompt") && $("drawPrompt").value || "").trim();
      $("presetSuffixInput").value = "";
      if ($("presetNegInput")) $("presetNegInput").value = "";
      if ($("presetModeSelect")) $("presetModeSelect").value = "all";
      if ($("presetDenoiseInput")) $("presetDenoiseInput").value = "";
      var curW = parseInt(($("sizeW") && $("sizeW").value) || "", 10) || "";
      var curH = parseInt(($("sizeH") && $("sizeH").value) || "", 10) || "";
      $("presetWInput").value = (curW && curH) ? String(curW) : "";
      $("presetHInput").value = (curW && curH) ? String(curH) : "";
      if ($("presetIncludeParams")) $("presetIncludeParams").checked = true;
    }
    modal.hidden = false;
    try { $("presetNameInput").focus(); } catch (e) {}
  }

  function closePresetModal() {
    var modal = $("presetModal");
    if (modal) modal.hidden = true;
  }

  function clearPresetModalForm() {
    ["presetNameInput", "presetDescInput", "presetPrefixInput", "presetSuffixInput", "presetNegInput", "presetDenoiseInput", "presetWInput", "presetHInput"].forEach(function (id) {
      if ($(id)) $(id).value = "";
    });
    if ($("presetModeSelect")) $("presetModeSelect").value = "all";
    setPresetMsg("", "");
    try { $("presetNameInput").focus(); } catch (e) {}
  }

  function submitPresetModal() {
    if (!state.isAdmin) { toast("仅管理员可保存风格预设"); return; }
    var name = String(($("presetNameInput") && $("presetNameInput").value) || "").trim();
    if (!name) { setPresetMsg("请填写预设名称（1-40 位中英文、数字、下划线或连字符）。", "error"); return; }
    var desc = String(($("presetDescInput") && $("presetDescInput").value) || "").trim();
    var prefix = String(($("presetPrefixInput") && $("presetPrefixInput").value) || "").trim();
    var suffix = String(($("presetSuffixInput") && $("presetSuffixInput").value) || "").trim();
    var negExtra = String(($("presetNegInput") && $("presetNegInput").value) || "").trim();
    var mode = String(($("presetModeSelect") && $("presetModeSelect").value) || "all").trim();
    var rawDenoise = String(($("presetDenoiseInput") && $("presetDenoiseInput").value) || "").trim();
    var denoiseVal = rawDenoise === "" ? null : Number(rawDenoise);
    if (denoiseVal !== null && (!Number.isFinite(denoiseVal) || denoiseVal < 0 || denoiseVal > 100)) {
      setPresetMsg("推荐重绘力度必须在 0..100 之间，或留空。", "error"); return;
    }
    var denoiseRatio = denoiseVal === null ? null : Math.round((denoiseVal / 100) * 10000) / 10000;
    var rawW = String(($("presetWInput") && $("presetWInput").value) || "").trim();
    var rawH = String(($("presetHInput") && $("presetHInput").value) || "").trim();
    if (!!rawW !== !!rawH) { setPresetMsg("推荐宽和高必须同时填写，或同时留空。", "error"); return; }
    var w = rawW ? parseInt(rawW, 10) : null;
    var h = rawH ? parseInt(rawH, 10) : null;
    var includeParams = !!($("presetIncludeParams") && $("presetIncludeParams").checked);
    var savePayload = {
      name: name,
      description: desc,
      mode: mode,
      denoise: denoiseRatio,
      positive_prefix: prefix,
      positive_suffix: suffix,
      negative_extra: negExtra,
      width: (w && h) ? w : null,
      height: (w && h) ? h : null,
    };
    if (includeParams) {
      var params = {};
      try { params = collectGenerationParams("gen"); } catch (e) { params = {}; }
      delete params.seed;
      savePayload.workflow = currentWorkflowName();
      savePayload.params = params;
      savePayload.loras = collectLoraSelection();
    }
    var btn = $("presetSubmitBtn");
    if (btn) { btn.disabled = true; btn.textContent = "保存中…"; }
    setPresetMsg("正在保存预设…", "pending");
    apiPost("page/preset-save", savePayload).then(function (r) {
      toast((r && r.message) || ("已保存预设：#" + name));
      closePresetModal();
      return loadPresets().then(function () {
        if ($("presetSelect")) { $("presetSelect").value = name; syncPresetButtons(); }
      });
    }).catch(function (e) {
      setPresetMsg("保存失败：" + (e.message || e), "error");
    }).finally(function () {
      if (btn) { btn.disabled = false; btn.textContent = "保存预设"; }
    });
  }

  function saveCurrentAsPreset() {
    openPresetModal();
  }

  function resetPresetDelArm() {
    presetDelArmed = "";
    if (presetDelTimer) { window.clearTimeout(presetDelTimer); presetDelTimer = null; }
    var btn = $("presetDelBtn");
    if (btn) btn.textContent = "删除预设";
  }

  function deleteSelectedPreset() {
    var sel = $("presetSelect");
    if (!sel || !sel.value) return;
    var name = sel.value;
    var btn = $("presetDelBtn");
    if (presetDelArmed !== name) {
      presetDelArmed = name;
      if (btn) btn.textContent = "确认删除 #" + name + "？";
      if (presetDelTimer) window.clearTimeout(presetDelTimer);
      presetDelTimer = window.setTimeout(resetPresetDelArm, 4000);
      return;
    }
    resetPresetDelArm();
    apiPost("page/preset-delete", { name: name }).then(function (r) {
      toast((r && r.message) || "已删除预设");
      loadPresets();
    }).catch(function (e) { toast("删除预设失败：" + (e.message || e)); });
  }
  function exportPresetsJson() {
    apiGet("page/preset-export").then(function (data) {
      var items = (data && Array.isArray(data.items)) ? data.items : state.presets;
      var payload = JSON.stringify({ version: "4.1.1", items: items }, null, 2);
      var blob = new Blob([payload], { type: "application/json;charset=utf-8" });
      var url = URL.createObjectURL(blob);
      var a = document.createElement("a"); a.href = url; a.download = "comfyui_presets_v4.1.1.json";
      document.body.appendChild(a); a.click(); document.body.removeChild(a);
      window.setTimeout(function () { URL.revokeObjectURL(url); }, 60000);
      toast("已导出 " + items.length + " 个风格预设");
    }).catch(function (e) { toast("导出预设失败：" + (e.message || e)); });
  }
  function importPresetsJson(file) {
    if (!state.isAdmin) { toast("仅管理员可导入风格预设"); return; }
    if (!file) return;
    var reader = new FileReader();
    reader.onload = function () {
      var parsed;
      try { parsed = JSON.parse(String(reader.result || "")); }
      catch (e) { toast("预设 JSON 解析失败：" + (e.message || e)); return; }
      var items = Array.isArray(parsed) ? parsed : (parsed && Array.isArray(parsed.items) ? parsed.items : null);
      if (!items) { toast("预设 JSON 格式无效：需要数组或包含 items 的对象"); return; }
      apiPost("page/preset-import", { items: items, overwrite: true }).then(function (r) {
        toast((r && r.message) || "导入完成"); loadPresets();
      }).catch(function (e) { toast("导入预设失败：" + (e.message || e)); });
    };
    reader.readAsText(file, "utf-8");
  }
  function resetPresetsToDefault() {
    if (!state.isAdmin) { toast("仅管理员可恢复默认预设"); return; }
    apiPost("page/preset-reset", {}).then(function (r) {
      toast((r && r.message) || "已恢复默认风格预设"); loadPresets();
    }).catch(function (e) { toast("恢复默认预设失败：" + (e.message || e)); });
  }
  function importPngMetadata(file) {
    if (!file) return;
    if (file.size > 32 * 1024 * 1024) { toast("图片不能超过 32MB"); return; }
    readFileAsDataUrl(file).then(function (dataUrl) { return apiPost("page/parse-png-metadata", { image: dataUrl }); }).then(function (meta) {
      applyHistoryParamsToTxt2img({ file: file.name || "导入的 PNG", prompt: meta.prompt || "", params: meta.params || {} });
      if (meta.width && meta.height) {
        if ($("sizeW")) $("sizeW").value = String(meta.width);
        if ($("sizeH")) $("sizeH").value = String(meta.height);
        syncRatio("");
      }
      toast("已从 PNG 导入参数（格式：" + (meta.format || "unknown") + "）");
    }).catch(function (e) { toast("读取 PNG 元数据失败：" + (e.message || e)); });
  }
  function freeVramAction() {
    if (!state.isAdmin || state.freeVramBusy) return;
    state.freeVramBusy = true;
    var btn = $("comfyFreeVramBtn");
    if (btn) { btn.disabled = true; btn.textContent = "释放中…"; }
    apiPost("page/free-vram", { unload_models: true, free_memory: true }).then(function (r) {
      toast((r && r.message) || "已释放显存"); loadStatus();
    }).catch(function (e) { toast("释放显存失败：" + (e.message || e)); }).finally(function () {
      state.freeVramBusy = false;
      if (btn) { btn.disabled = false; btn.textContent = "♻ 释放显存"; }
    });
  }

  function loadAll() {
    // 初始加载：等当前工作流与状态确定后，只发起一次默认参数读取
    Promise.all([loadStatus(), loadWorkflows({ skipDefaults: true })]).then(function () {
      loadGenerationDefaults(currentWorkflowName());
    });
    loadSize();
    loadModels();
    loadLoras();
    loadPresets();
    loadHistory().catch(function () {});
    loadTagReverseInfo();
    loadComfyProcess();
    loadI2iWorkflows().then(function () {
      loadI2iDefaults(i2iWorkflowValue());
      return loadI2iModels();
    }).then(function () {
      state.i2iLorasLoaded = false;
      return loadI2iLoras();
    });
    if (state.panel === "queue") ensureQueuePoll();
  }

  function scheduleHistoryReload() {
    if (state.filterDebounceTimer) window.clearTimeout(state.filterDebounceTimer);
    state.filterDebounceTimer = window.setTimeout(function () {
      state.filterDebounceTimer = null;
      reloadHistoryFromFilters();
    }, 260);
  }

  /* ---------- 启动 ---------- */
  function bindEvents() {
    $("refreshBtn").addEventListener("click", loadAll);
    if ($("comfyFreeVramBtn")) $("comfyFreeVramBtn").addEventListener("click", freeVramAction);
    if ($("presetSelect")) $("presetSelect").addEventListener("change", function () { resetPresetDelArm(); syncPresetButtons(); });
    if ($("presetApplyBtn")) $("presetApplyBtn").addEventListener("click", applySelectedPreset);
    if ($("presetSaveBtn")) $("presetSaveBtn").addEventListener("click", saveCurrentAsPreset);
    if ($("presetDelBtn")) $("presetDelBtn").addEventListener("click", deleteSelectedPreset);
    if ($("presetCloseBtn")) $("presetCloseBtn").addEventListener("click", closePresetModal);
    if ($("presetClearFormBtn")) $("presetClearFormBtn").addEventListener("click", clearPresetModalForm);
    if ($("presetSubmitBtn")) $("presetSubmitBtn").addEventListener("click", submitPresetModal);
    if ($("presetExportBtn")) $("presetExportBtn").addEventListener("click", exportPresetsJson);
    if ($("presetResetBtn")) $("presetResetBtn").addEventListener("click", resetPresetsToDefault);
    if ($("presetImportFile")) {
      $("presetImportFile").addEventListener("change", function (e) {
        var f = e.target.files && e.target.files[0];
        if (f) importPresetsJson(f); e.target.value = "";
      });
    }
    if ($("presetModal")) {
      $("presetModal").addEventListener("click", function (e) {
        if (e.target === $("presetModal")) closePresetModal();
      });
    }
    if ($("importPngFile")) {
      $("importPngFile").addEventListener("change", function (e) {
        var f = e.target.files && e.target.files[0];
        if (f) importPngMetadata(f);
        e.target.value = "";
      });
    }
    var comfyStartBtn = $("comfyStartBtn");
    if (comfyStartBtn) comfyStartBtn.addEventListener("click", function () { runComfyProcessAction("start"); });
    var comfyStopBtn = $("comfyStopBtn");
    if (comfyStopBtn) comfyStopBtn.addEventListener("click", function () { runComfyProcessAction("stop"); });
    var comfyNoticeClose = $("comfyProcessNoticeClose");
    if (comfyNoticeClose) comfyNoticeClose.addEventListener("click", hideComfyProcessNotice);
    var strictToggle = $("strictModeToggle");
    if (strictToggle) strictToggle.addEventListener("change", toggleStrictMode);
    window.addEventListener("resize", function () {
      Object.keys(historyCombos).forEach(function (id) {
        var combo = historyCombos[id];
        if (combo && combo.open) positionHistoryComboMenu(combo);
      });
    });
    $("moreBtn").addEventListener("click", loadMoreHistory);
    $("closeDrawer").addEventListener("click", closeDrawer);
    $("drawerMask").addEventListener("click", function (e) {
      if (e.target === $("drawerMask")) closeDrawer();
    });
    $("copyPrompt").addEventListener("click", copyPrompt);
    $("deleteImg").addEventListener("click", deleteCurrent);
    $("dFavorite").addEventListener("click", toggleCurrentFavorite);
    $("dMeta").addEventListener("click", downloadCurrentMetaPng);
    $("dRerun").addEventListener("click", rerunCurrent);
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
      loadI2iDefaults(wf);
      loadI2iModels(wf);
      loadI2iLoras(wf);
    });
    $("i2iModel").addEventListener("change", function () {
      var picked = currentI2iModel();
      var meta = $("i2iModelMeta");
      if (!meta) return;
      meta.textContent = picked ? ("本次使用 " + picked.name) : "不选则用工作流里写好的模型";
    });

    /* 参数表单 */
    $("genSeedRandom").addEventListener("click", function () { randomSeedFor("gen"); });
    $("genParamReset").addEventListener("click", function () { resetParamsFor("gen"); });
    $("i2iSeedRandom").addEventListener("click", function () { randomSeedFor("i2i"); });
    $("i2iParamReset").addEventListener("click", function () { resetParamsFor("i2i"); });

    /* 历史工具条与抽屉动作 */
    ["histQ", "histWorkflow", "histModel", "histSource"].forEach(function (id) {
      $(id).addEventListener("input", scheduleHistoryReload);
    });
    ["histWorkflow", "histModel", "histSource"].forEach(function (id) {
      $(id).addEventListener("change", function () {
        var combo = historyCombos[id];
        if (combo && combo.ignoreNextChange) {
          combo.ignoreNextChange = false;
          return;
        }
        commitHistoryFilterNow();
      });
    });
    bindHistoryCombos();
    $("histSort").addEventListener("change", reloadHistoryFromFilters);
    $("histFav").addEventListener("change", reloadHistoryFromFilters);
    $("histReset").addEventListener("click", resetHistoryFilters);
    $("histBatchDelete").addEventListener("click", deleteSelectedHistory);
    $("histExport").addEventListener("click", exportHistoryMetadata);

    /* 队列监控 */
    $("queueRefresh").addEventListener("click", refreshQueuePanel);
    $("queueAll").addEventListener("change", function () {
      if (state.isAdmin !== true) {
        $("queueAll").checked = false;
        return;
      }
      loadQueue(false);
    });

    /* 工作流管理弹窗 */
    $("wfManageBtn").addEventListener("click", openWfModal);
    $("wfCloseBtn").addEventListener("click", closeWfModal);
    $("wfValidateBtn").addEventListener("click", validateWorkflowFromForm);
    $("wfUploadBtn").addEventListener("click", uploadWorkflowFromForm);
    $("wfJsonFile").addEventListener("change", function () {
      var input = $("wfJsonFile");
      var file = input && input.files && input.files[0];
      if (file) readWfJsonFile(file);
    });
    $("wfModal").addEventListener("click", function (e) {
      if (e.target === $("wfModal")) closeWfModal();
    });

    /* 反推结果编辑 */
    $("revAddTagBtn").addEventListener("click", addReverseTagsFromInput);
    $("revAddTag").addEventListener("keydown", function (e) {
      if (e.key === "Enter" || e.keyCode === 13) {
        if (typeof e.preventDefault === "function") e.preventDefault();
        addReverseTagsFromInput();
      }
    });
    $("revToTxt2img").addEventListener("click", function () { writeReverseTagsTo("txt2img"); });
    $("revToImg2img").addEventListener("click", function () { writeReverseTagsTo("img2img"); });

    if (typeof document.addEventListener === "function") {
      document.addEventListener("keydown", function (e) {
        if (!e || e.key !== "Escape") return;
        if ($("presetModal") && !$("presetModal").hidden) { closePresetModal(); return; }
        if ($("wfModal") && !$("wfModal").hidden) {
          closeWfModal();
          return;
        }
        if ($("drawerMask") && !$("drawerMask").hidden) closeDrawer();
      });
    }
  }

  window.__test = {
    renderModels: renderModels,
    renderGenerationResult: renderGenerationResult,
    loadHistory: loadHistory,
    loadModels: loadModels,
    loadGenerationDefaults: loadGenerationDefaults,
    collectGenerationParams: collectGenerationParams,
    buildPreflightGate: buildPreflightGate,
    renderPreflight: renderPreflight,
    loadQueue: loadQueue,
    toggleFavorite: toggleFavorite,
    exportHistoryMetadata: exportHistoryMetadata,
    state: state,
    switchPanel: switchPanel,
    renderReverseCategories: renderReverseCategories,
    submitTagReverse: submitTagReverse,
    submitImg2Img: submitImg2Img,
    submitGeneration: submitGeneration,
    setSource: setSource,
    loadTagReverseInfo: loadTagReverseInfo,
    loadI2iModels: loadI2iModels,
    fallbackCopy: fallbackCopy,
    bindEvents: bindEvents,
    loadComfyProcess: loadComfyProcess,
    runComfyProcessAction: runComfyProcessAction,
    renderComfyProcess: renderComfyProcess
  };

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
