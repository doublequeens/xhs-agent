# llm_scene_v5 整页生成视觉生产架构设计

## 状态

- 日期：2026-09-14
- 状态：书面规格已批准（项目所有者经 grilling 决策链逐项确认）；等待实施计划执行
- 目标 workflow version：`llm_scene_v5`
- 当前生产 workflow version：`llm_scene_v4`
- 取代关系：`llm_scene_v4` 的确定性排版链（grammar solver → Chromium 渲染）由本设计取代；v4 链在 v5 cutover 前保持不动，符合"旧版本退休是单独计划"惯例

## 1. 背景与现场证据

`llm_scene_v4` 于 2026-09-14 完成端到端打通（run 47：内容链 → Q0-Q4 → 人工审核 →
发布包导出），但产出的 10 页 carousel 人工验收失败，三个症状：

1. **排版无美感、内容乱放**：文字贴顶或贴底、另一半大面积空白。根因是 grammar
   solver 的"区域撑满式"盒分配——元素盒预留整块区域，文字 ink 实际高度远小于盒高，
   渲染顶对齐画在盒顶，剩余空间全空白。
2. **一页 10 多个字、整页过空**：分页密度预算（`low ≤ 6 frags / 200 chars`）与
   family whitespace envelope 共同逼出的稀疏分页；任何渲染器都只会忠实画出稀疏分页。
3. **配图与主题完全不相关**：Pexels 检索使用 LLM 生成的中文/混合 query，语义漂移；
   `supports_fragment_refs` 只做引用不约束检索质量。

项目所有者判定：整页排版由本地确定性代码渲染的方案失败，要求新方案一次性覆盖
全部三个症状。

## 2. 决策链（grilling 记录，全部由项目所有者逐项拍板）

| # | 分岔 | 决策 | 被排除的选项与排除理由 |
| --- | --- | --- | --- |
| 1 | 三症状归因 | **一次性覆盖**，不分开验收 | 分开归因（排版/分页/检索三线各自修）——被所有者拒绝 |
| 2 | 文字渲染权 | **路 B：整页扩散生成**（含文字） | 路 A（文字本地渲染+LLM 布局参数）——所有者明确选择突破"可见文字只能来自 ContentAtomSet"合同，接受错字风险与信任链重写 |
| 3 | 错字兜底 | **生成 → 多模态校验 → 文字区域本地重绘** | 不兜底（错字=合规事故）；文字区永远本地画（退回混合架构，风格割裂） |
| 4 | 分页与整组连贯 | **两层：结构化分页（确定性）+ 整页生成** | 单层全生成（fragment 全覆盖/恰好一次失去确定性载体，漏内容比错字更严重） |
| 5 | 配图来源 | **按页面类型混合**：photo 页用升级检索的参考图融合，illustration 页纯生成 | 纯生成（质地/手法图塑料感、无法验证画的是文字说的东西）；全部参考图（清单/对照页不该有照片） |
| 6 | QA/合同体系 | **Q0 保留；Q1 改输出；Q2+Q3 合并为生成后多模态 QA；attestation 从可重放改为可追溯** | 保留确定性几何度量（度量对象消失） |

## 3. 架构

```
内容链（不动）
  └─ content_atomizer → content_lock
       └─ Q1' 结构层：分页 + 页面类型 + 配图需求          【确定性，可硬校验】
            · fragment 全覆盖/恰好一次（原 Q1 约束保留）
            · 每页：类型(photo | illustration) + 密度 + fragments + 检索需求
            · 密度参数治理症状②（每页字数下限等，参数可调）
       └─ 素材层（photo 页）：
            英文 query 改写 → Pexels/Unsplash 检索
            → 多模态相关性过滤（Gemini: fragment 原文 × 候选图打分，不过关换候选
              或降级纯生成）→ 参考图（授权链保留）
       └─ 生成层（逐页）：
            prompt = art direction + 该页 fragments 原文 + 页面类型
            + 参考图(photo 页) + 已生成前页缩略图（风格/节奏连贯）
            → gemini-3.1-flash-image 整页生成 1080×1440
       └─ Q2' 生成后多模态 QA（替代原 Q2+Q3）：
            文字逐字读回比对 ContentAtomSet + 文字区域定位坐标
            + 配图相关性复核 + 整页视觉质量
            失败梯子：文字区域本地重绘（复用 Chromium 只画文字）
            → 整页重生成 → typed revision
       └─ Q4 critic → human review → final guard → 发布
```

