# 参考项目与原创边界

查阅日期：2026-12-07。仅阅读下列公开页面与文件，未复制源代码、历史或视觉资产。

## 1. PyErgon

- 仓库：<https://github.com/richinex/pyergon>
- 分支：`main`；查阅版本：PyPI `0.8.1`（2026-01-18 发布）。
- 许可：MIT / Apache 2.0 双许可（仓库 README 的 License 段）。
- 已查看：仓库根目录、`README.md`、`src/pyergon/storage/sqlite.py`。
- 关键实现观察：
  - `SqliteExecutionLog` 用 `execution_log` 表记录每个 step 的 `id + step`、状态、尝试次数、参数哈希与返回值。
  - SQLite 使用 WAL、`BEGIN IMMEDIATE`、`busy_timeout`，并在 `(status, created_at)` 上建索引服务队列查询。
  - 完成步骤缓存，崩溃后从最后成功步骤恢复。
- 本项目借鉴：步骤级持久化、完成步骤不重复执行、SQLite 显式事务与索引。
- 本项目不照搬：没有引入 `@flow/@step` 装饰器、异步 worker、Redis 或信号/定时器框架；改为面向业务人员的任务/运行/步骤表和页面按钮。

## 2. Pynenc

- 仓库：<https://github.com/pynenc/pynenc>
- 分支：`main`；查阅版本：`v0.4.0`（README 的 What's New）。
- 许可：MIT License。
- 已查看：仓库根目录、`README.md`、`pynenc/state_backend/sqlite_state_backend.py`。
- 关键实现观察：
  - README 描述 invocation 状态机、runner 所有权、心跳、自动回收卡在 PENDING/RUNNING 的调用。
  - SQLite state backend 持久化 invocation、history、result、exception，history 以 `(invocation_id, timestamp, status)` 为主键。
  - 提供 memory/SQLite/Redis/MongoDB/RabbitMQ 多后端。
- 本项目借鉴：状态机、租约/心跳识别中断、历史记录可追溯。
- 本项目不照搬：不做分布式 runner、不做多后端插件、不做任务级并发控制；保留单机 SQLite 和用户可点的“从检查点恢复”。

## 3. 本项目差异

| 维度 | PyErgon | Pynenc | Run Harbor |
| --- | --- | --- | --- |
| 面向 | Python 开发者 | 分布式任务系统运维/开发 | 周报负责人 |
| 入口 | 装饰器 + worker | 任务框架 + 监控 UI | 多页工作台 + CLI |
| 恢复 | 自动从最后成功步骤 | runner 回收 + 状态机 | 用户看到中断后点击恢复，从最近检查点重放后续步骤 |
| 产物 | 步骤返回值 | 调用结果 | 四个周报文件 + ZIP，示例数据明确标注 |
| AI | 无 | 无 | 判断/解释/生成/有界工具规划，外发逐次确认 |

## 4. 依赖许可

| 依赖 | 版本 | 用途 | 许可 |
| --- | --- | --- | --- |
| cryptography | `>=42`，锁定 51.0.1 | Fernet 加密 API Key | Apache-2.0 / BSD-3-Clause |
| playwright | `1.49.1`（仅 ui extra） | Chromium 四档 UI 证据 | Apache-2.0 |
| ruff | `0.17.6`（仅 dev） | 静态检查 | MIT |
| unittest-xml-reporting | `3.2.0`（仅 dev） | JUnit 输出 | BSD-3-Clause |
| uv | `0.9.9`（开发工具，不入运行时依赖） | 锁定与构建 | Apache-2.0 / MIT |

字体使用 GitHub Actions Ubuntu 的 `fonts-noto-cjk` 系统包，不随仓库分发字体文件；页面不引用外部图片或第三方视觉资产。
