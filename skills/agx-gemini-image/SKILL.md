---
name: agx-gemini-image
description: 用内置模板库（22 个提示词模板）组织生图 prompt，并通过 agx（Gemini 网页版 MCP）生成图片、经本机 cdp-proxy + blob/canvas 自动下载。用户要求「走 agx 生图」「用 Gemini 网页版出图」「agx 生图并下载」时使用；用户只给自然语言意图时，由 Agent 调 recommend 自动选模板、按画幅分层入参填充 prompt。与 imagine-agy（走 agy CLI 直出图）互补。
---

# agx-gemini-image

- 唯一的 prompt 模板来源：仓库内置 `data/`（`data/style-library.json` 22 个模板、`data/cases.json` 546 个案例 prompt、`docs/templates.md` 模板原文，只读；原样整合自 awesome-gpt-image-2，见根目录 ATTRIBUTION.md）。
- 唯一的执行引擎：本地 agx（Gemini 网页版 MCP，`~/.local/bin/agx`）。
- 唯一的自动下载路径：本机 Chrome 会话 → cdp-proxy（`http://localhost:3456`，HTTP keep-alive 复用连接）→ 会话页内 `fetch(blobUrl)` + `FileReader.readAsDataURL` 直取原始字节（失败时自动回退至同页 `<canvas>` / 兜底新 tab `<canvas>`）→ Python 单次 JSON 解析并落盘。

所有命令均在仓库根目录下运行，脚本为 `skills/agx-gemini-image/scripts/agximg.py`。

## 与 imagine-agy 的区别

| | agx-gemini-image | imagine-agy |
|---|---|---|
| 引擎 | agx（Gemini 网页版 MCP） | agy（Antigravity CLI） |
| 图片落盘 | **不直接落盘**，由 `download` / `generate` 走 cdp-proxy blob-canvas 自动落盘 | 直接落盘到绝对路径 |
| 适用场景 | 需要走 Gemini 网页 Agent 路径 | 需要本地快速出图 |

## 意图路由（模板由谁选、怎么选）

**用户只需要给自然语言意图；模板由执行本 skill 的 Agent 负责选，不要让用户自己挑模板 id 或子模板。**

Agent 收到用户意图后：

1. 调 `recommend` 给 22 个模板打分（中英文关键词 + 同义词 + 示例案例标题/prompt），拿到 top 候选、推荐子模板（优先「JSON 进阶模板」）、默认画幅、`confidence` 与 `ask_user` 信号：
   ```bash
   python3 skills/agx-gemini-image/scripts/agximg.py recommend "<用户意图>" --top 3
   ```
   评分只依赖标准库：对 title/description/tags/useWhen/guidance/pitfalls/category/styles/scenes/id 以及 exampleCases 的标题/prompt 做中英文 token（英文词 + 中文 2/3-gram）加权匹配并乘 IDF；`confidence=high` 需同时满足 top1 分数 ≥ 4.0、top1 ≥ 1.6×top2、且 top2 不同类目时占比 < 0.6。
2. **高置信（`confidence=high`）**：Agent 直接选 top1 模板，自行 `show` 模板原文（优先 JSON 进阶模板或专属子模板），按模板 guidance/pitfalls 填好完整 prompt（含默认画幅、负面约束、必须出现的文字），直接进入 `generate`——**不再向用户反问模板问题**。
3. **低置信/歧义/关键信息缺失（`confidence=low`、`ask_user=true`）**（如画幅、必须出现的文字、受众、用途没说清）：
   - Agent 只追问**一句**简短问题，给出 2–3 个候选方向（用 `candidate_directions.business_direction` 这种用户能懂的业务描述，**不要报模板 id / 子模板名**）。
   - 用户补充后重新 `recommend` 或直接选定方向；**不要连环追问**。
   - 能推断的（画幅、受众、语言）先用模板默认值并在结果里说明。
4. `--intent` 只用于记录/提示：`generate --intent ...` 在缺少 `--prompt/--prompt-file` 时会报错并要求先 `recommend` + 由 Agent 填 prompt；脚本不会自动生成完整 prompt。

### 实测「意图 → 模板」示例

