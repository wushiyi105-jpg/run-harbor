# Run Harbor

长任务持久运行与恢复工作台。把批量周报拆成可观察步骤，按检查点保存进度；进程中断后从最近检查点恢复，失败可重试，取消会保留已完成部分。本地摘要与报告只写明确标注的草稿，正式周报必须由模型生成摘要、模型判断当前摘要与运行数据后，由用户确认发布。

版本 `0.3.1`，Python 3.10+，标准库 HTTP + SQLite，无 Web 框架依赖。

## 能做什么

- 创建任务、排队运行、一次推进一个步骤；任务与运行分离，同一任务可多次运行。
- 每完成指定步数写检查点，保存游标、步骤状态与产物哈希；每次推进使用唯一 fencing token，旧执行代际不能覆盖新领取。
- 服务启动时把租约过期的 `running` 运行标为 `interrupted`；从检查点恢复，检查点后的步骤重新执行，产物按唯一键幂等。
- 取消未完成步骤；失败/中断运行可重试，保留已完成步骤和产物，最多 3 次尝试；重试与恢复在同一事务内按原状态和 attempt 条件化。
- 周报切片产出 `weekly-data.json`、`weekly-summary.draft.md`、`weekly-report.draft.md`、`weekly-report.draft.json`；本地步骤完成后运行停在 `awaiting_model`，不会把草稿冒充正式成品。
- 正式发布要求模型 `generate` 绑定当前任务/运行/数据摘要，模型 `judge` 绑定同一摘要摘要值与核心摘要，verdict 为 `low/medium`，再由用户点击发布确认；正式产物为 `weekly-summary.md`、`weekly-report.md`、`weekly-report.json`，含 `publication_gate`。发布提交在单事务内重核当前任务/运行/产物哈希/生成/判断并重建文件，同时完成运行与任务；确认后快照变化拒绝旧发布，重复确认幂等，故障整体回滚。
- 默认 `provider_mode=byok`；未配置端点/模型/Key 时显示“模型任务不可用，等待配置”，只写本地草稿，不产生正式周报。
- 判断、解释、生成、有界工具规划四项 AI 能力；未配置模型时结果为 `local-draft`，标注 `generated_by=local_rules_v1` 与 `formal=false`。
- 外发模型前展示目标地址、模型、字段、Key 指纹、配置代际与完整 `messages`；确认一次只消费一次，确认后改地址/模型/Key 会使旧确认失效；重定向直接拒绝。AI 运行持久化当前活动 attempt，旧轮次迟到回包、失败或重复确认不能改写新轮次或已完成结果。
- 每日模型尝试预算按 UTC 持久化计数，取消未发送的确认不占预算；规划每轮新增观察都重新确认，最多 3 轮。
- 产物以不可变版本化对象保存；清理与发布共用 SQLite 写锁，清理先读引用也不能删除尚未提交的新对象，已提交对象不会被并发清理误删。
- 自带 OpenAI 兼容模型接入，Key 用 Fernet 加密保存，页面只显示掩码。

## 快速开始

```bash
uv sync --locked
uv run python -m app.cli --db data/app.db --data data/artifacts demo
uv run python -m app.cli --db data/app.db --data data/artifacts serve --port 8765
```

打开 `http://127.0.0.1:8765/app`。也可以安装为命令：

```bash
uv build --wheel
pip install dist/run_harbor-0.3.1-py3-none-any.whl
run-harbor --help
```

环境变量见 `.env.example`；`APP_DB`、`APP_DATA`、`PORT` 可覆盖默认值。

## 工作台

| 页面 | 路径 | 用途 |
| --- | --- | --- |
| 落地页 | `/` | 说明产品定位与恢复边界 |
| 工作台 | `/app` | 运行队列、状态统计与当前待处理对象 |
| 任务列表 | `/app/tasks` | 按状态查看任务 |
| 新建任务 | `/app/tasks/new` | 输入任务名、步骤与检查点间隔 |
| 任务详情 | `/app/tasks/{id}` | 运行历史、最新状态、创建运行与 ZIP 下载 |
| 运行详情 | `/app/runs/{id}` | 推进、取消、重试、恢复、步骤时间线、检查点、日志、产物 |
| AI 助手 | `/app/assistant` | 判断/解释/生成/规划；本地草稿与外发确认；正式周报发布入口 |
| 设置 | `/app/settings` | 显示名与本地偏好 |
| 模型接入 | `/app/settings/ai` | Base URL、模型名、Key、连接测试 |
| 帮助 | `/help` | 起步、恢复、数据保存和支持边界 |

## 真实边界

- 没有常驻后台调度器。页面按钮和 `python -m app.cli worker` 都调用同一个 `Engine.advance()`，一次只推进一个步骤；这是有意设计，文档不把它说成后台队列。
- 周报数据是明确标注 `sample: true` 的示例，不是真实经营指标；真实数据源未接入。
- 未配置模型时只写本地草稿，正式周报不可发布；真实模型效果、真实 Key、多人权限、读屏与完整 WCAG 审计未在本轮验证。
- 只支持单个本地用户的数据目录，不做登录和多租户隔离。
- SQLite 迁移版本为 4；旧 `records` 表保留，迁移测试检查旧数据仍可读，并覆盖 fencing token、AI 配置代际、当前活动 attempt 和 UTC 每日预算表。

## 测试与证据

```bash
uv sync --locked --extra dev
uv run ruff check app tests scripts
uv run python -m xmlrunner discover -s tests -v --output-file artifacts/junit/test.xml
uv run python scripts/ui_evidence.py --out artifacts/ui-evidence
uv run python scripts/model_core_evidence.py --out artifacts/model-core-evidence --commit "$(git rev-parse HEAD)"
```

远端 CI 在 `.github/workflows/ci.yml` 跑 lint、3.10/3.12 JUnit、wheel 安装验证、合成模型门禁证据和 Chromium 四档 UI 证据。本轮不在本机运行项目 pytest/E2E，也不使用真实模型 Key。

## 作者

shiyi · 18384198104
