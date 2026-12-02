# 2026-10-28 运行可靠性审查

审查对象：当前工作区（包含已有未提交修改），基线 HEAD `014453c`。本轮未修改业务实现、未恢复线上任务、未调用真实模型或素材 provider。测试在 `/tmp/xhs-review88.9l2Paf` 等隔离副本中运行。以下发现按生产影响排序；反例“通过”表示成功证明问题存在，不表示实现已修复。

## 任务 88 的确定根因

Registry：run 88，thread `xhs_conversation_20261028T031931_549846eb8ff14ec1b389fd3ac68305b2`，`llm_scene_v4 / production`。最后 checkpoint 为 `2026-10-28T03:51:46.447382+00:00`；registry 在约 10ms 后记录中断。

实际调用链：

```text
title_ranker 完成
  -> decision_engine 已产出 next_node=R1_REFLECTOR
  -> r1_reflector_node:58
  -> DeepSeekModel.execute:40
  -> DeepSeekModel.get_chat_model:35
  -> UnboundLocalError: local variable 'model'
```

`current_node` 仍为 TITLE_RANKER；decision_engine 返回值没有更新该字段。因此界面的“断在”是最后业务标记，而不是可靠的异常节点名。只读加载真实 checkpoint，并用其 decision_output 回放 R1，得到上述异常，尚未发出模型请求。

### F01 · P1 · DeepSeek 客户端创建语句被删除

- 位置：`src/models/deepseek_model.py:31-35`。
- 当前 `get_chat_model()` 在 `_chat_model is None` 时读取 `model`，但没有任何初始赋值。有工具时第 34 行报错，无工具时第 35 行报错。
- `git diff HEAD -- src/models/deepseek_model.py` 明确显示 `model = ChatDeepSeek(...)` 构造块在当前工作区被删除。它不是网络故障或模型输出错误。
- 任意首次使用该适配器都会失败。`tests/test_models.py::test_deepseek_client_has_one_bounded_retry_owner` 已能捕获当前错误。
- 修复方向：恢复有效的客户端构造，保持配置、工具绑定与缓存初始化完整；先跑适配器测试，不需要调整图架构或增加重试。

### F02 · P1 · 内容模型配置在节点和恢复进程间不一致

- 位置：`src/nodes/node_h_r1_reflector.py:52`、`src/nodes/node_i_r2_compliance.py:165`、`main.py:1305-1306`、`src/models/__init__.py:21-35`。
- R1/R2 无条件 `get_model("deepseek")`；即使内容主链选择 glm/gemini，也隐含依赖 DeepSeek。README 的“配置对应 provider 密钥”不能覆盖此真实依赖，缺密钥时会在后段交互索取或失败。
- CLI 只修改进程全局 `_default_provider`；registry/checkpoint 不保存该配置。新进程执行未携带 `--provider` 的恢复会使用默认 glm，而不是原任务的 provider。
- 工厂还把“显式传 glm”和“未传 provider”视为同一种情况。离线替换两个模型构造器后，设置默认 gemini 再调用 `get_model("glm")` 实际得到 gemini。
- 多模型策略可以保留，但应明确各阶段依赖、启动前验证，并让恢复使用原任务的配置；工厂应区分省略参数与显式选择。

### F03 · P1 · LAYOUT 修订请求没有改变布局输入

- 位置：`src/nodes/v4/revision.py:368-381`、`src/graph_v4.py:202-210`、`src/nodes/v4/layout.py:340-389`。
- typed revision 可以要求 REFLOW，但回到 layout_compiler 后，节点仍使用原有 layout_programs、内容、tokens、素材与 revision，不消费修订操作。
- 反例使用真实 composition_planning → layout → revision → layout：注入 RENDER_OVERFLOW 指纹，生成 REFLOW 请求后，前后 plan canonical hash 完全相同。
- 对确定性布局缺陷，这条回路会重复同一输出直到预算耗尽。反例中的失败指纹是合成的，证明修订操作无效果；并未声称样例页面本身发生真实 Q3 溢出。
- 修复方向：为操作实现可观察的输入变化或明确升级到能修改布局/构图的 producing node；不能仅靠清除 QA 结果重编译。

