# 任务 89：搜索素材绑定 ID 冲突

## 已确认的根因

任务 89 在 `asset_resolver` 中断。只读加载真实 checkpoint 后，三个素材 directive 的 ID 分别是 `asset_2`、`asset_4`、`asset_6`，没有重复。已有下载文件显示：

| Directive | 页面 | Pexels 图片 ID | 原 manifest ID |
| --- | --- | --- | --- |
| `asset_2` | `page_2` | `10981240` | `pexels-10981240` |
| `asset_4` | `page_4` | `10981240` | `pexels-10981240` |
| `asset_6` | `page_6` | `6986455` | `pexels-6986455` |

`_resolve_via_search` 原来直接用 `provider + provider_asset_id` 生成 `AssetManifestItem.asset_id`。两个独立的 directive 命中同一张外部图片时，分别下载并完成安全检查，却获得相同的 manifest ID；`_run_resolution` 最后构造 `AssetManifest` 时才被唯一性校验拒绝。外部图片身份和本次素材使用绑定身份在这里被混用了。

用真实 resolver、两个不同 directive 和返回同一候选的离线 provider，稳定复现了完全相同的 `asset manifest asset IDs must be unique` 错误。该触发不依赖模型输出异常或 checkpoint 损坏。此前测试主要覆盖单个 directive 的搜索成功、失败和安全边界，缺少同图多绑定的组合。

## 修复

- 搜索素材 ID 改为 `provider-binding-<sha256>`，哈希输入为无歧义 JSON 编码的 `(provider, provider_asset_id, 原始 directive_id)`。同一图片的不同使用获得不同 ID，同一绑定的 ID 不受 directive 顺序或目录位置影响。
- ID 长度固定，满足人工审核 `asset_id` 最长 160 字符的合同。provider、来源 URL、作者、许可和字节哈希保持原有绑定。
- 搜索文件名的可读 directive 前缀限制为 64 个 ASCII 字符；完整身份仍绑定在哈希中。不同长 ID 即使前缀或文件名清洗结果相同，也不会共用文件名。
- revision 复用接受精确的新文件名和精确的旧文件名，保留独立 result digest、来源、目录、no-follow、字节和事务检查；旧的已批准结果不需要改写。
- `AssetManifest` 的 asset/directive 唯一性检查保留。同一图片跨页使用时，仍是两个独立、可审核的素材绑定。

## 复现与验证

新增回归覆盖：同图跨页/页内复用、顺序无关的稳定 ID、文件名清洗碰撞、之前失败留下的旧文件、真实 v4 解析与 revision 复用、长 provider ID 的人工审核、长 directive 文件名，以及旧格式已批准结果的复用。

测试先复现了 5 项身份/文件冲突，独立复核又通过 3 项失败用例捕获了长度边界；修正后新增回归及既有复用测试合计 **31 passed**。

实际任务回放使用只读 checkpoint 和任务 89 的三个已下载素材文件（对应两张外部图片），在临时目录复制失败时的旧文件后执行真实 `asset_resolver_node`：得到三个唯一绑定，路由到 `composition_planning`，并成功复用到下一 revision。旧文件字节保持一致。外部搜索和下载由离线替身提供，未调用网络、模型或改动生产状态；这项回放只验证素材解析和复用边界。

最终聚焦测试为 **108 passed、1 个 live 测试跳过、9 条 checkpoint 重建相关警告**。主代理在 Python 3.12 `daily` 环境运行完整离线回归（包含本地 Chromium）：**2673 passed、6 个真实服务测试跳过、89 条 Pydantic 序列化警告、0 失败或错误，耗时 1097.00 秒**。日志为 `/tmp/xhs89-full-v2.log`，JUnit 为 `/tmp/xhs89-full-v2.xml`。编译和 diff 检查通过；修复经独立代码复核。

真实任务仍需在加载环境变量的 `daily` 环境执行 `python main.py --resume 89`。本轮没有实际继续调用真实 provider 或模型；后续视觉生成效果不属于本次离线回放结论。

## 独立观察

真实 checkpoint 中三个素材检索词都是字面值 `QUERY`。它可能影响图片相关性，也更容易反复命中同一候选；需要单独检查作者化输出质量。不同有效检索词同样可能命中同一张图片，因此素材绑定 ID 本身必须正确区分 directive。
