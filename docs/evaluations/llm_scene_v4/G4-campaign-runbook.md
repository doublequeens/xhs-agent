# G4 Shadow 盲评战役运行手册

> 状态：工具已就绪，真实战役尚未执行。G4 会消耗 Gemini/素材 provider 配额；只有项目所有者明确批准
> campaign ID、case 范围和 provider 后，才可执行真实 start/resume。离线 fixture、自动化测试或工具就绪
> 都不等于真实 G4 通过或人工批准。

预声明阈值只从 `tests/fixtures/llm_scene_v4/quality_manifest.json` 读取，命令行不能覆盖：

- 至少 10 个互异 `beauty/skincare` 主题；
- 至少 75 张 v4 页面；
- carousel 级 v4 better-or-equal 比例至少 `0.80`；
- 每个 candidate 最多 14 次模型尝试、最多 2 轮审美修订；
- 每次请求最多 `60000ms`，且 Attempt Ledger 有终局清理事件；
- 零 v4 critical regression；
- Critic calibration 通过且重复判定稳定。

以下示例统一使用：

```bash
export G4_ROOT="outputs/campaign/2026-09-06-g4-01"
export G4_MANIFEST="$G4_ROOT/campaign-manifest.json"
export G4_REGISTRY="data/agent_runs.sqlite"
```

`outputs/publish/`、`data/xhs_memory.db`、`data/chroma` 及其子路径永远不能作为 campaign 输出。

## 1. 冻结已批准的 v3 基线

准备仓库外或忽略目录内的 `baseline-sources.json`。每项必须包含安全的 `case_id`、已完成且批准的
v3 `run_id`，以及对应的已验证 publish bundle；也可在受控测试中用 `source_package` 代替 `run_id`。
至少 10 项，case/topic 必须互异。

```json
[
  {
    "case_id": "case-01",
    "run_id": "exact-v3-thread-id",
    "publish_bundle": "path/to/exact-v3-publish-bundle"
  }
]
```

一次性冻结，目标目录必须不存在：

```bash
python tests/integration/prepare_v4_g4_baselines.py \
  --input baseline-sources.json \
  --output "$G4_ROOT" \
  --checkpoint-path checkpoints.sqlite
```

该命令重验 v3 完成/批准状态、source contract、publish attestation、页面和 contact sheet 字节，生成
不可变 baseline 目录与 `campaign-manifest.json`。不要手工改写冻结文件或 manifest。

## 2. 显式启动或恢复 v4 shadow cases

只有本节会构造真实 gateway 并要求 `GEMINI_API_KEY`。首次启动所有尚未登记的 case：

```bash
python tests/integration/render_v4_shadow_review.py \
  --campaign \
  --manifest "$G4_MANIFEST" \
  --output "$G4_ROOT" \
  --registry-path "$G4_REGISTRY"
```

每个 case 从冻结 source contract 的 `content_atomizer` 入口运行，不读取 v3 checkpoint；已登记 case 不会
被覆盖或重置 budget。到达 `WAITING_HUMAN` 后，先物化并查看 operational Human Review workspace：

```bash
python main.py --review-materialize <exact-v4-shadow-thread-id>
python main.py --review-show <exact-v4-shadow-thread-id>
```

Human Review 只允许 `APPROVE` 或带实质理由的 `AESTHETIC_OVERRIDE`。这里不要先运行
`main.py --review-submit`：它会自己追加终局决定，与 campaign resume 的原子决定边界冲突。写入 intent：

```json
{"action":"APPROVE"}
```

然后用 campaign 命令恢复精确 case：

```bash
python tests/integration/render_v4_shadow_review.py \
  --campaign \
  --manifest "$G4_MANIFEST" \
  --output "$G4_ROOT" \
  --registry-path "$G4_REGISTRY" \
  --resume-case case-01 \
  --intent intent.json
```

重复 `review-materialize/show → campaign --resume-case/--intent`，直到所有 case 都有完成的 shadow bundle。
这一步的 operational Human Review 决定是工作流放行；它不是最终 A/B 盲评分数。

## 3. 一次性生成完整匿名 A/B workspace

所有 case 完成后执行；本节不需要模型凭证，也不会构造 live gateway：

```bash
python tests/integration/render_v4_shadow_review.py \
  --campaign \
  --manifest "$G4_MANIFEST" \
  --output "$G4_ROOT" \
  --registry-path "$G4_REGISTRY" \
  --prepare-blind
```

命令重开 CampaignRunner 完成态、Attempt Ledger、baseline manifest、shadow manifest、全部页面与 contact
sheet，随后一次性写入 `$G4_ROOT/comparison/`：

```text
comparison/
├── public/
│   ├── campaign-index.json
│   └── <case-id>/
│       ├── blind-payload.json
│       ├── A/{pages/,contact-sheet.png}
│       └── B/{pages/,contact-sheet.png}
├── decisions/
└── private/
    ├── workspace-manifest.json
    └── identities/<case-id>.json
```

