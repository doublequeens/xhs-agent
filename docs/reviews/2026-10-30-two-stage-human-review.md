# 终端双阶段人工审核

## 用户操作

继续使用 `python main.py` 或 `python main.py --new`。文案组装完成后先显示文案预览的绝对 file URI，并在当前终端等待；视觉生产与硬 QA 完成后，再显示视觉预览并等待。

- `YES`：通过当前阶段，继续同一进程。
- `NO`：随后输入非空修改意见。文案修改重新经过 R2、决策和组装，再次审核；视觉修改保留已批准文字，重新生成视觉并再次审核。
- Ctrl+C、EOF 或非交互终端：保留 `WAITING_HUMAN`；在交互终端执行 `python main.py --resume <run_id-or-thread_id>` 返回审核。不必手写 JSON 或 reference 文件。
- 现有高级 `--review-submit` / `--review-reference` 保留为视觉审核的可选入口。已进入视觉阶段的旧 v4 checkpoint 不补做追溯文案审核；新的完整生产流程包含两个审核阶段。

## 实现与发现的问题

1. `main.py` 将终端审核接入持久化 interrupt；关闭 stream 后读取输入，恢复时优先读取 checkpoint 中的 interrupt。预览来自重新验证的状态，不信任中断消息中的任意文件路径。预览损坏或输入取消会保留等待状态。
2. 新增 copy review/reviser，在 `assembler → copy_review → content_atomizer` 之间审核标题、封面文案、正文和话题。预览及决定不可覆盖，绑定内容和字节；atomizer、Final Guard 与导出边界重新校验。
3. 修正 R2 忽略 `r2_input_v4` 的问题：修改后的实际文字进入合规快照，保留原选题和 narrative plan，经过真实内容链后重新提交审核。
4. 完整图测试发现共享节点的旧 `AgentState` 注解让 LangGraph 过滤掉 v4 修订字段。共享链新增可选输入 schema，v4 显式使用 `AgentStateV4`，保留原 producer 与路由；新版文字、预算和话题不会在节点边界丢失。
5. 人工 NO 绑定当前候选、修订及源合同后开启新候选；归档旧决定、失败指纹和修订历史。新候选有正常的有界自动预算；普通 resume 不刷新预算。文案修改通过公共失效入口清除旧视觉批准和最终证明。
6. 视觉 Q4 失败会明确列出审美问题，用户选择 YES 才记录审美覆盖。Q0–Q3、Visual Critic、人工视觉审核、Final Guard 和发布字节检查继续执行。

同时把依赖声明为 `pydantic>=2.12,<3`：条件省略字段需要 Pydantic 2.12 新增的 `exclude_if`，避免旧安装保留空字段而改变历史证明哈希。当前验证环境的 Pydantic 2.13.4 已满足要求；没有修改本机环境。[官方发布说明](https://pydantic.dev/articles/pydantic-v2-12-release)

## 模型密钥预检

| 终端决定 | 立即需要的模型密钥 |
| --- | --- |
| 文案 YES | Gemini，开始视觉生产 |
| 文案 NO | 已配置的内容及 R2 模型 |
| 视觉 NO | Gemini，开始视觉修订 |
| 最终视觉 YES | 不要求模型密钥 |

预检发生在提交审核决定之前；旧 checkpoint 缺失 provider 配置时，配置与 resume 一起写入 checkpoint。新任务的生产预检仍检查所需完整配置。

## 验证

最终离线测试覆盖 **2740 个用例：2734 通过、6 跳过、0 失败**。四组均完整收集测试，再按互斥文件清单执行；汇总 XML 与 node ID 清单核实每个用例恰好执行一次。跳过项均为显式关闭的真实素材、Gemini 或 TypeSafe 在线 smoke tests。

同一生产代码的串行全套运行先取得 2730 通过、6 跳过；唯一失败是沿用旧规则、拒绝单字符反馈的测试断言。该断言按非空意见的产品要求更新后，相关 20 项测试通过，随后重新验证了上述完整最终集合。另补充真实生产图工厂和双审核 clean-room 测试，避免仅在手工组装的测试图上验证新状态字段。

Python 3.12 的 daily 环境验证了 `main.py --help`、`compileall` 和变更范围的 `git diff --check`。存在已知的 Pydantic checkpoint/fixture 序列化提示；测试仍通过严格合同重建与哈希复核。未调用真实模型或素材 provider。


真实模型输出质量及线上 provider 可用性不在本次离线验证范围。生产数据库、checkpoint 和输出包未用于开发实验；本次没有提交或推送原项目的 Git 修改。

## 实施决策

- 按用户明确要求，用文案、视觉两个终端审核阶段替代旧的单个视觉审核默认操作；旧文档同步更新。若改回旧策略，需要调整图及用户操作说明。
- 每次显式人工 NO 开启新候选，保留旧证据与自动修订历史；代价是新视觉候选可能重新请求素材。普通 resume 不产生这个效果。
- 复用隔离开发快照，并在交付前逐文件比较原始字节，保护原项目已有修改；相关 Git 提交仅用于隔离快照中的恢复记录。
- 按项目政策使用 Sol 负责方案和最终质量验证，Terra High 执行实现与独立审查。
- 显式指定 v4 共享节点的输入 schema，修复真实的字段过滤问题；后续新增状态字段仍应进入 v4 schema 并以完整图测试验证。
