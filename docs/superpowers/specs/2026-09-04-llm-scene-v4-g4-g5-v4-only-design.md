# llm_scene_v4 G4/G5 收口与 v4-only 切换设计

**日期：** 2026-09-04
**状态：** 设计已由项目所有者批准；实现尚未开始
**范围：** 先补齐 G4 shadow 质量门与 G5 cutover/持久化验证，再另行退役 v3 代码和旧 checkpoint

> **2026-09-07 所有者执行顺序更新：** 所有者要求合并已有 G4 工具修复并直接采用 v4
> 正常创作，不再以补齐 v3 基线和完成对比盲评作为默认启用 v4 的前置条件。
> 下文的 G4→G5 人工审批顺序保留为历史设计，现由此决定覆盖。G4 对比评估仍未执行、
> 未通过，不伪造其报告或审批；现有阈值保持原值，日常创作不需要 baseline 或 `--campaign`。
> G5 的数据适配、硬 QA、已验证人工审核、Final Guard、恢复预算和离线验收仍必须完成。
> 不自动运行付费 campaign、不删除现有状态文件；v3 文件的物理退役仍是独立阶段。

## 1. 背景与决策

当前 `llm_scene_v4` 已通过 G0–G3 离线门，但 G4/G5 仍不具备可信的可执行闭环：

- G4 campaign CLI 仍是占位实现；离线比较把同一张历史图片同时作为 v3/v4。
- 质量语料只有 2 个主题、19 页，未达到 10 个主题、至少 75 页的预声明门槛。
- 盲评工具会按较小页数静默截断，跨 case 的 page ID 也不唯一。
- Release Gate 接受调用方填写的聚合数字，没有从不可变 campaign 证据推导结论。
- G5 文档给出的显式 v4 新建命令与 CLI 互斥规则冲突。
- v4 production 复用 v3 `content_writer`，测试只验证节点被调用，没有验证 v4 数据真实写入
  SQLite 和 Chroma 后的语义完整性。
- 原回滚策略依赖把新任务切回 v3，与最终 v4-only 目标冲突。

项目决定采用以下迁移策略：

1. v3 只保留为 G4 的冻结质量基线，不再作为 campaign 的运行时依赖。
2. G4 的新生成全部走 v4 shadow，输入为冻结的 assembler/publish-package 内容副本。
3. G5 保持现有关系型数据库表和 Chroma metadata schema，不迁移业务数据；新增严格的
   v4 `ContentRecord` 适配边界和真实写入测试。
4. G4/G5 通过后默认和正式生产全面切到 v4。
5. 旧 checkpoint 不迁移。v3 graph、selector、legacy checkpoint 兼容与相关测试的物理删除是
   G4/G5 之后的独立退役阶段，避免在质量基线尚未固化时破坏对照证据。

## 2. 目标

### 2.1 G4

- 提供真正可执行、必须显式授权的 credential-backed campaign 命令。
- 使用至少 10 个不同 beauty/skincare 主题，生成至少 75 张 v4 页面。
- 使用冻结 v3 基线工件和新生成 v4 shadow 工件进行匿名人工盲评。
- better-or-equal 比例至少 0.80，且 v4 相对基线没有任何不可发布的 critical regression。
- 每个 candidate 的 provider attempts、审美修订和单请求时延均在预声明预算内。
- 所有 Gate 数字从哈希绑定的原始证据推导，调用方不能直接提交聚合数字让 Gate 通过。
- 只提交脱敏聚合报告；图片、模型 payload、身份映射和人工原始决定不提交 Git。

### 2.2 G5

- `python main.py --new ...` 创建 v4 production run；正常运行不需要 `--campaign`。
- v4 checkpoint 只由 v4 graph 恢复，恢复不会重置 revision/failure budget。
- v4 production 通过专用适配器写入现有 SQLite 和 Chroma schema。
- shadow/campaign 永远不写 `outputs/publish/`、`data/xhs_memory.db` 或 `data/chroma`。
- 完成文档、clean-room 启动、恢复、人工审核、导出、数据库写入和回滚演练。

## 3. 非目标

- 不兼容、不转换已有 v1/v2/v3 checkpoint。
- 不修改现有 `memory/schema.sql` 的业务表结构。
- 不修改 Chroma collection 名称或既有 metadata 字段集合。
- 不自动登录、上传或发布到小红书。
- 不用自动 Critic 代替 G4 的人工盲评结论。
- 本阶段不直接删除 v3 源码；物理退役必须在 G5 证据通过后单独执行和验证。

