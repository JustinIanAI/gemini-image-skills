# Gemini Image Skills

> **一个模板驱动的 Gemini 生图工作套件：把「一句话意图」变成「专业级提示词」，再交给 Gemini 出图。**
> 内置 22 个工业级提示词模板、546 个真实案例 prompt、意图自动路由、画幅分层控制，以及两套生图引擎（网页版 MCP / 本机 CLI）。

<p align="center">
  <img src="https://img.shields.io/badge/Templates-22-blue?style=flat-square" alt="22 templates">
  <img src="https://img.shields.io/badge/Cases-546-8b5cf6?style=flat-square" alt="546 cases">
  <img src="https://img.shields.io/github/languages/top/python?style=flat-square" alt="language: Python">
  <img src="https://img.shields.io/badge/Python-3.9%2B-success?style=flat-square" alt="Python 3.9+">
  <img src="https://img.shields.io/badge/Dependencies-0-py3-green?style=flat-square" alt="zero Python deps">
  <img src="https://img.shields.io/badge/Repo-AGPL%20style%20MIT-orange?style=flat-square" alt="license">
</p>

---

## 它是干什么的

大多数人让 AI 生图时，prompt 是随手写的几行话——画幅不对、信息密度失控、文字乱码、风格漂移。
这套套件的做法是：**模板先行**。

1. 你用自然语言说意图（「生成一张城市生态系统信息图」「做一张 App 图标」）
2. **意图路由**自动给 22 个模板打分，选出最匹配的那个（含置信度判定）
3. 读模板的**指导 / 避坑 / JSON 进阶模板 / 真实案例 prompt**
4. 按模板结构填好完整 prompt，画幅自动分层注入
5. 交给 Gemini 出图，自动下载、自动校验（尺寸/格式/sha256）

**不是「提示词合集」，是一套可重复、可验收的生图 SOP。**

---

## 特性

### 1. 意图路由（Intent Routing）

自然语言 → 模板打分，零依赖纯标准库实现：

```bash
python3 skills/agx-gemini-image/scripts/agximg.py recommend "生成一张城市生态系统图谱信息图"
```

输出 top 候选、推荐子模板、默认画幅、置信度：

```
意图: 生成一张城市生态系统图谱信息图
置信度: high  (top1_leads=True, cross_category_ambiguity=False, low_signal=False, top1=274.6, top2=77.5, margin=3.54)
1. infographic-engine — 信息图引擎  score=274.6  [Charts & Infographics]
   推荐子模板: JSON 进阶模板 (index=2)
   默认画幅: 9:16 — vertical 9:16 portrait aspect ratio (source=template)
   命中原因: 标题[信息图/图谱]; 标签[infographic]; 分类[图表]
ask_user: False
```

打分逻辑：对模板的 title / description / tags / useWhen / guidance / categories / styles / scenes / ID，
以及 546 个案例标题与 prompt 做中英文 token（英文词 + 中文 2/3-gram）加权匹配并乘 IDF。
**高置信时直接执行，低置信时只追问一句**——不会把「模板 id」甩给用户自己挑。

### 2. 分层画幅控制（Layered Aspect Ratio）

画幅由脚本分层处理，**显式入参为主，模板默认兜底**：

```
优先级: --aspect（cli） > template_defaults[模板]（aspect_defaults.json） > global_default（1:1）
```

- 22 个模板自带默认画幅（信息图 9:16、品牌包 1:1、建筑 16:9、写实摄影 3:2、文档 3:4…）
- prompt 里**没有**画幅短语 → 自动追加 `vertical 9:16 portrait aspect ratio` 等
- prompt 里**已有且一致** → 保留原文
- **冲突且显式传了 `--aspect`** → 以入参为准替换并打印 warning
- **冲突但没传 `--aspect`** → 只 warning、不改写，尊重手写 prompt
- 支持代号 `1:1 | 9:16 | 16:9 | 3:4 | 4:3 | 3:2 | 2:3 | auto`，也接受短语 `vertical 9:16 portrait`

