<div align="center">

# 🎨 AstrBot Plugin · ComfyUI 

**把本地 ComfyUI 接进 AstrBot：自然语言出图 · 多工作流热切换 · 图片反推 tag · 让 LLM 当你的分镜导演**

`v3.1.7` · 需要 AstrBot `>= 4.11` · 只认 ComfyUI **API 格式**工作流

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

### 7.6 反推与页面图生图 `tag_reverse`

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

### v3.1.7

- **修复「dump 前缀 + 正文」形态的 think 泄露。** v3.1.6 只覆盖了「整段就是一个 parts 列表」的情况；实际还会出现模型把 `[{'type': 'think', 'think': '…'}]` 放在行首、真实正文接在下一行，形如 `[{'type': 'think', …}]\n侧面。灯别调亮`。整串交给 `ast.literal_eval` 或补一个 `]` 都必然 `SyntaxError`，解析返回空，脏串照样发了出去，连 TTS 也照念。
- **新增前缀结构扫描。** `_scan_leading_structure` 引号与转义感知地定位行首 list 结构的结束下标，`_split_part_dump` 据此拆出 `(parts, rest)`：先解析前缀 dump、剩余部分作为正文 `rest`；再退回「整段 dump（模型常把末尾 `]` 吃掉）」；再按 `'text': '…'` 字段片段抢救被截断的字面量。
- **解析不出来也不外泄。** 所有候选都失败时，整段按 think 丢弃、只写空 `MessageChain()`，宁可这一轮不发文字，也不把未解析的原文送上屏；think 一律不进可见正文。
- **历史里嵌套的脏回复一并回收。** `_part_dump_to_plain` 现在对 parts 列表里的每个 `text` 段负载递归还原，「历史消息是 parts 列表、列表里的 text 又是一段 dump」这种双层结构也能清洗成纯正文。
- **正文拼接规则。** 前缀 dump 自带 `text` 段时按「text 段 + 换行 + rest」拼成正文，只有其中之一时直接用那一段，不会凭空多出空行。
- **可观测性**：还原时输出一条 warning，只记录 think 字数与正文前 40 字；日志里的乱码标记修正为 🧩。

### v3.1.6

- **修复模型把内部 parts 结构整段泄露到聊天。** 部分模型的部署没有把思考与正文分字段返回，而是把内部的 parts 列表按 Python repr 当成正文吐出来，形如 `[{'type': 'think', 'think': '…'}, {'type': 'text', 'text': '给了。'}]`。旧解析链只认 `<think>` / `<pic>` 标签，这种文本里一个控制标签都没有，`_extract_prompt_before_filter` 的唯一写回分支 `if cleaned_text != full_text:` 不成立，脏串原样留在 `completion_text` 里发了出去，连 TTS 也照着念。
- **新增 parts dump 识别与还原。** `_PART_DUMP_HEAD_RE` 只按开头特征（`[{"type": "think" | "reasoning" | "text"`）判定，不做全文匹配，不会误伤正常回复；`_parse_part_dump` 先走 `json.loads`，失败再用 `ast.literal_eval` 兜住单引号 repr，模型把结尾 `]` 截断时补一个括号重试；只接受 `type` 为 `think` / `reasoning` / `text` 的条目。
- **think 归位，正文上屏。** `_part_dump_to_plain` 把 `text` 段拼成可见正文、丢弃 `think` 段；`_recover_part_dump_reply` 再把正文过一遍控制标签清洗写回 `completion_text` 与 `result_chain`，同时把 think 内容并进 `resp.reasoning_content`，从思考里取 tags 的绘图兜底逻辑照旧可用。正文为空时写空 `MessageChain()` 而不是空 `Plain`，不会额外发一条空消息。
- **历史里已经落盘的脏回复一并回收。** 本轮识别出 dump 时置 `comfy_part_dump_recovered` 标记，回合结束的 `on_decorating_result`（priority=6）据此扫对话历史，把脏 assistant 消息替换成纯正文，避免模型下一轮照着学。
- **非 dump 文本零副作用。** 普通回复、带 `<pic>` 的回复、空串、长度超过 131072 的异常长文本都不进入该分支；原有四处写回点（planning 前缀兜底 / no-entries / 单图 / 多图）统一改用 `_write_back_visible_text`，空正文与正常正文两条路径行为一致。
- **可观测性**：识别到 dump 时输出一条 warning，只记录 think 字数与正文前 40 字，便于事后核对，不打印完整思考。

