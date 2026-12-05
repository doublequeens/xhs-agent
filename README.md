# xhs-agent

`xhs-agent` 是面向小红书美容护肤图文的本地内容生产工作流：选题、写作和合规检查后，依次审核文案、排版和最终成图，生成供人工使用的本地发布包。

当前账号正式定位是 `beauty/skincare`。代码也支持 `wellness` 和 `healthy_lifestyle`，但它们只是技术上的扩展 domain，不是当前账号的同等内容主线。项目不会自动登录、上传或发布到小红书。

## 本地图文编辑与排版

从一篇完整文章开始运行 `python -m src.editorial.cli --article article.txt --out outputs/review/my-article`。该独立入口让 Gemini 看参考图、编写手机端文案并设计每页，Chromium 使用本地字体成图，产物和审稿意见写入本地目录。原有 `python main.py` 仍进入生产工作流。运行环境、三组示例、人工确认文案与 2× 重绘见[编辑图文使用说明](examples/editorial/README.md)。

## 能力与边界

- 新任务使用 `editorial_carousel_v1`，从完整文章出发选择参考风格、拟定发布标题与独立封面标题，并按内容选择逐页文字。
- 终端依次审核文案与分页、排版与配图说明、最终成图；排版获批后才生成最终配图并本地渲染文字。
- 自动检查和多模态视觉复核提出的问题最多触发两轮自动修订；仍有问题时保留审核预览，必须修复后才能批准。
- 已有 `llm_scene_v4` 任务仍使用原图恢复和原有合同、审核及最终检查。新任务和旧任务均不自动登录、上传或发布到小红书。

## 安装

在 macOS 或兼容的 Python 3.12 环境中执行：

```bash
git clone <repository-url>
cd xhs-agent
/opt/anaconda3/envs/xhs-agent/bin/python -m pip install -r requirements.txt
/opt/anaconda3/envs/xhs-agent/bin/python -m playwright install chromium
cp .env.example .env
set -a
source .env
set +a
```

上面的 Python 可执行文件路径是示例环境路径；也可以先激活自己的 Python 3.12 环境，再将命令中的解释器替换为该环境的 `python`。项目运行时读取 shell 环境变量，不会自动加载 `.env`，因此每个新 shell 都要重新执行 `set -a; source .env; set +a`，或逐项 `export`。不要把 `.env` 提交到 Git。

### 环境变量

根据所选模型和功能，在 `.env` 后通过上面的 `source` 步骤加载，或直接在 shell 中设置相应变量。文档只列变量名，不包含任何值：

| 变量 | 用途 |
| --- | --- |
| `ZHIPUAI_API_KEY` | `glm` 默认模型 provider |
| `GEMINI_API_KEY` | `gemini` provider；也是视觉导演/页面设计/视觉复核与图像生成（`gemini-3.1-flash-image`）的密钥 |
| `GEMINI_VISUAL_MODEL` | 视觉 AI 模型名，固定为 `gemini-3.1-flash-image`（图像生成） |
| `GEMINI_AUTHORING_MODEL` | 可选：v4 结构化文本路径（语义/授权/审美批评）专用模型，默认 `gemini-flash-latest`；未设置时回退到 `GEMINI_VISUAL_MODEL`（见 `docs/architecture/semantic-judgments.md` 同期的模型拆分说明） |
| `DEEPSEEK_API_KEY` | `deepseek` provider |
| `TAVILY_API_KEY` | 需要证据检索的主题 |
| `PEXELS_API_KEY` | 外部素材解析的 Pexels provider |
| `UNSPLASH_ACCESS_KEY` | 外部素材解析的 Unsplash provider |
| `TYPE_SAFE_API_KEY` | 可选：TypeSafe（jev）语义判断层（路由/去重/证据），见 `docs/architecture/semantic-judgments.md`。与其他变量不同，未导出时会回退读取仓库 `.env`；未配置时语义层完全关闭 |
| `TYPE_SAFE_SEMANTIC` | 设为 `0` 强制关闭 TypeSafe 语义判断层（测试隔离也用它） |
| `RUN_LIVE_ASSET_PROVIDER_TESTS` | 设为 `1` 才启用真实 Pexels/Unsplash 搜索测试；默认关闭 |
| `RUN_LIVE_VISUAL_AI_TESTS` | 设为 `1`（且配置 `GEMINI_API_KEY`）才启用 Gemini 结构化视觉与图像生成测试；默认关闭 |
| `RUN_LIVE_TYPESAFE_TESTS` | 设为 `1`（且配置 `TYPE_SAFE_API_KEY`）才启用 TypeSafe 语义层 live smoke 测试；默认关闭 |