## 4. 术语与信任边界

### Frozen baseline bundle

每个 G4 case 的只读 v3 对照包，至少包含：

- assembler/publish-package 的规范内容副本；
- v3 页面 PNG 与 contact sheet；
- 页面顺序、图片字节 SHA-256 和 bundle 总体 SHA-256；
- domain/subdomain、case ID 和基线生成版本。

baseline 可以在 G4 准备阶段从已有完成包提取；不足 10 个时允许在 v3 退役前一次性生成。
一旦 campaign manifest 冻结，后续 G4 执行不再加载 v3 graph、v3 checkpoint 或 v3 registry run。

### V4 shadow candidate

从 baseline 中的规范内容副本直接初始化的 v4 `run_mode=shadow` run。它执行完整 v4 视觉链和
Human Review，但终端只能是 shadow exporter。

### Campaign evidence

一次 G4 战役的 append-only 本地证据树。所有结构化文件使用 canonical JSON 和 SHA-256
相互绑定；Gate evaluator 只接受证据树，不接受调用方传入的最终比例、主题数或最大值。

### Public blind package

交给评审者的匿名材料，只出现 case 的不透明编号、`A/B` 和图片；不得出现 workflow version、
真实路径、模型/provider、主题明文、run ID 或 private identity mapping。

## 5. G4 campaign 输入

新增独立的 campaign manifest 合同，核心字段如下：

```text
CampaignManifestV4
├── campaign_id
├── thresholds_sha256
├── cases[]
│   ├── case_id                       # 全局唯一
│   ├── domain = beauty
│   ├── subdomain = skincare
│   ├── source_contract_path
│   ├── source_contract_sha256
│   ├── baseline_bundle_path
│   ├── baseline_manifest_sha256
│   └── baseline_page_sha256[]
└── canonical_sha256
```

约束：

- `case_id` 唯一；page identity 使用 `<case_id>:<page_id>`，不能只使用 `page-1`。
- 至少 10 个 case，且主题语义互异。
- manifest 绑定现有 `quality_manifest.json` 中的预声明阈值，不能由 CLI 参数降低。
- source contract 必须通过与 v4 `content_lock_builder` 相同的 publish-package 校验边界。
- baseline 页面和 source contract 的每个字节必须在执行前重验。

## 6. G4 执行接口

保留 `--campaign`，但它只属于评估脚本：

```bash
python tests/integration/render_v4_shadow_review.py \
  --campaign \
  --manifest <campaign-manifest.json> \
  --output outputs/campaign/<campaign-id>
```

`--campaign` 是真实 API/配额调用的显式安全开关。没有该参数时，脚本只运行离线语料校验和
盲评包构建测试。它不是 `main.py` 参数，也不参与正常 production workflow。

执行顺序：

1. 验证 campaign manifest、threshold hash、全部输入路径 containment 和文件哈希。
2. 为每个 case 创建独立 v4 shadow run，并把冻结 source contract 作为 assembler 后的规范输入。
3. 执行 v4 视觉链；需要 Human Review 时记录 WAITING_HUMAN，并允许分批继续。
4. 从 checkpoint state、Attempt Ledger、shadow manifest 和实际图片提取运行证据。
5. 生成 public blind package 和分离的 private identity mapping。
6. 人工完成全部 case 的决定后，锁定决定文件并生成 Gate report。

失败必须 fail closed：单个 case 失败仍保留其原始异常和 attempt evidence，但整个 G4 不得通过。
campaign 可以从已完成 case 继续，不能覆盖已有终局证据或重置 v4 budget。

## 7. 盲评模型

v3/v4 都允许动态页数，因此不再按数组下标取较小值生成页面一对一比较。每个 case 的公开评审
材料包含：

- A、B 两套完整 contact sheet；
- A、B 各自的全部单页图片；
- 页数，但不暴露版本；
- carousel 级决定：`A_BETTER | B_BETTER | EQUAL`；
- 可选的逐页 critical issue，引用匿名 side + page ordinal。

better-or-equal 以 **case/carousel** 为统计单位：若 v4 被判更好或相当，该 case 计入分子。
页面数门槛按全部 v4 页面计数。critical regression 仍按页面判定：只要存在“基线可发布而 v4
不可发布”的页面，整个 G4 失败。