### v3.1.5

- **`/反推` 不再把结果甩回 WebUI。** 旧版在 tag 数量多时走降级分支，只回一行「各分类数量」并提示「请到 WebUI 反推页查看完整 tag」，实际等于没有结果。现在 `_format_tag_reverse` 去掉 `limit` 形参与降级逻辑，**始终返回全部 tag**，按分类分组原样输出。
- **超长内容按 1300 字分段发送。** QQ 单条消息约 1300 字上限，新增类常量 `_TAG_REVERSE_CHUNK_LIMIT = 1300` 与 `_split_chat_text()`：按行装段，单行本身超限时**优先在该行的 tag 分隔符 `, ` 处断开**，实在没有分隔符才硬切，保证不把一个 tag 切成两半；调用点改为逐段 `yield event.plain_result(chunk)`，一条 `/反推` 会连续发出多条消息。
- **切分可逆**：所有分段重新拼接后与原文逐字节相同（`test_split_chat_text_chunks` / `test_split_single_overlong_line` 断言 `"".join(chunks) == text`），不会因为分段丢 tag 或多出字符。

### v3.1.4

- **新增 `llm_settings.inject_mode` 开关，把「提示词走哪条注入通道」变成可选项。** 市场审核建议把这段绘图系统提示词从 `req.system_prompt` 挪到 `req.extra_user_content_parts` + `mark_as_temp()`。本版把这个建议做成了一个**配置项**，默认值 `system` 保持 v3.1.3 的原有行为，需要时可以把值改成 `temp_parts` 走审核建议的通道；宿主版本不支持临时内容块时自动回退 system 注入，不会丢提示词。
- **为什么默认仍然是 `system`。** 三条实测结论：① AstrBot 的 LLM 请求钩子在 `builder.py` 里排在 `system_prompt` 组装完成之后（人格、安全指令、子代理、工具模式提示词都先拼完才轮到插件），插件只是往 system 尾部追加，**system 开头那段逐字节不变，上游的前缀缓存照常命中**；② 这段提示词实测 6242 字，全文没有 `{time}` / `{date}` / `strftime` / 星期 / 日期等任何随时间变化的字段，配合「已存在则不重复追加」的判重，同一会话里注入内容逐轮完全一致；③ `lora_control.enabled` 默认关闭，LoRA 目录清单根本不会进这段文本。反过来，把静态提示词搬到 `extra_user_content_parts` 会被拼到用户发言之后（历史尾部），从「可缓存前缀」变成「每轮都要重算的尾段」，同时指令权重低于 system 位置，属于反向优化。
- **易变内容仍然走临时内容块。** 真正会逐轮变化的是绘图失败状态（带 `HH:MM:SS` 时间戳），它在 v3.1.3 已经改走 `extra_user_content_parts` + `mark_as_temp()`，本版把这段逻辑抽成 `_append_temp_content_part()` 与 `inject_mode` 共用，行为不变。

### v3.1.3

