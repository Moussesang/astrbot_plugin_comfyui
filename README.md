<div align="center">

# 🎨 AstrBot Plugin · ComfyUI 

**把本地 ComfyUI 接进 AstrBot：自然语言出图 · 多工作流热切换 · 图片反推 tag · 让 LLM 当你的分镜导演**

`v4.1.2` · 需要 AstrBot `>= 4.11` · 只认 ComfyUI **API 格式**工作流

</div>

---

## 目录

- [致谢与说明](#致谢与说明)
- [一、设计取舍](#一设计取舍)
- [二、功能一览](#二功能一览)
- [三、快速开始](#三快速开始)
- [四、接入你自己的工作流](#四接入你自己的工作流)
- [五、使用方式](#五使用方式)
- [六、指令速查](#六指令速查)
- [七、配置参考](#七配置参考)
- [八、常见问题](#八常见问题)
- [九、数据目录与升级](#九数据目录与升级)
- [十、更新日志](#十更新日志)

---

## 致谢与说明

本插件在设计思路上借鉴了 [lumingya/astrbot_plugin_comfyui_pro](https://github.com/lumingya/astrbot_plugin_comfyui_pro) 的开源实现，在此表示感谢。
本项目为独立开发与维护，本仓库的作者与贡献者仅 [Moussesang](https://github.com/Moussesang) 一人。

---

## 一、设计取舍

**v4.1.2 在 v4.1.1 基础上把模型未输出 `<pic>` 时的强制兜底补画移到回复发出后执行：文字与语音回复不再被二次 LLM 补提示词的耗时阻塞，补画失败也不影响已发送的回复。**

文生图 / 图生图面板可调整基础采样器的 seed、steps、CFG、sampler、scheduler，以及基础潜空间的宽高，并从当前工作流列出 LoRA 与模型候选。多阶段工作流中的高清修复等后续采样阶段保持原有参数，不会被改成同一组值；原生图生图的 `KSamplerAdvanced` 通过 `add_noise` / `start_at_step` 表达重绘，而不是写入并不存在的 `denoise` 输入。识别不到可安全覆写的节点时，面板会隐藏该能力或由后端拒绝，避免写坏工作流。除标准 `KSampler` / `KSamplerAdvanced` 外，类名包含 `KSampler` 且带 `latent_image` 输入的自定义包装节点（如 `XB_KSampler`）会按连接结构识别为采样器，参与提示词、参数、尺寸与图生图处理；无法确认结构的其他自定义节点仍保持原样。

每次生成前运行预检：ComfyUI 离线、缺节点、缺模型、尺寸或参数不可覆写时，面板直接展示原因，不把注定失败的任务排入队列。

提示词提取仍用正则抓 `<pic prompt="...">`，不依赖模型函数调用，任何兼容模型都能用；代价是修改 System Prompt 时必须保留标签格式。

---

## 二、功能一览

| 能力 | 说明 |
| :--- | :--- |
| **工作流热切换** | 后台下拉框、`/comfy_use` 指令都能切换，无需重载插件 |
| **节点 ID 自动识别** | 换工作流后忘记改 ID 也不会写错节点：正向提示词只认采样器的 positive 连线，不写负面节点 |
| **LLM 智能绘图** | 自然语言 → 英文 Danbooru tags → 出图；`<pic>` 正则提取兼容各类模型 |
| **多图分段** | 一次回复可包含多张图，文字与图片交替发送 |
| **LoRA 与模型控制** | LLM 可选 LoRA；WebUI 可从当前工作流列出模型 / LoRA 候选，并只影响本次生成 |
| **分级敏感词** | `none / lite / full` 三档，群聊与私聊分别设置，白名单群可逐群覆盖 |
| **访问控制** | QQ 群白名单、锁定、冷却、管理员特权；WebUI 使用独立的 Dashboard 管理员 / 允许名单 |
| **文生图工作台** | 提示词、LoRA、seed / steps / CFG / sampler / scheduler、宽高、模型选择；生成前预检，可中途停止 |
| **图生图工作台** | 上传或选历史图、提示词可留空、0–100% 重绘力度、可选宽高 / 参数，可临时指定工作流与模型；停止按钮中止任务 |
| **严格原生图生图** | 图生图页签顶部开关（默认开启）；原生图生图工作流只把上传图写入工作流自身的图像输入节点，保留自带提示词 / 重绘力度 / 参数 / 连线，忽略本次附加输入；禁止用原生图生图工作流作文生图 |
| **图片反推** | 上传图或挑历史图运行反推工作流，按 14 类展示 Danbooru tag；可编辑结果，并写入文生图或图生图输入框 |
| **任务队列** | 每用户并发与会话总量有上限；WebUI 与 QQ 指令 / LLM 出图触发的任务统一显示，管理员可查看并停止跨用户任务；任务结束后按 TTL 回收终态记录 |
| **出图历史** | 搜索、按工作流 / 模型 / 来源 / 收藏筛选（受控下拉可反复点选或输入过滤）、分页、批量删除；列表返回收藏与筛选项 |
| **元数据导出** | 单张详情可复制提示词、下载带 iTXt 元数据的 PNG、按参数重跑；也可导出 JSON |
| **工作流管理** | WebUI 校验、上传（支持覆盖前备份）、重命名、删除；主 JSON 与步骤 / LoRA sidecar 一起处理 |
| **安全备份** | 尺寸修改、模型切换、工作流覆盖 / 删除前备份；备份按每个工作流保留上限回收 |
| **系统监控** | ComfyUI 在线状态、版本、系统 / 设备显存、队列、插件任务与最近错误 |
| **超时与取消** | 等待出图时长可配；取消按 prompt_id 定向删除排队项或中断运行项，预取消不会再提交 |
| **图生图重绘** | 通用工作流自动上传并接入 `LoadImage + VAEEncode`；原生图生图工作流按采样器上游连线识别图像输入（含多 `LoadImage` / `ReferenceLatent` 分支），严格模式下只替换上传图并保留原图画布与专用采样阶段 |
| **标签自净** | `<pic>` `<think>` `<render>` `<final>` `<system_reminder>` 等包裹标签剥离；历史清理保留思考 / 图片 / 工具等非文本 parts |
| **进程启停** | WebUI 右上角按钮与 QQ `/comfy_start` / `/comfy_stop` 指令共用进程管理器（仅 WebUI 管理员可操作）；仅结束经进程指纹核验、由插件启动的自有进程；外部进程占用端口时只报错，不再按端口误杀 |
| **启动日志清理** | 启动时清理超过 30 天的 `comfyui_*.log`，可配置保留天数，不删除非日志文件 |
| **远程鉴权** | 可选 API Key、认证头、附加请求头、TLS 校验与查询超时，所有引擎 HTTP 请求统一使用 |

---

## 三、快速开始

### 1. 安装

把插件放到 AstrBot 的插件目录：

```
data/plugins/astrbot_plugin_comfyui/
```

然后在 **仪表盘 → 插件** 里重载一次。首次启动会自动创建数据目录，并把默认模板 `workflow_api.json` 复制进去。

### 2. 连上 ComfyUI

先确认 ComfyUI 已经启动，浏览器打开 `http://127.0.0.1:8188` 能看到界面。

然后在 **插件设置 → ComfyUI 服务端 IP、端口** 填：

```
127.0.0.1:8188
```

> 不用写 `http://`，插件会自动补；结尾的 `/` 也会被自动去掉。

### 3. 三分钟跑通

1. 把一个工作流 `.json` 丢进 `data/plugin_data/astrbot_plugin_comfyui/workflow/`
2. 重载插件两次（详见 [4.4](#44-让新工作流出现在下拉框)），在下拉框里选中它
3. 在聊天里发一句 **“帮我画一只在雨夜街头的白猫，赛博朋克风”**

出图了就算跑通。想看节点配置对不对，发 `/当前工作流`。

---

## 四、接入你自己的工作流

### 4.1 导出 API 格式

在 ComfyUI 里打开你的工作流，点菜单 **`Save (API Format)`**，得到一个 `.json`。

> ⚠️ **必须是 API 格式。** 普通 `Save` 导出的那份是给前端用的，节点结构完全不同，插件会读不出来。

### 4.2 节点 ID：填对更快，留空也能跑

打开 ComfyUI 设置里的「开发者模式」，节点标题上方会显示 ID。

| 配置项 | 是否必需 | 找不到时 |
| :--- | :--- | :--- |
| **正向节点** `input_node_id` | 建议填 | 自动从采样器的 `positive` 连线推断 |
| **负面节点** `neg_node_id` | **可以不填** | 留空则自动识别；**一旦填了，插件永远不会改它** |
| **输出节点** `output_node_id` | 可以不填 | 自动找 `SaveImage` / `PreviewImage` |

自动识别的规则比较严格，这也是 v2.6 的重点修复：

- **正向节点必须是文本节点**，并且**没有被任何采样器当作 negative 使用**；
- 采样器有 positive 连线时，该节点还必须真的出现在 positive 目标里。

所以哪怕你把正向 ID 误填成了负面提示词节点，插件也会自己纠正回来并打一条警告，而不是把你的画面描述写进负面条件里。

**负面节点是完全尊重你配置的**：只要你在配置里写了 ID，插件就照着写，不会因为“工作流里找不到这个 ID”而偷偷换成它猜的那个。这适合“负面提示词我早就写死了”的用法。

### 4.3 放到数据目录

```
data/plugin_data/astrbot_plugin_comfyui/workflow/
```

注意是 `plugin_data` 下面，不是插件目录下的 `workflow/`——后者只存默认模板，升级会被覆盖。

### 4.4 让新工作流出现在下拉框

AstrBot 的配置项有缓存，新文件不会立刻出现在下拉框里。按这个顺序操作：

1. **重载插件**
2. **刷新浏览器（F5）**
3. **再重载一次插件**

下拉框里就会出现新文件。这一步是框架行为，不是插件的问题。

### 4.5 运行时切换

不想重载也行，管理员直接在群里切：

```
/comfy_ls              # 看序号
/comfy_use 2           # 切到第 2 个
/comfy_use 2 6 7 9     # 顺便指定 正向/负面/输出 节点
```

> **序号只统计你自己放进 `workflow` 目录的工作流。** 插件自带的模板 `workflow_api.json` 会保留在目录里，但不参与编号，避免 `/comfy_use 4` 之类误切到模板。

切换只改内存，**不写回配置文件**——重启或重载插件后会回到后台配置里选的那个工作流。

工作流文件名支持中文、字母、数字、下划线、点、连字符和文件名内部的普通空格（例如 `My Workflow.json`、`示例 工作流.json`）；路径分隔符、`..`、冒号、控制字符、尾部空格以及 `.steps.json` / `.lora.json` 辅助文件仍会被拒绝。

---

## 五、使用方式

### 5.1 自然语言（推荐）

```
你：帮我画一只猫，赛博朋克风格，在下雨的东京街头
机器人：(分析需求 → 生成英文 tags → 调用 ComfyUI → 发图)
```



### 5.2 指令出图

```
/画图 1girl, white hair, raining street, cinematic lighting
```

以**合并转发**方式发送图片。



```
/画图no 1girl, white hair, raining street, cinematic lighting
```

**直接发送**，不打包转发，看起来更干净。



### 5.3 出图是怎么被触发的

插件从 LLM 回复里提取这个标签：

```html
<pic prompt="1girl, solo, white hair, raining street, cinematic lighting">
```

配套规则：

- `<think> ... </think>` 里的内容会被丢弃，不进入聊天；
- 允许**中文弯引号**：`<pic prompt=“...”>` 也能识别（v2.5 起）；
- 提示词里含中文时，会先调用当前会话模型翻译成英文 tags，失败则回退原文；
- 被误写进正向提示词的 `low quality` / `watermark` / `bad anatomy` 之类负面词会被自动剔除（v2.6 起还会按**当前工作流的负面节点**再剔一遍，工作流里写死的负面词不会混进正向）；
- 同一条回复里如果工具已经出过图，`<pic>` 不会二次触发；
- 模型未输出 `<pic>` 时（用户明确要求画图，或开启 `force_draw_when_no_prompt`），兜底补画会在**回复发出后**后台补提示词并校验权限 / 敏感词 / 冷却再发图，不阻塞正文与语音回复；
- 模型把思考过程写进正文（“我需要先给出 pic prompt…”）时，这些**导演笔记**会被兜底剥离；
- 标签被剥掉后残留的英文格式词（`then` / `then body text.`）也会被清掉，前提是它后面紧跟中文正文。

### 5.4 WebUI 工作台与权限

插件页左侧有「文生图 / 图生图 / 反推」三页，刷新后会停在上次停留的页面：

| 页面 | 主要能力 |
| :--- | :--- |
| **文生图** | 状态与系统监控、切换当前工作流与模型、提示词 / LoRA / 生成参数、尺寸、预检、生成 / 停止、队列、历史画廊 |
| **右上角进程按钮** | 进程状态徽标与「▶ 启动 ComfyUI」「■ 停止 ComfyUI」按钮；仅 WebUI 管理员可操作，与 QQ `/comfy_start` / `/comfy_stop` 共用进程管理器 |
| **图生图** | 上传或选历史图 → 提示词（可留空）+ 重绘力度（0–100%）+ 可选 LoRA / 参数 / 宽高；可临时选择本次工作流与模型 |
| **图生图 — 严格模式** | 工作流含接入采样器的图像输入节点时，图生图页签顶部显示「严格原生图生图模式」开关（默认开启）；只替换上传图，忽略本次附加的提示词、重绘力度、LoRA、生成参数、尺寸与模型选择，保留工作流自带提示词、采样参数与全部连线 |
| **反推** | 上传或选历史图 → 选择反推工作流 → 在线查询开关 → 分类 tag；可编辑 tag 并写入文生图 / 图生图输入框 |

图生图的工作流与模型下拉框只影响本次页面重绘，不会切换文生图当前工作流，也不写回工作流 JSON。

严格原生图生图模式由 `workflow_settings.native_img2img_strict` 控制（缺省为 `true`）。开启后，含接入采样器上游图像输入节点的工作流（按连线拓扑识别，支持不同节点 ID、多个 `LoadImage` 与 `ReferenceLatent` 等参考图 conditioning 分支）在图生图时只把本次上传图像写入这些图像输入节点，工作流自带的提示词、denoise、seed、步数、CFG、LoRA、连线与模型全部保持原样；页面 / QQ / LLM 附加的提示词、重绘力度、LoRA、生成参数、宽高与模型选择不会写入工作流。该模式同时禁止用含图像输入节点的工作流作文生图（WebUI、QQ 指令与 LLM 自动绘图 / 工具入口统一拦截）。开关位于「图生图」页签顶部，仅管理员可切换并保存到配置，保存后后续预检与生成即时生效；非管理员只读。关闭开关可恢复旧版原生图生图注入（写入提示词与首个采样节点重绘力度）。

WebUI 右上角显示 ComfyUI 进程状态徽标与「▶ 启动 ComfyUI」「■ 停止 ComfyUI」按钮：仅 WebUI 管理员可用，请求分别调用 `page/comfy-process-start` / `page/comfy-process-stop`，复用 QQ 指令的 `ComfyUIProcessManager` 与同一套本机 / 自有进程判断；操作期间按钮禁用并显示进行中提示，成功或失败后显示可关闭的结果提示条并刷新进程与系统状态。非管理员只读；`comfyui_process.enabled=false` 或 `server_address` 非本机地址时按钮禁用。

出图历史的工作流、模型、来源筛选是受控下拉列表：选中某项后再次点击或展开仍会显示全部候选项，无需先清空输入框；在输入框中输入文字才会过滤候选项，清空输入或重置筛选恢复全部，列表关闭不改变已选筛选条件。v4.0.2 起下拉选项按内容自适应宽度并限制在视口内，长工作流名与模型路径可完整换行显示，加大行距与点击区域，悬停可查看完整名称；菜单靠近视口右侧或底部时自动回收、上翻并限制高度。

提交前预检会检查工作流读取、正向提示词、LoRA 解析、参数可覆写、尺寸范围以及 ComfyUI 在线 / 节点 / 模型。存在阻断项时任务不会创建；预检可临时离线，但提交生成要求服务可用。

任务队列：同一用户同时进行的 WebUI 任务数受 `webui_max_concurrent_per_user` 限制，WebUI 任务总会话上限为 `webui_max_queue_size`。WebUI 页面任务，以及 QQ 指令与 LLM 出图触发的任务都登记在同一队列，QQ 任务归属显示为 `qq:<发送者 ID>`，不占用 WebUI 并发 / 总量限额。返回任务带队列位置，完成 / 失败 / 取消的任务在 TTL 后回收；插件重启不持久化任务记录，界面以 ComfyUI 远端队列补充实时状态。普通用户只能看到并停止自己的 Dashboard 任务；WebUI 管理员勾选「查看全部用户任务（管理员）」后可查看全部 WebUI 与 QQ 任务，并停止任意任务。

「管理工作流」需要 WebUI 管理员：支持读取本地 JSON、粘贴或校验、上传（同名覆盖前备份）、重命名和删除。当前使用的工作流不能被删除，至少保留一个工作流；主 JSON 旁的 `.steps.json` 与 `.lora.json` 会随同重命名、备份与删除。

**WebUI 身份独立于 QQ**：管理员只认 `control.webui_admin_users` 中填写的 **Dashboard 用户名**，不是 QQ 号。非管理员受 `webui_allow_users` 与 `lockdown` 控制。管理员操作（工作流修改、模型 / 尺寸切换、查看他人队列、删除 / 导出他人历史等）会记录到审计日志；默认不写完整提示词或凭据。

### 5.5 图片反推 tag

给一张图，让 WD14 打分并按 14 类分组返回：全部 / 质量·元 / 计数 / 角色 / 系列 / 画师 / 身体特征 / 服装 / 姿势 / 表情 / 背景 / 配饰 / 其他 / 未分类。

三个入口，同一套后端：

```
# QQ：同一条消息里发图 + 指令
[图片] /反推

# QQ：引用一张图再发指令
/反推

# WebUI：反推页选图 →「开始反推」
```

- 默认工作流是内置的 `wd_reverse_api.json`（`WD14TaggerPlus` + `DanbooruTagClassifier`）。插件会扫描工作流目录下含这两个节点的 JSON 作为候选，也可在反推页切换。
- `DanbooruTextPassthrough` 这类暂停节点及其全部下游会在提交前剪掉，不改工作流文件；日志会写明被剪节点 ID。
- 在线查询默认关闭，只查本地标签库，单张约 2 秒；开启后本地未命中的 tag 可能等待在线查询超时。
- 页面取消按任务定向处理；反推输入图写入临时文件，任务结束后清理。
- QQ 侧返回全部 tag，超长文本按 1300 字左右分条发送，不再降级为「只看 WebUI」。
- 反推专用工作流不会出现在文生图 / 图生图的工作流列表中（按内容判断：含反推节点且不含采样节点）。
- WebUI 反推结果可编辑：添加或删除 tag 后可写入文生图提示词或图生图描述；写入动作只修改当前页面输入框。

---

## 六、指令速查

| 指令 | 权限 | 说明 |
| :--- | :--- | :--- |
| `/画图 <提示词>` <br> 别名 `/绘画` | 所有用户 | 生成图片，合并转发发送 |
| `/画图no <提示词>` | 所有用户 | 生成图片，直接发送 |
| `/重绘 <提示词>` <br> 别名 `/重抽` `/reroll` | 所有用户 | 直接发送，用于同一提示词重抽 |
| `/comfy_redraw [力度] [描述]` <br> 别名 `/图生图` `/comfy_img2img` | 所有用户 | 与图片**同一条消息**发送，或**引用**一张图再发指令：把这张图当画布重绘；力度 0~1 默认 0.55（0 = 不重绘，1 = 完全重画），描述可省略 |
| `/反推` <br> 别名 `/comfy_tag` `/反推tag` `/taging` | 所有用户 | 与图片**同一条消息**发送，或**引用**一张图再发指令：跑反推工作流（默认 `wd_reverse_api.json`），按 14 分类返回 Danbooru tag |
| `/当前工作流` <br> 别名 `/comfy_current` `/当前wf` | 所有用户 | 查看当前工作流、三个节点、以及正向节点当前文本 |
| `/comfy帮助` | 所有用户 | 帮助 + 当前位置 / 违禁级别 / 冷却 / 锁定状态 |
| `/测试lora [关键词]` | 所有用户 | 列出当前工作流可用的 LoRA 及其触发词 |
| `/comfy_ls` | 管理员 | 列出可编号的工作流，标出当前项与步数覆盖数量 |
| `/comfy_use <序号> [正向ID] [负面ID] [输出ID]` | 管理员 | 热切换工作流，无需重载 |
| `/comfy_model list` | 管理员 | 查看当前工作流适配的 UNet/Checkpoint 加载器和编号模型候选 |
| `/comfy_model <模型序号>` 或 `/comfy_model <加载器序号> <模型序号>` | 管理员 | 按列表数字切换模型；多加载器时需指定加载器序号，切换前自动备份当前工作流 |
| `/comfy_save <文件名> <JSON>` | 管理员 | 直接粘贴 JSON 内容导入工作流 |
| `/comfy_add <节点ID> <步数>` | 管理员 | 按节点 ID 覆盖步数，见 [7.3](#73-步数覆盖) |
| `/comfy_lock on\|off\|status` | 管理员 | 动态开关全局锁定 |
| `/comfy_wl list\|add\|del\|clear` <br> 别名 `/白名单` `/comfy_whitelist` | 管理员 | 管理群白名单：list 查看（标出本群）；add/del 可一次多个群号，群内使用可省略群号默认本群；clear 清空。改动即时生效并写回配置文件 |
| `/违禁级别 <none\|lite\|full>` | 管理员 | 设置当前群的敏感词等级 |
| `/comfy_start` <br> 别名 `/comfy启动` `/启动comfyui` | 管理员 | 启动本机 ComfyUI（需配置 `comfyui_process` 段，见 [7.6](#76-comfyui-进程启停-comfyuiprocess)） |
| `/comfy_stop` <br> 别名 `/comfy关闭` `/关闭comfyui` `/停止comfyui` | 管理员 | 关闭本机 ComfyUI |
| `/comfy_status` <br> 别名 `/comfy状态` | 管理员 | 查看 ComfyUI 运行状态、PID、启动方式与最近日志 |

`/当前工作流` 的输出长这样：

```
🧠 当前 ComfyUI 工作流
- 文件: MiaoMiao Harem _Anima_1.6_api.json
- 正向节点: 6
- 负面节点: 26
- 输出节点: 20
- 该节点当前文本: (由上游节点提供，插件不写入)
```

如果正向节点配错了，会直接标出来：`正向节点: 5（⚠️ 该节点不是采样器的正向文本节点，出图时会自动纠正）`。

---

## 七、配置参考

### 7.1 ComfyUI 连接

| 配置项 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `server_address` | `127.0.0.1:8188` | ComfyUI 服务地址。自动补 `http://`、去尾部 `/`、去首尾空格 |

#### 远程连接鉴权 `remote_api`

| 配置项 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `api_key` | 空 | 可选。为空时按原样连接，不附加认证头 |
| `header_name` | `Authorization` | 认证请求头名称；使用网关要求的自定义头时可改为 `X-API-Key` |
| `api_key_prefix` | `Bearer ` | API Key 前缀（注意末尾空格）。使用 `X-API-Key` 这类直接放值的请求头时可留空 |
| `extra_headers` | 空 | 额外请求头，每行 `Header: value`；与已配置的认证头同名时以认证头为准，用于网关路由等非机密信息 |
| `verify_ssl` | `true` | 验证 HTTPS 证书。使用自签名证书且确实了解风险时才关闭 |
| `request_timeout_seconds` | `30` | 查询队列 / 状态、上传、提交等单次请求的超时；生成长任务仍由 `workflow_settings.timeout_seconds` 控制 |

远程配置只影响插件发往 ComfyUI 的 HTTP 请求，不会上传到前端；请勿在日志、截图或分享的配置中暴露 API Key。模型加载所需的文件路径与模型仍由 ComfyUI 端负责。

### 7.2 工作流设置 `workflow_settings`

| 配置项 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `json_file` | `workflow.json` | 使用哪个工作流文件（下拉框自动扫描 `workflow` 目录） |
| `input_node_id` | `6` | 正向提示词节点。填错/留空会按采样器连线自动纠正 |
| `neg_node_id` | `7` | 负面提示词节点。**留空则自动识别；填了就不会被改写** |
| `output_node_id` | 空 | 输出节点。留空自动找 `SaveImage` / `PreviewImage` |
| `max_backups` | `20` | 每个工作流在 `workflow_backups/` 里最多保留几份备份（尺寸修改与模型切换合计），超出按修改时间删最旧 |
| `timeout_seconds` | `1800` | 等待出图的最长秒数。最小 30 秒，见下方说明 |
| `native_img2img_strict` | `true` | 严格原生图生图模式。开启时，含原生图像输入节点的工作流只替换上传图并保留工作流自身提示词 / denoise / 参数 / 连线，忽略本次附加的提示词、重绘力度、LoRA、生成参数、尺寸与模型选择，并禁止用于文生图；可在 WebUI 图生图页签顶部切换并保存。关闭后恢复旧版原生图生图注入行为 |

**关于超时**：ComfyUI 的耗时完全取决于你的显卡与工作流。50 步 1.5MP 的 Flux 工作流实测单张要 **1100–1200 秒**，旧版本硬编码 300 秒，所以必然误报“生成超时”。现在默认 1800 秒，不够就继续调大。

**关于工作流备份**：在 WebUI 保存出图尺寸、在 WebUI / 指令里切换 Checkpoint 或 UNet、以及 WebUI 覆盖上传或删除工作流前，插件会先把受影响的当前工作流备份到 `workflow_backups/`（覆盖 / 删除同时备份主 JSON 与 `.steps.json`、`.lora.json` 附属文件）。备份按每个工作流分组回收——最多保留 `max_backups` 份，满了删最旧的，避免无限累积；想保留更久就调大，想省磁盘可调到 3~5。

如果模型走的是**工具调用**路径出图，还要同步调大 AstrBot 的 `工具调用超时时间`（`agent_runner.config.misc.tool_call_timeout`，默认 120 秒），否则框架会在插件之前就把这次调用掐断。

### 7.3 步数覆盖

复杂工作流里常有多个采样器（底图 + 高清修复）。`/comfy_add` 可以按节点 ID 单独钉死步数，让插件生成不受 ComfyUI 前端改动影响：

```
/comfy_add 3839 20                 # 把节点 3839 设成 20 步
/comfy_add 3839 20 4521 50         # 同时设置多个节点
/comfy_add list                    # 查看当前工作流的覆盖配置
/comfy_add 3839 off                # 取消单个覆盖
/comfy_add clear                   # 清空当前工作流的所有覆盖
```

覆盖配置按工作流独立存成 `<工作流名>.steps.json`，切换工作流时自动加载。

### 7.4 大语言模型设置 `llm_settings`

| 配置项 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `system_prompt` | 内置分镜导演提示词 | 定义 AI 如何把剧情转成绘图 tags。**必须保留 `<pic prompt="...">` 格式说明** |
| `multi_image_mode` | `false` | 开启后支持一次回复多张图，文字与图片交替分段发送 |
| `discard_prompt_from_history` | `false` | 开启后 `<pic>` 标签不留在对话历史里，减少上下文占用 |
| `force_draw_when_no_prompt` | `false` | 开启后，当 AI 产出的图片数不足时自动二次请求补图 |
| `target_image_count` | `1` | 期望的最少图片数，配合上一项使用 |
| `lora_control` | 关闭 | LoRA 堆控制，见下表 |

`lora_control` 子项：

| 子项 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `enabled` | `false` | 启用 LLM 控制 LoRA 堆 |
| `scan_directories` | 空 | ComfyUI 端的 `models/loras` 根目录，一行一个，会递归扫描 |
| `inject_catalog_into_system_prompt` | `true` | 把可用 LoRA 清单注入系统提示词 |
| `inject_selected_prompt_hints` | `true` | 选中 LoRA 时，把它的触发词自动加进正向提示词 |
| `keep_workflow_defaults_when_selected` | `true` | 保留工作流里原本已启用的 LoRA |
| `max_lora_count` | `4` | 一次最多选几个 |
| `max_trigger_options_per_lora` | `3` | 每个 LoRA 最多展示几个触发词候选 |
| `trigger_option_preview_length` | `80` | 触发词在提示词里的最大预览长度 |

### 7.5 访问控制 `control`

QQ 侧与 WebUI 侧的身份和权限分开：

| 配置项 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `admin_ids` | 空 | QQ 管理员号列表，只用于 QQ 指令 / 自动绘图权限 |
| `webui_admin_users` | 空 | WebUI 管理员 **Dashboard 用户名** 列表。与 QQ 的 `admin_ids` 不互通，**不要把 QQ 号填在这里** |
| `webui_allow_users` | 空 | WebUI 允许名单。留空 = 未开启 lockdown 时所有已登录 Dashboard 用户可用；非空时只允许名单内用户（管理员始终可用） |
| `whitelist_group_ids` | 空 | QQ 允许使用的群号。留空 = 所有群都不允许（私聊不受此限制）；可用 `/comfy_wl` 动态增删 |
| `cooldown_seconds` | `35` | QQ 每用户生成冷却秒数；WebUI 独立按 Dashboard 身份冷却 |
| `default_group_policy` | `full` | 白名单群的默认敏感词等级 |
| `default_private_policy` | `full` | QQ 私聊的默认敏感词等级 |
| `lockdown` | `false` | 全局锁定。QQ 侧只允许 `admin_ids`；WebUI 侧只允许 `webui_admin_users`，非管理员在提交、管理、查看队列等操作都会被拒 |
| `lockdown_command_enabled` | `true` | 管理员是否可用 `/comfy_lock` 动态切换锁定 |
| `webui_max_concurrent_per_user` | `2` | 每个 Dashboard 用户同时进行（排队 / 运行 / 停止中）的 WebUI 任务上限，至少 1 |
| `webui_max_queue_size` | `20` | 所有 WebUI 用户共享的任务上限，达到后新任务返回队列已满，至少 1 |
| `webui_task_ttl_seconds` | `3600` | 已结束 / 失败 / 取消任务记录在内存中保留的秒数，超过后回收，至少 60 |
| `webui_audit_enabled` | `true` | 是否把管理员操作写入 `audit/audit.jsonl`（时间、身份、动作、结果等，不记录 API Key / 完整提示词） |

`admin_bypass` 子项（仅管理员，默认全开）：

| 子项 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `whitelist` | `true` | 管理员无视 QQ 群白名单 |
| `cooldown` | `true` | 管理员无视生成冷却 |
| `sensitive_words` | `true` | 管理员无视敏感词 |

**升级提醒**：从 v3.x 升到 v4.0.1 后，原来的 QQ `admin_ids` 不会自动变成 WebUI 管理员。先在配置里填写 Dashboard 登录用户名到 `webui_admin_users`，否则没人能执行 WebUI 管理工作流、切换模型等管理员操作。若暂未填写管理员且开启了 `lockdown`，WebUI 非管理员功能会按规则受限。

### 7.6 ComfyUI 进程启停 `comfyui_process`

管理员可在 QQ 里用指令，或在 WebUI 右上角用按钮启动 / 关闭本机 ComfyUI（仅当 `server_address` 为本机地址时可用；WebUI 按钮只对 `control.webui_admin_users` 管理员开放，与 QQ 指令共用同一进程管理器）：

- `/comfy_start`（别名 `/comfy启动`、`/启动comfyui`）：启动并等待端口可连接
- `/comfy_stop`（别名 `/comfy关闭`、`/关闭comfyui`、`/停止comfyui`）：只结束由本插件启动、且 PID / 进程创建时间 / 命令行指纹核验通过的自有进程树；端口被外部进程占用时返回错误，**不会按端口杀掉无关进程**
- `/comfy_status`（别名 `/comfy状态`）：查看运行状态、PID、启动方式与最近日志

| 配置项 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `enabled` | `true` | 是否允许用 QQ 指令与 WebUI 按钮启停 |
| `comfyui_dir` | 空 | ComfyUI 便携版根目录（里面有 `ComfyUI` 与 `python_embeded`，如 `E:/AI`），也可填 `E:/AI/ComfyUI` 或批处理文件路径 |
| `launch_script` | 空 | 可选，显式指定启动脚本（如 `E:/AI/AutoLaunch_ComfyUI.bat`），优先于自动查找 |
| `launch_args` | `--reserve-vram 2.0 --enable-dynamic-vram --auto-launch --port {port}` | 直接以 `python_embeded/python.exe main.py` 启动时传给 `main.py` 的参数，`{port}` 替换为端口 |
| `port` | `8188` | ComfyUI 端口，需与 `server_address` 的端口一致 |
| `startup_timeout` | `120` | 启动后等待端口开放的最长秒数 |
| `stop_timeout` | `20` | 停止后等待端口释放的最长秒数 |
| `log_retention_days` | `30` | 启动日志保留天数。每次启动时清理修改时间超过该天数的 `logs/comfyui_*.log`（至少 1 天），当前启动日志及非日志文件不删除 |

启动方式识别顺序：`launch_script` → `comfyui_dir` 根目录下的 `AutoLaunch_ComfyUI.bat`（或其它含 `comfy` 的批处理）→ `python_embeded/python.exe main.py <launch_args>`。使用启动脚本时，脚本内 `--port` 要与 `port` 一致；脚本原有参数不会被改动。启动日志保存在插件数据目录的 `logs/comfyui_<时间>.log`；启动失败时回复附带日志末尾。进程状态写入 `logs/comfyui_process_state.json`。

**已知限制**：若启动脚本自行分离（detach）出新的独立进程，插件可能无法取得可追踪的 PID / 指纹，`/comfy_stop` 会给出无法安全确认的提示，而不会猜测并杀进程；QQ `/comfy_stop` 与 WebUI 停止按钮都会给出无法安全确认的提示。日志清理只在启动时执行，没有常驻定时器；POSIX 下的进程指纹实现尚未在真实 Linux / macOS 主机验证。

### 7.7 反推与页面图生图 `tag_reverse`

| 配置项 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `workflow_file` | `wd_reverse_api.json` | 反推用的工作流文件名（放在数据目录的 `workflow/` 下），留空则用内置模板 |
| `enable_api_query` | `false` | 是否让 `DanbooruTagClassifier` 走 Danbooru 在线查询。默认关闭只用本地标签库；开启后本地未命中的 tag 可能等待在线查询超时 |
| `img2img_denoise` | `55` | WebUI 图生图默认重绘力度（百分数，0–100；0 = 不重绘、按文生图生成，100 = 完全重画）；严格原生图生图模式下忽略 |
| `timeout_seconds` | `600` | 反推超时（秒） |

反推页可临时勾选「启用 Danbooru 在线查询（慢）」，覆盖这里的默认值；也可在下拉框换成自己的反推工作流。反推提交的查询开关优先使用当次请求的 `api_query`，其次才用配置默认值。图生图的 0% / 100% / 空描述规则与新宽高逻辑均按当前工作流能力校验；原生图生图工作流在严格模式（`workflow_settings.native_img2img_strict` 默认开启）下只替换上传图，保留自身 `LoadImage`、编辑指令、重绘力度与后续高清修复阶段，忽略本次附加的提示词、重绘力度、LoRA、生成参数、尺寸与模型选择，并禁止用于文生图；关闭该开关恢复旧版注入行为。

## 八、常见问题

**Q：LLM 明明输出了 `<pic prompt="...">`，却没出图？**

按顺序排查：

1. ComfyUI 是否真的在运行？（浏览器能打开 `http://127.0.0.1:8188`）
2. 后台选的 `json_file` 在 `plugin_data/.../workflow/` 里**还存在吗**？换过工作流目录的话这里经常指向一个已删除的文件。
3. 日志里有没有 `工作流文件不存在` / `工作流执行失败` / `生成超时`？
4. 你自定义过 `system_prompt` 吗？里面必须还有 `<pic prompt="...">` 的格式说明。

**Q：新加的 `.json` 在下拉框里看不到？**

重载插件 → 刷新浏览器（F5）→ 再重载插件。见 [4.4](#44-让新工作流出现在下拉框)。

**Q：报「生成超时」，但 ComfyUI 里图其实生成出来了？**

这是 v2.5 之前的经典问题：旧版本把等待上限写死 300 秒。现在去 **工作流设置 → 生成超时时间（秒）** 调到 `1800` 或更大。如果日志里是 `tool ... execution timeout`，那是 AstrBot 侧的工具超时，需要调 `工具调用超时时间`。

**Q：每次出的图都一模一样？**

插件会自动改写名为 `seed` 或 `noise_seed` 的输入。标准 `KSampler`、`KSamplerAdvanced`，以及类名包含 `KSampler` 且带 `latent_image` 输入的自定义包装节点（如 `XB_KSampler`）都可被识别并覆写采样参数。若工作流使用完全不同的自定义采样节点，请检查输入名或改用标准 `KSampler`；无法确认结构时，面板会隐藏对应能力或由后端拒绝。

**Q：换工作流之后提示词画错地方了 / 画到了负面词里？**

v2.6 已修：正向节点必须同时满足“是文本节点”且“不被任何采样器当作 negative”。如果你手动指定了错误的 ID，插件会纠正并在日志里警告。发 `/当前工作流` 可以看到实际生效的节点。

**Q：群里不回复 / 只有 @ 才回复？**

这和本插件无关，是 AstrBot 的唤醒策略（`wake_prefix`、`empty_mention_waiting`）或群聊增强插件的概率策略决定的。

**Q：`/comfy_use` 切换后重启又变回去了？**

符合预期。切换只改内存，不写配置文件。想固定就用后台下拉框选。

**Q：出图内容有什么限制？**

插件内置分级敏感词库（`lite` / `full`，默认 `full`）对提示词做分级拦截，敏感词范围可在 `sensitive_words.json` 自行增删。

**Q：反推一直没结果，日志里节点都跑完了却查不到 history？**

先看日志有没有 `反推已剪掉暂停节点及其下游: ...`。如果工作流里有 `DanbooruTextPassthrough` 这类需要前端点「继续」的节点，插件会自动剪掉它；但你自己的自定义节点如果有类似暂停逻辑，它会被当普通节点提交，任务就会一直挂着。把那个节点从反推工作流里删掉，重新 `Save (API Format)` 一次。

**Q：反推一张要十几秒？**

`enable_api_query` 开着。关掉只用本地标签库，单张约 2 秒；开着的时候每个本地未命中的 tag 都可能等 10 秒超时。

**Q：图生图页选了工作流 / 模型，会影响 QQ 的 `/图生图` 吗？**

不会。那两个下拉框只作用于本页这一次重绘，QQ 指令用的仍是当前工作流与工作流里写好的模型。

**Q：为什么图生图填了提示词 / 重绘力度，生成时没有生效？**

当前工作流含接入采样器的原生图像输入节点且「严格原生图生图模式」开启（默认）时，插件只把本次上传图写入工作流自身的图像输入节点，保留工作流自带的提示词、重绘力度、seed、步数、CFG、LoRA、连线与模型，忽略本次附加的提示词、重绘力度、LoRA、生成参数、尺寸与模型选择；同时该工作流会被禁止用于文生图。可在「图生图」页签顶部的「严格原生图生图模式」开关切换（仅管理员可保存），或配置 `workflow_settings.native_img2img_strict`；关闭后恢复旧版注入行为。

**Q：模型下拉框里看不到我的某个模型？**

候选按当前工作流的加载器节点 + 模型家族过滤：认得出家族时只列同族候选（`anime` 与 `anima` 互为同族），认不出时（别人的工作流名）**不过滤**，列出全部候选并把与当前模型同目录的排前面。想强制看全部候选，把工作流文件改成插件认不出的名字即可。家族判定的最终依据永远是 ComfyUI 自己的候选列表，过滤只是排序建议。

**Q：`/绘画`、`/重抽`、`/图生图` 这些别名以前不生效？**

v3.1.0 已修：AstrBot 4.30.3 的 `@filter.command()` 只认单数 `alias=`，写成 `aliases=` 会被塞进 handler 的 `extras_configs` 而没有消费方。现在全部指令别名与主指令等价。

**Q：点击切换工作流时提示「工作流文件名无效」？**

文件名允许中文与内部空格（如 `我的 工作流.json`），但首尾空格、`/`、`\`、`..`、`:`、控制字符、超长名称和辅助文件仍会被视为无效。请按提示把文件改成合法名称后重试。

**Q：WebUI 的队列里看不到 QQ 上发起的画图任务？**

QQ 任务以 `qq:<发送者 ID>` 登记，普通用户只看到自己的 Dashboard 任务；WebUI 管理员请勾选队列面板的「查看全部用户任务（管理员）」，即可看到并停止所有 WebUI 与 QQ 任务。

**Q：出图历史的筛选下拉框选了一项后，为什么看不到其他选项？**

v4.0.1 已将其改为受控下拉列表：选定后再次点击、聚焦或展开仍会显示全部选项；直接输入文字才会过滤候选，清空输入或重置筛选恢复全部。v4.0.2 修复下拉栏拥挤与截断：选项按内容自适应宽度并限制在视口内，长名称完整换行显示，行距与点击区域加大，菜单靠近视口边缘时自动回收或上翻。

---
---

## 九、数据目录与升级

从 v2.0 起，用户数据都保存在 `plugin_data` 下，升级 / 覆盖插件代码不会删除这些数据：

```
data/plugin_data/astrbot_plugin_comfyui/
├── workflow/
│   ├── workflow_api.json           # 插件自带模板，首次安装时复制
│   ├── wd_reverse_api.json         # 插件自带反推模板
│   ├── my_workflow_api.json        # 用户工作流
│   ├── my_workflow_api.steps.json  # 可选：步数覆盖配置
│   ├── my_workflow_api.lora.json   # 可选：LoRA sidecar
│   └── workflow_backups/           # 尺寸 / 模型 / 工作流覆盖或删除前备份（主 JSON 与附属 sidecar）
├── output/                         # 生成的图片（历史引用这里）
├── thumb_cache/                    # WebUI 历史缩略图缓存（可删，会重建）
├── history.jsonl                   # 出图历史（提示词 / 工作流 / 模型 / 来源 / 参数 / 收藏）
├── sensitive_words.json            # 敏感词库
├── audit/audit.jsonl               # WebUI 管理员操作审计（可关闭或清理旧记录）
└── logs/                           # ComfyUI 启动日志与进程状态；启动时清理过旧日志
```

后台配置由 AstrBot 管理，升级插件代码不会丢。**升级到 v4.1.2 前先备份插件目录与 `plugin_data/astrbot_plugin_comfyui`**，替换代码后在 WebUI 重载插件。本次 v4.1.2 没有新增必填配置项；从更早版本升级时，请按需检查 `control.webui_admin_users`（Dashboard 用户名）、`remote_api`、`workflow_settings.max_backups`、`workflow_settings.native_img2img_strict`、`comfyui_process.log_retention_days` 等配置。历史 `history.jsonl` 的旧记录缺少新字段时按缺省处理；步骤 / LoRA sidecar 以当前工作流文件名匹配，重命名工作流请使用 WebUI 的管理功能以同步搬移附属文件。

**从 v1.x 升级**：把旧插件目录 `workflow/` 里的 `.json` 挪到 `plugin_data/.../workflow/`，重载两次即可。

---

## 十、更新日志

当前发布版本为 **v4.1.2**，对应 `metadata.yaml`；更新日志见 [CHANGELOG.md](CHANGELOG.md)。Releases 中的 tag（`vX.Y.Z`）与 `metadata.yaml` 的 `version` 一一对应，插件市场详情页的「更新日志」页签读取它。

- 仓库版本与日志：[Releases](https://github.com/Moussesang/astrbot_plugin_comfyui/releases)
- 完整日志（v2.0 起）：[CHANGELOG.md](CHANGELOG.md)

升级方式：先备份旧插件目录与 `plugin_data`，再覆盖发布包内的全部文件（含新增的 `comfyui_core.py`、`comfyui_graph.py`，以及 `pages/comfyui/`、`data/t2i_templates/` 等页面与模板），在 AstrBot WebUI 重载插件；后台配置与 `plugin_data` 不受影响。v4 首次升级还需检查 `webui_admin_users` 与新增的 WebUI / 日志保留配置。

---

## 许可

见 [LICENSE](LICENSE)。原插件作者 [lumingya](https://github.com/lumingya/astrbot_plugin_comfyui_pro)，本仓库为其维护分支，当前由 [Moussesang](https://github.com/Moussesang) 维护。
