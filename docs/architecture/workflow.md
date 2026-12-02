# 当前生产工作流

## 定位和终点

项目的正式内容主线是美容护肤（`beauty` domain）。`wellness` 与 `healthy_lifestyle` 是代码支持的扩展 domain，不代表当前账号的同等定位。工作流生成经过审核的图文发布包并写入本地记忆；它不会自动发布到小红书。

## LangGraph 顺序

生产图由 `src/graph_v4.py` 构建，采用 `llm_scene_v4` 动态视觉生产架构。主路径为：

```text
domain_router -> domain_confirmation -> memory_retriever
-> topic_signal_collector -> creative_brief_builder -> topic_ideator
-> topic_diversity_filter -> angle_strategist -> novelty_guard
-> virality_score -> evidence_brief -> outline_architect -> draft_writer
-> title_lab -> title_ranker -> decision_engine -> hashtag -> assembler -> copy_review
-> content_atomizer -> content_lock_builder -> semantic_modeling
-> visual_authoring -> asset_resolver -> composition_planning
-> layout_compiler -> design_plan_qa -> generic_scene_renderer
-> render_qa -> visual_critic -> review_workspace_builder
-> human_review -> final_policy_guard -> content_writer
```

上图为 production；受控 shadow 从 assembler 直接进入内容原子化。

其中 `decision_engine` 根据决策结果进入 R1 reflector 或 R2 compliance，检查通过后才到 hashtag，R1/R2 结果回到 decision engine。Assembler 之后先进入文案人工审核，通过后进入 v4 动态视觉链：内容原子化、内容锁定、Q0/Q1 语义与作者化、素材解析、构图布局、Q2 Design Plan QA、通用 scene 渲染、Q3 Render QA、Visual Critic，然后进入 Review Workspace、Human Review、Final Guard 与 `content_writer`。

## 动态视觉修订回路

视觉阶段有三条确定性修订回路和一条审美回路，全部由 `src/graph_v4.py` 的条件边驱动：

- **Q0/Q1 失败 → typed revision**：`semantic_modeling` 和 `visual_authoring` 的结构化 QA 失败时回到对应 producing node；不得跳过内容锁或修改锁定事实。
- **Q2 Design Plan QA 失败 → typed revision**：`design_plan_qa` 在启动浏览器前确定性校验 scene graph。失败回到对应 v4 producing node；候选耗尽抛 `VisualExecutionInterrupted` 并 checkpoint，不进入 renderer。
- **Q3 Render QA 失败 → typed revision**：`render_qa` 基于实际 DOM/PNG 校验。失败回到对应 v4 producing node，不进入 Visual Critic 或 Human Review。
- **Q4 Visual Critic 失败 → typed revision**：`visual_critic` 是多模态审美复核。失败回到对应 producing node；候选耗尽时带 `visual_needs_attention` 进入 Human Review，并保留问题和评分。
- **Human Review 路由**：人工决定只能进入 Final Guard、重新修订、素材重新解析或 R2；硬 QA、Human Review 和 Final Guard 的边界不允许被强制放行。

`design_plan_qa` 和 `render_qa` 是硬 QA，失败永远不能强制放行，也不能回退旧 renderer。瞬时 Chromium/截图错误可以对同一个已绑定 plan 原样重试一次；确定性错误经统一 `revision` 节点规范化为 typed failure，再回到对应 producing node。

## 运行和恢复

`main.py` 使用 `data/agent_runs.sqlite` 展示可恢复任务，并以 `thread_id` 读取 `checkpoints.sqlite` 中的 LangGraph 状态。运行中断、等待审核或进程异常后，可以通过 `python main.py --resume` 选择普通可恢复任务，也可以用 run ID 或 thread ID 指定恢复。`WAITING_HUMAN` 可用 `--resume RUN` 重新进入文案或视觉终端审核。v4 的类型化合同、revision history 和失败预算随图状态 checkpoint；每个消费边界会从 canonical JSON 重建并重算哈希，而不仅信任序列化后的对象类型。素材下载、生成和渲染字节依赖 revision 目录中的事务证据与 SHA-256 绑定恢复。

