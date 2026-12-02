# 项目文档索引

## 当前入口

- `README.md`：安装、运行、恢复、输出和测试。
- `AGENTS.md`：编码 agent 必须遵守的规则。
- `CLAUDE.md`：Claude Code 入口，规则以 `AGENTS.md` 为准。

## 当前系统说明

- `docs/architecture/workflow.md`：生产 LangGraph 和恢复路径。
- `docs/architecture/editorial-contracts.md`：现代内容、视觉、审核和发布契约。
- `docs/architecture/persistence-and-assets.md`：checkpoint、run registry、记忆、素材和发布持久化。
- `docs/architecture/semantic-judgments.md`：assembler 前的 TypeSafe 语义判断层（路由、去重、证据）。
- `docs/domain-profiles.md`：domain/profile 和安全策略。
- `docs/metrics-collector.md`：指标采集器运行手册。
- `docs/trend-collector.md`：趋势信号采集器运行手册。
- `docs/agents/`：Issue、triage 和 domain-doc 协作规则。

## 设计与实施记录

以下文件记录已经实施的设计或执行过程。它们不是未完成任务清单；是否有待办事项以当前明确的 issue、用户请求或 active plan 为准。

| 主题 | Spec | Plan | 状态 |
| --- | --- | --- | --- |
| Domain profiles | `docs/superpowers/specs/2026-07-02-domain-profile-expansion-design.md` | `docs/superpowers/plans/2026-07-02-domain-profile-expansion.md` | 已实施 |
| Metrics collector | `docs/superpowers/specs/2026-07-05-xhs-metrics-collector-design.md` | `docs/superpowers/plans/2026-07-05-xhs-metrics-collector.md` | 已实施 |
| Signal-driven topics | `docs/superpowers/specs/2026-07-07-signal-driven-topic-generation-design.md` | `docs/superpowers/plans/2026-07-07-signal-driven-topic-generation.md` | 已实施 |
| Beauty account workflow | `docs/superpowers/specs/2026-07-10-beauty-account-content-workflow-design.md` | — | 已实施 |
| Run resume registry | `docs/superpowers/specs/2026-07-13-run-resume-registry-design.md` | `docs/superpowers/plans/2026-07-13-run-resume-registry.md` | 已实施 |
| Editorial carousel | `docs/superpowers/specs/2026-07-13-editorial-carousel-workflow-design.md` | `docs/superpowers/plans/2026-07-14-editorial-carousel-workflow.md` | 已实施 |
| Adaptive six-template content workflow | `docs/superpowers/specs/2026-07-16-adaptive-six-template-content-workflow-design.md` | `docs/superpowers/plans/2026-07-16-adaptive-six-template-content-workflow.md` | 历史实施记录（先后被 v3、v4 取代） |
| LLM-directed dynamic visual production | `docs/superpowers/specs/2026-07-31-llm-directed-dynamic-visual-production-design.md` | `docs/superpowers/plans/2026-07-31-llm-directed-dynamic-visual-production.md` | 历史实施记录（已由 `llm_scene_v4` 取代） |
| Constrained hybrid visual production v4 | `docs/superpowers/specs/2026-08-20-llm-scene-v4-visual-production-design.md` | `docs/superpowers/plans/2026-08-20-llm-scene-v4-visual-production.md` | 已实施；当前新 run 唯一生产路径为 `llm_scene_v4`。G4 比较战役未执行/未通过，项目所有者已授权无 comparative baseline 直接切换 |
| Full-page generative visual production v5 | `docs/superpowers/specs/2026-09-14-llm-scene-v5-full-page-generative-design.md` | `docs/superpowers/plans/2026-09-14-llm-scene-v5-full-page-generative.md` | 执行中（Phase 1） |
| Two-stage terminal human review | `docs/superpowers/specs/2026-10-29-terminal-two-stage-review.md` | `docs/superpowers/plans/2026-10-29-terminal-two-stage-review.md` | 已完成；完整离线验证 2734 通过、6 跳过，见 `docs/reviews/2026-10-30-two-stage-human-review.md` |
| LLM timeout and retry guard | `docs/superpowers/specs/2026-07-22-llm-timeout-retry-guard-design.md` | `docs/superpowers/plans/2026-07-22-llm-timeout-retry-guard.md` | 已实施 |
| Modern editorial integration tests | `docs/superpowers/specs/2026-07-22-modernize-stale-editorial-integration-tests-design.md` | `docs/superpowers/plans/2026-07-22-modernize-stale-editorial-integration-tests.md` | 已实施 |
| Project documentation | `docs/superpowers/specs/2026-07-15-project-documentation-design.md` | `docs/superpowers/plans/2026-07-15-project-documentation.md` | 已实施；当前文档已同步 v4-only production cutover |
| Project documentation governance | — | `docs/superpowers/plans/2026-07-15-project-documentation-governance.md` | 历史实施记录 |

历史 spec/plan 用于理解设计原因；修改某个子系统时再读取对应记录。没有“当前 active plan”时，不得从历史 plan 的未勾选项推断待办。

## 协作规则

- Issue tracker、triage 标签和 domain 文档规则见 `docs/agents/issue-tracker.md`、`docs/agents/triage-labels.md`、`docs/agents/domain.md`。
- 当前工作流和数据契约以 `docs/architecture/` 下三份文档及源代码为准。
