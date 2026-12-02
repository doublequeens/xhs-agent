# 持久化、素材与发布安全

## 本地存储

- `checkpoints.sqlite`：只保存 LangGraph checkpoint 状态。run registry 通过 LangGraph API 读取状态，不能解析该数据库的内部表结构。
- `data/agent_runs.sqlite`：面向 CLI 的运行索引，以 `thread_id` 为唯一键记录 domain、选题、标题、最近节点和错误摘要。`running`、`interrupted`、`awaiting_review` 是可恢复状态；只有终端状态经过导出验证后才记录为完成。
- `data/xhs_memory.db`：结构化内容记忆，`content_writer` 在最终审核和合规检查通过后写入；v4 writer 映射到现有 `contents` 表和迁移后的视觉签名列。
- `data/chroma`：与结构化内容对应的向量记忆，用于后续 domain-scoped retrieval；v4 使用经 Final Guard 验证的 run/candidate/revision 与 attestation 哈希生成稳定 ID，SQL insert-only 并核对内容，向量只新增并核对实际 document/metadata。向量失败时保留 SQL 行和 `v4_vector_recovery_pending` 事件，抛出原始异常链；重试核对并补齐，绝不删除可能已被并发使用的行。旧随机 ID 记录不自动迁移或去重。
- `data/asset_transactions/<run_id>/`：素材解析的事务目录，按 run 派生路径，存放 pending candidate、元数据和 recovery evidence；run ID 来自 `topic_generation_trace.run_id`（或 publish package 身份的稳定哈希）。
- `outputs/publish/<date>-<run_id>-<title>/`：经过验证的本地发布包。所有文件必须留在 publish root 内；不要手工改写 canonical JSON、ContentLock、manifest 或已生成图片。
- `~/.xhs-agent/`：浏览器 profile、下载文件、诊断数据和采集器日志。它属于本机运行状态，绝不能提交到仓库。

v4 的 production writer 继续使用既有持久化 schema：结构化记录写入 SQLite `contents`（包含 `domain/subdomain`、`template_family`、`page_count`、`direction_signature`、`design_signature` 等迁移列），向量记录写入 Chroma collection，使用同一 `content_id`、embedding text 和 domain/subdomain metadata。SQLite 是结构化事实源，Chroma 是 retrieval 索引；向量写入失败时先补偿删除 SQLite 行并保留原始异常。

## 发布包边界（llm_scene_v4）