### F04 · P1 · Q4 修订重放同一份失败评分

- 位置：`src/nodes/v4/revision.py:26`、`src/graph_v4.py:209`、`src/nodes/v4/critic.py:183-193`、`src/visual_ai/gateway.py:554-564`。
- AESTHETIC 失败被路由回 visual_critic，期间没有修改页面、plan、图片或评估上下文。
- Gateway 按相同请求指纹复用成功解析的评分，即使该评分的业务结论是不通过。
- 真实 critic → revision → critic 探针：第一次两阶段评分合计调用 worker 两次；修订后仍为两次，没有新调用，critique hash 与失败结论完全一致。
- 预算仍有限，最终可转人工；问题是自动“修订”阶段没有改善设计，不是无限循环或硬 QA 被放行。

### F05 · P1 · 修订未推进工件 revision 身份，素材重入撞文件

- 位置：`src/nodes/v4/revision.py:355-381`、`src/nodes/v4/assets.py:126-155`；初始身份在 `main.py:1338-1340`。
- Revision 节点追加历史事件，但没有更新图状态的 revision_id / revision / parent_revision_id。素材节点因此继续使用原 ArtifactIdentity 和 revision 目录。
- 临时目录探针中，第一次解析 required 生成素材成功；执行 AUTHORING 修订后身份仍为 revision-1，再次解析相同 directive/字节失败。
- 根异常链：`FileExistsError` → `ArtifactBindingError('artifact destination already exists')` → `AssetResolutionError('asset publication failed')` → `VisualProductionInterrupted`。
- 条件：素材已落盘后再次进入 resolver，且新结果命中已有目标（相同 directive 与生成字节）。不能假设每次生成都会更换字节；gateway 缓存恰好可能使其相同。
- 修复方向：统一修订事件、图状态与工件身份的推进；恢复同一事务时校验并复用已有证据，保持 no-replace 边界。

### F06 · P2 · 18 页草稿自动拆分后可能超过合同上限

- 位置：`src/nodes/v4/authoring.py:660-718`。
- 拆分页只检查已输出页数，未预留还没处理的原始页面。合法 18 页输入的前页超载时，可生成第 19 页。
- 反例：27 个独立 fragment，Q0 通过，18 页合法 draft；前页超载。拆分触发 page_count=19 的 Pydantic 错误，节点反馈变成泛化 SCHEMA_INVALID。
- 修复方向：拆分预算计入剩余原始页，无法在 18 页内修复时返回准确的超载问题，避免把本地修复错误当作 provider schema 错误。

### F07 · P1 · 恢复版本被当前环境开关重新决定

- 位置：`main.py:1309-1317`。
- 恢复已有 v4 时仍从 XHS_V5_SHADOW / XHS_V5_SHADOW_WORKFLOW 构造 requested_version，再与 registry 对比。
- 离线 CLI 反例：已有 v4 任务，当前环境 XHS_V5_SHADOW=1，执行 --resume，立即退出并报 requested v5 / persisted v4 mismatch。任务本身及 checkpoint 无须存在任何版本损坏。
- 修复方向：恢复采用 registry 已固定身份；新任务的选择开关只作用于新建。

### F08 · P1 · --thread-id 在 checkpoint 缺失时静默新建

- 位置：`main.py:1378-1383`。
- 防止空 checkpoint 新建的条件只覆盖 args.resume，遗漏 args.thread_id。
- 离线 CLI 对同一已登记、无 checkpoint 的任务：--resume 退出且不执行图；--thread-id 打印 starting a new run，并把新 initial_state 和原 run_id 送入图。
- 这会改变“恢复原任务”的含义，使同一 registry 身份承载重建内容。两个恢复入口应执行一致的校验。

### F09 · P1 · V5 shadow 实验被登记为 production，但生命周期未接通