新 run 只创建 `llm_scene_v4` production 身份。设置环境变量
`XHS_AGENT_DISABLE_NEW_RUNS=1` 可执行紧急停止；主程序会在生成 thread ID 或写入
registry 行之前拒绝 `--new`、交互式 `n` 和无可恢复任务时的自动新建。变量仅接受 `0`/`1`，
非法值 fail-closed。`--runs`、v4 `--resume`、`--thread-id`、`--clear`、`--clear-all`
及 `--review-materialize`/`--review-show`/`--review-submit`/`--review-verify` 仍可用。
演练必须使用临时 registry/checkpoint 和注入依赖；不得触碰生产状态。

`content_writer` 是图的终端节点。它在最终审核、合规、`RenderManifest` 和 publish package 均满足要求后写入结构化记忆和向量记忆；导出发布包由主程序在终端 checkpoint 验证后完成。

## 输出边界

终端导出会在 `outputs/publish/<date>-<run_id>-<title>/` 下创建本地发布包：10 个 canonical 合同 JSON（content atoms、visual direction、asset manifest、design plan、design plan QA、render manifest、render QA、visual critique、content lock、final policy attestation）、`pages/*.png`、`contact-sheet.png` 和 `publish-attestation.json`。导出前会重开 Final Guard、Human Review 决定和页面/contact/素材字节并重算哈希；导出采用 staging + 原子提升，不覆盖已存在的 canonical 包。输出供人工发布和复核，不包含对小红书平台的自动登录、上传或发布动作。

## 动态视觉生产（llm_scene_v4）

视觉阶段把设计权交给 LLM，同时保留内容锁、结构化 schema、素材安全、确定性 QA、Chromium 渲染、最终人工审核和本地发布边界。关键产品决策：

- **六个 family 是参考视觉 DNA，不是固定页面模板**：`pink_red`、`deep_teal`、`soft_pink`、`coral_impact`、`green_catalog`、`white_quote`。一套 carousel 只选一个 family；每页可在该 family 内自由改变构图、颜色比例、留白、装饰和信息密度。`FamilyStyleProfile` 只描述视觉情绪、色相/明度/饱和度范围、字体角色、装饰语言和参考图，不包含固定 DOM、坐标、archetype layout 或可执行模板代码。
- **语义建模 + 视觉作者化主导分页**：`semantic_modeling` 建立 `SemanticContentModelV4`，`visual_authoring` 一次性输出 `CarouselNarrativeV4`、`PageBriefSetV4` 和 `VisualDirectionPlanV4`，包含唯一 family、5–18 页、整套 art direction、每页目的/密度/视觉任务、页面节奏和素材 directive。页数由内容决定，**不是固定 5–7 页**。
- **Composition Grammar + 通用 scene→HTML 编译器**：`composition_planning` 为每页选择八种 grammar 之一，`layout_compiler` 用确定性 solver 生成合法 scene graph（`text`/`image`/`shape`/`line`/`icon` 原语）；`generic_scene_renderer` 编译成受控 HTML/CSS，再用 Chromium 生成 1080×1440 PNG 和 contact sheet。只有一个编译器，**没有 family-specific 布局分支**。
- **素材搜索 + 生成**：`asset_resolver` 按 `AssetDirective` 执行 `licensed_search`/`llm_generation`/`search_then_generate`/`generate_then_search`/`none` 策略；图片生成走 Gemini `gemini-3.1-flash-image`（Developer API `GEMINI_API_KEY`、`GEMINI_VISUAL_MODEL`）。
- **AI 来源仅内部**：生成模型、prompt 和 AI provenance 只写入 `AssetManifestItem.internal_provenance`，**绝不进入页面可见文字或 PNG**；用户在上传平台时统一完成 AI 内容标注。
- **图片不携带免责声明**：图片中不得自动加入“AI 生成”“示意图”“仅供参考”或任何合规/免责声明文字。
- **硬 QA 与审美复核分离**：Design Plan QA 和 Render QA 是确定性硬门；Visual Critic 是审美复核，最多自动修订两轮，之后可带 `visual_needs_attention` 进入 Human Review。审美评分可由人工显式覆盖，硬 QA 永远不能被覆盖。

## 旧 checkpoint 边界

