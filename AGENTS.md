# Repository Agent Instructions

## Project scope and product line

`xhs-agent` 生成美容护肤方向的小红书图文 carousel 和本地发布包。`beauty/skincare` 是当前账号正式主线；`wellness` 与 `healthy_lifestyle` 只是代码支持的扩展 domain。系统不会自动登录、上传或发布到小红书。

## Before changing code

先阅读与任务相关的当前文档和源代码：

- [文档总索引](docs/README.md)
- [当前工作流](docs/architecture/workflow.md)
- [编辑图文契约](docs/architecture/editorial-contracts.md)
- [持久化、素材与发布安全](docs/architecture/persistence-and-assets.md)
- `README.md`（使用、CLI 和输出）

涉及 domain、采集器或仓库协作时，继续阅读 `docs/domain-profiles.md`、对应 collector 手册和 `docs/agents/` 规则。先检查 `git status`，保护已有用户修改。

## Current architecture

新 production run 使用 `editorial_carousel_v1`（`src/editorial/production_graph.py`）。内容链经 R1/R2、hashtag 和 assembler 后依次进入文案与分页、带占位图的排版、最终成图三个本地审核门。第二门 YES 后才生成最终配图；最多两轮自动修订后仍有 QA findings 时必须修复，不能 YES 放行。`正文：` 反馈回 R2/assembler 并重新审核；`文案：`、`分页：` 修改上图文字和分页，重新审核。系统不登录、上传或发布到小红书。

已有 `llm_scene_v4` checkpoint 仍由原 `src/graph_v4.py` 恢复并遵循其合同、硬 QA、审核和 Final Guard；旧 v1/v2/v3 checkpoint 不受支持。不要将已有任务跨版本转换。

## Non-negotiable contracts

- 对已有 v4 任务，保持合同的 producer/consumer 和哈希绑定：`ContentAtomSetV4`、`ContentLock`、`SemanticContentModelV4`、`CarouselNarrativeV4`、`PageBriefSetV4`、`VisualDirectionPlanV4`、`AssetManifest`/`AssetResolutionResult`、`CarouselDesignPlanV4`、`DesignPlanQAResultV4`、`RenderManifestV4`、`RenderQAResultV4`、`CarouselAestheticEvaluationV4`、`ReviewWorkspaceReferenceV4`、`HumanReviewDecisionV4`/`HumanReviewDecisionReferenceV4`、`FinalPolicyAttestationV4` 和 `PublishAttestationV4`。每个消费边界重算 canonical hash 与文件字节绑定；v4 publish attestation 固定 `workflow_version=llm_scene_v4` 并绑定十个合同及每个 PNG/contact-sheet 字节哈希。v5（`llm_scene_v5`，见 `docs/superpowers/specs/2026-09-14-llm-scene-v5-full-page-generative-design.md`）的 publish attestation 携带每页完整生成证据链（prompt、模型版本、参考图及授权、校验与重绘记录）+ 字节哈希：可追溯、不可重放；原 Q2 几何度量与 Q3 DOM 探针合同在 v5 中退役，Q0/Q1 内容级合同与 Human Review、Final Guard、本地发布边界原样保留。
- 不恢复已删除的旧视觉 node/合同/renderer（`visual_strategy_planner`、`storyboard_generator`、`carousel_qa`、`editorial_carousel_renderer`、`VisualPlan`、`CarouselPayload`、`ResolvedVariant`、`modern_v2`、`recommended_frame_count`、固定六模板 HTML/CSS）；不让业务节点绕过 v4 合同边界处理旧状态。旧名称只允许出现在历史 spec、checkpoint 迁移说明和断言其不存在的测试中。v3 物理代码退休不与本次 cutover 混做。
- 对已有 v4 任务，不绕过 Q0–Q3、Visual Critic、Human Review 或 Final Guard；硬 QA 失败必须走 typed revision 回路或中断，永远不允许强制放行。人工可见文字编辑必须通过公共 invalidation seam 清除 atoms 及全部 v4 下游合同，回 R2/assembler/content_atomizer 重新进入。
- 不修改 ContentLock 已锁定的事实、标题、步骤或可见文字来实现“视觉救援”；视觉阶段只能换行、分组、强调和按语义边界拆分分页。
- 外部素材必须通过 provider、许可、containment、no-follow、事务绑定和字节哈希检查后才能进入已批准 manifest；AI provenance 仅写入内部数据，绝不进入页面可见文字或 PNG。

## Commands and verification

从仓库根目录使用当前 Python 3.12 环境：

```bash
python -m pip install -r requirements.txt
python -m playwright install chromium
python main.py --help
pytest -q
python -m compileall -q src main.py
git diff --check
```

默认测试离线，不调用真实素材 provider、Gemini 或 Chromium 远程能力。只有明确需要时才设置 `RUN_LIVE_ASSET_PROVIDER_TESTS=1`（Pexels/Unsplash）、`RUN_LIVE_VISUAL_AI_TESTS=1` 配合 `GEMINI_API_KEY`（结构化视觉与图像生成）运行 live smoke tests。修复行为时先添加能复现问题的回归测试；完成前必须重新运行与风险相称的聚焦测试和全套验证。

## State, assets, and outputs

- 不删除或重建 `checkpoints.sqlite`、`data/agent_runs.sqlite`、`data/xhs_memory.db`、`data/chroma` 来解决普通故障；中断任务用 `main.py --runs` 和 `--resume` 恢复。旧 v1/v2/v3 checkpoint 不受支持，用户可在确认不再需要后自行删除，代码不得迁移或重建它们。
- `outputs/publish/` 是验证后的本地发布包。不要手工覆盖 canonical JSON、ContentLock、manifest 或已生成图片，也不要把运行产物提交到 Git。
- `~/.xhs-agent/` 下的浏览器 profile、下载、诊断和日志属于本机状态，不提交。
- 外部素材事务失败时保留主异常、recovery journal 和清理证据；不得用清理异常掩盖原始失败。

## Git and safety rules

未来需要新建 worktree 时，放在主仓库内的 `.worktree/` 目录（单数）。

保护用户已有改动；不要使用破坏性 reset/checkout/clean 或删除状态文件，除非用户明确授权。不要提交密钥、cookie、私有路径、本机 profile、数据库或 outputs。未经用户明确授权不得 push、创建外部消息或合并分支。完成前以新鲜命令输出为证据，不要仅凭历史测试或计划声称通过。

## Documentation index

从 [docs/README.md](docs/README.md) 查找当前架构、domain/collector 手册、agents 协作规范和 spec/plan 状态。spec/plan 是设计和实施记录，不是自动待办；只有当前用户请求、issue 或明确 active plan 才定义工作范围。

## Issue tracker, triage, and domain docs

- GitHub Issues 使用 `doublequeens/xhs-agent`；外部 PR 不是 triage surface。操作见 [docs/agents/issue-tracker.md](docs/agents/issue-tracker.md)。
- canonical labels 为 `needs-triage`、`needs-info`、`ready-for-agent`、`ready-for-human`、`wontfix`，见 [docs/agents/triage-labels.md](docs/agents/triage-labels.md)。
- 单一 context 的 domain 文档规则见 [docs/agents/domain.md](docs/agents/domain.md)；按规则读取根目录 `CONTEXT.md`（若存在）和相关 `docs/adr/`。
