# 更新日志（v2.0 → v4.1.2）

> 本文件保留了旧版 README 中「更新日志」章节的原文（v2.0 → v3.1.7），并自 v3.2.0 起同步记录新版本说明；v4.1.2 为当前发布版本。
> 每个版本同时在 [GitHub Releases](https://github.com/Moussesang/astrbot_plugin_comfyui/releases) 发布，那里每个 tag 对应一个版本的更新说明。

---

## v4.1.2

### 改进

- **强制兜底补画改为回复发出后执行**：`on_llm_response` 不再同步等待二次 LLM 补提示词。模型未输出可用 `<pic>` 时，任务挂到 `comfy_deferred_force_draw`，正文立即返回并发送；新增 `@filter.after_message_sent(priority=90)` 钩子在回复发送完成后后台执行补提示词、人设锚点注入、权限 / 敏感词 / 冷却校验，并复用 `_send_image_async` 异步发图。覆盖「用户要求画图但模型未输出 `<pic>` 且 think 无 tags」与 `llm_settings.force_draw_when_no_prompt=true` 两条兜底路径；正常 `<pic>` 路径与 think 内已有 tags 的快速路径保持不变。
- **资源版本刷新**：插件注册版本、`metadata.yaml`、WebUI 静态资源与预设导出文件名更新到 `4.1.2`。

## v4.1.1

### Bug 修复

- **修复编辑预设时丢失 `negative_extra`**：`StylePresetStore.save()` 改为按传入字段局部合并，缺省字段保留原有值；WebUI 预设弹窗补齐「额外负面提示词」输入框并完整回显/提交，不再清空已保存数据。
- **统一预设应用逻辑**：`comfyui_presets.py` 新增 `apply_preset_to_generation()` 共享助手。QQ `/画图 #预设名` 现在会一并应用预设的 `params`（steps / cfg / sampler_name / scheduler）、`loras` 及尺寸；WebUI `applySelectedPreset()` 同步应用推荐重绘力度并在存在绑定工作流/负面词/LoRA 时给出明确提示。
- **修复空/损坏 `presets.json` 不回填默认预设**：`ensure_default_presets()` 在文件为空 `{}` 或 JSON 损坏时自动重新写入 4 套默认预设（损坏文件先重命名为 `.corrupted.<ts>.bak` 备份）。
- **修复非管理员只读提示与初始化调用位置**：WebUI 预设栏对非管理员增加明确只读提示；将误放在 `runComfyProcessAction` 里的 `loadPresets()` 移回 `loadAll()`。

### 新功能

- **预设适用模式与重绘力度**：风格预设新增 `mode`（`all` / `txt2img` / `img2img`）与可选 `denoise` 字段，`GET page/presets` 支持按 `mode` 筛选。
- **预设导入 / 导出 / 恢复默认**：新增 `GET page/preset-export`、`POST page/preset-import`、`POST page/preset-reset` 接口与 WebUI 对应按钮，支持 JSON 一键导入导出与恢复 4 套内置默认预设。
- **离线单元测试**：新增 `tests/test_v411_presets.py`，覆盖预设合并保存、防字段丢失、空/损坏 JSON 自动恢复、模式筛选、批量导入导出与 `#预设名` 解析。

## v4.1.0

### Bug 修复与稳定性加固

- **补齐插件 `terminate()` 生命周期与后台任务强引用追踪**：`main.py` 新增 `_bg_tasks` 与 `_spawn_task()`，替换全部 8 处游离 `asyncio.create_task()` 调用；插件卸载/重载时优雅取消未完成任务并关闭共享 HTTP 会话。
- **消除异步路径同步写盘与裸 `except:`**：`main.py` 全部图片写盘统一改用 `asyncio.to_thread(img_path.write_bytes, ...)`；3 处裸 `except:` 收窄为 `except Exception:`，避免吞掉 `asyncio.CancelledError`。
- **HTTP 长连接池复用**：`comfyui_api.py` 维护事件循环绑定的共享 `aiohttp.ClientSession`（`_SessionBorrow` 借用模式），降低远程 HTTPS 重复握手开销。
- **审计日志自动轮转**：`audit/audit.jsonl` 改用异步线程写入，超过 2 MB 时自动原子截断保留最近 2000 条。
- **WebUI 轮询与下载修复**：`pages/comfyui/app.js` 的 `pollTask()` 改为可追踪取消的 `state.pollTimers`；`URL.revokeObjectURL` 释放延迟延长至 60 秒，避免大 PNG 下载偶发截断。

### 架构模块化与通信升级

- **新增独立模块**：
  - `comfyui_png_meta.py`：PNG `iTXt`/`tEXt`/`zTXt` 元数据写入与反向解析（支持插件 `comfyui`、ComfyUI 原生 `prompt` 节点图与 A1111 `parameters`）。
  - `comfyui_presets.py`：风格预设持久化存储（`presets.json`）与 `#预设名` 提示词解析。
  - `comfyui_ws.py`：ComfyUI `/ws?clientId=...` 实时节点进度与 `b_preview` 预览帧监听（不支持或断连时自动降级回 HTTP `/history` 轮询）。
  - `comfyui_pool.py`：多后端池 `BackendPool`，按队列负载分流并在主节点离线时故障转移。
- **新增离线回归测试集**：`tests/test_v410_features.py` 覆盖工作流图分析、PNG 元数据编解码、风格预设 CRUD、`#预设名` 解析、WebSocket 预览帧解码与多后端池选路。

### 新功能

- **实时采样进度与预览图**：WebUI 文生图与图生图页实时显示当前节点、采样步数进度条及 `b_preview` 预览图。
- **PNG 元数据一键导入**：新增 `POST page/parse-png-metadata`，WebUI 文生图页新增「📥 导入 PNG 参数」，支持读取本插件或 ComfyUI 原生导出的 PNG 自动回填提示词、尺寸与采样参数。
- **风格预设（Presets）**：新增 `page/presets`、`page/preset-save`、`page/preset-delete` 接口与 WebUI 预设栏（页内弹窗新建/编辑、二次点击确认删除，兼容 iframe 视图并适配深色主题下拉框）；首次启动预置 4 套默认预设（`赛璐璐`、`厚涂插画`、`胶片质感`、`水彩绘本`）；QQ 支持 `/画图 #预设名 <描述>` 与 `/comfy_preset` 指令。
- **显存释放（`/free`）与多后端池**：新增 `workflow_settings.auto_free_vram_on_switch`、`remote_api.fallback_servers` 配置；新增 `POST page/free-vram`、WebUI 顶栏「♻ 释放显存」按钮及 QQ `/comfy_free` 指令。
- **批量抽卡（1–4 张）与创作闭环**：WebUI 文生图支持选择 1–4 张批量生成，完成后内联展示卡片并提供「图生图」「反推」「详情」一键流转。

---

## v4.0.3

### WebUI 右上角 ComfyUI 启停按钮

- **WebUI 与 QQ 指令共用 ComfyUI 进程管理器。** 页面右上角新增「▶ 启动 ComfyUI」「■ 停止 ComfyUI」按钮与进程状态徽标；仅 WebUI 管理员可操作，复用 `_get_comfy_process_manager()` 与 `ComfyUIProcessManager`，QQ `/comfy_start`、`/comfy_stop`、`/comfy_status` 行为不变。
- **状态与安全边界一致。** 进程状态通过 `page/comfy-process-status` 读取（仅返回启停所需字段，不暴露本机路径与日志位置），启停通过 `page/comfy-process-start` / `page/comfy-process-stop` 管理员接口执行并写审计日志；启用开关、仅本机地址、外部占用、非自有进程、配置异常等限制与 QQ 指令共用同一判断。
- **操作反馈与防重复提交。** 启动 / 停止期间按钮禁用并显示「启动中… / 停止中…」与等待提示，请求超时按管理器配置的启动 / 停止超时放宽；成功或失败后显示可关闭的结果提示条并刷新进程 / 系统状态。非管理员只读，窄屏头部自动换行。
- **资源版本刷新。** 页面静态资源与插件注册版本更新到 `4.0.3`，重载插件后加载新版页面。

---

## v4.0.2

### 严格原生图生图模式与 WebUI 工作台修复

- **新增严格原生图生图模式（`workflow_settings.native_img2img_strict`，默认开启）。** 工作流含接入采样器上游的原生图像输入节点时，图生图只把本次上传图像写入这些 `LoadImage` 节点，工作流自带的提示词、denoise、seed、步数、CFG、LoRA 与连线全部保留；用户附加的提示词、重绘力度、LoRA、生成参数、尺寸与模型选择不会写入工作流。
- **原生图像输入按拓扑识别。** 从采样器上游链接追踪实际图像输入节点，兼容不同节点 ID、多个 `LoadImage` 输入与 `ReferenceLatent` 等参考图 conditioning 分支；孤立未接入采样链路的 `LoadImage` 不受影响。
- **严格模式禁止文生图。** WebUI、QQ 指令、LLM 自动绘图与工具入口统一拦截含原生图像输入节点的工作流用于文生图；关闭 `native_img2img_strict` 开关后恢复旧版图生图注入行为。
- **WebUI 新增可见开关。** 「严格原生图生图模式」卡片仅在「图生图」页签显示，其他页签隐藏；页面读取 `page/status` 返回的 `native_img2img_strict`，管理员可直接切换并保存到插件配置，后续预检与图生图请求即时读取新值，无需重载插件。非管理员只读显示，保存失败自动回滚。
- **修正历史筛选下拉栏。** 工作流 / 模型 / 来源选项按内容自适应宽度并限制在视口内，长名称完整换行显示，行距与点击区域加大，悬停可查看完整名称；菜单靠近视口右侧或底部时自动回收、上翻并限制高度。
- **资源版本刷新。** 页面静态资源与插件注册版本更新到 `4.0.2`，重载插件后加载新版页面。

---

## v4.0.1

### 安全、权限与数据完整性

- **WebUI 身份与 QQ 身份分离。** 新增 `control.webui_admin_users`（Dashboard 用户名）、`webui_allow_users`、`webui_audit_enabled`；WebUI 管理员不再读取 QQ `admin_ids`。WebUI 所有管理接口（模型切换、尺寸保存、工作流上传 / 重命名 / 删除、跨用户队列 / 审计等）逐路由鉴权，并补齐 `lockdown` 对 WebUI 的阻断。
- **命令权限补齐。** `/comfy_current` 增加 QQ 权限与管理员判断并处理 API 未连接；`/comfy_save` 增加安全文件名（拒绝路径穿越 / 辅助文件 / 控制字符）、工作流结构校验、已有文件先备份、临时文件原子替换。
- **工作流文件名兼容内部空格。** WebUI 切换、历史回显与工作流管理允许中文及文件名内部的普通空格（如 `My Workflow.json`、`示例 工作流.json`）；继续拒绝空名称、路径分隔符、`..`、冒号、控制字符、尾部空格、超长名称以及 `.steps.json` / `.lora.json` 辅助文件。
- **删除调试后用命令。** 移除 `comfy_probe_send`、`comfy_test_send2`、`api_test_all` 及其探测代码，避免未鉴权的测试入口留在正式插件中。
- **WebUI 鉴权顺序修正。** 敏感词先于冷却扣减；非法尺寸 / LoRA / 参数在预检失败时不扣冷却；强制补画调用 LLM 前先做 QQ 权限与 API 连接检查。
- **历史清理不再破坏结构化消息。** `discard_prompt_from_history` 只处理本轮新增的 assistant 消息；文本字符串和 `list` parts 均保留 think、图片、工具等非文本部分，仅清洗文本 part 中的 `<pic>` 等标签，不再对 parts 列表执行 `str()` 覆盖。
- **非数字 self_id 不再崩溃。** 统一整数解析；缺失或非法时退回 `chain_result` 直接发图，不构造 `Node(user_id=0)`。
- **WebUI 生成有界。** 宽高范围 64–4096、成对指定、按工作流 (`multiple` / 8) 对齐、像素总数不超过 `image_size.max_pixels`（默认 8,388,608）；LoRA / 参数统一校验。QQ 指令、LLM 工具、页面与引擎共用校验路径。

### 引擎与工作流

- **取消与超时定向化。** `cancel_prompt` 对排队项删除队列项、对运行项发送带 `prompt_id` 的 `/interrupt`，不再无差别中断其他任务；任务被预先取消时不再 POST；等待超时主动定向取消。新增 `CancelledError` 语义，取消不计为普通失败。
- **参数覆写只在安全范围生效。** 单次生成可覆写基础采样器的 `seed / steps / cfg / sampler_name / scheduler`；多阶段工作流只改基础阶段，保留高清修复等后续阶段原参数；支持 `KSamplerAdvanced` 的 `add_noise` / `start_at_step` 与 `RandomNoise` 种子；不再把所有采样器一起改成同一组值，也不对原生图生图写入无效 `denoise`。
- **自定义采样器包装节点兼容。** 除标准 `KSampler` / `KSamplerAdvanced` 外，类名包含 `KSampler` 且带 `latent_image` 输入的自定义包装节点（如 `XB_KSampler`）也会按连接结构识别为采样器；提示词、参数覆写、尺寸、图生图与重绘力度按其真实链路生效，类名包含 `KSamplerAdvanced` 的节点沿用 `add_noise` / `start_at_step`。
- **LoRA 与尺寸修复。** img2img 默认遵循 LoRA 选择；清空默认 LoRA 可生效；工作流与 LoRA / 步骤 sidecar 按当前文件匹配；只对可识别的潜空间节点覆写尺寸，`LatentUpscale` 不被误改；图生图原生分支也处理 LoRA / 宽高 / 参数。
- **反推修复。** `api_query` 请求字段与配置 `enable_api_query` 统一；反推工作流与 `/comfy_save` 文件名进行路径与类型校验；输入图使用临时文件并在结束后清理。
- **上传与历史安全。** 引擎上传图使用确定性名称，减少累积；PNG 元数据写入 iTXt；URL / 错误文本脱敏；BOM 兼容（`utf-8-sig`）；新增工作流图分析、采样选项、系统状态、远端队列、预检与生成上下文接口。
- **远程鉴权与可观测性。** 新增 `remote_api`（`api_key / header_name / api_key_prefix / extra_headers / verify_ssl / request_timeout_seconds`），HTTP 请求统一带认证；API 记录最近错误供状态页显示（脱敏）。

### WebUI 工作台

- **三页升级。** 文生图支持 LoRA / 参数 / 尺寸 / 预检 / 停止 / 队列 / 历史筛选与收藏；图生图支持临时工作流与模型、参数与宽高、预检与停止；反推支持编辑 tag 并写入文生图 / 图生图输入。
- **任务队列。** 新增 `comfyui_core.GenerationJobRunner`：每用户并发上限、全局上限、排队位置、停止中状态、按 owner 取消、终态 TTL 回收；页面任务与 ComfyUI 远端队列共同展示。任务状态中标明本地终态；重启不保留内存任务。
- **QQ 任务统一入队。** QQ 指令与 LLM 出图触发的文生图、图生图与反推任务统一登记到同一任务队列，以 `qq:<发送者 ID>` 标识归属；管理员勾选「查看全部用户任务（管理员）」后可查看并停止任意任务，普通用户仍只看到自己的 Dashboard 任务。QQ 任务不占用也不阻塞 WebUI 并发 / 队列限额。
- **生成前预检。** 校验工作流可读、提示词、LoRA、参数可覆写、尺寸、ComfyUI 在线、节点与模型候选；阻断项直接返回原因，不创建注定失败的任务。
- **工作流管理。** 新增校验、上传（覆盖前备份、附属 sidecar 清理）、重命名（原子搬移主文件与 sidecar、当前工作流同步切换）、删除（备份含 sidecar、禁止删除当前 / 最后一个）。
- **系统监控与审计。** 显示 ComfyUI 版本 / 系统 / 设备显存 / 队列 / 插件任务 / 最近错误；管理员操作写 `audit/audit.jsonl`。
- **历史与导出。** 历史接口支持 q / 工作流 / 模型 / 来源 / 用户 / 收藏 / 时间 / 排序 / 分页与筛选项聚合；支持单条收藏、元数据 JSON 导出、带 iTXt 元数据的 PNG 下载、单删 / 批量删（按所有者）。
- **历史筛选下拉交互修复。** 工作流 / 模型 / 来源筛选改为受控下拉列表：选定选项后重新点击、聚焦或展开会显示全部候选，无需先清空输入框；输入关键字可过滤，清空或重置恢复全部，保留分页、排序与收藏等原有历史请求参数。
- **失败一致性与清理。** 页面生成先完成图片写入再记录历史（避免历史引用不存在的文件）；临时图片异常路径也会清理。

### 进程与日志

- **停止只杀自有进程。** 进程管理器通过 PID / 创建时间 / 命令行指纹核验，仅结束由插件启动的进程树；端口被外部进程占用时抛出可读错误，不按端口误杀。进程状态持久化到 `logs/comfyui_process_state.json`。
- **启动日志自动清理。** 新增 `comfyui_process.log_retention_days`（默认 30 天、至少 1），每次启动清理 `logs/comfyui_*.log` 中修改时间超过保留期的文件；保留当前启动日志、不删除非日志文件，清理失败仅警告不阻断启动。仅在启动时清理，无常驻定时任务。
- **AstrBot 日志接口规范。** `comfyui_process.py` 移除 Python 内置 `logging` 及 `logging.getLogger(__name__)`，统一改用 `from astrbot.api import logger` 记录进程状态、启动日志清理等告警与信息，日志统一由 AstrBot 管理。

## v3.2.0

- **新增管理员 QQ 指令 `/comfy_start`（别名 `/comfy启动`、`/启动comfyui`）**：启动本机 ComfyUI 并等待配置端口开放，已在运行时直接提示无需重复启动。
- **新增 `/comfy_stop`（别名 `/comfy关闭`、`/关闭comfyui`、`/停止comfyui`）**：结束插件启动的进程树及监听配置端口的进程，并等待端口释放。
- **新增 `/comfy_status`（别名 `/comfy状态`）**：查看运行状态、PID、启动方式与最近日志。
- **新增 `comfyui_process` 配置段**：`enabled`、`comfyui_dir`、`launch_script`、`launch_args`、`port`、`startup_timeout`、`stop_timeout`。`comfyui_dir` 可填便携版根目录、`ComfyUI` 目录或批处理路径；优先使用 `launch_script`，否则自动查找 `AutoLaunch_ComfyUI.bat`（或其它含 comfy 的批处理），再回退到 `python_embeded\python.exe main.py`。
- **安全与限制**：仅允许本机地址启停，非管理员会被拒绝；启动、停止或状态查询失败时返回中文错误信息，启动失败回复附带日志末尾；启动日志写入插件数据目录 `logs/comfyui_<时间>.log`。
- **其他**：新增 `tests/test_comfyui_process.py`（35 项单元测试）；README 更新日志说明同步调整。

## v3.1.7

- **修复「dump 前缀 + 正文」形态的 think 泄露。** v3.1.6 只覆盖了「整段就是一个 parts 列表」的情况；实际还会出现模型把 `[{'type': 'think', 'think': '…'}]` 放在行首、真实正文接在下一行，形如 `[{'type': 'think', …}]\n侧面。灯别调亮`。整串交给 `ast.literal_eval` 或补一个 `]` 都必然 `SyntaxError`，解析返回空，脏串照样发了出去，连 TTS 也照念。
- **新增前缀结构扫描。** `_scan_leading_structure` 引号与转义感知地定位行首 list 结构的结束下标，`_split_part_dump` 据此拆出 `(parts, rest)`：先解析前缀 dump、剩余部分作为正文 `rest`；再退回「整段 dump（模型常把末尾 `]` 吃掉）」；再按 `'text': '…'` 字段片段抢救被截断的字面量。
- **解析不出来也不外泄。** 所有候选都失败时，整段按 think 丢弃、只写空 `MessageChain()`，宁可这一轮不发文字，也不把未解析的原文送上屏；think 一律不进可见正文。
- **历史里嵌套的脏回复一并回收。** `_part_dump_to_plain` 现在对 parts 列表里的每个 `text` 段负载递归还原，「历史消息是 parts 列表、列表里的 text 又是一段 dump」这种双层结构也能清洗成纯正文。
- **正文拼接规则。** 前缀 dump 自带 `text` 段时按「text 段 + 换行 + rest」拼成正文，只有其中之一时直接用那一段，不会凭空多出空行。
- **可观测性**：还原时输出一条 warning，只记录 think 字数与正文前 40 字；日志里的乱码标记修正为 🧩。

## v3.1.6

- **修复模型把内部 parts 结构整段泄露到聊天。** 部分模型的部署没有把思考与正文分字段返回，而是把内部的 parts 列表按 Python repr 当成正文吐出来，形如 `[{'type': 'think', 'think': '…'}, {'type': 'text', 'text': '给了。'}]`。旧解析链只认 `<think>` / `<pic>` 标签，这种文本里一个控制标签都没有，`_extract_prompt_before_filter` 的唯一写回分支 `if cleaned_text != full_text:` 不成立，脏串原样留在 `completion_text` 里发了出去，连 TTS 也照着念。
- **新增 parts dump 识别与还原。** `_PART_DUMP_HEAD_RE` 只按开头特征（`[{"type": "think" | "reasoning" | "text"`）判定，不做全文匹配，不会误伤正常回复；`_parse_part_dump` 先走 `json.loads`，失败再用 `ast.literal_eval` 兜住单引号 repr，模型把结尾 `]` 截断时补一个括号重试；只接受 `type` 为 `think` / `reasoning` / `text` 的条目。
- **think 归位，正文上屏。** `_part_dump_to_plain` 把 `text` 段拼成可见正文、丢弃 `think` 段；`_recover_part_dump_reply` 再把正文过一遍控制标签清洗写回 `completion_text` 与 `result_chain`，同时把 think 内容并进 `resp.reasoning_content`，从思考里取 tags 的绘图兜底逻辑照旧可用。正文为空时写空 `MessageChain()` 而不是空 `Plain`，不会额外发一条空消息。
- **历史里已经落盘的脏回复一并回收。** 本轮识别出 dump 时置 `comfy_part_dump_recovered` 标记，回合结束的 `on_decorating_result`（priority=6）据此扫对话历史，把脏 assistant 消息替换成纯正文，避免模型下一轮照着学。
- **非 dump 文本零副作用。** 普通回复、带 `<pic>` 的回复、空串、长度超过 131072 的异常长文本都不进入该分支；原有四处写回点（planning 前缀兜底 / no-entries / 单图 / 多图）统一改用 `_write_back_visible_text`，空正文与正常正文两条路径行为一致。
- **可观测性**：识别到 dump 时输出一条 warning，只记录 think 字数与正文前 40 字，便于事后核对，不打印完整思考。

## v3.1.5

- **`/反推` 不再把结果甩回 WebUI。** 旧版在 tag 数量多时走降级分支，只回一行「各分类数量」并提示「请到 WebUI 反推页查看完整 tag」，实际等于没有结果。现在 `_format_tag_reverse` 去掉 `limit` 形参与降级逻辑，**始终返回全部 tag**，按分类分组原样输出。
- **超长内容按 1300 字分段发送。** QQ 单条消息约 1300 字上限，新增类常量 `_TAG_REVERSE_CHUNK_LIMIT = 1300` 与 `_split_chat_text()`：按行装段，单行本身超限时**优先在该行的 tag 分隔符 `, ` 处断开**，实在没有分隔符才硬切，保证不把一个 tag 切成两半；调用点改为逐段 `yield event.plain_result(chunk)`，一条 `/反推` 会连续发出多条消息。
- **切分可逆**：所有分段重新拼接后与原文逐字节相同（`test_split_chat_text_chunks` / `test_split_single_overlong_line` 断言 `"".join(chunks) == text`），不会因为分段丢 tag 或多出字符。

## v3.1.4

- **新增 `llm_settings.inject_mode` 开关，把「提示词走哪条注入通道」变成可选项。** 市场审核建议把这段绘图系统提示词从 `req.system_prompt` 挪到 `req.extra_user_content_parts` + `mark_as_temp()`。本版把这个建议做成了一个**配置项**，默认值 `system` 保持 v3.1.3 的原有行为，需要时可以把值改成 `temp_parts` 走审核建议的通道；宿主版本不支持临时内容块时自动回退 system 注入，不会丢提示词。
- **为什么默认仍然是 `system`。** 三条实测结论：① AstrBot 的 LLM 请求钩子在 `builder.py` 里排在 `system_prompt` 组装完成之后（人格、安全指令、子代理、工具模式提示词都先拼完才轮到插件），插件只是往 system 尾部追加，**system 开头那段逐字节不变，上游的前缀缓存照常命中**；② 这段提示词实测 6242 字，全文没有 `{time}` / `{date}` / `strftime` / 星期 / 日期等任何随时间变化的字段，配合「已存在则不重复追加」的判重，同一会话里注入内容逐轮完全一致；③ `lora_control.enabled` 默认关闭，LoRA 目录清单根本不会进这段文本。反过来，把静态提示词搬到 `extra_user_content_parts` 会被拼到用户发言之后（历史尾部），从「可缓存前缀」变成「每轮都要重算的尾段」，同时指令权重低于 system 位置，属于反向优化。
- **易变内容仍然走临时内容块。** 真正会逐轮变化的是绘图失败状态（带 `HH:MM:SS` 时间戳），它在 v3.1.3 已经改走 `extra_user_content_parts` + `mark_as_temp()`，本版把这段逻辑抽成 `_append_temp_content_part()` 与 `inject_mode` 共用，行为不变。

## v3.1.3

- **修复 think 兜底永远取不到 tags。** 从模型正文里抠 `<think>` 块的正则被写成了 `r"oppablethink>(.*?)</think>"`（多了一段 `oppable`），实际永远匹配不到任何内容，于是「用户点名要画、模型把 tags 写在 think 里」这一整条兜底路径长期是死的。现在改为 `r"<think[^>]*>(.*?)</think>"`，同时兼容 `<think type="plan">` 这类带属性的写法；无 `prompt:` / `tags:` / `提示词:` 标注的 think 内容仍然按 v2.9.5 的收敛规则丢弃，不会再把思考过程当提示词送出。
- **启动时不再无条件重写 `_conf_schema.json`。** 工作流列表回写只影响 WebUI 下拉候选，但旧代码每次初始化都直接覆盖插件安装目录里的 schema 文件，且是就地写：一旦写入中途失败（断电、文件被杀软占用），下次加载会因为「插件配置 schema 不是有效的 JSON」整个插件起不来。现在先比对 `options` / `enum` 与当前工作流列表，**内容一致就完全跳过写盘**；确实需要更新时先写同目录 `.tmp`、`flush` + `fsync`、再用 `os.replace` 原子替换，异常只记 error 日志不影响初始化。
- **绘图失败状态不再每轮污染 System Prompt。** `_inject_draw_failure_context` 原本把带时间戳的失败原因拼到 `system_prompt` 末尾，而那条注入每轮都可能变化，等于每轮改一次提示词前缀，上下文缓存命中率被打掉。现在优先把状态块放进 `req.extra_user_content_parts` 并 `mark_as_temp()`（只在本轮生效、不写回历史），只有宿主不支持时才回退到旧的 system 注入；同时删掉了 `hasattr(req, "add_user_text")` 这个死分支——`add_user_text` 在 AstrBot 核心里根本不存在，那个 if 从来没进去过。
- **删除每轮就地改写 `conversation.history` 的清理逻辑。** `_clean_pic_tags_from_req` 在 `discard_prompt_from_history` 开启时，会在 LLM 请求钩子里直接改 `req.conversation.history` 里的助手消息。但主路径下 `req.contexts` 来自事件存储（`astr_agent_runtime/main_agent/request.py` 的 `req.contexts = conversation.content or []`），改这份 legacy 快照既不影响本轮请求、也基本不会落库，纯粹多一次写盘风险；真正负责清理的是回合结束后的 `_cleanup_history_prompts`（`on_decorating_result`，走 `conv_mgr.update_conversation` 正规路径），两处重复。in-flight 那份已删除，`disable_prompt_from_history` 的行为保持由回合后清理负责。

## v3.1.2

- **修复 Krea2 家族模型被整片隐藏。** 家族判定里重名（anime）与产品线（krea2）两张标记表同时命中时，旧代码只看文件名是否以 `.json` 结尾就下结论：工作流名以 `.json` 结尾时一律判 `anime`，于是名字里带 `Anything` 的 Krea2 工作流（内置的 `Krea2-Anything2Real-V3_api.json` 就是）被算成 anime 家族，模型选择器里只剩 anima / MiaoMiao 那批候选，`Krea-2\` 目录下的模型一个都看不到。现在改成**按标记出现位置判主次**：`Krea2-Anything2Real-V3_api.json` 产品线写在前面 → `krea2`，`Anime_Krea2_workflow.json` 画风写在前面 → 仍是 `anime`；模型文件（非 `.json`）里产品线一律优先，`Krea2-krea2Anime_v15_int8_convrot.safetensors` 稳定归 `krea2`。修改点 `comfyui_api.py` 的 `_model_family`。
- **实测结果**：用内置 Krea2 工作流拉一遍 UNETLoader 候选，34 项里保留 14 项，正好是 `Krea-2\` 目录下全部 14 个 UNet（含 `Krea-2\放大\` 子目录里的 Krea2 / seedvr2），当前在用的 `Krea-2\Krea2-ultra_v16_int8_convrot.safetensors` 也在其中；修复前同一工作流只剩 13 项 anima / MiaoMiao 候选、`Krea-2\` 一个都不剩。
- 新增两条回归：`tests/test_model_switch.py` 的 `test_workflow_name_mentioning_anything_keeps_krea2_family`（名字带 `Anything` 的 Krea2 工作流判 `krea2`，而画风写在前的 Anime 工作流仍判 `anime`）与 `test_krea2_workflow_lists_krea2_models`（Krea2 工作流下 Krea2 候选全部保留、anima 与未知模型照旧被过滤），该文件累计 16 项全部通过。前端 `pages/comfyui/app.js` 没有第二套家族逻辑，无需改动。

## v3.1.1

- **WebUI 新增「停止任务」按钮。** 文生图 / 图生图 / 反推三页的执行按钮旁边各加了一个红色的停止按钮，只在任务真正跑着的时候可点。点下后前端调新增的 `page/cancel` 路由，后端给任务置取消标记，下一次轮询（1 秒一次）发现标记就对 ComfyUI 发 `POST /queue {"delete": [prompt_id]}` 把排队项删掉、再发 `POST /interrupt` 中断正在执行的采样，任务状态变成 `canceled` 并显示「已停止本次生成 / 重绘 / 反推」，随后按钮与输入状态自动复位。实现上给 `generate` / `generate_img2img` / `generate_tag_reverse` 各加了一个 `cancel_event` 参数（`threading.Event`），取消只在本任务的作用域内生效；`page/cancel` 按 Dashboard 身份校验 owner，别人的任务和已结束的任务都动不了（后者幂等返回原状态），任务结束后取消标记会随任务一起清理。
- **重绘力度放开为 0%–100%，两头都真正可用。** **0% = 不重绘**：`generate_img2img` 不再把原图编码成采样潜空间，而是让采样器从空潜空间起步，等于用所选模型按提示词从零生成一张（原生图生图工作流仍会上传原图作为编辑模型的条件参考，见下一条）；**100% = 完全重画**：仍按原图编码潜空间但 `denoise` 写 1.0。前端只拦 `< 0` 与 `> 100`，后端 `page_img2img` 与 `_apply_img2img`、配置读取、QQ `/comfy_redraw` 的力度解析（`0~1`）同步放开。
- **0% 力度支持「原生图生图工作流」。** 上一版遇到自带 `LoadImage` + `VAEEncode` 的工作流（内置的 `K2-Anything2Real-V3_api.json` 就是这种）会直接报「没有空潜空间节点」把 0% 堵死。现在新增 `_ensure_txt2img_latent`：没有空潜空间就按工作流里实际加载的 VAE / UNet 名称新建一个 `Empty*Latent*` 节点（`qwen` / `flux` / `sd3` / `krea` 走 16 通道，`sd15` / `sdxl` / `anything` 走 4 通道），提交前用 `GET /object_info/<class>` 确认该类在当前 ComfyUI 上存在，然后把**图生图采样阶段**的 `latent_image` 指过去、`denoise` 归 1.0。原图仍然上传并填进工作流自带的 `LoadImage` 作为条件参考；多级采样只改第一级，细化阶段的潜空间来源不动。
- **原生图生图工作流的力度与描述不再被吞掉。** 这类工作流以前只填图、不改 `denoise`，100% 也还是工作流写死的 0.18（等于轻微调整），页面填的描述也被静默丢弃。现在新增 `_apply_native_denoise` 把力度写进图生图采样阶段，新增 `_inject_native_prompt` 把描述写进带图像输入的编辑指令节点（如 `Easy_QwenEdit2509` 这类带 `prompt` 字段的编辑节点），没有这类节点时保持工作流原样。
- **图生图提示词改为可以留空。** 页面的「画面描述」标签回到「（可留空）」，去掉了 `required` / `aria-required`，空描述直接提交；后端 `page_img2img` 不再因空串报「请先填写提示词」，只在超过 4000 字符时拒绝。真正留空时 `generate_img2img` 把提示词按 `None` 传给 `_inject_params`，**保留工作流自带的提示词文本**（传空串会把提示词节点清空），所以留空 = 只按重绘力度改造原图。**QQ 侧 `/comfy_redraw` 同样可省略描述。**
- **停止中的过渡态。** 点下停止后任务会先进入 `canceling`（「正在停止…」），等下一次轮询确认 ComfyUI 那边真的停了才落到 `canceled`。前端通用轮询器原来只把 `queued / generating / running` 当「继续轮询」，`canceling` 会被当成终态直接收尾，于是界面永远停在「正在停止…」、按钮也不复位 —— 已修，`canceling` 现在继续轮询直到拿到终态；同时给 `canceled` 加了独立的警示色（`state-warn`，琥珀色），和失败（红）、完成（绿）、进行中（灰）区分开。
- 新增回归 `tests/test_cancel_task.py`（`_abort_prompt` 的两个 ComfyUI 调用、三个生成方法的取消返回、`page/cancel` 路由与鉴权、力度边界 `<0` / `>100` 被拒而 `0` / `100` / `55` 放行、空描述放行、幂等与状态判定）、`tests/test_img2img_workflow.py` 的 0% / 100% / 空描述 / 原生工作流四组用例（0% 不上传原图且不生成 `LoadImage`/`VAEEncode`、100% 仍写 `denoise 1.0`、空描述保留工作流原文本、原生工作流 0% 自动补空潜空间且只改图生图采样阶段并保留细化阶段与 `VAEEncode`、无采样节点时才报错），以及 `tests/test_webui_tagrev.js` 的第 8–13 段（空描述照常提交且 `prompt` 为空串、`-1`/`101`/`150` 被前端拦下而 `0`/`100` 放行、三个页面的停止按钮各自发出 `page/cancel`、`canceling` 过渡态继续轮询并最终复位且结果用警示色）。

## v3.1.0

**三页视图**

- **WebUI 改为三页侧边导航：文生图 / 图生图 / 反推。** 单目录 SPA，不新增插件页入口；左侧侧边栏切换，刷新后回到上次停留的页。原「ComfyUI 画图」页的全部内容原样保留在文生图页。

**反推 tag**

- **新增「反推」页：图片 → Danbooru tag。** 上传图片或直接点选历史图，跑 `wd_reverse_api.json`（`WD14TaggerPlus` + `DanbooruTagClassifier`），返回 14 个分类：全部 / 质量·元 / 计数 / 角色 / 系列 / 画师 / 身体特征 / 服装 / 姿势 / 表情 / 背景 / 配饰 / 其他 / 未分类。单击任意 tag 即复制，也可一键复制全部，方便直接粘到文生图页。
- **新增 `/反推` 指令（QQ 可用）。** 与 WebUI 反推页同一套后端（WD14 + 14 分类、暂停节点自动剪枝、在线查询默认关闭），支持两种取图方式：① **同一条消息**里发图 + `/反推`；② **引用**一张图再发 `/反推`（引用消息里的图片由 OneBot 适配器放进 `Reply.chain`，插件直接读取，缺 `chain` 的平台回退到 AstrBot 的引用解析工具）。结果按分类分段输出，超过 1800 字自动降级成「各分类数量」并提示去 WebUI 看完整 tag。同时 `/图生图` 也支持引用图片了。
- **暂停节点自动剪枝。** `DanbooruTextPassthrough` 这类节点在 API 提交时会无限等待前端点「继续」，表现是任务永远查不到 history。反推提交前会自动剪掉该节点**及其全部下游依赖**，工作流文件本身不用改；剪掉了哪些节点会写进日志。
- **在线查询默认关闭。** `启用API查询` 默认覆写为 `false`，只查本地标签库（`weilin_tags.db` / `gelbooru_tags.csv` 等），实测单张 2 秒完成；开启在线查询后本机每个未命中 tag 都要等 10 秒超时。
- **新增配置段 `tag_reverse`**（反推工作流文件、是否启用在线查询、图生图默认重绘力度、反推超时），无需改代码即可换反推工作流。
- **内置 `workflow/wd_reverse_api.json`**，首次安装自动复制到数据目录；也可在反推页下拉框切换到你自己的带 `WD14TaggerPlus` / `DanbooruTagClassifier` 的工作流。
- 新增后端路由 `page/tag-reverse`、`page/img2img`、`page/tag-reverse-info`，沿用原有鉴权（登录用户、锁定、敏感词、冷却、LoRA 上限）。
- **反推工作流自动排除**：含 `WD14TaggerPlus` / `DanbooruTagClassifier` 且**不含采样节点**的 JSON 会被识别为反推专用，不再出现在文生图 / 图生图的工作流切换列表、`/comfy_ls` 列表与插件配置的 `json_file` 下拉里（判定按内容而非文件名，你自己加的反推工作流同样生效；同时含采样节点的「出图 + 打标」组合流照常保留在出图列表）。

**WebUI 图生图**

- **新增 WebUI 图生图页。** 选图（本地上传或历史图）→ 提示词 + 重绘力度（默认 55%）+ 可选 LoRA → 复用现有 img2img 改造流程出图，结果写入历史并标记来源「WebUI 图生图」；原图与临时上传图分别处理，不会误删你的历史图。
- **图生图页可单独选工作流。** 页面新增「图生图工作流」下拉框，只作用于本页重绘：不选则跟随当前工作流，选中后本次重绘用该工作流而**不切换**文生图正在用的那个。实现上给 `generate_img2img` 增加 `workflow_file` 参数并透传到 `_load_workflow` / `get_lora_runtime_context` / `_load_steps_override` / LoRA manifest 解析，全程不改实例状态，因此并发与 `await` 轮询期间不会串流；**QQ 侧 `/图生图` 不传该参数，行为与之前完全一致**。顺带修掉页面级调用会改写全局 `input_node_id/neg_node_id/output_node_id` 的隐患。
- **图生图页可单独选模型。** 工作流下拉框右边新增「模型（Checkpoint / UNet）」下拉，候选按所选工作流的加载器实时过滤（`page/models` 现在接受 `workflow` 参数），只影响本页本次重绘：`generate_img2img` 新增 `model_override` 参数，仅改写本次提交的副本、**不写回工作流 JSON**；不选则沿用工作流里写好的模型。**QQ 侧 `/图生图` 不传该参数，行为完全一致。**

**维护性修复**

- **工作流备份自动回收**：`workflow_backups/` 里每个工作流最多保留 `workflow_settings.max_backups` 份（默认 20，尺寸修改备份与模型切换备份**合计**计数），超出的按修改时间删最旧，长期改尺寸 / 换模型不会把磁盘堆满。同时修掉了尺寸备份原本写到 `data_dir/workflow_backups`、与模型切换备份分成两个目录的错位问题，现在统一在 `workflow/workflow_backups/`。
- **修复全部指令别名失效**：AstrBot 4.30.3 的 `@filter.command()` 只认单数 `alias=`，写成 `aliases=` 会被塞进 handler 的 `extras_configs` 而没有任何消费方 —— 于是 `/绘画`、`/重抽`、`/图生图`、`/白名单`、`/全局锁定`、`/当前wf`、`/lora测试`、`/敏感级别` 这些别名一直无效。现已全部改成 `alias=`，别名与主指令等价（同一 `CommandFilter`，冷却 / 权限 / 白名单判定完全一致）。
- **修复模型候选家族误判。** 以前 `MiaoMiao Anime.json` 下只看得到 2 个候选：`Krea2-krea2Anime_v15` 因为名字里带 `Anime` 被算成 anime 家族挤进来，而 `_Anima_*` / `_Ani2.9B` / `_Ani_2.5d` 这些 MiaoMiao 自己的模型被判成别的家族（甚至 unclassified）被隐藏。现在 `Krea2` 一律按产品线归 `krea2`（画风写在后面不算），`anima` 与 `anime` 互为同族别名，`Ani+数字` 这类缩写也归 anime —— 同一个工作流下从 2 个恢复成 13 个。另外工作流名看不出家族时改为**不过滤**（列出全部候选，同目录的排前面），不再拿当前 checkpoint 的名字去猜，避免一个偶然的模型名把整片候选藏掉；标记表也补上了 `Flux` / `SDXL` / `SD1.5` / `HiDream` / `HunyuanDiT` / `Kolors` / `Lumina` / `Chroma` / `Qwen-Image` / `WAN` 等常见生态，别家的命名识别率从 21% 提到 96%。

## v3.0.2

- **历史结果定位修复**：生成完成提示中的“在历史中查看”会直接打开对应图片的历史详情。
- **历史模型信息**：按本次实际提交的工作流快照记录 Checkpoint/UNet，并在历史详情中展示。
- **模型选择状态修复**：保存后继续选中实际保存值，忽略过期的模型列表响应，避免下拉框回落到首项。

## v3.0.1

- **LoRA 候选检测修复**：WebUI 直接读取当前工作流 LoRA loader 中的候选项，不再受 legacy LLM LoRA 开关影响；工作流内已有 8 个 LoRA 时，关闭 LLM 标签控制也会显示候选。
- **单次生成 LoRA 生效**：Dashboard 为本次生成显式开启 LoRA 应用；LoRA 选择、权重与触发词只作用于该次生成，并通过工作流副本提交，不改变保存的工作流或 LLM 标签控制设置。

## v3.0.0

- **WebUI 模型切换**：Checkpoint/UNet 加载器候选依当前工作流分类显示，按模型序号选择并保存到工作流；自动备份，分类依据工作流/文件名提示，最终兼容性由 ComfyUI 校验。
- **单次生成与 LoRA 控制**：WebUI 可编辑提示词、启用 LoRA、调整 strength/clip strength、选择触发词并提交生成；本次选择作为精确集合，仅作用于当前生成，不写回工作流。
- **访问与输入校验**：使用 Dashboard 登录身份、应用私聊敏感词/冷却设置；校验 LoRA 清单、数量、强度与触发词索引，并支持任务状态查询。

## v2.9.8

- **工作流模型切换**：管理员可用 `/comfy_model list` 查看当前工作流的 UNet/Checkpoint 加载器及数字候选，并按序号切换；候选根据工作流/文件名标记估算家族，未知工作流显示完整列表，过滤机制不等同于真实架构校验。切换前自动备份工作流并清理 LoRA 缓存。

## v2.9.7

- **LoRA 标签解析健壮性**：`<lora picks>` 支持单引号写法；残缺引号/未闭合的 lora 标签不再漏进聊天或提示词。
- **A1111 风格内联标签**：支持 `<lora:名字:强度>` 写法，正确解析并从提示词中剥除（此前会留在正文里导致 ComfyUI 端无法解析的残留）。
- **含冒号的 LoRA 名字不再误拆**：解析保留原始 token，未命中时按原始 token 逐级去尾冒号回退重试（如 `character:v2:0.8` → `character:v2` → `character`）。
- **强度上下限可配置**：新增 `lora_strength_min` / `lora_strength_max`（百分比，默认 0~150 即 0~1.5），越界自动钳制并输出告警。
- **末尾悬空 LoRA 不再丢弃**：多段 prompt 中位于末尾、未跟随 `<pic>` 的 LoRA 指定归属最后一个画图请求。
- **扫描与日志优化**：LoRA 目录扫描增量维护别名索引（去掉 O(n²) 重建）、事件循环外异步预热、扫描缓存纳入根目录 mtime；未命中与超限截断日志升级为 warning 并带名字。

## v2.9.6

- **插件简介与文档完善**：重写 `metadata.yaml` 的插件描述（desc）与帮助（help），完整覆盖 LLM 智能绘图、工作流热切换、图生图、LoRA 选型、WebUI 画廊、敏感词与访问控制等核心能力，并给出快速上手步骤；tags 扩充（AI绘画 / 文生图 / 图生图 / 画廊）。
- **版本号同步**：修复 `main.py` `@register` 中版本号仍为 1.2.0、描述仍为「ComfyUI Pro 连接器」的遗留不一致，现与 `metadata.yaml`（2.9.6 / ComfyUI_Remix）保持一致。

## v2.9.5

- **版本号提升**：本版本与 v2.9.4 重发版内容一致，包含内容合规修订——默认工作流不再内置特定模型（改为通用占位 `model.safetensors`，模型在工作流里自行选择）；默认系统提示词与自动补图指令清理示例标签，不再包含不适宜内容的示例与绕过表述；默认敏感词策略提升为 `full`（拦截 sexual/nudity 等类别）。

## v2.9.4

- **内容合规修订**：默认工作流不再内置特定模型（改为通用占位 `model.safetensors`，模型在工作流里自行选择）；默认系统提示词与自动补图指令清理示例标签，不再包含不适宜内容的示例与绕过表述；默认敏感词策略提升为 `full`（拦截 sexual/nudity 等类别）。
- **出图尺寸可配置**：修复出图尺寸永远是工作流里写死的固定值的问题。新增「出图尺寸覆盖」配置段 `image_size`（默认关闭）：开启后每次画图都会把配置的宽高写入工作流中的 Latent / params 尺寸节点，并按节点自身要求取整（如 16 的倍数）。
- **指令分辨率参数**：`/画图` 与 `/画图no` 支持在提示词末尾附加分辨率，如 `/画图 1girl, smile 832x1216`（支持 `x` / `×` / `*` 分隔，自动向下取 8 的倍数）。显式分辨率优先于配置覆盖；未带分辨率则沿用工作流默认尺寸。
- **画幅比例自动同步**：写尺寸的同时同步分辨率控制节点的 `aspect_ratio` 与倍数要求——精确命中常见比例（1:1、2:3、3:2、3:4、4:3、9:16、16:9、21:9）时写入对应枚举串，其余写「自定义」，避免 ComfyUI 端校验尺寸与比例不一致导致生成失败。
- **WebUI 出图尺寸编辑**：视图页新增「出图尺寸」卡片——读取当前工作流的实际分辨率，提供比例下拉（8 个常用 16 倍数预设）+ 宽高输入 + 保存；保存会直接修改当前工作流文件（自动备份到 `workflow_backups/`），下次出图即生效；状态卡的宽高改为显示工作流实际值。
- **WebUI 深色模式修复**：尺寸卡样式改用主题变量（`--text`/`--muted`/`--card`/`--border`），深色模式下不再出现黑字不可读。
- **画图链路改进**：LLM 直接画图工具改为配置开关（`llm_settings.enable_txt2img_tool`，默认关闭，关闭时走 `<pic>` 路线、图与文字共存）；新增「人设锚点」（`self_draw_anchor`）：消息含触发词时把人设 tags 强制注入绘图提示词；think 提取兜底改为只认 `prompt:/tags:/提示词:` 标注行，不再把思考正文误当画图提示词。

## v2.9.3

- **插件品牌化**：WebUI 显示名改为 `ComfyUI_Remix`，新增插件 `logo.png`（`.gitignore` 加 `!logo.png` 例外）。插件注册名保持 `astrbot_plugin_comfyui` 不变。
- **按插件市场审查建议清理**：移除 `comfyui_api.py` 中未被调用的 `requests` 同步封装（`_http_get` / `_http_post` / `_http_request` / `_build_http_session`）及其配套的超时/重试常量；HTTP 请求统一走插件自带的异步客户端。移除误提交的 `data/cmd_config.json`（后台配置归 AstrBot 管理，不随插件分发）。

## v2.9.2

- **新增群白名单管理指令 `/comfy_wl`**：管理员可直接在 QQ 端维护群白名单——`/comfy_wl` 查看当前列表（标出本群）、`/comfy_wl add [群号...]` 添加（支持一次多个、全角逗号，群内使用可省略群号默认本群）、`/comfy_wl del [群号...]` 移除、`/comfy_wl clear` 清空。改动即时生效，无需重载插件，并自动写回配置文件持久化。

## v2.9.1

- 作者署名更新：原作者 lumingya + 维护者 Moussesang；插件 repo 链接指向本仓库。

## v2.9.0

- **插件重命名**：插件注册名与目录统一改为 `astrbot_plugin_comfyui`（去掉 `_pro` 后缀）；data 目录、配置文件与历史数据一并迁移，指令与视图页入口不变。
- **新增视图页**：WebUI 内置「ComfyUI 画图」画廊——查看状态/历史出图、大图预览、切换工作流、删除图片；出图自动写入历史与缩略图缓存。

## v2.8.3

- **图生图分辨率自动提升**：QQ 发送的图片常被压缩到低分辨率，此前图生图输出会跟着变小。现在会自动检测工作流潜空间的目标像素量，把过小的输入图等比 Lanczos 放大到匹配分辨率（只放大、不缩小）；K2 等自带 LoadImage 的原生图生图工作流输出分辨率仍由其内部节点决定。

## v2.8.2


- **原生图生图工作流适配**：工作流自带 LoadImage 输入节点时（如 K2-Anything2Real 图生三次元），图片直接填入该节点，保留工作流自带提示词与潜空间链路，不再注入 VAEEncode 改造、不改写提示词；用户描述在此类工作流中会被忽略。种子与步数覆盖照常刷新。

## v2.8.1


- **修复编辑类工作流节点识别**：K2-Anything2Real 这类自带 conditioning 包装节点的编辑工作流（正向提示词在 Easy_QwenEdit 等编辑节点的 prompt 输入里，采样器 positive 连线中间隔着包装节点）此前会被误报「没有输入节点」。现在 strict 识别完全失败时放宽为“有可写文本输入且未被任何采样器当作 negative 使用”的节点兜底；常规文生图工作流仍走严格规则，行为不变。

## v2.8

- **新增图生图指令 `/comfy_redraw`**：与图片同一条消息发送，可选重绘力度（0.05~0.95，默认 0.55）与画面描述。插件先把图片上传到 ComfyUI 输入目录，再在运行时把当前工作流改造成 img2img——自动注入 `LoadImage + VAEEncode` 节点，把每个 `KSampler`/`KSamplerAdvanced` 的 `latent_image` 重指向编码结果，同时压低 `denoise`；不修改工作流文件本身。
- **工作流兼容性**：改造基于节点结构自动完成，无需预先在导出时加入图片节点；若工作流不含 `KSampler`/`KSamplerAdvanced` 采样器或找不到 VAE 来源，会给出明确的中文错误而不静默失败。
- **超大图预处理**：入图超过 1536px 时先用 PIL 等比缩到 1536px 内再上传，避免显存浪费；无 PIL 时按原图上传。
- **历史记录接入画廊**：图生图出图同样写入 `history.jsonl`，来源标记为「指令图生图」。

## v2.7

- **新增插件视图页**：WebUI 插件管理页出现「ComfyUI 画图」入口。功能包括：服务器探活与当前工作流/尺寸/出图总数总览；历史画廊（生成记录与输出目录合并，缩略图经 PIL 缓存加载，浏览不卡）；点开任意图片查看原图、提示词、工作流、LoRA、来源与用户，可下载或删除（删除会连同缩略图与历史记录一起清理）；不重载插件直接切换工作流。
- **新增历史记录**：每次出图自动把文件名、提示词、工作流、尺寸、LoRA、来源、用户写入 `plugin_data/astrbot_plugin_comfyui_pro/history.jsonl`，供视图页画廊使用。
- **视图页 API 走 AstrBot 插件 web_api**：`page/status`、`page/history`、`page/thumb`、`page/image`、`page/workflows`、`page/switch-workflow`、`page/delete` 七个路由，`page/image` 读取做了路径校验，防目录穿越。

## v2.6

- **正向节点识别收紧**：只认采样器 `positive` 连线指向的文本节点，并排除所有采样器的 `negative` 目标。此前若把 `input_node_id` 误填成负面提示词节点，插件会认为“它是文本节点，合法”，于是把画面描述写进负面条件。
- **负面节点不再被自动改写**：`neg_node_id` 非空时永远按你写的来；只有配置为空时才自动补一个参考值。适合“负面提示词写死在工作流里”的用法。
- **`/当前工作流` 显示运行时真实状态**：改为读运行中的 API 实例，而非配置文件原始值；新增负面节点、输出节点、以及正向节点当前文本（若文本来自上游节点会明确标注“插件不写入”）；节点配错时直接打警告。
- **正文导演笔记兜底剥离**：模型偶尔不把“我需要给出 pic prompt”、“保持简洁”、“避免重复”写进 `<think>`，而是直接写进正文，这类句子没有标签可剥，会随分段发送漏到聊天里。现在按特征词密度判定并丢弃笔记区。
- **系统提示词新增第 7 条**：明确禁止把思考、计划、草稿、自我提醒写进正文。
- **负面词按工作流二次过滤**：内置词表只能挡住通用负面词，模型仍会照着工作流里的负面提示词抄。现在提交前会读取当前工作流的负面节点文本，把正向提示词里与之重复的 tag 再剔一遍；配置的 `neg_node_id` 指向已不存在的节点时，自动按采样器的 `negative` 连线回退取值，不会因为换了工作流就静默失效。
- **英文指令碎片兜底**：模型偶尔把格式说明念出来（`then <pic ...> then body text.`），标签被剥掉后 `then` / `body text` 会留在正文里。现在只有当开头是一串纯格式说明词（then、body、text、prompt 等）且后面紧跟中文正文时才会剥离，正常英文台词不受影响。

## v2.5

- **修复慢速工作流被误判“生成超时”**：等待上限原本硬编码 300 秒，实测 1100–1200 秒的工作流必然失败。改为可配置 `workflow_settings.timeout_seconds`（默认 1800）。
- **超时提示更明确**：带上实际等待秒数并提示去哪个配置项调大；工作流内部报错时直接返回 `工作流执行失败: ...`，不再干等到超时。
- **自动识别节点 ID**：配置的节点与工作流不匹配时自动推断并打印日志，换工作流不必手动改 ID。
- **输入节点缺失时报错可读**：从静默失败改为明确提示检查 `input_node_id` 或改用 API 格式。
- **标签泄漏修复**：统一剥离 `<render>` / `</think>` / `</final>` / `<system_reminder>` 等无渲染器的包裹标签，并在提示词里禁止输出。
- **中文引号兼容**：`<pic prompt=“...”>` 不再匹配失败。
- **中文提示词自动转英文 tags**：含中文时先调用当前会话模型翻译，失败回退原文。
- **正向提示词清理**：剔除误写进正向的 `low quality` / `watermark` / `bad anatomy` 等负面词。
- **避免重复绘图**：工具已出图时，抑制同一轮回复里 `<pic>` 的二次自动绘图。
- **工作流编号排除自带模板**：`/comfy_ls` 与 `/comfy_use` 不再把 `workflow_api.json` 算进序号。

## v2.0

- 数据持久化改造：工作流、图片、敏感词迁到 `plugin_data`，升级不再丢失。
- 首次安装自动初始化默认工作流与敏感词库。
- 按节点 ID 的步数覆盖功能（`/comfy_add`）。
- 提示信息全部改为说明具体原因，不再只回一句“禁止输入”。
- 统一使用 `pathlib` 处理路径，重构权限检查逻辑。

## 加固说明

- `server_address` 自动归一化：去首尾空格、缺协议补 `http://`、去尾部 `/`
- HTTP 请求带默认超时，不再无限等待
- 瞬时失败（`429` / `502` / `503` / `504`）自动退避重试
- 已有配置保持兼容，填完整 URL 的行为不变

> 如果你的 ComfyUI 挂在反向代理后面，记得把上游超时预算调够——出图是长任务，代理默认 60 秒就会断开。