旧 v1/v2/v3 checkpoint 不属于当前生产恢复面，`src/editorial_carousel/legacy.py` 仅保留
历史兼容代码和断言，不在新 run 或恢复路径中迁移旧状态。未知版本 fail-closed。用户可在
确认不再需要后自行删除旧 checkpoint；系统不会替用户迁移、重建或转换旧状态。

当前 v4 CLI 不接受旧 checkpoint 作为恢复目标。不得把旧状态转换成 v4，也不得通过
新 run 绕过旧 checkpoint 的故障处理。

## 默认离线与 live smoke

默认测试离线，不调用真实素材 provider、Gemini 或远程 Chromium 能力。需要时通过显式环境变量启用：

- `RUN_LIVE_ASSET_PROVIDER_TESTS=1`：Pexels/Unsplash 真实搜索。
- `RUN_LIVE_VISUAL_AI_TESTS=1` 配合 `GEMINI_API_KEY`：Gemini 结构化视觉与图像生成。

这些 live smoke 不进入默认离线验证门。

## 版本选择与 llm_scene_v4（当前生产）

`llm_scene_v4` 是当前唯一的新 production run 路径。正常 CLI 不提供
`--visual-workflow` 或 `--shadow-v4-from`，也没有 `--campaign` 参数；`--campaign`
只存在于 `tests/integration/render_v4_shadow_review.py`，仅供另行授权的 G4 shadow 比较工具
使用。registry 中的 v4 身份在 checkpoint 之前确定，并在恢复时保持不可变。项目所有者已
授权在没有 comparative baseline 的情况下直接 cutover；G4 比较战役未执行、未通过，不能
被文档或离线工具就地宣称通过。

正常新建入口固定为：

```bash
python main.py --new --domain beauty --subdomain skincare --focus_keyword "夏季防晒"
```

### checkpoint 之前的版本选择

`src/editorial_carousel/workflow_selection.py` 在读取任何 checkpoint 之前解析不可变的工作流身份：registry 行是权威来源；新 run 固定选择 `llm_scene_v4`，已存在的 thread 不能切换版本或 run mode（mismatch fail-closed）。v4 checkpoint 不得回退到 v3 图。

### v4 视觉链

```text
assembler -> copy_review -> content_atomizer -> content_lock_builder
-> semantic_modeling(Q0) -> visual_authoring(Q1) -> asset_resolver
-> composition_planning -> layout_compiler -> design_plan_qa(Q2)
-> generic_scene_renderer -> render_qa(Q3) -> visual_critic(Q4)
-> review_workspace_builder -> human_review -> final_policy_guard
-> content_writer(production) | shadow_artifact_writer(shadow)
```

- **Q0–Q3 是硬门**，全部从当前合同与字节重新计算；类型化修订边界（Task 14）拥有全部修复重入：所有层同一 fingerprint 最多进行两轮修复，第三次出现即耗尽；LAYOUT 依次使用 REFLOW 和预批准的 CHANGE_GRAMMAR。Q0–Q3 修复耗尽时中断，Q4 自动修复耗尽后进入人工审核；高级 CLI 的既有候选修订在预算耗尽时中断；终端视觉 NO 开启新的人工候选及其独立预算。预算持久在 checkpoint 状态里，v4 恢复**不重置**失败预算。
- **八个 Composition Grammar**（`editorial_hero`、`comparison_grid`、`step_flow`、`diagnostic_matrix`、`checklist`、`evidence_card`、`image_annotation`、`summary_closing`）各有独立确定性 solver，全部通过真实 Chromium 渲染与独立 Q3。
- **Review Workspace**（`review_workspace_builder`）在 Human Review 中断之前构建：`build_review_workspace` 把整套 Q0–Q4 证据、页面 contact sheet 和素材证据写进 revision 目录的 `review/`，外部授权引用 `ReviewWorkspaceReferenceV4` 持久在 state——review 文件系统永远不能自我授权。
- **Human Review 五种动作**（APPROVE/AESTHETIC_OVERRIDE/REQUEST_REVISION/REJECT_OR_REPLACE_ASSET/VISIBLE_COPY_EDIT）都从不可信 intent 派生、追加 append-only 决定记录，并在路由前经 `verify_human_review_decision` 重开决定记录、workspace、Q0–Q3 与全部页面/contact/素材字节。
- **双终端**：production 走 `content_writer`（写记忆/Chroma，发布包由 CLI 在终端 checkpoint 后经 v4 exporter 导出）；shadow 走 `shadow_artifact_writer`，把非发布评估 bundle 写到 `outputs/shadow/`（`shadow-manifest.json` 标记 `run_mode=shadow`、`publishable=false`），**绝不触碰** publish root、记忆或 Chroma。

