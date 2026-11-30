<div align="center">

# 🎨 AstrBot Plugin · ComfyUI 

**把本地 ComfyUI 接进 AstrBot：自然语言出图 · 多工作流热切换 · 让 LLM 当你的分镜导演**

`v2.9.3` · 需要 AstrBot `>= 4.11` · 只认 ComfyUI **API 格式**工作流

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
| **图生图重绘** | 收到图片后把当前工作流改造成 img2img：自动上传图片、注入 `LoadImage + VAEEncode`、把采样器重指向编码潜空间并压低重绘力度，原图画布保留 |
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

![LLM 绘图演示](https://raw.githubusercontent.com/lumingya/astrbot_plugin_comfyui_pro/main/assets/llm.png)

### 5.2 指令出图

```
/画图 1girl, white hair, raining street, cinematic lighting
```

以**合并转发**方式发送图片。

![指令演示](https://raw.githubusercontent.com/lumingya/astrbot_plugin_comfyui_pro/main/assets/draw.png)

```
/画图no 1girl, white hair, raining street, cinematic lighting
```

**直接发送**，不打包转发，看起来更干净。

![直发演示](https://raw.githubusercontent.com/lumingya/astrbot_plugin_comfyui_pro/main/assets/drawno.png)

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

---

## 六、指令速查

| 指令 | 权限 | 说明 |
| :--- | :--- | :--- |
| `/画图 <提示词>` <br> 别名 `/绘画` | 所有用户 | 生成图片，合并转发发送 |
| `/画图no <提示词>` | 所有用户 | 生成图片，直接发送 |
| `/重绘 <提示词>` <br> 别名 `/重抽` `/reroll` | 所有用户 | 直接发送，用于同一提示词重抽 |
| `/comfy_redraw [力度] [描述]` <br> 别名 `/图生图` `/comfy_img2img` | 所有用户 | 与图片**同一条消息**发送：把这张图当画布重绘；力度 0.05~0.95 默认 0.55，描述可省略 |
| `/当前工作流` <br> 别名 `/comfy_current` `/当前wf` | 所有用户 | 查看当前工作流、三个节点、以及正向节点当前文本 |
| `/comfy帮助` | 所有用户 | 帮助 + 当前位置 / 违禁级别 / 冷却 / 锁定状态 |
| `/测试lora [关键词]` | 所有用户 | 列出当前工作流可用的 LoRA 及其触发词 |
| `/comfy_ls` | 管理员 | 列出可编号的工作流，标出当前项与步数覆盖数量 |
| `/comfy_use <序号> [正向ID] [负面ID] [输出ID]` | 管理员 | 热切换工作流，无需重载 |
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
| `timeout_seconds` | `1800` | 等待出图的最长秒数。最小 30 秒，见下方说明 |

**关于超时**：ComfyUI 的耗时完全取决于你的显卡与工作流。50 步 1.5MP 的 Flux 工作流实测单张要 **1100–1200 秒**，旧版本硬编码 300 秒，所以必然误报“生成超时”。现在默认 1800 秒，不够就继续调大。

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
| `default_group_policy` | `lite` | 白名单群的默认敏感词等级 |
| `default_private_policy` | `lite` | 私聊的默认敏感词等级 |
| `lockdown` | `false` | 全局锁定：开启后仅管理员可用 |
| `lockdown_command_enabled` | `true` | 是否允许用 `/comfy_lock` 动态切换锁定 |

`admin_bypass` 子项（管理员特权，默认全开）：

| 子项 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `whitelist` | `true` | 管理员无视群白名单 |
| `cooldown` | `true` | 管理员无视冷却 |
| `sensitive_words` | `true` | 管理员无视敏感词 |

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

**Q：能画 R18 吗？**

插件本身不做内容审查之外的额外限制，但内置敏感词库（`lite` / `full`）会拦截。查 `sensitive_words.json`，可以自行增删。

---

## 九、数据目录与升级

从 v2.0 起，所有用户数据都在 `plugin_data` 下，**升级插件不会覆盖**：

```
data/plugin_data/astrbot_plugin_comfyui/
├── workflow/                     # 你的工作流（放这里）
│   ├── workflow_api.json         # 插件自带模板，首次安装时复制
│   ├── my_workflow_api.json      # 你自己导入的
│   └── my_workflow_api.steps.json# 可选：步数覆盖配置
├── output/                       # 生成的图片历史
└── sensitive_words.json          # 敏感词库（可自行修改）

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