| 用户意图 | recommend 结果（实测） | 置信度 / 处理 |
|---|---|---|
| `生成一张城市生态系统/城市生命系统图谱信息图` | top1 `infographic-engine`（信息图引擎，score 274.6；top2 `scientific-scale-diagram` 77.5，margin 3.54） | `high`：直接选 top1，`--aspect 9:16`（模板默认），JSON 进阶模板填 prompt 后 `generate` |
| `App 图标` | top1 `brand-identity-package`（品牌身份包，score 98.6；top2 `ui-screenshot-system` 48.9，margin 2.01） | `high`：直接选 top1，默认画幅 `1:1` |
| `写实产品摄影` | top1 `realistic-photography`（写实摄影，score 165.9；top2 `product-commerce-visual` 79.2，margin 2.10） | `high`：直接选 top1，默认画幅 `3:2`（可 `--aspect 1:1` 覆盖） |
| `海报` | top1 `poster-layout-system` 69.2，top2 `sports-campaign-poster` 62.4，top3 `nature-science-poster` 49.3（margin 1.11） | `low`：只追问一句「活动/电影海报、运动商业海报、自然科普海报…哪种方向？」+ 用途/文字/画幅 |
| `做张图` | 无稳定命中（top score < 阈值，`low_signal=true`） | `low`：追问一句具体想做什么类型/主题/用途 |

## 流程

### 1. 选模板

```bash
# 用户意图 -> 自动推荐（Agent 用；输出置信度、命中原因、推荐子模板、默认画幅）
python3 skills/agx-gemini-image/scripts/agximg.py recommend "生成一张城市生态系统图谱信息图"

# 关键词搜索（中英文，按同样打分排序）
python3 skills/agx-gemini-image/scripts/agximg.py search "海报 字体"

# 列出全部 22 个模板（含默认画幅）
python3 skills/agx-gemini-image/scripts/agximg.py list

# 查看模板：指导、避坑、JSON 进阶模板原文、示例案例
python3 skills/agx-gemini-image/scripts/agximg.py show infographic-engine --case-limit 2 --max-chars 3000
```

### 2. 读模板原文 + 指导 + 避坑 + 同名示例案例

```bash
python3 skills/agx-gemini-image/scripts/agximg.py show <template-id> --case-limit 2 --max-chars 3000
# 可指定子模板：--subtemplate "JSON 进阶" 或 --subtemplate 2
```

### 3. 按模板填 prompt

- 优先用模板里的 **JSON 进阶模板（推荐给 Agent 调用）** 或与需求最匹配的专属子模板。
- **画幅由脚本分层处理（显式入参为主，模板默认兜底）**：
  - 默认映射表在 `skills/agx-gemini-image/aspect_defaults.json`：`template_defaults[template_id] -> 画幅代号`，未列出走 `global_default`（`1:1`）。
  - 常见默认：`infographic-engine` / `scientific-scale-diagram` / `poster-layout-system` / 概念字体/水墨/自然科普海报 / 美妆报告 / 街拍 → `9:16`；`brand-identity-package` / `sports-campaign-poster` / `product-commerce-visual` / `3d-collectible-toy` / `illustration-art-style` → `1:1`；`brand-touchpoint-board` / `architecture-space` / `character-design-sheet` / `scene-storytelling` / `concept-product-breakdown` → `16:9`；`realistic-photography` → `3:2`；`document-publishing` → `3:4`；其余见 `aspect_defaults.json`。
  - `generate --aspect` 支持代号 `1:1|9:16|16:9|3:4|4:3|3:2|2:3|auto`（也接受短语如 `vertical 9:16 portrait`）。脚本会映射为标准短语并作用于最终 prompt：
    - prompt 里**没有**画幅短语 → 自动追加 `square 1:1 aspect ratio` / `vertical 9:16 portrait aspect ratio` 等；
    - **已有且一致** → 保留原文；
    - **冲突且显式传了 `--aspect`** → 以入参为准替换旧短语并打印 warning；
    - **冲突但未传 `--aspect`** → 只打印 warning、不改写，尊重手写 prompt；
    - `--aspect auto` → prompt 已有画幅短语则沿用，否则回退模板默认/全局默认。
  - 优先级：`--aspect`（source=`cli`）> 模板默认（source=`template`）> 全局默认（source=`global`）；最终生效的 `aspect`（code/phrase/source/action/warnings）会写入 `.meta.json`。
  - 可先离线验证（不调 agx、不写文件）：
    ```bash
    python3 skills/agx-gemini-image/scripts/agximg.py generate \
      --template infographic-engine \
      --prompt-file outputs/_prompts/city-ecosystem-map.txt \
      --aspect 9:16 --dry-run
    ```
  - 仍按需求选画幅：需求明确横版/方图时直接传 `--aspect 16:9` / `--aspect 1:1`，不要靠猜或硬编码进正文。
