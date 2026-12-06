# Changelog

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
