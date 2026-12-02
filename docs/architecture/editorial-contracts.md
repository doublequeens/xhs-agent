# 编辑图文契约

## 当前生产边界

当前新 run 固定使用 `llm_scene_v4`。v4 视觉链用冻结 Pydantic 契约连接内容原子化、语义建模、视觉作者化、素材、构图、布局、渲染、审美复核、人工审核、Final Guard 和发布。契约自绑定 `canonical_sha256`；每个消费边界会从 canonical JSON 重建模型并重算哈希，不仅依赖 LangGraph 序列化后的对象身份。

## Producer / consumer

| Contract | Producer | Consumer | Required invariant |
| --- | --- | --- | --- |
| `ContentAtomSetV4` / `VisibleCopyProjectionV4` | `content_atomizer` | `content_lock_builder`、Q0/Q1、workspace、publish | 标题、封面、正文、列表和步骤等可见文字逐字符投影；表格/步骤结构保留；每个 atom 可独立验证。 |
| `ContentLock` | `content_lock_builder` | Q0–Q4、review、Final Guard、publish | 锁定所有可见源文并绑定 `content_atom_set_sha256`；任何可见文案变更使所有下游视觉契约失效。 |
| `SemanticContentModelV4` + Q0 | `semantic_modeling` | `visual_authoring`、Q2、workspace、publish | fragment 与 atom 逐字符一致；文字守恒、语义边界和哈希都是硬门。 |
| `CarouselNarrativeV4` / `PageBriefSetV4` / `VisualDirectionPlanV4` + Q1 | `visual_authoring` | `asset_resolver`、composition、Q2、workspace、publish | 全局节奏、每页语义任务、fragment 归属、密度预算、唯一 family 和素材 directive 全部类型化；每个 fragment 全局精确出现一次。 |
| `AssetManifest` / `AssetResolutionResult` | `asset_resolver` | composition、layout、Q2/Q3、review、publish | directive → manifest item → 渲染字节三级绑定；provider、许可、containment、no-follow、事务和 SHA-256 检查全部通过。 |
| `LayoutProgramV4` | `composition_planning` | `layout_compiler` | 每页选择八种 Composition Grammar 之一，区域、关系和约束为类型化输入，solver 不允许任意 HTML/CSS/JavaScript。 |
| `CarouselDesignPlanV4` / `DesignPlanQAResultV4` (Q2) | `layout_compiler` / `design_plan_qa` | renderer、Q3、workspace、publish | scene graph 只包含批准的 text/image/shape/line/icon 原语；Q2 重算 Q0/Q1、几何、密度、对齐和层级策略，阈值不可由调用方放宽。 |
| `RenderManifestV4` / `RenderQAResultV4` (Q3) | `generic_scene_renderer` / `render_qa` | critic、workspace、publish | revision-root 相对路径；每页 PNG/DOM/字体/文字/素材证据哈希绑定；Q3 从最终文件独立重算。 |
| `CarouselAestheticEvaluationV4` (Q4) | `visual_critic` | Human Review、publish | 页级和整套审美评估绑定源哈希；Q4 独立于 Q0–Q3，审美覆盖不能覆盖硬门。 |
| `ReviewWorkspaceManifestV4` / `ReviewWorkspaceAnchorV4` / `ReviewWorkspaceReferenceV4` | `review_workspace_builder` | Human Review、review CLI、Final Guard、publish | workspace 是不可变评估树；anchor 绑定整棵树的字节；只能从 checkpoint 携带的外部 reference 进入授权边界。 |
| `HumanReviewIntentV4` / `HumanReviewDecisionV4` / `HumanReviewDecisionReferenceV4` | review 决定边界 | 路由助手、Final Guard、publish、review CLI | intent 是有界且不可信的输入；终局决定为 append-only，绑定全套契约、页面、contact sheet、素材和 action-specific payload 哈希。 |
| `FinalPolicyAttestationV4` / `PublishAttestationV4` | Final Guard / `src/publishing/v4_artifacts.py` | publish | Final Guard 重验审核决定和所有字节；publish attestation 固定 `workflow_version=llm_scene_v4`，绑定十个 canonical 输出契约及每个 PNG/contact-sheet 哈希。 |
| `ShadowManifestV4` | `src/publishing/shadow_artifacts.py` | G4 评估工具 | `run_mode=shadow`、`publishable=false`；不携带 publish attestation，不触碰 production 记忆或 publish root。 |

## 可见文字与视觉约束