### v4 人工审核 CLI

文案及视觉审核都在终端显示经验证的预览 URI，接受 YES 或 NO；NO 必须提供反馈，取消后可用 `--resume RUN` 继续。文案 NO 回 R2 并重新审核；视觉 NO 开启新的人工修订轮次。视觉 Q4 失败时会列出问题并明确提示 YES 接受问题。非交互模式保留等待状态。

视觉审核也可选用本地 review CLI（graph-free，只读 checkpoint）：

```bash
python main.py --review-materialize <run>  # 从 checkpoint 物化/验证 workspace
python main.py --review-show <run>      # 打印 review/index.html 的 file:// URI
python main.py --review-submit <run> --review-intent intent.json > reference.json
python main.py --review-verify <run> --review-reference reference.json  # 重开全部字节验证
python main.py --resume <run> --review-reference reference.json  # 通过既有决定恢复图
```

使用此高级路径恢复已提交决定时需要同一个外部 reference 文件。`review/decision.json` 只是可变 UI intake，不是授权根；提交边界先以 no-replace 方式封存 revision root 下的 `human-review-intent.json`，再追加唯一的 `human-review-decision.json`。恢复时 Human Review 会重开决定、封存 intent 和 action-specific payload/hash（包括 asset rejection 与 visible-copy 结果），然后生成普通 route/state patch，不会第二次追加决定。无人工等待的 v4 中断仍可按普通
`--resume`/`--thread-id` 恢复。

shadow 评估只能由受控离线工具创建；正常生产 CLI 不提供 `--campaign` 或跨版本派生参数。

### 发布门与回滚

- **G0** 基线 fixture replay / legacy 隔离 / shadow 隔离；**G1** timeout/retry/resume/crash 注入；**G2** Composition Grammar 真实渲染过硬 QA；**G3** 已知坏页被拦截、已审核字节即发布字节；**G4** shadow 盲评（≥10 主题、≥75 页、≥80% better-or-equal、零 critical 回归、尝试/修订/时延预算内，阈值预声明在 `tests/fixtures/llm_scene_v4/quality_manifest.json` 且调用方不可放宽）；**G5** v4-only 入口、Human Review 恢复、现有 SQLite/Chroma schema 兼容、发布导出、文档、回滚演练和全套验证。G0–G3 已离线通过；G4 未执行、未通过，本次直接 cutover 由项目所有者授权且没有 comparative baseline；G5 已完成并有 clean-room 和全套离线测试证据。
- **回滚**：先设置 `XHS_AGENT_DISABLE_NEW_RUNS=1`，保留并继续处理已有 v4 checkpoint；再部署上一个已验证的 v4 release（或恢复本次 v4 release 的默认选择器）。回滚只影响未来新 run，已有 v4 checkpoint 继续用 v4 图恢复。回滚**绝不切换到 `llm_scene_v3`**，不删除或迁移状态；恢复新 run 前须在临时 registry/checkpoint 上完成 `--new` 被拒绝、`--runs` 可用和 v4 resume 可用的离线演练。

v3 graph/nodes/contracts 的物理删除、旧 checkpoint 迁移边界的清理和 v3-only tests 的退休不属于本次 cutover；这些是独立的后续计划。

### 恢复与重入保证

视觉有效修订推进独立工作 revision，失败指纹预算随 checkpoint 保留；同一指纹允许两轮修复，Q4 耗尽后带注意事项进入审核。记忆与发布重入验证已存在的记录和字节，匹配时复用，冲突时停止，不覆盖证据。已验证的批准恢复无需模型密钥；需要模型调用的修订仍需对应密钥。
