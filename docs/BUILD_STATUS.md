# 构建状态：Run Harbor 0.3.0

更新日期：2026-12-08（UTC+8）

## 已完成并应有证据

| 项 | 状态 | 证据入口 |
| --- | --- | --- |
| 任务/运行/步骤领域模型与状态机 | 已实现 | `app/domain.py`、`tests/test_domain.py` |
| SQLite 版本化迁移 LATEST=4，旧 records 保留 | 已实现 | `app/migrations.py`、`tests/test_store.py` |
| 单步执行、检查点、检查点恢复 | 已实现 | `app/engine.py`、`tests/test_engine.py` |
| 每次领取 fencing token、产物暂存后事务发布 | 已实现 | `app/engine.py`、`app/adapters/sqlite_store.py`、`tests/test_store.py` |
| AI 当前活动 attempt 绑定、旧轮次迟到写入隔离 | 已实现 | `app/assistant.py`、`app/adapters/sqlite_store.py`、`tests/test_assistant.py`、`tests/test_store.py` |
| 清理与版本化产物发布共用写锁、AI 摘要原子登记 | 已实现 | `app/adapters/sqlite_store.py`、`tests/test_storage_concurrency.py` |
| 取消、失败重试、租约中断检测 | 已实现 | `tests/test_store.py` |
| 重试/恢复事务条件化，防止状态回退 | 已实现 | `tests/test_store.py` |
| 周报草稿四件产物、单文件下载、任务 ZIP | 已实现 | `app/engine.py`、`tests/test_server.py` |
| 本地步骤完成停在 `awaiting_model`，不伪造正式结果 | 已实现 | `app/engine.py`、`app/domain.py`、`tests/test_engine.py` |
| 模型生成+绑定判断+用户确认的正式发布门禁 | 已实现 | `app/assistant.py`、`app/domain.py`、`app/adapters/sqlite_store.py`、`tests/test_assistant.py` |
| 多页工作台（含 /app/me）与响应式布局 | 已实现 | `app/ui.py`、`scripts/ui_evidence.py` |
| 判断/解释/生成/规划四项能力 | 已实现 | `app/assistant.py`、`tests/test_assistant.py` |
| 本地规则只写 `local-draft`，不更新正式发布 | 已实现 | `app/domain.py`、`app/assistant.py`、`tests/test_assistant.py` |
| BYOK 配置、Fernet Key、掩码 | 已实现 | `app/security.py`、`tests/test_assistant.py` |
| 外发确认配置代际/Key 指纹绑定、单次消费、重定向拒绝 | 已实现 | `app/assistant.py`、`app/model_client.py`、`app/adapters/sqlite_store.py` |
| UTC 每日模型尝试预算与失败计数 | 已实现 | `app/adapters/sqlite_store.py`、`tests/test_assistant.py` |
| 锁定依赖、ruff、六 job CI | 已实现 | `pyproject.toml`、`uv.lock`、`.github/workflows/ci.yml`、`scripts/model_core_evidence.py` |
| README/README.en/CHANGELOG/LICENSE/.env/AGENTS | 已实现 | 仓库根目录 |
| 产品说明/页面/AI/参考/标准 | 已实现 | `docs/` |

## 未完成或未验证

| 项 | 状态 | 说明 |
| --- | --- | --- |
| 真实周报数据源 | 未接入 | 当前 `sample: true` |
| 真实模型 Key 与真实供应商效果 | 未验证 | CI 只用合成 HTTP；需用户自接 |
| 常驻后台调度器 / 分布式 worker | 未实现 | 页面/CLI 主动推进，文档不冒充 |
| 在线登录、多人权限、租户隔离 | 未实现 | 本机单人工作区 |
| 读屏器、完整 WCAG、移动键盘实测 | 未验证 | 本轮只做响应式与键盘焦点基础 |
| 组织级模型地址白名单、真实成本上限 | 未实现 | 已实现 UTC 每日尝试次数预算；地址白名单与按 token 计费未做 |
| 计费与真实用户反馈 | 未做 | 商业假设见 PRODUCT_BRIEF |
| 真实模型工具轨迹证据 | 未做 | 合成 HTTP 轨迹在 CI；真实轨迹待用户 Key |

## 本轮验收方式

- 远端 GitHub Actions：lint、3.10/3.12 JUnit、wheel 安装验证、合成模型门禁证据、Chromium 四档 UI。
- 同 SHA JUnit、wheel、model-core-evidence、UI 证据包下载到评审目录。
- 正式报告记录代码 SHA、同 SHA CI、主流程、模型证据五项、产物与 UI 索引、未完成项。
- 只有 Codex 可审核关闭；本仓不自行宣称通过。
