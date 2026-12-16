<div align="center">

# 🎨 AstrBot Plugin · ComfyUI 

**把本地 ComfyUI 接进 AstrBot：自然语言出图 · 多工作流热切换 · 图片反推 tag · 让 LLM 当你的分镜导演**

`v3.2.0` · 需要 AstrBot `>= 4.11` · 只认 ComfyUI **API 格式**工作流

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

**插件不提供“图片尺寸 / 步数 / LoRA”这类前端参数面板，这不是偷懒。**

ComfyUI 的工作流是图灵完备的，任何试图把参数抽象成开关的做法，最终都会在某个用户的自定义节点前失效——一个 `PrimitiveNode` 链就能绕开所有假设。所以本插件的立场是：**参数留给你在工作流里调，插件只负责把“提示词”和“种子”注入进去。**

同样的取舍也体现在提示词提取上：插件用**正则**从 LLM 回复里抓 `<pic prompt="...">`，而不是依赖模型的函数调用能力。这样任何模型、任何兼容层都能用，代价是你改了 System Prompt 之后必须保证这个标签还存在。

> 如果你更希望走原生函数调用，可以关闭模型的工具调用权限并在提示词里保留 `<pic>` 标签——两条路都通。

---

## 二、功能一览

| 能力 | 说明 |
| :--- | :--- |
| **工作流热切换** | 后台下拉框、`/comfy_use` 指令都能切，**不需要重载插件** |
| **节点 ID 自动识别** | 换工作流后忘记改 ID 也不会画错——正向节点只认采样器的 positive 连线，且绝不写入负面节点 |
| **超时可配置** | 高步数工作流单张跑 20 分钟很常见，超时上限默认 1800 秒且可在后台改 |
| **LLM 智能绘图** | 自然语言 → 英文 Danbooru tags → 出图，全自动，无需用户写 tag |
| **多图分段** | 一次回复里可以有多张图，文字与图片交替发送 |
| **LoRA 堆控制** | 可选：把工作流里的 LoRA 清单注入提示词，让 LLM 自己挑 LoRA（含触发词） |
| **分级敏感词** | `none / lite / full` 三档，群聊与私聊可分别设置，白名单群可逐群覆盖 |
| **访问控制** | 群白名单、全局锁定、冷却时间、管理员特权（无视冷却/白名单/敏感词） |
| **视图页** | WebUI 插件页自带「ComfyUI 画图」视图：状态总览、历史画廊（缩略图加载）、原图查看/下载、切换工作流、删除记录与图片 |
| **三页视图** | WebUI 左侧侧边栏切换「文生图 / 图生图 / 反推」，记住上次停留的页；原画图页能力全在文生图页 |
| **图片反推 tag** | 上传图或挑历史图跑 `wd_reverse_api.json`，返回 14 个分类的 Danbooru tag（角色/画师/服装/姿势/表情/背景…），单击复制单个 tag、一键复制全部 |
| **暂停节点自动剪枝** | 含 `DanbooruTextPassthrough`（导出 API 后要手动点「继续」）的工作流会被自动剪掉该节点及全部下游，不改文件即可 API 调用 |
| **WebUI 图生图** | 选图 + 提示词（可留空）+ 重绘力度（0–100）+ 可选 LoRA，直接出图并写入历史（来源标记「WebUI 图生图」） |
| **图生图独立工作流** | 图生图页可单独挑一个工作流，不切换、不影响文生图正在用的那个；不选则跟随当前工作流，QQ 指令行为不变 |
| **图生图独立模型** | 同一个工作流下还能单独挑本次用的 Checkpoint / UNet，候选按该工作流的加载器实时过滤；只改本次提交的副本，不写回工作流 JSON，QQ 指令行为不变 |
| **停止任务** | 文生图 / 图生图 / 反推三页都有「停止」按钮：点了立刻通知 ComfyUI 删掉队列项并中断正在跑的采样，任务收敛为「已停止」，不会白等超时 |
| **图生图重绘** | 收到图片后把当前工作流改造成 img2img：自动上传图片、注入 `LoadImage + VAEEncode`、把采样器重指向编码潜空间并按力度重绘；原生图生图工作流则直接填它自带的 `LoadImage`，原图画布保留 |
| **标签自净** | `<pic>` `<think>` `<render>` `<final>` `<system_reminder>` 等包裹标签一律剥离，不会漏到聊天里 |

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
- 模型把思考过程写进正文（“我需要先给出 pic prompt…”）时，这些**导演笔记**会被兜底剥离；
- 标签被剥掉后残留的英文格式词（`then` / `then body text.`）也会被清掉，前提是它后面紧跟中文正文。

### 5.4 WebUI 三页视图