- 位置：`main.py:572-574,1317`、`src/graph_v5.py:253-260`、`main.py:723-724`、`src/run_registry.py:262-278`。
- XHS_V5_SHADOW=1 可创建 v5，但入口传入 run_mode=production。Phase 1 v5 图明确是 shadow 图，终点在 review_workspace，没有生产 Human Review / Final Guard / writer。
- 反例验证：CLI 导出会拒绝无批准的终态；随后登记为 WAITING_HUMAN。然而本地 review CLI 只接受 v4，可恢复列表也遗漏 v5，导致无法沿现有审核流程完成。
- 没有在反例中生成正式发布包或绕过硬 QA，问题是错误暴露了一条无法完成的 production 生命周期。
- 同一 list_resumable 查询还保留不受支持的 v3，与恢复入口拒绝 v3 的规则不一致。
- 修复方向：让实验入口保持真实 shadow 身份并与生产选择隔离；完成生命周期接入之前不能对用户承诺 production 可完成。

### F10 · P1 · 记忆写入跨 checkpoint 崩溃窗口不幂等

- 位置：`src/nodes/v4/content_writer.py:317-355`。
- 每次执行生成新的随机 content_id，再写 SQLite/向量库。两库提交后、节点 checkpoint 提交前若崩溃，恢复会重跑并生成另一 ID。
- 相同已批准状态调用 writer 两次，记录管理器收到两个不同 ID、两次向量写入；读取确认抛异常也可能进入同类窗口。
- 这是跨副作用/图 checkpoint 的故障窗口，不是正常已提交终态恢复必然重复。
- 修复方向：从已绑定的运行/内容身份派生稳定幂等键，恢复时核验并认领既有写入，保留现有补偿规则。

### F11 · P1 · 发布成功与 registry 完成之间的崩溃无法同日恢复

- 位置：`src/publishing/v4_artifacts.py:167-192`、`main.py:1432-1438`。
- 发布包先原子提升，之后 registry 才标 completed。两者之间崩溃时，终端 checkpoint 已存在；恢复再次导出，碰到 canonical 目录即抛错。
- 对同一已批准终态同日导出：第一次成功；第二次必然 canonical package already exists。跨日目录改变可能产生另一包，也不构成幂等恢复。
- 修复方向：验证已存在包的完整绑定后认领成功，不覆盖旧包；安全 no-overwrite 规则不应被删除。

### F12 · P2 · 可选 TypeSafe 增强层的 schema 故障能逃逸回退

- 位置：`src/tools/typesafe_client.py:82-88`，消费方如 `src/domain/router.py:68-72`。
- 网络/JSON 解析在 try 中，但 body.get 在 try 外；合法 JSON 的根对象若为 null / 数组 / 字符串，则抛 AttributeError，而不是消费者捕获的 TypeSafeError。
- 三种根类型离线反例均能使 _semantic_route 抛异常，与“增强层失败回退、不打断 run”的文档契约冲突。

### F13 · P2 · critic 记录的模型名与实际调用不一致

- 位置：`src/nodes/v4/critic.py:152-158`、`src/visual_ai/v4_gemini.py:159-165`。
- 拆分文本/图像模型时，实际评分调用 text_model，critique 中 evaluator identity 却取 config.model（图像模型）。
- 这是确定的配置/追溯错误；当前 authoring identity 为 None，不能据此声称它导致了虚假的独立性通过。

## 验证体系的两个问题（与运行缺陷分开计数）

### T01 · 素材节点接口变更后，关键集成测试尚未对齐

- `src/graph_v4.py:94-98` 现在给素材节点注入 search_provider / generation_provider；`tests/integration/v4_harness.py:236` 中的替身只接受一个 _state 参数。
- 8 个 evaluation / clean-room / workflow 测试因此在素材节点报 TypeError 或产生派生断言失败，包括原本要验证 Q4 预算、人工修订、文字编辑重入和 shadow 隔离的用例。
- 这不表示生产 resolver 本身拒绝这些参数；它说明这些集成测试当前没有抵达要验证的下游场景。先修测试接口，再以真实 producer/consumer 的反例验证边界。

### T02 · 默认离线测试没有完整隔离 tracing 配置