- 视觉阶段只能换行、分组、强调和按语义边界分页；不得新增、删除、改写、缩写或替换 `ContentAtomSetV4` 中的可见文字。
- 每套 carousel 只使用一个 family，页数为 5–18，由 `visual_authoring` 根据内容决定。六个 family 是视觉 DNA，不是固定 DOM、坐标、页序或模板分支。
- 只有通过 provider、许可、路径、no-follow、事务和字节哈希检查的素材可进入 renderer。未解析的 optional directive 作为显式证据保留，下游不得引用它；required directive 无法解析时中断当前候选。
- AI 模型、prompt 和 provenance 只写入 `internal_provenance`，绝不进入页面可见文字或 PNG。页面也不会自动添加“AI 生成”“示意图”或免责声明。

## Human Review 决定边界

assembler 后的文案审核绑定标题、封面、正文、话题和预览字节；拒绝后经 R2 和 assembler 重新审核。视觉 Human Review 在 Q0–Q3 硬门和 Q4 审美复核之后进行。决定路由是闭集：

| Action | Required intent fields | Route | Invalidation |
| --- | --- | --- | --- |
| `APPROVE` | 无 | `final_policy_guard` | 无 |
| `AESTHETIC_OVERRIDE` | `rationale`，且 Q4 必须未通过 | `final_policy_guard` | 只记录显式审美覆盖，不覆盖硬门 |
| `REQUEST_REVISION` | `feedback` | `revision` | 保留已验证 Q0–Q4 以派生 typed revision，先清除 review/final 槽位；revision 再失效依赖工件并决定重入层 |
| `REJECT_OR_REPLACE_ASSET` | `asset_ids` + `rationale` | `asset_resolver` | 保留签名路由 `asset_resolver`；graph bridge 重新验证决定并派生新的 ASSET revision，再由 revision 失效依赖工件并进入 resolver |
| `VISIBLE_COPY_EDIT` | `visible_copy_payload` | `r2_compliance` | 用公共 invalidation seam 清除 atoms 和所有 v4 视觉/review/final 契约，将合并后完整 package 作为 R2 输入 |

`review/decision.json` 只是可变 UI intake，不是授权根。提交边界会先重验 workspace 和 Q0–Q3 源，再以 no-replace 方式把 canonical intent 封存到 revision root 下的 `human-review-intent.json`，最后追加唯一的 `human-review-decision.json`。相同 intent 可在封存后的崩溃窗口安全重试；不同或并发的终局 intent 在改变已有决定前 fail-closed。

`--resume RUN --review-reference reference.json` 不会再次提交 intent。恢复边界会重开封存 intent、append-only 决定、workspace reference、Q0–Q3、全部页面/contact/素材字节，并核对 asset rejection 或 visible-copy payload/result 哈希后才生成路由。路由 evidence 是审计传输，不是授权 capability。

## 修订、Final Guard 和中断

- Q0–Q3 失败必须进入统一 `revision` 节点或中断，不允许构造默认页面、放宽阈值或回退旧 renderer。
- `NormalizedFailureV4` / `RevisionRequestV4` / `RevisionEventV4` 持久 fingerprint、重入层、允许操作和 append-only lineage。所有层同一 fingerprint 最多两轮修复，第三次出现即耗尽；LAYOUT 第一轮 REFLOW，第二轮使用 Page Brief 预批准的备选 grammar。Q0–Q3 修复耗尽时中断，Q4 自动修复耗尽后进入人工审核；高级 CLI 既有候选修订在预算耗尽时抛 `VisualExecutionInterrupted`；终端视觉 NO 开启新的人工候选和独立预算。预算随 checkpoint 持久，v4 resume 不重置。
- Q4 只是审美复核。审美失败可按 typed revision 修复；预算耗尽后带 `visual_needs_attention` 进入 Human Review。
- Final Guard 可接受显式 `AESTHETIC_OVERRIDE`，但必须拒绝任何未通过的 Q0–Q3、素材安全、内容哈希、审核字节或合规检查。

## 发布与旧版本边界

production 导出保留十个 canonical JSON 文件名：`content_atom_set.json`、`visual_direction_plan.json`、`asset_manifest.json`、`carousel_design_plan.json`、`design_plan_qa.json`、`render_manifest.json`、`render_qa.json`、`visual_critique.json`、`content_lock.json`、`final_policy_attestation.json`，另加 `publish-attestation.json`、页面 PNG 和 contact sheet。中间契约仍是 checkpoint、workspace 和 Final Guard 的必需证据，不因未单独导出为上述文件名而可省略。

旧 v1/v2/v3 checkpoint 不属于当前恢复面，未知或旧版本 fail-closed，系统不迁移、转换或重建它们。物理 v3 源码和 v3-only 测试的删除是独立的后续退役工作；它们不得被正常 CLI 导入或选择。

G4 shadow 比较战役尚未执行或通过，当前没有 comparative baseline。项目所有者已授权直接切换到 v4；该授权不改变任何硬 QA、Human Review、Final Guard 或事先声明的 G4 阈值。