公开包和私有映射必须写入不同目录：

```text
outputs/campaign/<campaign-id>/
├── blind/<case-id>/...
├── decisions/<case-id>.json
└── raw/
    ├── identity/<case-id>.json
    ├── runs/<case-id>.json
    ├── attempts/...
    └── gate-evidence.json
```

任何 `blind/` 文件出现 `llm_scene`、真实路径、run ID、provider/model 或 private mapping 都视为
构建失败。

## 8. Gate 推导

把当前以多个标量参数调用的 `evaluate_release_gate(...)` 收紧为证据驱动接口：

```text
evaluate_release_gate(quality_manifest, campaign_evidence) -> ReleaseGateResult
```

evaluator 必须自行验证并推导：

- unique topic count；
- v4 page count；
- carousel-level better-or-equal ratio；
- critical regressions；
- 每个 candidate 的最大 attempts；
- Attempt Ledger 中每次请求的 wall-clock latency/terminal status；
- revision history 中的最大 aesthetic revision 数；
- critic calibration 的 case-qualified 页面决定及重复稳定性；
- campaign evidence 的所有引用哈希。

缺字段、重复 ID、额外未登记 case、哈希不一致、未完成决定、超预算请求或清理状态未知都必须
使 Gate 失败。CLI 不提供覆盖阈值的参数。

G4 通过条件保持不变：

- `topics >= 10`
- `v4_pages >= 75`
- `better_or_equal_ratio >= 0.80`
- `critical_regressions == 0`
- `max_attempts_per_candidate <= 14`
- `max_aesthetic_revisions <= 2`
- `max_request_ms <= 60000`，且 timeout 后 worker 清理有终局证据
- critic calibration 通过且重复决定稳定

## 9. G5 v4 production CLI

G4 人工批准后，正常新任务的唯一生产图是 v4：

```bash
python main.py --new --domain beauty --subdomain skincare --focus_keyword "..."
```

设计要求：

- `--new` 直接以 `workflow_version=llm_scene_v4, run_mode=production` 原子创建 registry 行。
- `--visual-workflow` 和 `--shadow-v4-from` 从正常用户命令面移除；前者在 v4-only 下没有选择意义，
  后者依赖 v3 checkpoint，改由 G4 campaign 的 source-contract seed 取代。
- `--resume` 只恢复 registry 中的 v4 run；缺 registry 身份或旧 checkpoint 明确报“不受支持”，
  不做猜测或迁移。
- v4 graph/checkpointer 公共设施不能继续从 `src.graph` 的 v3 模块反向导入；G5 或后续退役前将
  checkpoint factory/常量移动到中性模块。
- `--campaign` 永远不加入 `main.py`。

## 10. V4 到现有数据库 schema 的适配

新增明确的 v4 record builder/terminal writer，不再让 v4 graph 依赖带有 v3 语义的
`node_p_content_writer`。数据库 I/O 和补偿语义可以复用现有 `XHSMemoryManager`。

映射如下：

| 现有字段 | v4 来源 |
| --- | --- |
| topic/topic_id/angle/angle_id/title/content/hashtags | 最终 `publish_package` |
| domain/subdomain/content_intent/risk/profile_version | 现有 domain/topic metadata |
| compliance_status | 最终 R2 compliance audit |
| image_paths | `ArtifactPaths.revision_root` + 已验证 `RenderManifestV4.pages[].path` |
| card_count/page_count | `len(RenderManifestV4.pages)` |
| template_family | `VisualDirectionPlanV4.template_family` |
| direction_signature | `VisualDirectionPlanV4.canonical_sha256` |
| design_signature | `CarouselDesignPlanV4.canonical_sha256` |
| density_summary | 每页 `PageScene` 中 TextElement 数量 |
| color_summary.palette | `FamilyTokensV4.palette` |
| color_summary.page_backgrounds | 每页 `CompiledPageV4.scene.background` |
| metadata_json | 原内容合同 + `workflow_version=llm_scene_v4` + v4 terminal contract hashes |

约束：

- 不新增或重命名 `contents` 表列。
- Chroma collection 仍为 `xhs_contents`，document/embedding_text 的构造保持不变。
- Chroma metadata 保持当前简单标量字段集合；v4 内部复杂合同不写入 Chroma metadata。
- SQLite 写成功而 Chroma 写失败时，继续执行现有补偿删除；原始向量异常为主异常。
- writer 必须先重验 v4 Final Guard、全部必需合同和图片路径，再构造 `ContentRecord`。
- `image_paths` 必须是可解析、经过 containment/hash 检查的实际页面文件，不存无法脱离 revision
  root 解释的裸相对路径。

