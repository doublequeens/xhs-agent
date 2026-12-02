# 语义判断层（TypeSafe System One / jev）

生产链在 assembler 之前的三个启发式缝隙上叠加了可选的语义判断层，由 TypeSafe System One API（`jev-latest`）提供快速、带概率的 typed 判断。该层是**增强层**，不是新的 QA 门，也不触碰任何 v4 合同边界。

## 覆盖的缝隙

| 缝隙 | 旧行为 | 语义增强 | 失败回退 |
| --- | --- | --- | --- |
| Domain routing（`src/domain/router.py`） | 关键词计数；未命中时静默落到 `healthy_lifestyle/daily_habits`（conf 0.5），平局取第一个（conf 0.6） | 未命中或平局时向 jev 发一次批量请求：`route` Choice（含 `out_of_scope`）+ `in_scope` Noul；confidence ≥ 0.7 采纳，`classification_source="semantic"` | 保持旧默认/平局行为 |
| Topic diversity（`src/topic_signals/diversity.py`） | SequenceMatcher ≥ 0.72（只能抓字面重复） | 字面阈值先行（不调 API）；候选 vs 已选选题按对（pair）Noul 批量判断语义重复，p ≥ 0.5 判重 | 保留候选（不误杀） |
| Evidence（`src/nodes/node_c_01_evidence_brief.py`） | 按 provider 顺序取前 5 条；claim 取第一句启发式 | 先按「是否直接回答选题」对每条结果做对 Noul 重排序，**再**截断到 5 条；claim 用 Choice 在句子级选择（confidence ≥ 0.7 采纳） | provider 顺序 + 第一句启发式 |

阈值与问题形状都在 `experiments/typesafe/`（实验记录见 `PROPOSAL.md`、`report.md`）上验证后固化：路由 12/12、语义去重 12–13/14、claim 选择 5/6、pairwise 重排 3/3 top-1。

## 启用与关闭

- 客户端：`src/tools/typesafe_client.py`，仅依赖 `requests`。密钥从 `TYPE_SAFE_API_KEY` 或 `TYPESAFE_API_KEY`（环境或仓库 `.env`）读取。
- **未配置密钥时所有缝隙行为与旧实现完全一致（bit-identical），不产生任何网络调用。**
- 任何 API 失败（网络、HTTP、schema）都归一为 `TypeSafeError`，由所在缝隙回退到确定性旧行为，绝不清空或中断 run。
- 强制关闭：`TYPE_SAFE_SEMANTIC=0`（测试隔离也用它）。

## 与 Human Review / Final Guard 的关系

`in_scope` 概率低（< 0.6）的路由结果会把 `classification_confidence` 钳制到 0.6，从而触发现有的 `domain_confirmation` interrupt（低于 0.65 触发），由人工确认而不是静默路由。语义层不参与 Q0–Q4、Human Review、Final Guard 的任何判定，也不修改 ContentLock 及其下游合同。

## 测试

- 默认测试离线：`tests/conftest.py` 的 autouse fixture 在非 live 模式下清除密钥并设置 `TYPE_SAFE_SEMANTIC=0`，单测用 stub client 注入。
- Live smoke：`RUN_LIVE_TYPESAFE_TESTS=1 python -m pytest tests/tools/test_live_typesafe.py`，直接调用生产缝隙函数验证线上问题形状。