## 运行 Agent

先查看完整参数：

```bash
python main.py --help
```

创建一个新的美容护肤任务（新 run 固定为 `editorial_carousel_v1`）：

```bash
python main.py --new --domain beauty --subdomain skincare --focus_keyword "夏季防晒"
```

查看最近任务。默认显示最新 20 条，可恢复任务会显示业务摘要、断点节点和短 ID；需要复制完整 thread ID 时使用 `--verbose`：

```bash
python main.py --runs
python main.py --runs --verbose
```

恢复任务可以传 run ID 或完整 thread ID：

```bash
python main.py --resume <run_id-or-thread_id>  # 包括等待人工审核的任务
python main.py --thread-id <thread_id>  # 恢复指定任务
```

如果不传 `--new`、`--resume` 或 `--thread-id`，CLI 会在有可恢复任务时显示列表并要求选择；没有可恢复任务时会创建新任务。`--resume` 不带值也会进入同一选择流程。`--topic_num` 控制主题信号数量，默认值为 `5`；`--provider` 选择内容模型（默认 `glm`），`--review-provider` 选择 R1/R2 模型（默认 `deepseek`）；两者都支持 `glm`、`gemini`、`deepseek`。内容或视觉生产前需配置两者对应的 API key，并配置 editorial 视觉生产必需的 `GEMINI_API_KEY`；已通过源与字节验证的最终视觉批准可以无模型 key 继续，修订仍需相应密钥。provider 写入 checkpoint，恢复时沿用；显式传入不同 provider 会报错，旧 checkpoint 缺失配置时使用显式参数或以上默认值。列表和本地审核命令不需要模型 key。等待人工审核时可直接使用 `--resume RUN` 重新查看预览并输入决定。

新建任务使用 `editorial_carousel_v1`；已有 `llm_scene_v4` production 任务按 registry 记录恢复原图，不能切换版本。设置 `XHS_AGENT_DISABLE_NEW_RUNS=1` 可在写入 registry 之前停止新建；`0` 允许新建，其他值会报错。已有任务的 `--runs`、`--resume` 等恢复操作仍可用。

## 工作流与人工审核

运行 `python main.py --new` 后，终端依次显示本地预览地址；打开查看，在同一终端输入 `YES` 或输入 `NO` 并填写反馈。

| 审核 | 查看内容 | 通过后 |
| --- | --- | --- |
| 文案与分页 | 原始完整正文、话题、拟发布标题、封面及逐页文字 | 设计排版 |
| 排版 | 已确认文字、配图说明和占位图 | 生成最终配图并渲染 |
| 最终成图 | 实际页面、contact sheet 与自动检查结果 | 复核合规并生成本地包 |

`正文：` 修改文章本身，回到 R2 合规检查、hashtag 和 assembler，再重新审核文案；`文案：` 或 `分页：` 修改上图文字或分页，返回文案审核；`配图：` 在成图阶段重生成配图。排版修改需重新审核。最多两轮自动修订后若仍有检查问题，预览会列出问题，不能用 YES 越过；输入 NO 提供反馈后重试。

