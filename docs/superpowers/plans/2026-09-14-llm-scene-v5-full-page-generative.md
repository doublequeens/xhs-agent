# llm_scene_v5 整页生成视觉生产实施计划

- 日期：2026-09-14
- Spec：`docs/superpowers/specs/2026-09-14-llm-scene-v5-full-page-generative-design.md`
- 状态：执行中

每步独立可测、独立提交；测试全部离线（live 验证单独跑 shadow run）。

## Phase 1 — 合同与请求通道基础

1. `src/schemas/v5/` 新包：
   - `PageBriefV5`（page_kind: photo|illustration、density、fragment_refs、
     asset_needs（英文 query、语义标签）、beat 绑定）
   - `PageBriefSetV5`（全覆盖/恰好一次约束，复用 v4 校验语义）
   - `GenerationEvidenceV5`（prompt、模型、参考图 sha+授权、前页缩略图 sha）
   - `PageTextVerificationV5`（逐字比对结果、文字区域定位）
   - `PostGenerationQAResultV5`（Q2' 汇总：逐字绿灯、配图复核、修复记录）
2. gateway/worker 图像调用支持参考图：`_image_call` 消费
   `request.image_inputs`（参考图 + 前页缩略图）；`generate_image` 传递
   image_inputs。多模态文字读回走 `_text_call` + image_inputs（已支持）。

## Phase 2 — Q1' 结构层

3. `src/nodes/v5/authoring.py`：v5 分页节点。LLM 输出 PageBriefSetV5 draft
   （页面类型、密度、fragments、asset_needs）；本地确定性校验：fragment
   全覆盖/恰好一次、密度上下限（参数化，治理症状②）、页面类型合法性。
   revision feedback 复用 v4 机制。
4. prompt：`src/prompts/base/v5_page_planning.txt`。

## Phase 3 — 素材层

5. 英文 query 改写 + 多模态相关性过滤（`src/asset_resolver/v5.py`）：
   gateway 多模态调用（fragment 原文 × 候选图打分）；不过关换候选，
   全不过关降级 illustration 并记录。授权/安全链复用 v4。

## Phase 4 — 生成层

6. `src/nodes/v5/generator.py`：逐页生成节点。prompt = art direction +
   fragments 原文 + 页面类型 + 参考图（photo 页）+ 前页缩略图（第 2 页起）；
   产出 PNG + GenerationEvidenceV5。前页缩略图从已验证页缩放生成。
7. 生成 prompt：`src/prompts/base/v5_page_generation.txt`。

## Phase 5 — Q2' 生成后多模态 QA

8. `src/nodes/v5/post_qa.py`：多模态读回页内文字 → 与该页 fragments 逐字比对
   + 文字区域定位输出（PageTextVerificationV5）。
9. 局部重绘层（`src/rendering/v5_repaint.py`）：按定位坐标用 Chromium 只重绘
   文字区域（文字来自 atoms；只画字不排版）。
10. 失败梯子接线：局部重绘 → 整页重生成（有限预算）→ typed revision。

## Phase 6 — 接线与切换面

11. Q4 critic 适配 v5（输入：已验证页 + 证据链）；review workspace v5。
12. attestation：`PublishAttestationV5` 证据链语义（prompt/模型/参考图授权/
    校验重绘记录 + 字节哈希）。
13. `src/graph_v5.py` 完整接线（内容链复用）+ `main.py` workflow_version 入口
    + run registry 支持。shadow 模式开关。

## 验证

- 每个 Phase 离线单测
- 全链路 live shadow run（真实 Gemini + Pexels）→ 人工审美验收三症状