- 负面约束：`no text, no watermark, no logo`（信息图类改为 `no cyberpunk, no gibberish text, no watermark`）。
- 把填好的最终 prompt 写入文件（如 `outputs/_prompts/<name>.txt`）。

### 4. 用 agx 执行生图

```bash
python3 skills/agx-gemini-image/scripts/agximg.py generate \
  --template infographic-engine \
  --subtemplate "JSON 进阶模板" \
  --prompt-file outputs/_prompts/city-ecosystem-map.txt \
  --aspect 9:16 \
  --name city-ecosystem-map.png \
  --model neon --effort high --transport http --feature-mode remy
```

- `--template`：模板 id（来自 `data/style-library.json`；Agent 由 `recommend` 选出）。
- `--subtemplate`：可选，`docs/templates.md` 子模板标题子串或序号（校验并记录到 meta）。
- `--aspect`：显式画幅（见上节优先级与冲突规则）。
- `--dry-run`：只打印最终 prompt 与生效 aspect，不调用 agx、不写文件。
- `--intent`：可选，记录原始意图；不会自动生成 prompt（缺 prompt 时直接报错提示先 `recommend`）。
- `--model`：`hydrogen`/`neon`/`auto`（默认 `hydrogen`）。
- `--effort`：`low`/`medium`/`high`/`max`（默认 `low`）。
- `--transport`：`http`（BG3 executeSubscription）或 `webchannel`（executeGraphqlStream）。
- `--feature-mode`：`remy`（标准沙盒，默认）/ `janus` / `vesper` / `chat`。
- 输出落在 `outputs/<name>`，并写出 `<name>.meta.json`（`template_id`、subtemplate、最终 prompt、aspect、serving_url、model、elapsed、download_method、download_ok、download_errors、image 尺寸/字节/sha256）。
- 脚本自动下载：agx 生图 → 提取 conversationId → 走 **`cdp-proxy + blob URL canvas`**（`_download_via_cdp`）写文件；若失败则把可操作的 `cdp-proxy` 失败原因写入 `download_errors` 并输出到 stderr。

### 5. 验收

- 核对 sidecar 中 `aspect`（code/phrase/source/action）、`serving_url`、`model`、`download_method`、`download_ok`、`image.width/height/bytes`、`sha256`。
- 图片尺寸/画幅是否符合预期（如城市生态图 1530×2720，9:16）；需要单独重下已有会话时用 `download` 子命令（见下节）。
- **复杂信息图/知识图必须跑 `references/qa-rubric.md`**（严格验收 rubric + 5 步人工验收动作：整图 Read → 5 张 native 切片放大 → 逐条对照 → 缺陷分级 → 任一 P0 必须改 prompt 重生成），不允许只看缩略图/2× 截图下结论。
- **图片下载**：见下方「图片下载」章节。

## 图片下载（核心难点）

### 实测结论

agx 返回的响应帧中包含 `servingUrl`（`https://lh3.googleusercontent.com/gg-dl/...`），但**直链下载全部 403**：

| 方法 | 结果 | 说明 |
|---|---|---|
| curl + Cookie | 403 | 即使带完整 Cookie 和 Referer |
| Python urllib + Cookie | 403 | 同上 |
| Playwright Chromium 导航到 URL | 403 | 带注入 Cookie + Referer |
| Playwright ctx.request.get | 403 | 同上 |
| Playwright XHR fetch | 403 | 即使 `--disable-web-security` |
| janus 沙盒 curl | 403 | Gemini 云端沙盒也返回 403 HTML |

**根因**：`gg-dl` 直链需要 Gemini 网页的内部签名请求（非标准 Cookie 鉴权），`imageBytes` 始终为 `null`。

### ✅ 推荐自动路径（已验证）：`download` 子命令

`servingUrl` 直链 403、`imageBytes` 为 null、注入 Cookie 的新浏览器会话里 `<img>` 不渲染（`naturalWidth=0`）——**但本机已登录的 Chrome（cdp-proxy :3456，连接真实 Chrome 会话）里 `<img>` 的 `src` 是 `blob:https://gemini.google.com/<uuid>` 且 `naturalWidth>0`**。脚本已把这套流程脚本化：

```bash
# 从已有会话重新导出（--conversation 接受 c_xxx 或去掉 c_ 前缀的 xxx）
python3 skills/agx-gemini-image/scripts/agximg.py download \
  --conversation c_<conversationId> \
  --name cdp-download.png \
  --out outputs/_verify

# 调试时可加 --verbose；代理地址可用 --proxy 或 CDP_PROXY_URL 覆盖（默认 http://localhost:3456）
```