- **修复 think 兜底永远取不到 tags。** 从模型正文里抠 `<think>` 块的正则被写成了 `r"oppablethink>(.*?)</think>"`（多了一段 `oppable`），实际永远匹配不到任何内容，于是「用户点名要画、模型把 tags 写在 think 里」这一整条兜底路径长期是死的。现在改为 `r"<think[^>]*>(.*?)</think>"`，同时兼容 `<think type="plan">` 这类带属性的写法；无 `prompt:` / `tags:` / `提示词:` 标注的 think 内容仍然按 v2.9.5 的收敛规则丢弃，不会再把思考过程当提示词送出。
- **启动时不再无条件重写 `_conf_schema.json`。** 工作流列表回写只影响 WebUI 下拉候选，但旧代码每次初始化都直接覆盖插件安装目录里的 schema 文件，且是就地写：一旦写入中途失败（断电、文件被杀软占用），下次加载会因为「插件配置 schema 不是有效的 JSON」整个插件起不来。现在先比对 `options` / `enum` 与当前工作流列表，**内容一致就完全跳过写盘**；确实需要更新时先写同目录 `.tmp`、`flush` + `fsync`、再用 `os.replace` 原子替换，异常只记 error 日志不影响初始化。
- **绘图失败状态不再每轮污染 System Prompt。** `_inject_draw_failure_context` 原本把带时间戳的失败原因拼到 `system_prompt` 末尾，而那条注入每轮都可能变化，等于每轮改一次提示词前缀，上下文缓存命中率被打掉。现在优先把状态块放进 `req.extra_user_content_parts` 并 `mark_as_temp()`（只在本轮生效、不写回历史），只有宿主不支持时才回退到旧的 system 注入；同时删掉了 `hasattr(req, "add_user_text")` 这个死分支——`add_user_text` 在 AstrBot 核心里根本不存在，那个 if 从来没进去过。
- **删除每轮就地改写 `conversation.history` 的清理逻辑。** `_clean_pic_tags_from_req` 在 `discard_prompt_from_history` 开启时，会在 LLM 请求钩子里直接改 `req.conversation.history` 里的助手消息。但主路径下 `req.contexts` 来自事件存储（`astr_agent_runtime/main_agent/request.py` 的 `req.contexts = conversation.content or []`），改这份 legacy 快照既不影响本轮请求、也基本不会落库，纯粹多一次写盘风险；真正负责清理的是回合结束后的 `_cleanup_history_prompts`（`on_decorating_result`，走 `conv_mgr.update_conversation` 正规路径），两处重复。in-flight 那份已删除，`disable_prompt_from_history` 的行为保持由回合后清理负责。

### v3.1.2