插件页左侧侧边栏有三个页面，刷新后停在上次待的那一页：

| 页面 | 干什么 |
| :--- | :--- |
| **文生图** | 状态总览、切换工作流、切换 Checkpoint/UNet、单次生成（提示词 + LoRA）、出图尺寸、历史画廊；生成中可随时「停止生成」 |
| **图生图** | 选图（本地上传或历史图）→ 提示词（可留空）+ 重绘力度（0–100%）+ 可选 LoRA → 重绘，中途可「停止重绘」；还能单独指定本次用的**工作流**与**模型** |
| **反推** | 选图（本地上传或历史图）→ 跑反推工作流 → 按 14 个分类展示 Danbooru tag，单击任意 tag 即复制；中途可「停止反推」 |

图生图页那两个下拉框都**只作用于本页这一次重绘**：不选就跟随当前设置，选了也不会切换文生图正在用的工作流，更不会写回工作流 JSON。QQ 的 `/图生图` 指令完全不受它们影响。

**关于重绘力度与停止任务：** 重绘力度接受 **0%–100%** 全区间，两头都是真能跑的行为，不是靠拒绝换来的：

- **0% = 不重绘。** 插件不再走「上传原图 → `VAEEncode` 编码成采样潜空间」那条路，而是让采样器改从空潜空间起步，等于用所选模型按提示词从零画一张。
  - 通用工作流的采样器本来就接在空潜空间上（`EmptyLatentImage` / `EmptySD3LatentImage` / `EmptyFlux2LatentImage`），照旧即可。
  - **原生图生图工作流**（自带 `LoadImage` + `VAEEncode`，例如 `K2-Anything2Real-V3_api.json`）本身没有空潜空间，插件会自动补一个 `Empty*Latent*` 节点并把**图生图采样阶段**指过去（该阶段原本写死的 `denoise` 一并归 1.0）；它的原图仍然填进工作流自带的 `LoadImage`，作为编辑模型的条件参考，所以 0% 也不会把原图彻底丢掉。节点类别按工作流里实际加载的 VAE / UNet 名称判定（`qwen` / `flux` / `sd3` / `krea` 走 16 通道，`sd15` / `sdxl` / `anything` 走 4 通道），提交前再向 ComfyUI 的 `/object_info` 确认该类存在。
  - 多级采样（先重绘、再细化）只改**第一级**，细化阶段的潜空间来源保持原样，否则会把已经画好的中间结果丢掉。
  - 只有真的连采样节点都没有的工作流才在提交前报错说明。
- **100% = 完全重画。** 仍然按原图尺寸编码潜空间，但 `denoise` 写 1.0；原生图生图工作流同样会把图生图采样阶段的 `denoise` 覆盖成 1.0（否则它还会沿用工作流里写死的 0.18，等于只做了轻微调整）。
- **描述留空**时，通用工作流保留它自带的提示词文本，原生图生图工作流保留它自己的编辑指令。

中间值就是常规 img2img，数值越低越贴原图。前端只拦 `< 0` 与 `> 100`，后端 `page_img2img`、`_apply_img2img`、配置读取与 QQ `/comfy_redraw` 的力度解析（`0~1`）全部同步放开。

三页的「停止」按钮走 `page/cancel` 路由：置位任务取消标记后，后端在下一次轮询里对 ComfyUI 发 `POST /queue {"delete": [prompt_id]}` 删掉排队项、再发 `POST /interrupt` 中断正在跑的采样，任务状态收敛为 `canceled`，提示语「已停止本次生成 / 重绘 / 反推」。停止只影响自己发起的任务（按 Dashboard 身份校验），已结束的任务重复点停止是幂等的。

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

- 默认工作流是内置的 `wd_reverse_api.json`（`WD14TaggerPlus` + `DanbooruTagClassifier`）。插件会扫描 `workflow/` 下所有含这两个节点的 JSON 作为候选，你也可以在反推页下拉框里换成自己的。
- `DanbooruTextPassthrough` 这类节点在 API 提交时会一直等前端点「继续」。反推前会自动剪掉它**和它的全部下游节点**，日志里会写明剪掉了哪些 ID，你的工作流文件不用改。
- 在线查询默认关闭，只查本地标签库，单张约 **2 秒**；勾选「启用 Danbooru 在线查询」或把配置 `enable_api_query` 改成 `true` 后，每个本地未命中的 tag 都可能等 10 秒超时。
- QQ 侧结果超过 1800 字会自动降级成「各分类数量 + 去 WebUI 看完整 tag」，避免刷屏。
- 反推用的工作流不会出现在文生图 / 图生图的工作流列表里（判定按内容：含反推节点且不含采样节点即视为反推专用）。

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

### 7.2 工作流设置 `workflow_settings`