发布层（`src/publishing/v4_artifacts.py`）从终端状态重新验证 Final Guard、读取已持久化的 v4 合同、重算每个 PNG 字节哈希后，才导出本地发布包。canonical 包内容：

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
├── pages/<NN>-<page_id>.png ...
├── contact-sheet.png
└── publish-attestation.json
```

`publish-attestation.json` 的 `workflow_version=llm_scene_v4`，记录十个合同的 canonical sha256，以及每个 PNG（`pages/*.png` + `contact-sheet.png`）的字节 sha256；attestation 本身作为单独文件写出，不参与它所携带的哈希（无循环依赖）。导出采用 staging + 原子提升：bundle 先写入同级 staging 目录，再原子重命名到 canonical 路径，**绝不手工覆盖已存在的 canonical 包**。AI provenance 只存在于 `AssetManifestItem.internal_provenance`，绝不进入页面可见文字或 PNG。导出的本地文件供人工检查和发布，不会触发小红书上传。

## 外部素材生命周期

素材解析（`src/asset_resolver/`）按 `AssetDirective` 执行允许的来源策略（`licensed_search`/`llm_generation`/`search_then_generate`/`generate_then_search`/`none`），先在受控事务目录中创建 pending candidate 和元数据，再进入安全审核。任何 provider 素材在改变 catalog 或迁移为 approved 前，都必须验证 provider identity、URL/路径要求、目录 containment、no-follow 约束、事务绑定和字节哈希。审批记录要绑定 directive/page/run/素材指纹和安全决定，不能只凭文件名信任。搜索 provider 是 Pexels/Unsplash；图片生成走 Gemini `gemini-3.1-flash-image`（Developer API `GEMINI_API_KEY`、`GEMINI_VISUAL_MODEL`）。

外部素材事务必须保留主异常；清理、回滚或 durability 确认失败时，要保留 recovery journal/backup 路径和可恢复证据，不能用清理异常覆盖最初失败原因。pending/rejected/approved 状态共同构成素材信任边界：只有 `security_status=approved` 的素材能进入 renderer，`human_decision` 在整套 Human Review 前保持 pending。required directive 无法解析时中断当前候选并保留 recovery evidence；optional directive 无法解析时记入 `unresolved_optional_assets`，下游 layout 不得引用其不存在的字节。

## 故障处理

普通超时或人工审核暂停应通过 run registry 和 `--resume` 继续，不要删除 checkpoint、run registry 或素材恢复记录。typed revision 候选耗尽时抛出的 `VisualExecutionInterrupted` 会保留 checkpoint；恢复后 revision history 和失败预算不重置。`WAITING_HUMAN` 可直接用 `--resume RUN` 重新审核经验证的预览；高级 CLI 已提交的视觉决定则使用其经验证的 `--review-reference`。遇到发布导出异常，先读取审计与 recovery 证据，再决定是否重试；不要直接覆盖已生成的 canonical 文件或把未审核外部素材复制进最终 images 目录。

## llm_scene_v4 持久化（当前生产）

### 候选/修订工件存储

v4 视觉工件以 `ArtifactPaths`（`<base>/<run_id>/<candidate_id>/<revision_id>/`）为唯一事务边界，revision 下分 `assets/`、`render/`、`review/`、`artifacts/`。base root 不允许落在 `outputs/` 下；路径对象携带 trusted base 身份（dev/inode）并在每次消费前 `revalidate_artifact_paths` 重钉。渲染 manifest 只存 revision 相对路径；读取一律经 descriptor-relative 验证快照（哈希 + containment + no-follow + nlink）。

### Attempt Ledger 与网关

v4 的结构化语义、创作和审美请求通过 `VisualLLMGateway` 执行；其 `AttemptLedger`（append-only，存 `data/agent_runs.sqlite` 同库）记录网关尝试的状态、时延和结果指纹。生产素材图像通过 `factory.get_image_generation_provider` → `GeminiImageGenerationProvider`，使用适配器自身的有界重试，不保证具有网关尝试记录。失败预算（同一 revision fingerprint 重复次数）持久在图状态，v4 `--resume` 不重置失败计数。

### Review Workspace 与 review CLI

`review/` 是不可变评估树（HTML 索引、页面对比、素材证据、Q0–Q4 报告），发布前先在 staging 验证再原子提升；外部授权引用 `ReviewWorkspaceReferenceV4` 持久在图 state，`review-anchor.json` 绑定完整树指纹。本地 review CLI（`--review-materialize/--review-show/--review-submit/--review-verify`）是 graph-free checkpoint 入口：它以 `mode=ro` 打开 `checkpoints.sqlite`（不 setup、不缓存连接、成功与异常路径都关闭；崩溃写者的 WAL 保持字节不动），从 channel values canonical 重验证全部合同，并只经 checkpoint 携带的外部引用加载 workspace。

`review/decision.json` 是可变 UI intake，不是终局信任根。`--review-submit` 先将验证后的 canonical intent 以 no-replace 方式封存到 revision root 下的 `human-review-intent.json`，再追加单一 `human-review-decision.json`；两者都位于不可变 `review/` 树之外。相同 intent 可安全重试封存后、决定追加前的崩溃窗口；不同或并发的终局 intent 会在覆盖既有证据前 fail-closed。使用高级 CLI 的决定恢复时须把同一个 reference 传给 `--resume RUN --review-reference reference.json`；生产 Human Review 重开 sealed intent、append-only 决定和所有绑定字节，不重复追加决定。

### v4 发布包与 shadow 隔离

production 终端导出（`src/publishing/v4_artifacts.py`）写入十个 canonical 合同文件 + `publish-attestation.json`，目录为 `<date>-<run_id>-<title>`（日期来自审核决定）；重试会查找旧日期包并逐字节验证完整目录，无覆盖地复用；导出时重验 Final Guard、Q0–Q3 聚合与每个页面/contact/素材字节。shadow bundle（`src/publishing/shadow_artifacts.py`）只写 `outputs/shadow/<date>-shadow-<run>-<revision>/`：合同 + 页面 + `shadow-manifest.json`（`run_mode=shadow`、`publishable=false`），永不携带发布 attestation，永不触碰 `outputs/publish/`、`data/xhs_memory.db` 或 `data/chroma`。

### 版本选择、发布门与回滚

- 版本身份在 checkpoint 之前由 `workflow_selection` 解析：registry 行权威，新 run 固定 `llm_scene_v4`，进行中的 run 不能切换版本。正常 CLI 移除了 `--visual-workflow` 和 `--shadow-v4-from`；`--campaign` 仅存在于 `tests/integration/render_v4_shadow_review.py`，供另行授权的 G4 比较工具使用。
- 发布门 G0–G5 见 workflow 文档；G4 比较战役尚未执行或通过，当前 cutover 没有 comparative baseline，但已获项目所有者直接切换授权。盲评证据工具仅用于另行授权的 G4。
- 回滚只部署上一个已验证的 v4 release，只影响未来新 run：已存在的 v4 checkpoint 永远用 v4 图恢复。旧 v1/v2/v3 checkpoint 不支持，用户可自行删除不再需要的旧状态；物理 v3 代码退休是独立后续计划。

### Gemini 生成尺寸

生成素材请求保留 directive 的原始最小宽高，并单独指定与方向一致的 3:4、4:3 或 1:1 比例，
再由生产 factory 的 Gemini adapter 根据 [Gemini 3.1 Flash Image 输出尺寸表](https://ai.google.dev/gemini-api/docs/image-generation)
选择两个轴都满足请求的最小 1K、2K 或 4K 原生输出；无法满足时调用前失败。
较大的最小尺寸可能增加生成成本。实际解码像素仍须满足原 directive 最小宽高和方向，
不通过放大修补。此说明不覆盖独立的 shadow gateway 图像调用路径。