最终生效的画幅（code / phrase / source / action / warnings）会写进 `.meta.json`，可审计。

### 3. 两套生图引擎

| | `agx-gemini-image` | `imagine-agy` |
|---|---|---|
| 引擎 | agx（Gemini 网页版 MCP） | agy（Antigravity CLI） |
| 图片落盘 | 不直接落盘，走 cdp-proxy + blob/canvas 自动下载 | 直接落盘到绝对路径 |
| 适用 | 需要走 Gemini 网页 Agent 路径（含配额/模型切换） | 需要本地快速出图 |
| 额外能力 | `recommend` 意图路由、`--aspect` 分层画幅、`--dry-run` 离线验证 | 同样模板库，更简的调用面 |

两套 skill 共用同一份模板数据（`data/`），输出结构一致，`.meta.json` sidecar 记录
模板 id、子模板、最终 prompt、生效画幅、模型、耗时、下载方式、图片尺寸/字节/sha256。

### 4. 严格验收 Rubric（信息图 / 学科知识图）

生成 ≠ 交付。`references/qa-rubric.md` 提供 A 内容准确性 / B 符号与文字渲染 /
C 版式与信息架构 / D 视觉审美 / E 教学适配 / F 流程合规 六维验收，
P0/P1/P2 三级判定 + 5 步人工验收动作（整图 Read → 5 张 native 切片放大 → 逐条对照 → 缺陷分级 → 决策）。
**任一 P0 必须改 prompt 重生成，不允许带病交付。**

> 实测沉淀的 Gemini 图像渲染坑（v1→v4 四版迭代验证）：
> `∪` 易被排成拉丁 `U`、`∓` 易被画成汉字「干」、`∁_U A` 易变 `C_U A`、分数指数上标易塌陷。
> 正解不是删记号，而是 prompt 写死禁止条款 + 展开写法——详见 `skills/agx-gemini-image/SKILL.md`。

### 5. 零依赖、纯本地

- Python 3.9+ 标准库即可运行（无第三方 pip 依赖）
- 不联网跑模板路由（`recommend` / `search` / `show` 全离线）
- 模板数据内置在仓库里（`data/`），**不依赖任何外部仓库**
- 图片生成需要本机已登录的 Gemini（agx / agy 二进制），其余全部本地完成

---

## 快速开始

### 面向 Agent（Claude Code / 其他 Agent 宿主）

把本仓库放入你的 skills 目录，Agent 会自动识别 `skills/*/SKILL.md`：

```bash
git clone https://github.com/JustinIanAI/gemini-image-skills.git
cd gemini-image-skills
```

然后直接对 Agent 说意图即可，例如：

> 生成一张高一上数学知识点全貌图，面向新高一学生，教材必修第一册

Agent 会自动：调 `recommend` 选模板 → 读模板原文 → 按 JSON 进阶模板填 prompt →
`--aspect 9:16` → `generate` → 跑 rubric 验收。

**给 Agent 的三条铁律**（来自 SKILL.md）：
1. 模板由 Agent 选，**不要让用户自己挑模板 id**
2. 高置信直接执行；低置信**只追问一句**，给 2–3 个业务方向描述（不报模板 id）
3. 复杂信息图必须跑 `references/qa-rubric.md`，不许只看缩略图下结论

### 面向人（手动 CLI）

```bash
# 1. 看全部 22 个模板
python3 skills/agx-gemini-image/scripts/agximg.py list

# 2. 关键词搜索
python3 skills/agx-gemini-image/scripts/agximg.py search "海报 字体"

# 3. 查看某个模板的指导 / 避坑 / JSON 进阶模板 / 案例 prompt
python3 skills/agx-gemini-image/scripts/agximg.py show infographic-engine --case-limit 2

# 4. 填好 prompt 文件后生成（离线验证可用 --dry-run）
python3 skills/agx-gemini-image/scripts/agximg.py generate \
  --template infographic-engine \
  --subtemplate "JSON 进阶模板" \
  --prompt-file outputs/_prompts/my-map.txt \
  --aspect 9:16 \
  --name my-map.png
```