| 配置项 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `json_file` | `workflow.json` | 使用哪个工作流文件（下拉框自动扫描 `workflow` 目录） |
| `input_node_id` | `6` | 正向提示词节点。填错/留空会按采样器连线自动纠正 |
| `neg_node_id` | `7` | 负面提示词节点。**留空则自动识别；填了就不会被改写** |
| `output_node_id` | 空 | 输出节点。留空自动找 `SaveImage` / `PreviewImage` |
| `max_backups` | `20` | 每个工作流在 `workflow_backups/` 里最多保留几份备份（尺寸修改与模型切换合计），超出按修改时间删最旧 |
| `timeout_seconds` | `1800` | 等待出图的最长秒数。最小 30 秒，见下方说明 |

**关于超时**：ComfyUI 的耗时完全取决于你的显卡与工作流。50 步 1.5MP 的 Flux 工作流实测单张要 **1100–1200 秒**，旧版本硬编码 300 秒，所以必然误报“生成超时”。现在默认 1800 秒，不够就继续调大。

**关于工作流备份**：在 WebUI 「出图尺寸」卡保存宽高、或在 WebUI/指令里切换 Checkpoint/UNet 时，插件会先把当前工作流复制一份到 `workflow_backups/` 再改写。备份按工作流分组回收——每个工作流最多 `max_backups` 份（两类备份合计），满了就删最旧的，所以长期使用也不会越攒越多。想保留更久就调大这个值，想更省磁盘就调小到 3~5。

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

| 配置项 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `admin_ids` | 空 | 管理员 QQ 号列表 |
| `whitelist_group_ids` | 空 | 允许使用的群号列表。**留空 = 所有群都不允许**（私聊不受此限制）。可用 `/comfy_wl` 指令动态增删，改动即时写回此配置 |
| `cooldown_seconds` | `35` | 每个用户的冷却时间 |
| `default_group_policy` | `full` | 白名单群的默认敏感词等级 |
| `default_private_policy` | `full` | 私聊的默认敏感词等级 |
| `lockdown` | `false` | 全局锁定：开启后仅管理员可用 |
| `lockdown_command_enabled` | `true` | 是否允许用 `/comfy_lock` 动态切换锁定 |

`admin_bypass` 子项（管理员特权，默认全开）：

| 子项 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `whitelist` | `true` | 管理员无视群白名单 |
| `cooldown` | `true` | 管理员无视冷却 |
| `sensitive_words` | `true` | 管理员无视敏感词 |

---

### 7.6 ComfyUI 进程启停 `comfyui_process`

管理员可在 QQ 里用指令启动/关闭本机 ComfyUI（仅当 `server_address` 为 `127.0.0.1`/`localhost` 等本机地址时可用）：

- `/comfy_start`（别名 `/comfy启动`、`/启动comfyui`）：启动并等待端口可连接
- `/comfy_stop`（别名 `/comfy关闭`、`/关闭comfyui`、`/停止comfyui`）：结束启动的进程树及监听该端口的进程
- `/comfy_status`（别名 `/comfy状态`）：查看运行状态、PID、启动方式与最近日志