`download` 内部步骤（与实测跑通的路径一致）：

1. 探测 cdp-proxy `http://localhost:3456`：`GET /health`（要求 `status=ok` 且 `connected=true`）；不可用则给出启动方式并失败退出。整个下载流程复用同一条 HTTP keep-alive 连接（遇到空闲连接被对端关闭时自动重连一次）。
   ```bash
   node ~/.agents/skills/web-access/scripts/cdp-proxy.mjs --browser chrome   # 需要本机 Chrome 已登录 Gemini 且开启远程调试
   ```
2. `POST /new` 打开 `https://gemini.google.com/app/<去掉 c_ 前缀的 conversationId>`，滚动触发懒加载；`<img>` 懒加载时 `src` 为空 / `naturalWidth=0`，此时用 `POST /clickAt?target=<tid>`（CDP 真实鼠标事件，**算用户手势**）点击 `button:has(img.image)`（包裹按钮 `button.image-button`）激活图片；`eval` 读 `img.image` 的 `src`（必须是 `blob:https://gemini.google.com/<uuid>`）与 `naturalWidth`（>0 才继续）。
3. **主路径（同 tab 直取 blob）**：`blob:` URL 与会话页同源，脚本直接在当前会话 tab 内执行异步 `fetch(blobUrl)` + `FileReader.readAsDataURL` 返回原始 data URL 字符串（不经 `JSON.stringify`、不开第二个 tab、不分配 `<canvas>` RGBA 缓冲也不做 PNG 二次编码），Python 侧单次 `json.loads` 解析后直接 `base64.b64decode` 落盘（`download_method: "cdp-proxy-blob-fetch"`，`canvas_width`/`canvas_height` 为 `null`）。
4. **自动 `<canvas>` 回退链**：若直接 `fetch(blobUrl)` 抛错、cdp-proxy 未等待 Promise（返回非字符串）、base64 损坏或格式不是 PNG/JPEG，则记录 warning 并自动在当前会话 tab 对已加载的 `img.image` 执行同页 `<canvas>` 提取（不经 `JSON.stringify`）；若同页 canvas 也失败，再自动回退至旧版新 tab `POST /new` + canvas 提取（`download_method: "cdp-proxy-blob-canvas"`，填充 `canvas_width`/`canvas_height`）。
5. 校验 PNG/JPEG 魔数、文件字节数、宽高（解析 PNG IHDR/JPEG SOF 头，兜底 `sips`）、`sha256`；写 `.meta.json`（`conversation_id`、`conversation_url`、`download_method`、`blob_url`、`width/height`、`canvas_width/canvas_height`、`bytes`、`sha256`、`elapsed_seconds`、`click_log`、`warnings`）。最后仅关闭脚本自己创建的 tab（主路径仅 1 个会话 tab，兜底路径额外关闭 blob tab；不关闭用户已有标签）并关闭 HTTP keep-alive 连接。

**关键踩坑（保留）**：

1. **conversationId 去 `c_` 前缀**：agx 响应里的 conversationId 形如 `c_888c8dd054fe3d80`，拼 URL 必须是 `https://gemini.google.com/app/888c8dd054fe3d80`；带前缀会跳回首页。
2. **懒加载 `src` 为空**：会话页初始 `<img class="image animate">` 的 `src` 常是空字符串、`naturalWidth=0`，CSS 选择器 `img[src*='googleusercontent.com/gg/']` 匹配不到；先滚动，再用 `clickAt` 点按钮（`button:has(img.image)` / `button.image-button`）。
3. **`clickAt` 算手势**：CDP `Input.dispatchMouseEvent` 的真实鼠标点击能激活图片/触发 Lightbox；普通 JS `el.click()` 不算用户手势。
4. **blob URL 会话级**：`blob:https://gemini.google.com/<uuid>` 只在原会话页存活期间有效，**必须在会话页内立刻 `fetch(blobUrl)`（或在回退时立刻 canvas 提取）**；不能跨会话复用。若提取失败/`base64` 解码失败/魔数不对，脚本会明确提示重新运行 `download`（重新打开会话页拿新 blob URL），不要拿旧 blob 链接重试。
5. **`servingUrl` 直链 403 且注入 Cookie 的新会话不渲染**：`lh3.googleusercontent.com/gg-dl/...` 没有页面内部签名请求就 403；注入 agx Cookie 的 headless 浏览器会话里 `<img>` 常 `naturalWidth=0`。只有用户真实 Chrome 登录态渲染得了 → 所以必须走 cdp-proxy。
6. **cdp-proxy 的 `/eval`、`/clickAt` POST body 是原始 JS/CSS 选择器文本，不要 URL-encode**：`curl --data-urlencode` 会把空格变 `+`、括号变 `%28`，导致 JS 解析错误（如 `typeof+document.body` 返回 `number`、`1+1` 报 `Uncaught`）；Python 侧直接发送原始 UTF-8 body。
7. **手动/截图兜底**（仅当自动路径不可用时）：在真实 Chrome 里右键图片 → Download image；或 Playwright 对已加载 `<img>`（`complete && naturalWidth>0`）截图（非原始文件，且未渲染完成时截出来是空白占位图）。

