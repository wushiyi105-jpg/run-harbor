# Changelog

## 0.3.1 — 2026-12-08

- RH-MC1：正式发布改为单事务 `publish_model_bundle`。在 `BEGIN IMMEDIATE` 写锁内重新读取任务、运行、数据/草稿产物、模型生成与最新模型判断，按实际文件哈希重算 `core_digest` 并重建摘要、报告和 manifest；确认后数据、草稿、判断、任务/运行快照任一变化都拒绝旧发布。
- 正式产物写入、运行置为 `completed`、任务置为 `completed` 在同一事务提交；写入或状态更新中断整体回滚并删除未登记对象，不再出现“产物已落库但运行仍等待”的中间状态。
- 完全相同的重复确认按幂等处理，返回同一正式产物；已存在另一份正式门禁时拒绝覆盖。移除独立的 `finalize_model_publication` 二次事务。
- 新增检查后数据变更、检查后新判断、双线程同步屏障重复发布、状态更新故障注入与回滚后重试测试。
- 版本号 0.3.1；历史 0.3.0 已通过项与关闭项保留，旧 tag 不移动。

## 0.3.0 — 2026-12-08

- 核心模型门禁：本地摘要与报告只写 `weekly-summary.draft.md`、`weekly-report.draft.md/.json`，明确 `draft=true`、`formal=false`，不再生成正式周报。
- 默认 `provider_mode=byok`；未配置端点/模型/Key 时四项能力写 `local-draft`，运行停在 `awaiting_model`，页面提示“模型任务不可用，等待配置”。
- 正式发布要求模型 `generate` 绑定当前任务/运行/数据摘要，模型 `judge` 绑定同一摘要摘要值与核心摘要，verdict 为 `low/medium`，再由用户确认；正式产物 `weekly-summary.md`、`weekly-report.md`、`weekly-report.json` 含 `publication_gate`。
- 模型失败、非法输出、旧摘要判断、旧运行 attempt 或配置漂移均拒绝发布；旧正式产物保留，运行可重新生成/判断。
- 新增 `scripts/model_core_evidence.py` 五段合成 HTTP 证据；UI 证据改用本地合成端点走完生成、判断、发布、正式下载。
- 测试补默认 BYOK 草稿、模型摘要+判断发布、缺失判断拒绝、高风险拒绝、模型失败保留草稿、核心摘要变化、`awaiting_model` 检查点与恢复。
- 版本号 0.3.0；作者统一为 `shiyi`；旧 0.2.1 tag 不移动。

## 0.2.1 — 2026-12-07

- 修复 RH-R1：外发确认绑定完整消息、URL、模型、Key 指纹和配置代际；确认与配置更新原子线性化；发送只使用确认快照；HTTP 重定向直接拒绝。
- 修复 RH-R1b：`ai_runs.active_attempt_id` 持久化当前活动 attempt；确认、模型回包、失败、工具轨迹、attempt 终态和下一轮过渡按当前 attempt 条件化；旧轮次迟到写入不能覆盖新轮次或已完成结果，规划下一轮与 pending 创建同事务。
- 修复 RH-R2：每次领取生成唯一 fencing token；启动、心跳、步骤完成/失败、产物发布和终态写入全部条件化；产物先写暂存目录，随步骤事务发布，取消或新领取先胜出时旧执行者不能覆盖。
- 修复 RH-R2b：清理与 `finish_step` / `publish_generated_artifact` 共用 SQLite 写锁；AI 摘要写对象和数据库指针在同一事务完成；清理快照后并发发布的新对象不会被误删，旧对象最终可回收。
- 修复 RH-R3：retry/resume 在单一事务内按原状态、attempt 和检查点 generation 条件化；竞争失败不写事件或产物。
- 修复 RH-R4：新增 UTC 每日模型尝试预算与失败计数表；确认事务内预留预算；取消未发送的确认不占预算。
- 迁移版本 4；新增 runs/run_steps/checkpoints/artifacts 的 fencing 字段、pending_ai/ai_runs 的配置代际与 Key 指纹、`ai_runs.active_attempt_id`、`ai_attempts` 预算表。
- 测试补租约过期重领、旧完成/失败迟到、旧轮次覆盖新轮次、取消与产物并发、清理与发布交错、两个 AI 摘要并发、消息篡改、换/删 Key、换模型/地址、重定向、跨日预算和规划观察驱动不同后续工具。
- 版本号 0.2.1，旧 0.2.0 tag 不移动。

## 0.2.0 — 2026-12-07

- 长任务与运行分离，支持 draft/queued/running/interrupted/failed/completed/cancelled。
- 检查点、租约中断检测、从最近检查点恢复、取消、失败/中断重试（最多 3 次）。
- 周报切片实际产出四个文件，单文件下载与任务 ZIP 下载；示例数据带 `sample: true`。
- SQLite 迁移版本 2，新增 runs 租约字段、检查点、产物、事件、AI 收据与设置；旧 `records` 保留。
- 判断、解释、生成、有界工具规划四项 AI 能力；本地规则回退；外发前完整范围确认、单次消费、规划逐轮确认、只读工具白名单。
- 多页工作台、响应式 360/390/768/1280 布局、状态徽章、步骤时间线、检查点、日志与产物区。
- 远端 CI：lint、3.10/3.12 JUnit、wheel 安装验证、Chromium 四档 UI 证据。

## 0.1.0 — 2026-12-06

- 初始切片：单表 records、简单周报步骤推进、CLI demo 与基础 HTTP 页面。