中断或非交互终端保留 checkpoint，可用 `python main.py --runs` 查看，或用 `python main.py --resume <run_id-or-thread_id>` 恢复当前审核。不要删除或重建 `checkpoints.sqlite`、`data/agent_runs.sqlite`、记忆数据库或运行产物来解决普通故障。旧 v4 任务继续使用原审核流程。

## 发布产物

审核预览和证据位于 `outputs/render_runs/<thread_id>-<hash>/editorial/`；每一轮有自己的 `copy-*`、`layout-*` 或 `final-*` 目录与 `index.html`，决定记录位于 `decisions/`。通过全部审核及合规检查后，本地包写入 `outputs/publish/editorial/<run_id>-<title>/`，包含 `manifest.json`、`pages/*.png` 和 `contact-sheet.png`。导出重验审核与文件字节，并不会覆盖冲突的已有包。不要手工覆盖审核证据或产物。

已有 v4 任务仍使用原 v4 发布包格式和原校验边界。

## llm_scene_v4（已有任务恢复）

`llm_scene_v4` 是已有任务的生产视觉链（语义建模 → 作者化 → 构图/布局 → Q0–Q3 硬门 → 盲评审美 → 哈希绑定人工审核 → Final Guard）。正常 CLI 不提供 `--visual-workflow` 或 `--shadow-v4-from`，也没有 `--campaign` 选项；已有 v4 run 按原身份恢复。`--campaign` 只存在于 `tests/integration/render_v4_shadow_review.py`，仅供另行授权的 G4 shadow 比较工具使用。v4 的命令面：

```bash
# 高级视觉审核（可选的本地 graph-free review CLI）
python main.py --review-materialize <run>
python main.py --review-show <run>
python main.py --review-submit <run> --review-intent intent.json > reference.json
python main.py --review-verify <run> --review-reference reference.json
python main.py --resume <run> --review-reference reference.json
```

v4 的人工审核在本地 review workspace（`file://.../review/index.html`）完成；`--review-submit` 先封存不可变 `human-review-intent.json`，再追加单一的 `human-review-decision.json`，两者位于 revision root 而不在可变的 review 树内。该命令向 stdout 输出 decision reference，因此示例将它保存为 `reference.json`。相同 intent 可在“已封存、尚未追加决定”的崩溃窗口安全重试；不同或并发的终局 intent 会 fail-closed，不会覆盖先前记录。`--review-verify` 重开决定、封存 intent 和所有绑定字节，使用该高级路径时把同一个 reference 文件传给 `--resume`。shadow 评估工件只写 `outputs/shadow/`，绝不写发布目录、记忆或 Chroma。详细架构见 [workflow 文档](docs/architecture/workflow.md) 的“版本选择与 llm_scene_v4”章节。

此前 v4 的 G5 生产 cutover 已完成：实际 Human Review 恢复、Final Guard、SQLite/Chroma 持久化和发布导出已经 clean-room 验证。这不代表 G4 比较战役已执行或通过：G4 仍是另行授权的 shadow 比较工作，当前没有 comparative baseline。项目所有者已授权直接切换到 v4；v3 物理代码、旧 checkpoint 迁移边界和 v3-only 测试的退休是后续独立计划。

### 紧急停止与已有 v4 任务

发现生产问题时，先在受控环境设置 `XHS_AGENT_DISABLE_NEW_RUNS=1`，停止未来新 run，
再用 `--runs`、`--resume` 和 review 命令处理已有 v4 run。开关不删除 checkpoint 或
registry 行；恢复路径仍按 registry 中的 v4 身份执行。

回滚应部署上一个已验证的 release，只影响未来新 run；已经存在的 v4 checkpoint 必须继续由 v4 恢复。回滚期间绝不切换到
`llm_scene_v3`，不迁移或删除当前 v4 状态，也不通过正常 CLI 伪造 campaign 参数。恢复新 run 前，
先在临时 registry/checkpoint 上完成 `--new` 被拒绝、`--runs` 可用和 v4 resume 可用的
离线演练，再清除环境变量。

## 测试与质量检查