### 失败兜底

- 如果 `serving_url` 为空：检查 agx 是否登录（`agx status`），检查模型是否支持生图（`hydrogen`/`neon` 支持，`auto` 可能路由到纯文本模型）。
- 如果 429 配额错误：**不要死循环重试**；等待后重试一次，或换模型（`--model neon`），离线验证优先用 `--dry-run`。
- 如果 1061 权限错误：运行 `agx sync` 刷新登录态。
- 如果 `download` 报 cdp-proxy 不可用：按提示启动 `cdp-proxy.mjs --browser chrome`；若报已启动但未连接浏览器，确认 Chrome 远程调试开关已开启（Chrome 地址栏 `chrome://inspect/#remote-debugging`）。
- 如果下载校验失败：先看 `.meta.json`/stderr 的 `click_log`/`last_state`，再重跑 `download`；若会话里确实没有图片，检查 conversation_id 是否属于含图的会话。

## 注意事项

- agx 的 `stream_gemini_turn` 是核心引擎，`agx chat --raw` 是 CLI 入口但需要登录态同步（`--auto-sync`）。
- `agx_task_start` / `agx_task_status`（MCP 工具）也可用，但 janus 模式需要用户批准网络访问。
- `imageBytes` 在响应帧中始终为 `null`，不要尝试从中提取图片数据。
- `referenceId` 是 protobuf 编码的引用 ID，不是 base64 图片数据。
- Cookie 文件 `~/.config/agx/cookie.txt` 是 pair-string 格式（`name=value; name=value`），仅供 agx 生图调用读取；不要打印/写入任何 Cookie 内容或文件。
- cdp-proxy 使用本机 Chrome 现有登录会话；脚本只关闭自己创建的 tab，不干扰用户已有标签，不读取/打印 Cookie。
- 不引入外部 Python 依赖（标准库即可；`sips`/PIL 仅作尺寸解析兜底）。

## 信息图模板（infographic-engine）实战经验

### prompt 写法要点（城市生态图实测）

- 用 JSON 进阶模板结构：`type/topic/audience/aspect_ratio/structure{modules[]}/scene/style/bottom/constraints/rendering`。
- **画幅**：可写 `"aspect_ratio": "vertical 9:16 portrait"` 并在文末再重复一次 `vertical 9:16 portrait aspect ratio`；也可不手写而交给 `--aspect 9:16` 由脚本自动追加/校验/替换（两者一致时保留原文）。
- 每个模块给 `no/title/icon/text` 四字段，`title` 用 `中文 / English` 双语，`text` 用 `中文 English` 逐条列出——模型更容易把双语标签画进图里。
- 场景拆 `above_ground` / `below_ground` / `flows` 三个键；`below_ground` 里写深度刻度（`0m -10m -30m -50m -100m -200m -300m`），模型才会画地下剖面。
- `bottom` 拆 `system_flow_overview` / `key_indicators` / `timeline` 三块，时间轴写明 6 个时段 + 中英标签。
- `style` 写 `aesthetic/colors/background` 三键；`constraints` 写 `No cyberpunk, no gibberish text, no watermark`。
- 文末加一段自然语言总结句（`Generate the vertical 9:16 portrait infographic described above: ...`），模型对自然语言指令的遵循度高于裸 JSON。

### 学科知识图谱/学习海报实测（高一上数学 · 教材必修第一册）

