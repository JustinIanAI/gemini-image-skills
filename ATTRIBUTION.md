# Attribution & Provenance

## 模板数据来源

本仓库 `data/style-library.json`、`data/cases.json`、`docs/templates.md`
（原 `data/` + `docs/templates.md`）原样整合自：

- **项目**: [awesome-gpt-image-2](https://github.com/freestylefly/awesome-gpt-image-2)
- **作者**: freestylefly
- **协议**: MIT License（见仓库根 `LICENSE`）
- **内容**: 22 个工业级提示词模板（Infographic Engine、Poster Layout System、
  Brand Identity Package、Realistic Photography 等）、546 个真实案例 prompt、
  每模板的指导（guidance）与避坑（pitfalls）

为避免运行时依赖外部仓库（clone 断链、上游改版导致脚本失效），
已将模板数据 vendor 进本仓库。脚本通过 `--repo` 或环境变量
`AWESOME_GPT_IMAGE2_DIR` 仍可指向外部目录。

## 致谢

- **freestylefly / awesome-gpt-image-2**: 模板体系与案例库的原始创作者。
  本仓库的意图路由、画幅分层、验收 rubric 等工程化能力均建立在其模板数据之上。
- **Gemini (Google)**: 图像生成引擎。
- 本仓库的「严格验收 rubric」与 Gemini 符号渲染坑清单（∪→U、∓→「干」等）
  来自实际交付中的迭代验证，非上游内容。