### 3.1 Q1' 结构层

保留 `visual_authoring` 的节点位置与 Q0 绑定，输出合同变更：

- `PageBriefV5.page_kind: Literal["photo", "illustration"]`
- 密度不再映射 grammar 构图，改为内容量约束（每页 fragments 数与字符量上下限，
  参数化，治理症状②）
- `asset_needs`：photo 页的配图检索需求（英文改写后的 query、语义标签）

fragment 全覆盖、恰好一次、叙事节拍等内容级硬约束**原样保留**，继续确定性校验。

### 3.2 素材层

- 检索 query 由多模态模型按 fragment 原文改写为英文（治理症状③的中文检索漂移）
- 多模态相关性过滤为**硬门**：Gemini 对 fragment 原文 × 候选图打分，不达标的候选
  依次替换；全部不达标时该页降级为 illustration 纯生成并记录
- provider、许可、containment、no-follow、事务绑定和字节哈希检查链原样保留

### 3.3 生成层

- 逐页生成，输入携带已生成前页缩略图以保持整套风格与节奏连贯
- photo 页携带参考图（真实素材融合：裁切、风格化、融入版面）
- illustration 页纯生成，允许统一装饰风格

### 3.4 Q2' 生成后多模态 QA

- **文字逐字校验**：多模态模型读回页内文字，与该页 fragments 的 ContentAtomSet
  原文逐字比对；不一致时给出文字区域定位
- **局部重绘**：按定位坐标，用本地 Chromium 渲染仅重绘文字区域（正确文字来自
  atoms；复用现有渲染能力但不再做排版决策）
- **配图相关性复核 + 视觉质量**：原 Q4 critic 职责部分前移
- 失败梯子：局部重绘 → 整页重生成（有限预算）→ typed revision
- 每页最终必须有"文字已逐字验证"绿灯才进发布包（这是新信任链的最后一公里）

### 3.5 持久化与恢复

- checkpoint：已通过 Q2' 的页 PNG 持久化，resume 复用不重新生成（控成本）
- 生成是概率性的：同一 checkpoint 恢复不重放，复用已验证字节

## 4. 合同修订（项目所有者已授权）

1. "图片内可见文字只能来自 ContentAtomSetV4，视觉阶段不得增删改写"
   → **改为**："页内文字必须通过 Q2' 逐字校验（或经本地重绘修复后校验）后才能
   进入发布包"
2. "publish attestation 确定性可重放"
   → **改为**："attestation 携带每页完整生成证据链（prompt、模型版本、参考图及
   授权、校验与重绘记录）+ 字节哈希；可追溯、不可重放"
3. 原 Q2 几何度量合同与 Q3 DOM 探针合同**退役**，记录于 v4→v5 迁移说明；
   Q0/Q1 内容级合同与 Human Review、Final Guard、本地发布边界**原样保留**

## 5. 三症状覆盖矩阵（验收标准）

| 症状 | 归属层 | 解法 | 验收 |
| --- | --- | --- | --- |
| ① 排版乱放/大空白 | 生成层 | 版式由多模态模型决策 | 人工审美验收 + Q4 critic |
| ② 一页 10 个字 | 结构层 | Q1' 密度参数治理 | 参数化检查：每页字数下限 |
| ③ 配图不相关 | 素材层 | 英文改写 + 多模态相关性硬门 | 过滤打分记录可审计 |

## 6. 迁移策略

- 新 `workflow_version = llm_scene_v5`；v4 链保留不动（旧版本退休另行计划）
- shadow 模式并行生成，人工对比 v4/v5 发布包后 cutover
- run registry、review CLI、review workspace 沿用（visual_needs_attention 语义保留）

## 7. 工程边界

- 复用：gateway/attempt ledger、素材安全链、Human Review、Final Guard、
  本地发布、restart 工具语义
- 退役：grammar solver 几何、确定性排版编译（compile_layout 的排版职责）、
  DOM 探针 render QA
- 保留 compile_layout 的文本测量能力供重绘层使用（只画文字不排版）