- 入口：`recommend "高一上数学知识点全貌图 知识图谱 信息图 面向新高一学生 教材必修第一册"` → `infographic-engine`（top1 高置信）；`--subtemplate "JSON 进阶模板"`；`--aspect 9:16`。
- 版式：JSON 里自定义 `structure.layout` / `card_design` 比默认模板更可控——实测「标题栏 + 6 步知识主线 + 2×2 卡片 + 1 张通栏卡 + 1 张细长通栏卡 + 时间轴」在 1530×2720 上一次成型；每张卡片给 `no/title/chapter_tag/text/formula_box/pitfall` 六字段，正文纯中文、只有标题保留英文副标题，中文正确率明显高于全双语。
- **公式符号避坑（4 版实测，v1→v4）**：
  - **绝不把 `±`/`∓` 留给模型合并书写**：`cos(α±β)=cosαcosβ∓sinαsinβ` 里的 `∓` 会稳定被画成汉字「干」（v2 直接错；v3 即使 prompt 分开写两条，模型仍自行合并回 `±/∓` 并出错）。正解：把和差公式 4 条全部展开写死 `sin(α+β)=…+…`、`sin(α−β)=…−…`、`cos(α+β)=…−…`、`cos(α−β)=…+…`，并在 `language_rule` + `constraints` 里双重写明「NEVER use ∓ / never combine the two cosine formulas」，v4 才 4 条全对。
  - `∪` 在「易错」短句里容易被排成英文字母 `U`（`单调区间不能写 U`）：改用纯文字「单调区间之间用「，」或「和」隔开，不能写并集符号」，v3/v4 生效；`A∩B`、`A∪B` 公式框里的 `∩/∪` 一般能正常渲染。
  - 补集：写 `∁U A` 会被排成 `C_U A`（v1），改成中文「补集（U 中不属于 A 的元素）」仍会被模型自行改回 `C_U A`（v3）；v4 在 constraints 明确「write 补集 only as the Chinese phrase … never as C_U A」后才保留中文写法。真子集 `⫋` 会被排成 `⊊/⊆`，可不写符号只写「真子集」。
  - 分数指数幂：`a^(m/n)=ⁿ√(a^m)` 的 `m/n` 会被排成 `a^m/n`（v1–v3）；改成中文「ⁿ√(a^m)=a 的 m/n 次幂（a>0）」并在 constraints 禁止 `a^m/n`，v4 生效。
  - 下标/上标用 `log_a`、`x^2`、`²`、`₁` 混排实测可读；分式写成 `(a+b)/2`、`(-b±√Δ)/(2a)` 比堆叠分数更稳；`sin/cos` 公式里 `±` 单用（如 `x=(−b±√Δ)/(2a)`、`sin(α+β)` 展开式）不受影响。
- **重试策略（4 版记录）**：v1 版式大字清晰、公式全对，仅副标题数字、∪→U、C_U A、a^m/n 四处小瑕疵；v2（改副标题+主线标题）版式变小 + `∓`→「干」+ 漏 `tanφ=b/a`，弃；v3（仅改副标题/∪/补集/指数措辞）版式干净、∪ 与副标题修好，但模型自行把 cos 两条合并回 `±/∓` 再出「干」，弃；v4（constraints 加 5 条强制符号规则 + cos 四条全展开）**四处瑕疵全部修好、公式全对、版式仍清晰 → 采用 v4**。结论：**每轮重试都要先备份上一版 png/meta/prompt 到 `_raw/`，并逐区放大核对公式**；对模型容易“自行归一化”的符号（∓、∪、∁、分数指数）必须用显式禁止条款，光改正文措辞不够。
- `--model hydrogen --effort low --transport http --feature-mode remy --timeout 900` 实测稳定（4 次 35–45s）；4 次生成全部走 `cdp-proxy-blob-canvas` 一次下载成功，无 429。

### 常见问题与修正

| 问题 | 原因 | 修正 |
|---|---|---|
| 输出横图而非竖图 | 画幅没写或只写了 JSON 字段 | 传 `--aspect 9:16` 让脚本追加/校验 `vertical 9:16 portrait aspect ratio`，或在 prompt 标准短语 + 文末自然语言双重强调 |
| 地下剖面缺失 | 只写了 above ground | `scene.below_ground` 单独列出隧道/管廊/含水层/基岩 + 深度刻度 |
| 面板编号错乱 | 模块没给 `no` 字段 | 每个 module 加 `"no": 1..12`，文末写明 12 numbered panels |
| 中文乱码/英文拼错 | 双语标签太长 | title 用 `中文 / English`，text 逐条短标签；文末强调 `clean and legible` |
| 密度过高挤成一团 | 模块太多没留白 | `constraints` 写 `strict structural layout, high information density but tidy` |

## 严格验收 checklist（信息图 / 学科知识图）