| 配置项 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `enabled` | `true` | 是否允许用 QQ 指令启停 |
| `comfyui_dir` | 空 | ComfyUI 便携版根目录（里面有 `ComfyUI\` 与 `python_embeded\`，如 `E:\AI`），也可填 `E:\AI\ComfyUI` 或 `.bat` 文件路径 |
| `launch_script` | 空 | 可选，显式指定启动脚本（如 `E:\AI\AutoLaunch_ComfyUI.bat`），优先于自动查找 |
| `launch_args` | `--reserve-vram 2.0 --enable-dynamic-vram --auto-launch --port {port}` | 直接以 `python_embeded\python.exe main.py` 启动时传给 `main.py` 的参数，`{port}` 会替换为端口 |
| `port` | `8188` | ComfyUI 端口，需与 `server_address` 的端口一致 |
| `startup_timeout` | `120` | 启动后等待端口开放的最长秒数 |
| `stop_timeout` | `20` | 停止后等待端口释放的最长秒数 |

启动方式识别顺序：`launch_script` → `comfyui_dir` 根目录下的 `AutoLaunch_ComfyUI.bat`（便携版根目录下其它含 `comfy` 的 `.bat`）→ `python_embeded\python.exe main.py <launch_args>`。
使用启动脚本时，脚本内的 `--port` 要与 `port` 配置一致（脚本原有参数不会被改动）。
启动日志保存在插件数据目录的 `logs/comfyui_<时间>.log`，启动失败时回复会带日志末尾。

### 7.7 反推与页面图生图 `tag_reverse`

| 配置项 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `workflow_file` | `wd_reverse_api.json` | 反推用的工作流文件名（放在 `plugin_data/.../workflow/` 下）。留空则用内置模板 |
| `enable_api_query` | `false` | 是否让 `DanbooruTagClassifier` 走 Danbooru 在线查询。**默认关闭只用本地标签库，单张约 2 秒；打开后每个未命中本地的 tag 都可能等 10 秒超时** |
| `img2img_denoise` | `55` | WebUI 图生图的默认重绘力度（百分数，范围 0–100；0 = 不重绘按文生图生成，100 = 完全重画） |
| `timeout_seconds` | `600` | 反推超时（秒）。反推比出图快得多，不需要 1800 秒 |

反推页可以临时勾选「启用 Danbooru 在线查询（慢）」，覆盖这里的默认值；也可以在下拉框里换成你自己带 `WD14TaggerPlus` / `DanbooruTagClassifier` 的工作流。

---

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

插件会自动改写名为 `seed` 或 `noise_seed` 的输入。如果你的工作流用自定义节点管种子，插件可能认不出来——把该节点改成标准 `KSampler`，或在 `seed` 命名上对齐。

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

**Q：模型下拉框里看不到我的某个模型？**

候选按当前工作流的加载器节点 + 模型家族过滤：认得出家族时只列同族候选（`anime` 与 `anima` 互为同族），认不出时（别人的工作流名）**不过滤**，列出全部候选并把与当前模型同目录的排前面。想强制看全部候选，把工作流文件改成插件认不出的名字即可。家族判定的最终依据永远是 ComfyUI 自己的候选列表，过滤只是排序建议。

**Q：`/绘画`、`/重抽`、`/图生图` 这些别名以前不生效？**

v3.1.0 已修：AstrBot 4.30.3 的 `@filter.command()` 只认单数 `alias=`，写成 `aliases=` 会被塞进 handler 的 `extras_configs` 而没有消费方。现在全部指令别名与主指令等价。

---
---

## 九、数据目录与升级

从 v2.0 起，所有用户数据都在 `plugin_data` 下，**升级插件不会覆盖**：

```
data/plugin_data/astrbot_plugin_comfyui/
├── workflow/                       # 你的工作流（放这里）
│   ├── workflow_api.json           # 插件自带模板，首次安装时复制
│   ├── wd_reverse_api.json         # 插件自带反推模板，首次安装时复制
│   ├── my_workflow_api.json        # 你自己导入的
│   ├── my_workflow_api.steps.json  # 可选：步数覆盖配置
│   └── workflow_backups/           # 改尺寸 / 换模型时的自动备份，按 max_backups 回收
├── output/                         # 生成的图片历史
├── thumb_cache/                    # WebUI 历史缩略图缓存（可删，会自动重建）
├── history.jsonl                   # 出图历史（提示词 / 工作流 / 模型 / 来源）
└── sensitive_words.json            # 敏感词库（可自行修改）

data/plugins/astrbot_plugin_comfyui/   # ⚠️ 插件代码，升级会覆盖
├── main.py
├── comfyui_api.py
├── _conf_schema.json
└── workflow/                     # 仅存放默认模板
```

后台填的所有配置（管理员、白名单、节点 ID、超时等）由 AstrBot 框架管理，升级同样不会丢。

**从 v1.x 升级**：把旧插件目录 `workflow/` 里的 `.json` 挪到 `plugin_data/.../workflow/`，重载两次即可。

---

## 十、更新日志

更新日志在 **[GitHub Releases](https://github.com/Moussesang/astrbot_plugin_comfyui/releases)** 发布，并在 [CHANGELOG.md](CHANGELOG.md) 同步记录：每个 Release 的 tag（`vX.Y.Z`）与 `metadata.yaml` 里的 `version` 一一对应，Release 正文就是该版本的更新说明，插件市场详情页的「更新日志」页签直接读它。

- 最新版本：[v3.2.0](https://github.com/Moussesang/astrbot_plugin_comfyui/releases/tag/v3.2.0)
- 全部版本：[Releases 列表](https://github.com/Moussesang/astrbot_plugin_comfyui/releases)
- 完整日志（v2.0 → v3.2.0，含旧版 README 与未发 Release 的版本）：[CHANGELOG.md](CHANGELOG.md)

升级方式：覆盖 `main.py` / `metadata.yaml` / `README.md` 后在 AstrBot WebUI 重载插件；后台配置与 `plugin_data` 不受影响。

---

## 许可

见 [LICENSE](LICENSE)。原插件作者 [lumingya](https://github.com/lumingya/astrbot_plugin_comfyui_pro)，本仓库为其维护分支，当前由 [Moussesang](https://github.com/Moussesang) 维护。