- **修复 Krea2 家族模型被整片隐藏。** 家族判定里重名（anime）与产品线（krea2）两张标记表同时命中时，旧代码只看文件名是否以 `.json` 结尾就下结论：工作流名以 `.json` 结尾时一律判 `anime`，于是名字里带 `Anything` 的 Krea2 工作流（内置的 `Krea2-Anything2Real-V3_api.json` 就是）被算成 anime 家族，模型选择器里只剩 anima / MiaoMiao 那批候选，`Krea-2\` 目录下的模型一个都看不到。现在改成**按标记出现位置判主次**：`Krea2-Anything2Real-V3_api.json` 产品线写在前面 → `krea2`，`Anime_Krea2_workflow.json` 画风写在前面 → 仍是 `anime`；模型文件（非 `.json`）里产品线一律优先，`Krea2-krea2Anime_v15_int8_convrot.safetensors` 稳定归 `krea2`。修改点 `comfyui_api.py` 的 `_model_family`。
- **实测结果**：用内置 Krea2 工作流拉一遍 UNETLoader 候选，34 项里保留 14 项，正好是 `Krea-2\` 目录下全部 14 个 UNet（含 `Krea-2\放大\` 子目录里的 Krea2 / seedvr2），当前在用的 `Krea-2\Krea2-ultra_v16_int8_convrot.safetensors` 也在其中；修复前同一工作流只剩 13 项 anima / MiaoMiao 候选、`Krea-2\` 一个都不剩。
- 新增两条回归：`tests/test_model_switch.py` 的 `test_workflow_name_mentioning_anything_keeps_krea2_family`（名字带 `Anything` 的 Krea2 工作流判 `krea2`，而画风写在前的 Anime 工作流仍判 `anime`）与 `test_krea2_workflow_lists_krea2_models`（Krea2 工作流下 Krea2 候选全部保留、anima 与未知模型照旧被过滤），该文件累计 16 项全部通过。前端 `pages/comfyui/app.js` 没有第二套家族逻辑，无需改动。

### v3.1.1

- **WebUI 新增「停止任务」按钮。** 文生图 / 图生图 / 反推三页的执行按钮旁边各加了一个红色的停止按钮，只在任务真正跑着的时候可点。点下后前端调新增的 `page/cancel` 路由，后端给任务置取消标记，下一次轮询（1 秒一次）发现标记就对 ComfyUI 发 `POST /queue {"delete": [prompt_id]}` 把排队项删掉、再发 `POST /interrupt` 中断正在执行的采样，任务状态变成 `canceled` 并显示「已停止本次生成 / 重绘 / 反推」，随后按钮与输入状态自动复位。实现上给 `generate` / `generate_img2img` / `generate_tag_reverse` 各加了一个 `cancel_event` 参数（`threading.Event`），取消只在本任务的作用域内生效；`page/cancel` 按 Dashboard 身份校验 owner，别人的任务和已结束的任务都动不了（后者幂等返回原状态），任务结束后取消标记会随任务一起清理。
- **重绘力度放开为 0%–100%，两头都真正可用。** **0% = 不重绘**：`generate_img2img` 不再把原图编码成采样潜空间，而是让采样器从空潜空间起步，等于用所选模型按提示词从零生成一张（原生图生图工作流仍会上传原图作为编辑模型的条件参考，见下一条）；**100% = 完全重画**：仍按原图编码潜空间但 `denoise` 写 1.0。前端只拦 `< 0` 与 `> 100`，后端 `page_img2img` 与 `_apply_img2img`、配置读取、QQ `/comfy_redraw` 的力度解析（`0~1`）同步放开。
- **0% 力度支持「原生图生图工作流」。** 上一版遇到自带 `LoadImage` + `VAEEncode` 的工作流（内置的 `K2-Anything2Real-V3_api.json` 就是这种）会直接报「没有空潜空间节点」把 0% 堵死。现在新增 `_ensure_txt2img_latent`：没有空潜空间就按工作流里实际加载的 VAE / UNet 名称新建一个 `Empty*Latent*` 节点（`qwen` / `flux` / `sd3` / `krea` 走 16 通道，`sd15` / `sdxl` / `anything` 走 4 通道），提交前用 `GET /object_info/<class>` 确认该类在当前 ComfyUI 上存在，然后把**图生图采样阶段**的 `latent_image` 指过去、`denoise` 归 1.0。原图仍然上传并填进工作流自带的 `LoadImage` 作为条件参考；多级采样只改第一级，细化阶段的潜空间来源不动。
- **原生图生图工作流的力度与描述不再被吞掉。** 这类工作流以前只填图、不改 `denoise`，100% 也还是工作流写死的 0.18（等于轻微调整），页面填的描述也被静默丢弃。现在新增 `_apply_native_denoise` 把力度写进图生图采样阶段，新增 `_inject_native_prompt` 把描述写进带图像输入的编辑指令节点（如 `Easy_QwenEdit2509` 这类带 `prompt` 字段的编辑节点），没有这类节点时保持工作流原样。
- **图生图提示词改为可以留空。** 页面的「画面描述」标签回到「（可留空）」，去掉了 `required` / `aria-required`，空描述直接提交；后端 `page_img2img` 不再因空串报「请先填写提示词」，只在超过 4000 字符时拒绝。真正留空时 `generate_img2img` 把提示词按 `None` 传给 `_inject_params`，**保留工作流自带的提示词文本**（传空串会把提示词节点清空），所以留空 = 只按重绘力度改造原图。**QQ 侧 `/comfy_redraw` 同样可省略描述。**
- **停止中的过渡态。** 点下停止后任务会先进入 `canceling`（「正在停止…」），等下一次轮询确认 ComfyUI 那边真的停了才落到 `canceled`。前端通用轮询器原来只把 `queued / generating / running` 当「继续轮询」，`canceling` 会被当成终态直接收尾，于是界面永远停在「正在停止…」、按钮也不复位 —— 已修，`canceling` 现在继续轮询直到拿到终态；同时给 `canceled` 加了独立的警示色（`state-warn`，琥珀色），和失败（红）、完成（绿）、进行中（灰）区分开。
- 新增回归 `tests/test_cancel_task.py`（`_abort_prompt` 的两个 ComfyUI 调用、三个生成方法的取消返回、`page/cancel` 路由与鉴权、力度边界 `<0` / `>100` 被拒而 `0` / `100` / `55` 放行、空描述放行、幂等与状态判定）、`tests/test_img2img_workflow.py` 的 0% / 100% / 空描述 / 原生工作流四组用例（0% 不上传原图且不生成 `LoadImage`/`VAEEncode`、100% 仍写 `denoise 1.0`、空描述保留工作流原文本、原生工作流 0% 自动补空潜空间且只改图生图采样阶段并保留细化阶段与 `VAEEncode`、无采样节点时才报错），以及 `tests/test_webui_tagrev.js` 的第 8–13 段（空描述照常提交且 `prompt` 为空串、`-1`/`101`/`150` 被前端拦下而 `0`/`100` 放行、三个页面的停止按钮各自发出 `page/cancel`、`canceling` 过渡态继续轮询并最终复位且结果用警示色）。

### v3.1.0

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

### v3.0.2

- **历史结果定位修复**：生成完成提示中的“在历史中查看”会直接打开对应图片的历史详情。
- **历史模型信息**：按本次实际提交的工作流快照记录 Checkpoint/UNet，并在历史详情中展示。
- **模型选择状态修复**：保存后继续选中实际保存值，忽略过期的模型列表响应，避免下拉框回落到首项。

### v3.0.1

- **LoRA 候选检测修复**：WebUI 直接读取当前工作流 LoRA loader 中的候选项，不再受 legacy LLM LoRA 开关影响；工作流内已有 8 个 LoRA 时，关闭 LLM 标签控制也会显示候选。
- **单次生成 LoRA 生效**：Dashboard 为本次生成显式开启 LoRA 应用；LoRA 选择、权重与触发词只作用于该次生成，并通过工作流副本提交，不改变保存的工作流或 LLM 标签控制设置。

### v3.0.0

- **WebUI 模型切换**：Checkpoint/UNet 加载器候选依当前工作流分类显示，按模型序号选择并保存到工作流；自动备份，分类依据工作流/文件名提示，最终兼容性由 ComfyUI 校验。
- **单次生成与 LoRA 控制**：WebUI 可编辑提示词、启用 LoRA、调整 strength/clip strength、选择触发词并提交生成；本次选择作为精确集合，仅作用于当前生成，不写回工作流。
- **访问与输入校验**：使用 Dashboard 登录身份、应用私聊敏感词/冷却设置；校验 LoRA 清单、数量、强度与触发词索引，并支持任务状态查询。

### v2.9.8

- **工作流模型切换**：管理员可用 `/comfy_model list` 查看当前工作流的 UNet/Checkpoint 加载器及数字候选，并按序号切换；候选根据工作流/文件名标记估算家族，未知工作流显示完整列表，过滤机制不等同于真实架构校验。切换前自动备份工作流并清理 LoRA 缓存。

### v2.9.7

- **LoRA 标签解析健壮性**：`<lora picks>` 支持单引号写法；残缺引号/未闭合的 lora 标签不再漏进聊天或提示词。
- **A1111 风格内联标签**：支持 `<lora:名字:强度>` 写法，正确解析并从提示词中剥除（此前会留在正文里导致 ComfyUI 端无法解析的残留）。
- **含冒号的 LoRA 名字不再误拆**：解析保留原始 token，未命中时按原始 token 逐级去尾冒号回退重试（如 `character:v2:0.8` → `character:v2` → `character`）。
- **强度上下限可配置**：新增 `lora_strength_min` / `lora_strength_max`（百分比，默认 0~150 即 0~1.5），越界自动钳制并输出告警。
- **末尾悬空 LoRA 不再丢弃**：多段 prompt 中位于末尾、未跟随 `<pic>` 的 LoRA 指定归属最后一个画图请求。
- **扫描与日志优化**：LoRA 目录扫描增量维护别名索引（去掉 O(n²) 重建）、事件循环外异步预热、扫描缓存纳入根目录 mtime；未命中与超限截断日志升级为 warning 并带名字。

### v2.9.6

- **插件简介与文档完善**：重写 `metadata.yaml` 的插件描述（desc）与帮助（help），完整覆盖 LLM 智能绘图、工作流热切换、图生图、LoRA 选型、WebUI 画廊、敏感词与访问控制等核心能力，并给出快速上手步骤；tags 扩充（AI绘画 / 文生图 / 图生图 / 画廊）。
- **版本号同步**：修复 `main.py` `@register` 中版本号仍为 1.2.0、描述仍为「ComfyUI Pro 连接器」的遗留不一致，现与 `metadata.yaml`（2.9.6 / ComfyUI_Remix）保持一致。

### v2.9.5

- **版本号提升**：本版本与 v2.9.4 重发版内容一致，包含内容合规修订——默认工作流不再内置特定模型（改为通用占位 `model.safetensors`，模型在工作流里自行选择）；默认系统提示词与自动补图指令清理示例标签，不再包含不适宜内容的示例与绕过表述；默认敏感词策略提升为 `full`（拦截 sexual/nudity 等类别）。

### v2.9.4

- **内容合规修订**：默认工作流不再内置特定模型（改为通用占位 `model.safetensors`，模型在工作流里自行选择）；默认系统提示词与自动补图指令清理示例标签，不再包含不适宜内容的示例与绕过表述；默认敏感词策略提升为 `full`（拦截 sexual/nudity 等类别）。
- **出图尺寸可配置**：修复出图尺寸永远是工作流里写死的固定值的问题。新增「出图尺寸覆盖」配置段 `image_size`（默认关闭）：开启后每次画图都会把配置的宽高写入工作流中的 Latent / params 尺寸节点，并按节点自身要求取整（如 16 的倍数）。
- **指令分辨率参数**：`/画图` 与 `/画图no` 支持在提示词末尾附加分辨率，如 `/画图 1girl, smile 832x1216`（支持 `x` / `×` / `*` 分隔，自动向下取 8 的倍数）。显式分辨率优先于配置覆盖；未带分辨率则沿用工作流默认尺寸。
- **画幅比例自动同步**：写尺寸的同时同步分辨率控制节点的 `aspect_ratio` 与倍数要求——精确命中常见比例（1:1、2:3、3:2、3:4、4:3、9:16、16:9、21:9）时写入对应枚举串，其余写「自定义」，避免 ComfyUI 端校验尺寸与比例不一致导致生成失败。
- **WebUI 出图尺寸编辑**：视图页新增「出图尺寸」卡片——读取当前工作流的实际分辨率，提供比例下拉（8 个常用 16 倍数预设）+ 宽高输入 + 保存；保存会直接修改当前工作流文件（自动备份到 `workflow_backups/`），下次出图即生效；状态卡的宽高改为显示工作流实际值。
- **WebUI 深色模式修复**：尺寸卡样式改用主题变量（`--text`/`--muted`/`--card`/`--border`），深色模式下不再出现黑字不可读。
- **画图链路改进**：LLM 直接画图工具改为配置开关（`llm_settings.enable_txt2img_tool`，默认关闭，关闭时走 `<pic>` 路线、图与文字共存）；新增「人设锚点」（`self_draw_anchor`）：消息含触发词时把人设 tags 强制注入绘图提示词；think 提取兜底改为只认 `prompt:/tags:/提示词:` 标注行，不再把思考正文误当画图提示词。

### v2.9.3

- **插件品牌化**：WebUI 显示名改为 `ComfyUI_Remix`，新增插件 `logo.png`（`.gitignore` 加 `!logo.png` 例外）。插件注册名保持 `astrbot_plugin_comfyui` 不变。
- **按插件市场审查建议清理**：移除 `comfyui_api.py` 中未被调用的 `requests` 同步封装（`_http_get` / `_http_post` / `_http_request` / `_build_http_session`）及其配套的超时/重试常量；HTTP 请求统一走插件自带的异步客户端。移除误提交的 `data/cmd_config.json`（后台配置归 AstrBot 管理，不随插件分发）。

### v2.9.2

- **新增群白名单管理指令 `/comfy_wl`**：管理员可直接在 QQ 端维护群白名单——`/comfy_wl` 查看当前列表（标出本群）、`/comfy_wl add [群号...]` 添加（支持一次多个、全角逗号，群内使用可省略群号默认本群）、`/comfy_wl del [群号...]` 移除、`/comfy_wl clear` 清空。改动即时生效，无需重载插件，并自动写回配置文件持久化。

### v2.9.1

- 作者署名更新：原作者 lumingya + 维护者 Moussesang；插件 repo 链接指向本仓库。

### v2.9.0

- **插件重命名**：插件注册名与目录统一改为 `astrbot_plugin_comfyui`（去掉 `_pro` 后缀）；data 目录、配置文件与历史数据一并迁移，指令与视图页入口不变。
- **新增视图页**：WebUI 内置「ComfyUI 画图」画廊——查看状态/历史出图、大图预览、切换工作流、删除图片；出图自动写入历史与缩略图缓存。

### v2.8.3

- **图生图分辨率自动提升**：QQ 发送的图片常被压缩到低分辨率，此前图生图输出会跟着变小。现在会自动检测工作流潜空间的目标像素量，把过小的输入图等比 Lanczos 放大到匹配分辨率（只放大、不缩小）；K2 等自带 LoadImage 的原生图生图工作流输出分辨率仍由其内部节点决定。

### v2.8.2


- **原生图生图工作流适配**：工作流自带 LoadImage 输入节点时（如 K2-Anything2Real 图生三次元），图片直接填入该节点，保留工作流自带提示词与潜空间链路，不再注入 VAEEncode 改造、不改写提示词；用户描述在此类工作流中会被忽略。种子与步数覆盖照常刷新。

### v2.8.1


- **修复编辑类工作流节点识别**：K2-Anything2Real 这类自带 conditioning 包装节点的编辑工作流（正向提示词在 Easy_QwenEdit 等编辑节点的 prompt 输入里，采样器 positive 连线中间隔着包装节点）此前会被误报「没有输入节点」。现在 strict 识别完全失败时放宽为“有可写文本输入且未被任何采样器当作 negative 使用”的节点兜底；常规文生图工作流仍走严格规则，行为不变。

### v2.8

- **新增图生图指令 `/comfy_redraw`**：与图片同一条消息发送，可选重绘力度（0.05~0.95，默认 0.55）与画面描述。插件先把图片上传到 ComfyUI 输入目录，再在运行时把当前工作流改造成 img2img——自动注入 `LoadImage + VAEEncode` 节点，把每个 `KSampler`/`KSamplerAdvanced` 的 `latent_image` 重指向编码结果，同时压低 `denoise`；不修改工作流文件本身。
- **工作流兼容性**：改造基于节点结构自动完成，无需预先在导出时加入图片节点；若工作流不含 `KSampler`/`KSamplerAdvanced` 采样器或找不到 VAE 来源，会给出明确的中文错误而不静默失败。
- **超大图预处理**：入图超过 1536px 时先用 PIL 等比缩到 1536px 内再上传，避免显存浪费；无 PIL 时按原图上传。
- **历史记录接入画廊**：图生图出图同样写入 `history.jsonl`，来源标记为「指令图生图」。

### v2.7

- **新增插件视图页**：WebUI 插件管理页出现「ComfyUI 画图」入口。功能包括：服务器探活与当前工作流/尺寸/出图总数总览；历史画廊（生成记录与输出目录合并，缩略图经 PIL 缓存加载，浏览不卡）；点开任意图片查看原图、提示词、工作流、LoRA、来源与用户，可下载或删除（删除会连同缩略图与历史记录一起清理）；不重载插件直接切换工作流。
- **新增历史记录**：每次出图自动把文件名、提示词、工作流、尺寸、LoRA、来源、用户写入 `plugin_data/astrbot_plugin_comfyui_pro/history.jsonl`，供视图页画廊使用。
- **视图页 API 走 AstrBot 插件 web_api**：`page/status`、`page/history`、`page/thumb`、`page/image`、`page/workflows`、`page/switch-workflow`、`page/delete` 七个路由，`page/image` 读取做了路径校验，防目录穿越。

### v2.6

- **正向节点识别收紧**：只认采样器 `positive` 连线指向的文本节点，并排除所有采样器的 `negative` 目标。此前若把 `input_node_id` 误填成负面提示词节点，插件会认为“它是文本节点，合法”，于是把画面描述写进负面条件。
- **负面节点不再被自动改写**：`neg_node_id` 非空时永远按你写的来；只有配置为空时才自动补一个参考值。适合“负面提示词写死在工作流里”的用法。
- **`/当前工作流` 显示运行时真实状态**：改为读运行中的 API 实例，而非配置文件原始值；新增负面节点、输出节点、以及正向节点当前文本（若文本来自上游节点会明确标注“插件不写入”）；节点配错时直接打警告。
- **正文导演笔记兜底剥离**：模型偶尔不把“我需要给出 pic prompt”、“保持简洁”、“避免重复”写进 `<think>`，而是直接写进正文，这类句子没有标签可剥，会随分段发送漏到聊天里。现在按特征词密度判定并丢弃笔记区。
- **系统提示词新增第 7 条**：明确禁止把思考、计划、草稿、自我提醒写进正文。
- **负面词按工作流二次过滤**：内置词表只能挡住通用负面词，模型仍会照着工作流里的负面提示词抄。现在提交前会读取当前工作流的负面节点文本，把正向提示词里与之重复的 tag 再剔一遍；配置的 `neg_node_id` 指向已不存在的节点时，自动按采样器的 `negative` 连线回退取值，不会因为换了工作流就静默失效。
- **英文指令碎片兜底**：模型偶尔把格式说明念出来（`then <pic ...> then body text.`），标签被剥掉后 `then` / `body text` 会留在正文里。现在只有当开头是一串纯格式说明词（then、body、text、prompt 等）且后面紧跟中文正文时才会剥离，正常英文台词不受影响。

### v2.5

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

### v2.0

- 数据持久化改造：工作流、图片、敏感词迁到 `plugin_data`，升级不再丢失。
- 首次安装自动初始化默认工作流与敏感词库。
- 按节点 ID 的步数覆盖功能（`/comfy_add`）。
- 提示信息全部改为说明具体原因，不再只回一句“禁止输入”。
- 统一使用 `pathlib` 处理路径，重构权限检查逻辑。

### 加固说明

- `server_address` 自动归一化：去首尾空格、缺协议补 `http://`、去尾部 `/`
- HTTP 请求带默认超时，不再无限等待
- 瞬时失败（`429` / `502` / `503` / `504`）自动退避重试
- 已有配置保持兼容，填完整 URL 的行为不变

> 如果你的 ComfyUI 挂在反向代理后面，记得把上游超时预算调够——出图是长任务，代理默认 60 秒就会断开。

---

## 许可

见 [LICENSE](LICENSE)。原插件作者 [lumingya](https://github.com/lumingya/astrbot_plugin_comfyui_pro)，本仓库为其维护分支，当前由 [Moussesang](https://github.com/Moussesang) 维护。