> 配套 `references/qa-rubric.md`（A 内容准确性 / B 符号与文字渲染 / C 版式与信息架构 / D 视觉审美 / E 教学适配 / F 流程合规，每项给出 P0/P1/P2 判定标准与验收动作）。**交付前必跑 rubric + 5 步人工验收动作**；出现任一 P0 不得带病交付。
> 判定口径：**P0 = 阻断（必须返工）**；**P1 = 重要（发布/打印前应清）**；**P2 = 打磨（backlog，重生成时顺手修）**。自检通过 ≠ 严格验收通过——独立审稿实测能在「自检全绿」的成品上再揪出 4 项 P0（符号、缺括号、章属、漏式）。

### P0 内容与符号（建模 / prompt 阶段就要避开）

- **逐条核对公式符号**：把图/outline 里每个公式抄成「公式核对表」，逐条对照教材/课标/outline 核对**符号、系数、正负号、括号配对、上下标、根指数、等号成立条件**；prompt 写完后先做一次 **outline → prompt 逐项 diff**（公式/符号/条件/章属/时间轴），防 prompt 阶段丢项。
- **已知 Gemini 图像渲染坑（4 版实测 + 独立审稿复核）**：
  - **`∪` 易被排成拉丁 `U`**（`A∪B`→`AUB`、`并集 ∪`→`并集 U`；易错条写「不能写 U」反而放大模仿，旧自检还曾误判为「公式框正常」）。正解：文字表述「不能用并集符号连接」或避免孤立 ∪；constraints 写 `write ∪ as cup-shaped union symbol, never Latin U; A∪B, not AUB`；验收时把 `∪` 与同页真字母 `U` 并排 4× 比对。
  - **`∓` 易被画成汉字「干」**，且模型会把分开写的 cos 和差公式自行合并回 `±/∓` 再出错。正解：sin/cos/tan 四条和差**全部展开写死**（`sin(α+β)=…+…`、`sin(α−β)=…−…`、`cos(α+β)=…−…`、`cos(α−β)=…+…`，tan 同理），并在 `language_rule` + `constraints` 双重写明 `NEVER use ∓ / never combine the two cosine formulas`。
  - **`∁` 易变 `C`**（`∁_U A`→`C_U A`；只改中文「补集（U 中不属于 A 的元素）」模型仍会自行改回 `C_U A`）。正解：constraints 明确 `write 补集 only as the Chinese phrase … never as C_U A`；需保留记号时用后处理/LaTeX 叠字。
  - **上下标 / 分式 `a^{m/n}` 易塌陷成 `a^m/n`**（只 m 上标；`a^(−r)=1/a^r` 还曾漏右括号变 `a^(−r=1/a^r`）。正解：改用更稳写法（如「ⁿ√(a^m)=a 的 m/n 次幂（a>0）」）或在 prompt 注明 `clean superscript fractions`、`both parentheses must be visible`；`log_a`、`x₁ x₂`、`a^r` 等逐式 4×/8× 看是否抬升/下沉/有括号。
  - **公式框里不要用竖线 `|` 分隔两条式子**：集合语境像条件分隔符。分两行或改用「；」；描述法花括号内保留单竖线。
  - **α 与拉丁 a 同形**：`sinα` 读成 `sina`、`|α|` 像 `|a|`；prompt 写 `use italic Greek α (U+03B1), visually distinct from Latin a`。
- **所有公式写全条件**：`a>0`、`a≠1`、`a≠0`、`Δ≥0`、`A>0, ω>0`、初相 `φ`、`T≠0`、`α≠π/2+kπ (k∈Z)`、奇偶性「定义域关于原点对称」、换底 `a,c>0 且≠1, b>0`、基本不等式 `a,b>0` 等；不能只靠易错条兜底。
- **核对教材版本/口径**：先联网核实目标地区教材版本分布与册次/章节归属（如江苏 11 市苏教版 + 2 市人教A版；苏教 8 章 vs 人教A 5 章；幂函数归属苏教 6.1/人教A 3.3；周期性苏教 7.3.1/人教A 5.4；三角恒等变换人教A 必修一 5.5 vs 苏教必修二第 10 章），每张卡章标签两版都要对；时间轴按主流版本/双轨写，并注明「以本校进度为准」。
- **副标题数字口径要和图中卡片数/章数一致**：封面/副标题/脚注出现的一切数字（卡片数、章数、地区数、步骤数）逐个与图内元素对账。

### P1 版式与审美（prompt 里前置约束）

