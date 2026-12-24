---
name: imagine-agy
description: 用内置模板库（22 个提示词模板）组织生图 prompt，并调用本地 imagine-agy（Antigravity CLI `agy` 的 generate_image）生成与保存图片。用户要生成海报、信息图、UI、商品图、品牌视觉、建筑、写实摄影、插画、角色、场景叙事、古风、文档出版物等图片，或要求「按模板出图」时使用。
---

# imagine-agy

唯一的 prompt 模板来源：仓库内置 `data/`（`data/style-library.json` 22 个模板、`data/cases.json` 546 个案例 prompt、`docs/templates.md` 模板原文；原样整合自 awesome-gpt-image-2，见根目录 ATTRIBUTION.md）。
唯一的执行引擎：本地 `imagine-agy`（Antigravity CLI `agy` 的 `generate_image` 工具，直接落盘到绝对路径，无需额外下载）。

## 流程

所有命令均在仓库根目录下运行，脚本为 `skills/imagine-agy/scripts/gptimg.py`。

### 1. 选模板（禁止自创模板）

```bash
python3 skills/imagine-agy/scripts/gptimg.py list            # 22 个模板：id / 中文名 / 分类 / anchor / 示例案例
python3 skills/imagine-agy/scripts/gptimg.py search "海报 字体"  # 按关键词匹配模板与案例
```

### 2. 读模板原文 + 指导 + 避坑 + 同名示例案例

```bash
python3 skills/imagine-agy/scripts/gptimg.py show poster-layout-system --case-limit 2
```

输出包含：`useWhen`、`guidance`、`pitfalls`、`docs/templates.md#<anchor>` 下的全部子模板（常规模板 / JSON 进阶模板 / 专属模板），以及 `exampleCases` 的真实 prompt。

### 3. 按模板填 prompt

- 优先用模板里的 **JSON 进阶模板（推荐给 Agent 调用）** 或与需求最匹配的专属子模板；保留其结构、字段名、句式与关键用词，只替换方括号占位或示例值。
- 指导与避坑必须落实；示例案例只用于学习密度/写法，不要整段照抄无关题材。
- 必须追加：
  - 画幅：带数字的字样，如 `square 1:1 aspect ratio`、`vertical 9:16 portrait aspect ratio`、`16:9 widescreen aspect ratio`（agy 默认 1:1 / 1024×1024）。
  - 负面约束：如 `no text, no watermark, no logo` 或模板自带的负面行。
- 把填好的最终 prompt 写入文件（如 `outputs/_prompts/<name>.txt`），避免 shell 引号转义问题。

### 4. 用 imagine-agy 执行生图

```bash
python3 skills/imagine-agy/scripts/gptimg.py generate \
  --template realistic-photography \
  --subtemplate "JSON 进阶模板" \
  --name apple-photo.jpg \
  --prompt-file outputs/_prompts/apple-photo.txt
```

- `--template` 必须是 `data/style-library.json` 中的 22 个 id 之一，否则脚本拒绝执行。
- `--subtemplate` 会校验该标题确实位于模板 anchor 对应的 `docs/templates.md` 小节中（可选，推荐填写）。
- 默认模型 `Gemini 4 Hydrogen (Low)`，可用 `--model` 换成 agy 识别的其他模型（如 `Gemini 4 Carbon (High)`）。
- 输出落在 `outputs/<name>.jpg`（脚本保证绝对路径），并写出 `<name>.jpg.meta.json`（模板 id、子模板、prompt、尺寸、格式、字节数、sha256、elapsed、agy 输出尾部）。
- 脚本已内置 imagine-agy 的安全与执行约束：`--name` 仅接受安全文件名并限制落盘在 `--out` 目录内、prompt 以 JSON 数据块隔离传入、仅要求 `agy` 调用 `generate_image`（不执行任何 shell 命令）、`--add-dir <输出目录>`、绝对路径、`--print-timeout`；`--mode` 默认 `auto`（可按需传 `accept-edits` 或 `plan` 以收紧权限，无需 `--dangerously-skip-permissions`）。

### 5. 验收

- 读图看内容是否正确、文字/字体是否可读（若模板要求文字）、画幅是否符合。
- 核对 sidecar 中 `image.width/height`、`format`（agy 始终输出 JPEG 字节流，无论扩展名）、`ok: true`。
- 不合格：修改 prompt（不改结构）重试，最多 2–3 次；仍失败则报告失败原因与已有输出。

## 注意事项

- `docs/templates.md` 上游在 `tpl-poster` 的「签名练习拆解图模板」处少写了一个闭合围栏；脚本已做隐式闭合恢复（`fence_closed: false` 仅提示原文如此），不影响提取。
- `data/style-library.json` 的 `useWhen` 是字符串，`guidance` / `pitfalls` 是数组；脚本均兼容。
- 若 `agy` 被权限/分类器拦截或超时：确认宿主 settings 允许 `Bash(agy:*)`，并检查 agy 版本与模型名；不要改用 CDP/浏览器方式生成。
- 批量生图：每个模板/图片单独一次 `generate` 调用，便于单独验收与重试。

## 文件

- `scripts/gptimg.py`：模板解析（list / search / show）+ imagine-agy 执行与校验（generate）。
- `data/`（仓库根）：模板数据（`data/style-library.json`、`data/cases.json`），原样整合自 awesome-gpt-image-2（见根 ATTRIBUTION.md）。
- `outputs/`：默认输出目录（含 `_prompts/` 与 `.meta.json` sidecar）。
