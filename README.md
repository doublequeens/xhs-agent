# xhs-agent

`xhs-agent` 是一个面向小红书图文帖的内容生产工作流。它围绕美容护肤人群完成选题、证据整理、写作、合规检查、内容原子化、视觉导演、素材解析、scene graph 设计、确定性 QA、Chromium 渲染、人工审核和最终策略检查，最后生成一个可供人工发布的本地 editorial carousel 发布包。

当前账号正式定位是 `beauty/skincare`。代码也支持 `wellness` 和 `healthy_lifestyle`，但它们只是技术上的扩展 domain，不是当前账号的同等内容主线。项目不会自动登录、上传或发布到小红书。

## 本地图文编辑与排版

从一篇完整文章开始运行 `python -m src.editorial.cli --article article.txt --out outputs/review/my-article`。该独立入口让 Gemini 看参考图、编写手机端文案并设计每页，Chromium 使用本地字体成图，产物和审稿意见写入本地目录。原有 `python main.py` 仍进入生产工作流。运行环境、三组示例、人工确认文案与 2× 重绘见[编辑图文使用说明](examples/editorial/README.md)。

## 能力与边界

- 根据 domain、subdomain 和 focus keyword 生成面向明确人群的内容选题。
- 通过记忆和可选证据检索减少重复，执行内容与合规策略检查。
- 把规范文案原子化为不可变 `ContentAtomSetV4` 并建立 `ContentLock`，再由语义建模和视觉作者化决定分页、art direction 与素材需求。
- 解析外部素材（Pexels/Unsplash 搜索、Gemini 图像生成），绑定 provider、许可、路径、哈希和事务证据。生成请求按尺寸和方向选择最小可用的原生 1K/2K/4K；更大尺寸可能增加成本，生成结果仍须通过实际像素检查。
- 由 `composition_planning` 选择类型化 Composition Grammar，`layout_compiler` 确定性生成 scene graph，经 Q2 Design Plan QA、通用 scene→HTML 编译器和 Q3 Render QA 输出 5–18 张 1080×1440 PNG 和 contact sheet。
- Visual Critic 做多模态审美复核，最多自动修订两轮。
- 在 Human Review 暂停，允许人工批准、按现代 schema 编辑可见文字、替换图片或反馈设计。
- 运行 Final Guard，导出含 10 个合同 JSON + PNG + `publish-attestation.json` 的本地发布包。
- 通过 checkpoint 与 run registry 支持超时或进程中断后的恢复。

v4 视觉作者化的分页范围是 5–18 页，由文案决定，**不是固定 5–7 页**；六个 family（`pink_red`、`deep_teal`、`soft_pink`、`coral_impact`、`green_catalog`、`white_quote`）是参考视觉 DNA，不是固定页面模板。图片中不会自动加入“AI 生成”“示意图”“仅供参考”或任何免责声明；AI provenance 仅写入内部 manifest。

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

创建一个新的美容护肤任务（新 run 固定为 `llm_scene_v4`）：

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

如果不传 `--new`、`--resume` 或 `--thread-id`，CLI 会在有可恢复任务时显示列表并要求选择；没有可恢复任务时会创建新任务。`--resume` 不带值也会进入同一选择流程。`--topic_num` 控制主题信号数量，默认值为 `5`；`--provider` 选择内容模型（默认 `glm`），`--review-provider` 选择 R1/R2 模型（默认 `deepseek`）；两者都支持 `glm`、`gemini`、`deepseek`。内容或视觉生产前需配置两者对应的 API key，并配置 v4 视觉生产必需的 `GEMINI_API_KEY`；已通过源与字节验证的最终视觉批准可以无模型 key 继续，修订仍需相应密钥。provider 写入 checkpoint，恢复时沿用；显式传入不同 provider 会报错，旧 checkpoint 缺失配置时使用显式参数或以上默认值。列表和本地审核命令不需要模型 key。等待人工审核时可直接使用 `--resume RUN` 重新查看预览并输入决定。