映射 seed 使用不可预测随机值，只存在 private tree。private record 同时绑定 campaign manifest hash、该
case 的 blind payload hash、版本身份以及两侧实际 page/contact 字节 hash。public tree 不含版本、主题、
路径、run ID、provider/model、seed 或 identity mapping。评审者只获得完整 `public/` tree；不要分 case
提前解封，`campaign-index.json` 必须先列齐 manifest 中全部 case。

## 4. 提交 carousel 级盲评决定

每个 case 只提交一次 `A_BETTER | B_BETTER | EQUAL`。critical 页面只能引用匿名 side 和一基 ordinal，
例如 `A:1`；不接受自由文本，且 ordinal 必须属于该 side 的完整 carousel。

```json
{
  "case_id": "case-01",
  "decision": "A_BETTER",
  "critical_pages": ["B:2"]
}
```

逐 case 锁定：

```bash
python tests/integration/render_v4_shadow_review.py \
  --campaign \
  --manifest "$G4_MANIFEST" \
  --output "$G4_ROOT" \
  --registry-path "$G4_REGISTRY" \
  --blind-decision case-01-decision.json
```

决定文件用 exclusive create 写入并绑定当时的 blind payload hash。第二次决定、替换文件、多余/缺失
决定、symlink/path escape、payload/page/contact 漂移都会 fail closed。只有决定文件集合与 manifest
case ID **完全相等**且每个 hash 通过时，report 步骤才会读取 private mapping。解封后，匿名 critical
引用按 private mapping 归属：v4 side 的有效 ordinal 计为 v4 regression；v3 side 的 issue 不误算成
v4 regression；未知格式或越界仍使 Gate 失败。锁定的原始决定不会被改写或删除。

## 5. Critic calibration

对固定 quality corpus 独立执行至少两次 Critic 判定。每次 JSON object 必须精确覆盖 fixture 的全部
`case_id:page_id` key，value 只能是 boolean；不能用裸 `page_id`。把多次 object 组成一个 JSON array，
保存为 private `calibration-runs.json`。`evaluate_calibration` 会检查正面封面、已知负面、critical 人工
回归和重复稳定性。缺少 calibration 不会生成看似通过的 G4 报告。

## 6. 运行 Gate 并生成脱敏报告

先从已审查提交导出的无本机状态临时 source snapshot 运行并记录 Task 9 离线验证；不要在含有
`data/`、`checkpoints.sqlite` 或 campaign 产物的工作树里执行该测试命令。只有实际通过时才传
`PASSED`：

```bash
git diff --check
export G4_TEST_ROOT="$(mktemp -d)"
git archive --format=tar HEAD | tar -x -C "$G4_TEST_ROOT"
(
  cd "$G4_TEST_ROOT"
  RUN_LIVE_ASSET_PROVIDER_TESTS=0 RUN_LIVE_VISUAL_AI_TESTS=0 \
    pytest -q tests/evaluation tests/integration/test_v4_campaign_cli.py \
      tests/integration/test_v4_campaign_entry.py tests/integration/test_v4_workflow.py \
      tests/review tests/publishing/test_shadow_artifacts.py
  python -m compileall -q src tests/integration/render_v4_shadow_review.py
)
```

生成报告（即使 Gate 为 No-Go，报告仍会写出，命令以非零退出）：

```bash
python tests/integration/render_v4_shadow_review.py \
  --campaign \
  --manifest "$G4_MANIFEST" \
  --output "$G4_ROOT" \
  --registry-path "$G4_REGISTRY" \
  --report "docs/evaluations/llm_scene_v4/2026-09-06-shadow-evaluation.md" \
  --report-date 2026-09-06 \
  --calibration-runs "$G4_ROOT/calibration/calibration-runs.json" \
  --verification-status PASSED
```

report 命令会再次从同一 durable ledger 收集 evidence，重新构建 baseline/shadow bundle 并核对锁定
public v4 page/contact hash；`VariantBundle.attempts/latency/revision_rounds` 只是展示字段，绝不进入 Gate。
Gate 的 attempts、latency、revision lineage 只从 Attempt Ledger projection 推导，阈值只来自固定 fixture。

脱敏 Markdown 只写 campaign ID/date、安全 reviewer role、case IDs、真实数值与阈值、calibration/Gate
状态、closed failure categories、命令证据状态和 approval status；不会转录原始 reason/rationale、主题、
路径、run/attempt ID、provider payload 或 private mapping。默认 approval status 必须是
`PENDING_OWNER_APPROVAL`。离线 fixture 或 report 生成成功不能把它改成已批准；项目所有者复核真实 G4
证据并明确决定后，才可在后续独立动作中记录批准或拒绝。

## 7. 停止条件和产物边界

- 任一阈值、calibration、完整决定集、字节绑定或 ledger integrity 失败：G4 No-Go，停止。
- 本任务不运行真实 campaign、不提交 campaign/raw/private/blind 产物，也不做 G5 cutover、merge 或发布。
- 保留原始异常、append-only case events、Attempt Ledger 和决定锁；不要通过删除数据库、重建 checkpoint、
  覆盖 canonical 文件或降低阈值来“修复”失败。
- 只有经项目所有者复核批准的脱敏报告才可单独提交；执行前仍需确认工作树没有混入战役私有产物。