- 首轮全套输出出现 LangSmith multipart ingest 网络尝试及 ConnectionError。`tests/conftest.py` 只关闭了 TypeSafe 的在线增强，未统一关闭 LangSmith tracing。
- 补充验证显式设置 `LANGSMITH_TRACING=false LANGCHAIN_TRACING_V2=false`，避免观测配置使离线测试尝试联网。
- 本轮未启用真实模型或素材 provider 测试；tracing 的网络尝试与模型/provider 调用应区分。

## 可复核证据

- 任务 88 checkpoint 使用 LangGraph SqliteSaver API 与 mode=ro 加载，没有解析内部 checkpoint 表。读取前后 checkpoint 字节哈希一致。
- 原因回放：真实 decision_output 的 next_node 是 R1_REFLECTOR；R1 → DeepSeek 初始化复现同一 UnboundLocalError。
- 内容反例：`python -m pytest -q /tmp/xhs-review88-content-probes.py`（在隔离项目副本运行），5 passed，覆盖 F01、显式 glm 被覆盖和三种 TypeSafe 根类型。
- 视觉反例：`python -m pytest -s -q /tmp/xhs-visual-audit/test_audit.py`，4 passed。主 agent 已复核脚本并在隔离副本重跑。
- CLI 反例：在 `/tmp/xhs-runtime-audit.xUiNeH` 运行 `python -m pytest -s -q tests/test_runtime_counterexamples_temp.py`，4 passed。
- 终端反例：同一副本运行 `python -m pytest -s -q tests/test_terminal_counterexamples_temp.py`，2 passed。writer 使用真实已批准合同与 RecordingManager，导出使用真实 exporter 和临时发布目录。
- 上述 15 个反例通过代表问题已复现，均没有发出真实模型请求。
- 聚焦现有测试：54 passed、2 failed、3 skipped。失败之一是 DeepSeek 初始化；另一个是 draft writer 的测试仍要求 ValueError，但实现的三次重试终止抛 RuntimeError，应区分测试预期落后与业务错误。
- 首轮全套：`16 failed, 2530 passed, 14 skipped, 4 warnings in 759.79s`。JUnit 证据：`/tmp/xhs-review88-results.xml`。
- 16 项失败分布：8 项素材替身接口不匹配及其派生失败；DeepSeek 初始化 1 项；3 项旧预期与现有实现不一致（draft 异常包装、v5 选择、审美预算）；4 项本地 Chromium 启动被沙箱限制。
- 将上述 4 项 Chromium 用例在隔离副本中以允许本地浏览器启动的权限重跑，同时关闭 tracing：`4 passed in 11.57s`，证据 `/tmp/xhs-review88-browser.xml`。这些不计为产品缺陷；没有重跑全套或将剩余失败称为通过。
- 编译与 CLI --help 已通过。业务代码和已有未提交文件与测试快照逐字节比对一致；本轮仅新增本报告。

## 建议修复顺序

1. 恢复 DeepSeek 适配器，明确各内容阶段 provider/密钥依赖及恢复身份；加入异常实际节点标记。
2. 修复 typed revision 的实际操作消费、工件身份推进和 Q4 producing-node 路由。将“修订后是否改变输入/输出”加入集成验收。
3. 统一所有恢复入口的 checkpoint 校验；让已有任务版本不受新建实验开关影响；隔离 v5 shadow 的生命周期。
4. 修复 18 页拆分预算、TypeSafe 失败归一和模型身份记录。
5. 补记忆写入、发布导出的崩溃幂等恢复，再运行完整离线回归和授权范围内的真实模型验证。

这些修复可以逐项进行，不需要先整体更换架构。全套测试通过也不能替代对真实模型效果和异常恢复链路的验证。

## 修复状态（隔离快照，2026-10-29）

原始发现和证据保留如上；以下状态指代码修复和离线验证，不表示真实模型质量已验证。