- **中英体例统一**：不要一半英文小标题一半中文；面向学生统一中文小标题，若保留英文副标题则全图统一 `中文 / English` 格式。
- **色彩纪律**：不要 6 色彩虹，采用「主色 + 低饱和模块辅助色」；公式框 / 易错条语义色全图统一（公式=模块浅色 + 「公式」标签、易错=独立琥珀色整行条）；标签文案统一。
- **密度平衡**：避免一张卡过密一张偏空；可拆栏 / 增减要点 / 重新分栏，同排卡片高度差控制在 ~20% 内。
- **bullet 悬挂缩进**：换行续行对齐正文首列，不是对齐 `•` 下方；prompt 增加 `wrapped bullet lines align with the first-line text after the label (hanging indent), not with the bullet dot`。
- **排版度量**：行高 1.55–1.6；正文字号 ≥30px @1530 宽（脚注也尽量保证可读/可打印）；卡片边距/栏距/间距成一套刻度（如边距 70px、栏距 24–28px，区块间距 24–28px 别底部突然放大）；关键词加粗或用主题色。
- **字体 prompt**：`clean professional Chinese sans-serif (Noto Sans SC / Source Han Sans style), uniform stroke weight, consistent letter spacing, no condensed/distorted glyphs, no AI-garbled characters`；不混用字体，同层级字号差 ≤4px。

### P2 与多版本择优

- 多版本择优时先列**对比表**（各版本可见缺陷、修复项、回归项、版式变化），**内容正确性优先于版式小改进**——别为了版式微调换掉公式全对的版本；「取长补短」= 以最佳版为底只移植已验证的修正点。
- P2 打磨项（标点/空格/简称统一、α 字形、上标字号、竖线一符两用、图标/徽图细节、来源小字）入 backlog，不单独为此返工。

### 5 步人工验收动作（生成后必做；细则见 `references/qa-rubric.md` §7）

1. **整图 Read**：先记录 SHA-256 并复制快照到 `outputs/_verify/review_source_snapshot.png`（防并行覆盖）；通读标题/副标题/徽章/主线/卡片/底部脚注，列「待放大核对清单」。
2. **5 张 native 切片**：用 `sips -c H W --cropOffset Y X`（或 `ffmpeg crop`）从快照裁 5 张原生分辨率分区到 `outputs/_verify/`（顶部标题+主线 / 卡 1–2 / 卡 3–4 / 卡 5–6 / 底部时间轴+脚注），再对公式框/符号行做 2×–8× 放大（`nearest`/`lanczos`）逐张 Read；**不信缩略图/2× 印象，只信 4× 放大图**。
3. **逐条对照 rubric**：填「公式核对表」「符号核对表」「版本/口径核对表」（模板见 `references/qa-rubric.md` §7、附录 A），内容以教材/课标为准，不以 prompt 为准。
4. **缺陷分级**：每条写全「编号｜P0/P1/P2｜位置｜实际所见原文｜为什么错/正确改法」；统计数量并列 Top 10 必改项。
5. **决策**：**任一 P0 必须改 prompt 重生成**（内容/章属/缺项先改 outline/prompt 源头；渲染类在 constraints 写死禁止条款 + 展开写法）；**最多 2 次重试并保留最佳版**，每轮重试前把上一版 png/meta/prompt 备份到 `_raw/`，生成后从 Step 1 重跑；两轮仍错的 1–2 个字形可矢量/LaTeX 后处理但须全量复验；0 P0 + ≥1 P1 为条件通过（发布/打印前清 P1）；仅 P2 为通过。

## 文件

- `scripts/agximg.py`：模板解析与意图路由（`list` / `recommend` / `search` / `show`）、agx 执行与画幅分层（`generate`，含 `--aspect`、`--dry-run`、`--intent`）、cdp-proxy blob-canvas 下载（`download`）。
- `aspect_defaults.json`：模板 id → 默认画幅映射、标准画幅短语、全局默认 `1:1`。
- `references/qa-rubric.md`：信息图/学科知识图严格验收 rubric（A 内容准确性 / B 符号与文字渲染 / C 版式与信息架构 / D 视觉审美 / E 教学适配 / F 流程合规，P0/P1/P2 判定标准、5 步人工验收动作、AI 符号渲染黑名单与 constraints 模板）。
- `data/`（仓库根）：模板数据（`data/style-library.json`、`data/cases.json`），原样整合自 awesome-gpt-image-2（见根 ATTRIBUTION.md）。
- `outputs/`：默认输出目录（含 `_prompts/`、`_verify/` 与 `.meta.json` sidecar）。