## 11. 持久化验收测试

新增真实边界测试，而不是 sentinel-only 测试：

1. 使用临时 SQLite 初始化当前 `memory/schema.sql`。
2. 使用真实 v4 terminal state 构造并写入 `ContentRecord`。
3. 用 fake/in-memory Chroma adapter 捕获 upsert，验证 document、ID 和 metadata schema。
4. 重新读取 SQLite 行，验证内容字段、v4 视觉签名、JSON 字段和图片路径。
5. 模拟 Chroma 失败，验证 SQLite 补偿删除和主异常保留。
6. shadow terminal 测试注入会立即失败的 DB/vector adapter，证明二者不会被调用。
7. 对 `memory/schema.sql` 做 schema snapshot，证明 G5 没有业务列变更。

## 12. G5 回滚

v4-only 后不再以 v3 selector 作为回滚机制。回滚对象是“发布版本”，不是“进行中 run 的图身份”：

- 暂停创建新 run；
- 将代码回退到上一个通过 G4/G5 的 v4 release；
- 保留失败 v4 checkpoint、Attempt Ledger、artifact 和 review evidence；
- 进行中的 v4 run 不能换图，只能由兼容的 v4 release 恢复或保持中断；
- 不把 v4 state 转换成 v3 state。

回滚演练至少覆盖：新 run 禁用、旧 v4 run 恢复、shadow 不写正式存储、失败证据仍可读取。

## 13. 实施顺序

### G4-A：评估合同和离线失败测试

- campaign manifest/evidence/decision 合同；
- case-qualified page identity；
- 不同页数的完整 carousel 盲评；
- public/private 泄漏测试；
- evidence-derived Gate，删除可伪造的聚合标量入口。

### G4-B：v4-native campaign runner

- 从 source contract 初始化 v4 shadow，不加载 v3 checkpoint；
- 支持逐 case 执行、WAITING_HUMAN、恢复和证据采集；
- `--campaign` 真实执行，默认模式仍完全离线；
- 生成 blind workspace、private mapping 和 gate evidence。

### G4-C：正式人工战役

- 固化至少 10 个 frozen baseline cases；
- 经项目所有者批准后使用真实 Gemini/provider 配额运行；
- 完成人工盲评并生成脱敏报告；
- Gate 失败则停留在 G4，修复具体问题后用新 campaign ID 重跑，不能降低阈值。

### G5-A：CLI 与默认生产

- 修复 registry 创建顺序和参数模型；
- 新 run 默认且唯一使用 v4；
- clean-room 验证新建、Human Review、恢复和导出。

### G5-B：v4 persistence adapter

- 实现 v4 `ContentRecord` 映射和 terminal writer；
- SQLite/Chroma 兼容、补偿和 shadow 隔离测试。

### G5-C：文档、回滚和全量验证

- 更新 README、架构、合同、持久化和 AGENTS 文档；
- 执行 v4-only rollback drill；
- 运行聚焦测试、全套 `pytest -q`、compileall 和 `git diff --check`。

### Post-G5：v3 物理退役

- 删除 v3 graph、视觉 nodes/contracts、selector 分支和 legacy checkpoint migration；
- 删除/重写只验证 v3 恢复的测试；
- 清理文档中的当前态 v3 描述，历史 spec/报告保留；
- 用户自行删除旧 checkpoint；代码不执行自动批量删除。

## 14. 完成定义

只有同时满足以下条件，才可宣布 G4/G5 完成：

- G4 campaign 工具不再包含占位分支或手工伪代码步骤。
- 至少 10 个主题、75 张 v4 页面形成完整哈希证据。
- 人工盲评和 critic calibration 通过所有预声明门槛。
- 人工批准的脱敏 G4 报告已生成。
- `python main.py --new ...` 创建并运行 v4 production。
- v4 production 使用真实 writer 成功写入现有 SQLite 和 Chroma schema。
- shadow/campaign 对 publish root、SQLite 内容记忆和 Chroma 保持零写入。
- v4 checkpoint 恢复不重置 budget。
- v4-only 回滚演练通过。
- 全套离线测试、编译和 diff 检查通过；live smoke 仅在显式批准和凭证存在时执行。