默认测试不访问真实模型、Pexels、Unsplash、Gemini 或小红书网络服务：

```bash
pytest -q
```

常用的聚焦测试：

```bash
pytest -q tests/integration/test_dynamic_visual_workflow.py
pytest -q tests/dynamic_visual/test_golden_set.py
pytest -q tests/architecture/test_no_obsolete_visual_path.py
```

只有在明确需要验证官方素材 provider 或 Gemini 视觉能力时才启用 live 测试：

```bash
RUN_LIVE_ASSET_PROVIDER_TESTS=1 pytest -q tests/asset_resolver/test_live_providers.py
RUN_LIVE_VISUAL_AI_TESTS=1 pytest -q tests/visual_ai/test_live_gemini.py
```

live 测试会消耗外部服务配额并依赖有效 API key，平时不要开启。

## 采集器

指标采集器和趋势采集器是独立的 creator-center 辅助工具，不会发布内容：

- [指标采集器操作手册](docs/metrics-collector.md)：手动认证、22:00 LaunchAgent、workbook 诊断和数据库核对。
- [趋势信号采集器操作手册](docs/trend-collector.md)：22:30 LaunchAgent、趋势 surface 边界和日志。
- [Domain 与内容策略](docs/domain-profiles.md)：domain、风险和旧数据迁移。

## 常见问题

### 请求超时后如何继续？

先确认 `checkpoints.sqlite` 和 `data/agent_runs.sqlite` 仍在原位置，然后运行 `python main.py --runs`。按选题和“断在”节点选择任务，或使用其 run ID/thread ID 执行 `--resume`。不要手动新建一个相同标题的任务来替代原 checkpoint。

### 模型 key 错误怎么办？

检查 `.env` 是否包含与 `--provider` 对应的变量名，并确认当前 shell 已加载 `.env`。`glm` 使用 `ZHIPUAI_API_KEY`，`gemini` 使用 `GEMINI_API_KEY`，`deepseek` 使用 `DEEPSEEK_API_KEY`。视觉导演/页面设计/视觉复核和图像生成也使用 `GEMINI_API_KEY` 和 `GEMINI_VISUAL_MODEL`。不要把 key 粘贴到 issue、日志或代码中。

### Playwright 无法启动？

确认已安装依赖和 Chromium：

```bash
python -m pip install -r requirements.txt
python -m playwright install chromium
```

采集器另要求本机安装 **Google Chrome**，并使用 `~/.xhs-agent/browser-profile` 保存手动登录状态；详细步骤见采集器手册。

## 项目导航

- [文档总索引](docs/README.md)
- [Agent 编码规则](AGENTS.md)
- [Claude Code 入口](CLAUDE.md)
- [当前 workflow](docs/architecture/workflow.md)
- [当前 editorial contracts](docs/architecture/editorial-contracts.md)
- [持久化与素材安全](docs/architecture/persistence-and-assets.md)
- `src/editorial/production_graph.py`：新任务的 editorial LangGraph；`src/graph_v4.py`：已有 v4 任务恢复图
- `src/schemas/`：v4 内容、视觉、素材、scene graph、渲染和 ContentLock 合同
- `src/utils.py`：跨节点共享的小工具（`get_value`/`require_contract`/`required_directive_ids`）
- `src/visual_design/geometry.py`：Design Plan QA 与 Render QA 共用的 box 几何判定
- `src/rendering/scene/`：通用 scene→HTML 编译器与字体解析
- `src/asset_resolver/`：素材解析、provider 和安全生命周期
- `src/visual_ai/`：Gemini 结构化视觉与图像生成适配器
- `src/publishing/`：发布包验证和导出
- `tests/`：离线单元、集成、架构守卫和 golden set 测试

设计规格和执行计划集中在 `docs/superpowers/specs/` 与 `docs/superpowers/plans/`，其状态和阅读规则见 [文档总索引](docs/README.md)。历史计划用于解释设计背景，不会自动变成当前待办。