新建任务只走当前生产 `llm_scene_v4`，v5 实验选择环境变量不能用于新建生产任务。恢复时以现有 run 身份为准，仅支持 v4 production。紧急停止新建任务时设置
`XHS_AGENT_DISABLE_NEW_RUNS=1`；它会在生成 thread ID 或写入 run registry 之前拒绝
`--new`、交互式 `n` 和“没有可恢复任务时自动新建”三条路径。变量只能是 `0` 或 `1`，
其他值也会 fail-closed。`--runs`、`--resume`、`--thread-id`、`--clear`、`--clear-all`
以及 v4 review 命令不受该开关影响。

## 工作流与人工审核

生产路径从 domain routing、记忆和趋势信号开始，经过选题、角度、写作、标题、R1/R2 检查到达 assembler；assembler 之后先进行文案审核，再进入 `llm_scene_v4` 动态视觉链：语义建模、视觉作者化、构图与布局、Q0–Q3 硬门、通用 scene 渲染、Render QA、Visual Critic，然后进入 Human Review、Final Guard 和 `content_writer`。详细节点、修订回路和合同见：

- [当前工作流](docs/architecture/workflow.md)
- [编辑图文契约](docs/architecture/editorial-contracts.md)
- [持久化、素材与发布安全](docs/architecture/persistence-and-assets.md)

生产运行有两个终端审核门：assembler 后先审核文案，视觉生成和 Q0–Q4 后再审核整套图片。终端打印经验证的本地预览 URI；输入 `YES` 通过，输入 `NO` 后必须填写修改意见。文案修改回到 R2 和 assembler 并重新审核；视觉修改开启新的人工修订轮次并重新审核。Q4 未通过时终端列出问题，`YES` 明确接受这些审美问题；Q0–Q3 硬门不能覆盖。EOF、Ctrl-C 或非交互终端保留等待状态，使用 `python main.py --resume <run_id-or-thread_id>` 继续。视觉 `YES` 无需模型密钥；文案 `YES` 需 Gemini，文案修改需内容和审核模型密钥，视觉修改需 Gemini。

高级视觉审核仍可使用 graph-free review CLI 提交结构化动作，并用 `--resume RUN --review-reference reference.json` 恢复已验证的决定。可见文字编辑会清除下游合同并回 R2；图片替换重新解析素材并重做 QA。Final Guard 在视觉审核后再次检查。
LangGraph 状态保存在 `checkpoints.sqlite`，CLI 友好的任务索引保存在 `data/agent_runs.sqlite`。发生 request timeout、终端中断或人工审核暂停时，不要删除、迁移或重建当前 v4 状态；重新运行 `main.py`，用 `--runs` 选择任务，或直接使用 `--resume <run_id-or-thread-id>`。每个动态视觉合同成功生成后立即 checkpoint；恢复时从最后一个完整且哈希一致的合同继续，不重复已完成的下载或图片生成事务。视觉阶段的 `VisualExecutionInterrupted` 也允许 `--resume`。旧 v1/v2/v3 checkpoint 不支持当前生产恢复；确认不再需要后用户可以自行删除，系统不会迁移或重建旧状态。

## 发布产物

验证通过后，发布目录形状如下（目录名中的日期、domain 和标题由实际任务生成）：

```text
outputs/publish/<date>-<run_id>-<title>/
├── content_atom_set.json
├── visual_direction_plan.json
├── asset_manifest.json
├── carousel_design_plan.json
├── design_plan_qa.json
├── render_manifest.json
├── render_qa.json
├── visual_critique.json
├── content_lock.json
├── final_policy_attestation.json
├── pages/01-*.png .../<NN>-*.png
├── contact-sheet.png
└── publish-attestation.json
```

- 10 个合同 JSON：`llm_scene_v4` 动态视觉链的每个合同单独持久化（content atoms、visual direction、asset manifest、design plan、design plan QA、render manifest、render QA、visual critique、content lock、final policy attestation）。
- `pages/`：按 RenderManifest 顺序排列的 5–18 张 1080×1440 PNG。
- `contact-sheet.png`：整套 carousel 的接触表，供人工视觉检查。
- `publish-attestation.json`：`workflow_version=llm_scene_v4` 的整体绑定，记录 10 个合同的 canonical sha256 和每个 PNG 的字节 sha256；导出采用 staging + 原子提升，不覆盖已存在的 canonical 包。