- F01、F02、F07–F09：客户端构造、provider 持久化与恢复身份边界已修复；旧 checkpoint 仅回填配置，不重置预算。
- F03–F05：修订消费结构化反馈并推进工作 revision；保留锁定内容及哈希和事务验证。
- F06、F12、F13：页数上限、可选语义 API 异常回退和 critic 模型身份已修复。
- F10–F11：记忆和发布重入采用稳定身份并验证已有记录及包；崩溃窗口由离线回归覆盖。
- T01–T02：集成 fixture 适配注入接口；默认测试在导入测试模块前关闭 tracing 和 telemetry。
- F14（后续发现）：生产 Gemini 素材生成根据方向生成兼容比例并按两个轴选择原生尺寸，实际像素检查仍为硬门。官方尺寸表及成本说明见素材文档；未执行真实生成。

完整生命周期、多轮修订和最终全套验证仍以 Task 6 报告及后续主代理独立复核为准。G4 比较和 live 模型质量未验证。
- F15（后续离线反例）：超密页拆分曾将 `visual_priority` 留在不拥有该 fragment 的首页，或将素材 directive 与其 supports 分开。拆分现按归属分配 priority，整体移动 overflow directive 并重绑 page ID；跨切口的 supports 会锁定切口，没有合法切口时保留原页交给 Q1。离线回归通过，未调用真实模型。


## 最终离线验证与实施裁定（2026-10-29）

主代理在隔离快照 `629e258` 使用 `/opt/anaconda3/envs/daily/bin/python` 完成全套测试：**2665 passed、6 个明确需手动启用的 live 测试跳过、89 个 Pydantic serializer 警告、0 失败或错误，耗时 1056.34 秒**。关闭 LangSmith/LangChain tracing、TypeSafe 在线增强及 telemetry；测试包含本地 Chromium 八种 grammar 和 probe/workspace 测试。JUnit 为 `/tmp/xhs-fix88-final-v2.xml`，日志为 `/tmp/xhs-fix88-final-v2.log`。源码 compileall、CLI `--help` 和 diff 检查通过；原工作区 754 个跟踪文件与已审快照字节一致，已知例外为 `src/models/__init__.py` 末尾换行规范化。该结果不证明真实生成、外部 provider、G4 比较或视觉效果。用户确认 `daily` 为实际运行环境；另一个未使用的 `xhs-agent` 环境存在 OpenTelemetry 依赖不匹配，不是当前运行依赖故障。

F14 使用满足双轴最低要求的最小原生尺寸，较高尺寸可能增加 provider 成本，解码像素检查仍生效；F15 的 priority、directive 和 supports 分割修复均经离线回归验证。均未执行真实生成。

实施期间的八项裁定及取舍：

1. 在包含用户已有改动的私有快照修复，整合前逐字节比对，避免覆盖原工作区。
2. R1/R2 默认 DeepSeek 并持久化 provider；正常生产仅支持 v4，未完成的 v5 留在受控 shadow 路径。
3. REFLOW 携反馈回 visual_authoring；CHANGE_GRAMMAR 在 composition 消费已授权备选。额外创作调用受持久预算约束。
4. 向量写入结果不明时保留确定性 SQL 记录和恢复证据，由重试修复索引；恢复前检索可能暂时缺失。
5. 发布保留中文名称，使用本地固定描述符租约和 no-replace 提升；其根目录和并发边界有专门测试。
6. 图片请求选择满足双轴最低要求的最小原生尺寸，不能通过放大或降低最低要求放行；更大尺寸可能提高成本。
7. 两次修复失败后人工审美覆盖的离线场景以最终 revision 合同和批准字节绑定验收；不同像素不是必然结果，也不能证明真实视觉改善。
8. 临时生成请求以可选 aspect ratio 提示表达方向，尺寸最低值保持独立；其他 provider 可能忽略提示，解码后方向和尺寸检查仍是硬门。

以上保留实施 ledger 的八项裁定及主要风险。主代理已完成整批代码及文档复核，并逐字节核验后整合至原工作区；未提交或 push 原工作区代码，未改动生产数据库、checkpoint 或发布产物。全套测试之后仅修改上述文档，业务源码与已测版本 `629e258` 一致。