输出写在 `outputs/<name>` + `<name>.meta.json`（模板、prompt、生效画幅、模型、下载方式、sha256）。

### 环境要求

| 组件 | 用途 | 必需性 |
|---|---|---|
| Python 3.9+ | 模板路由 / 画幅控制 / 下载校验 | 必需 |
| `agx`（Gemini 网页版 MCP） | `agx-gemini-image` 引擎 | 用该引擎时必需 |
| `agy`（Antigravity CLI） | `imagine-agy` 引擎 | 用该引擎时必需 |
| 本机 Chrome（已登录 Gemini） | cdp-proxy 自动下载 | 用 agx 引擎时必需 |

> 模板路由、画幅解析、prompt 组装、`--dry-run` 全部离线可用，不需要任何登录态。

---

## 仓库结构

```
gemini-image-skills/
├── README.md                        # 本文件
├── ATTRIBUTION.md                   # 模板数据来源与致谢
├── LICENSE                          # MIT
├── data/                            # 内置模板数据（不再引用外部仓库）
│   ├── style-library.json           #   22 个模板元数据（指导/避坑/标签/默认案例）
│   ├── cases.json                   #   546 个真实案例 prompt
│   └── templates.md → docs/templates.md   # 模板原文（常规模板 / JSON 进阶模板 / 专属子模板）
├── docs/templates.md
├── skills/
│   ├── agx-gemini-image/
│   │   ├── SKILL.md                 # Agent 工作流文档
│   │   ├── scripts/agximg.py        # list / recommend / search / show / generate / download
│   │   ├── aspect_defaults.json     # 模板 → 默认画幅映射
│   │   └── references/qa-rubric.md  # 信息图严格验收 rubric
│   └── imagine-agy/
│       ├── SKILL.md
│       └── scripts/gptimg.py        # list / search / show / generate
├── outputs/                         # 生成产物（_prompts/ 放填好的 prompt）
└── .claude-plugin/marketplace.json   # 可选：作为 Claude Code 插件市场安装
```

---

## 常见问题

**Q: 模板数据从哪来？**
A: 内置在 `data/`，原样整合自 [awesome-gpt-image-2](https://github.com/freestylefly/awesome-gpt-image-2)
（MIT 协议，作者 freestylefly）。为避免运行时依赖外部仓库，已 vendor 进本仓库，
来源与致谢见 `ATTRIBUTION.md`。

**Q: 为什么 agx 引擎不直接下载图片？**
A: agx 返回的 servingUrl 直链一律 403（需要 Gemini 网页内部签名请求），
`imageBytes` 恒为 null。已验证的路径是：本机已登录 Chrome 会话里 `<img>` 的
`src` 是会话级 `blob:` URL → 新 tab canvas `toDataURL` → Python 落盘。
详见 `skills/agx-gemini-image/SKILL.md` 的「图片下载」章节。

**Q: 想换模板数据？**
A: `--repo <path>` 或环境变量 `AWESOME_GPT_IMAGE2_DIR` 指向任意含
`data/style-library.json` + `data/cases.json` + `docs/templates.md` 的目录即可。

---

## 致谢

- [awesome-gpt-image-2](https://github.com/freestylefly/awesome-gpt-image-2) —
  22 个工业级提示词模板与 546 个逆向工程案例的原始出处（MIT）。
- [Gemini](https://gemini.google.com) — 图像生成引擎。
- 所有在 v1→v4 迭代中被「严格验收 rubric」逼出来的渲染坑知识。

## License

MIT — 见 [LICENSE](LICENSE)。模板数据部分遵循其原始 MIT 协议（见 ATTRIBUTION.md）。