不要手工修改 canonical JSON、ContentLock、manifest 或已验证图片后声称它们仍然通过审核。需要改变内容时，应从 Human Review 或重新运行工作流开始。

## llm_scene_v4（当前生产）

`llm_scene_v4` 是生产视觉链（语义建模 → 作者化 → 构图/布局 → Q0–Q3 硬门 → 盲评审美 → 哈希绑定人工审核 → Final Guard）。正常 CLI 不提供 `--visual-workflow` 或 `--shadow-v4-from`，也没有 `--campaign` 选项；新 run 默认且只能创建 v4。`--campaign` 只存在于 `tests/integration/render_v4_shadow_review.py`，仅供另行授权的 G4 shadow 比较工具使用。v4 的命令面：

```bash
# 高级视觉审核（可选的本地 graph-free review CLI）
python main.py --review-materialize <run>
python main.py --review-show <run>
python main.py --review-submit <run> --review-intent intent.json > reference.json
python main.py --review-verify <run> --review-reference reference.json
python main.py --resume <run> --review-reference reference.json
```

v4 的人工审核在本地 review workspace（`file://.../review/index.html`）完成；`--review-submit` 先封存不可变 `human-review-intent.json`，再追加单一的 `human-review-decision.json`，两者位于 revision root 而不在可变的 review 树内。该命令向 stdout 输出 decision reference，因此示例将它保存为 `reference.json`。相同 intent 可在“已封存、尚未追加决定”的崩溃窗口安全重试；不同或并发的终局 intent 会 fail-closed，不会覆盖先前记录。`--review-verify` 重开决定、封存 intent 和所有绑定字节，使用该高级路径时把同一个 reference 文件传给 `--resume`。shadow 评估工件只写 `outputs/shadow/`，绝不写发布目录、记忆或 Chroma。详细架构见 [workflow 文档](docs/architecture/workflow.md) 的“版本选择与 llm_scene_v4”章节。

G5 生产 cutover 已完成：新 run 只能创建 v4，实际 Human Review 恢复、Final Guard、SQLite/Chroma 持久化和发布导出已经 clean-room 验证。这不代表 G4 比较战役已执行或通过：G4 仍是另行授权的 shadow 比较工作，当前没有 comparative baseline。项目所有者已授权直接切换到 v4；v3 物理代码、旧 checkpoint 迁移边界和 v3-only 测试的退休是后续独立计划。

### 紧急停止与 v4 回滚

发现生产问题时，先在受控环境设置 `XHS_AGENT_DISABLE_NEW_RUNS=1`，停止未来新 run，
再用 `--runs`、`--resume` 和 review 命令处理已有 v4 run。开关不删除 checkpoint 或
registry 行；恢复路径仍按 registry 中的 v4 身份执行。

回滚只能部署上一个已验证的 v4 release（或恢复本次 v4 release 的默认选择器），只影响
未来新 run；已经存在的 v4 checkpoint 必须继续由 v4 恢复。回滚期间绝不切换到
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
- `src/graph_v4.py`：LangGraph 拓扑（`llm_scene_v4`）
- `src/schemas/`：v4 内容、视觉、素材、scene graph、渲染和 ContentLock 合同
- `src/utils.py`：跨节点共享的小工具（`get_value`/`require_contract`/`required_directive_ids`）
- `src/visual_design/geometry.py`：Design Plan QA 与 Render QA 共用的 box 几何判定
- `src/rendering/scene/`：通用 scene→HTML 编译器与字体解析
- `src/asset_resolver/`：素材解析、provider 和安全生命周期
- `src/visual_ai/`：Gemini 结构化视觉与图像生成适配器
- `src/publishing/`：发布包验证和导出
- `tests/`：离线单元、集成、架构守卫和 golden set 测试

设计规格和执行计划集中在 `docs/superpowers/specs/` 与 `docs/superpowers/plans/`，其状态和阅读规则见 [文档总索引](docs/README.md)。历史计划用于解释设计背景，不会自动变成当前待办。
