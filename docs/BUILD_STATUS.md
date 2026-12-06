# 构建状态：Run Harbor 0.2.0

更新日期：2026-12-07（UTC+8）

## 已完成并应有证据

| 项 | 状态 | 证据入口 |
| --- | --- | --- |
| 任务/运行/步骤领域模型与状态机 | 已实现 | `app/domain.py`、`tests/test_domain.py` |
| SQLite 版本化迁移 LATEST=2，旧 records 保留 | 已实现 | `app/migrations.py`、`tests/test_store.py` |
| 单步执行、检查点、检查点恢复 | 已实现 | `app/engine.py`、`tests/test_engine.py` |
| 取消、失败重试、租约中断检测 | 已实现 | `tests/test_store.py` |
| 周报四件产物、单文件下载、任务 ZIP | 已实现 | `app/engine.py`、`tests/test_server.py` |
| 多页工作台（含 /app/me）与响应式布局 | 已实现 | `app/ui.py`、`scripts/ui_evidence.py` |
| 判断/解释/生成/规划四项能力 | 已实现 | `app/assistant.py`、`tests/test_assistant.py` |
| 本地规则回退并标注 | 已实现 | `app/domain.py`、`app/assistant.py` |
| BYOK 配置、Fernet Key、掩码 | 已实现 | `app/security.py`、`tests/test_assistant.py` |
| 外发确认单次消费、规划逐轮确认 | 已实现 | `app/assistant.py`、`app/adapters/sqlite_store.py` |
| 锁定依赖、ruff、五 job CI | 已实现 | `pyproject.toml`、`uv.lock`、`.github/workflows/ci.yml` |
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
| 组织级模型地址白名单、成本上限 | 未实现 | 当前只做轮数与工具白名单 |
| 计费与真实用户反馈 | 未做 | 商业假设见 PRODUCT_BRIEF |
| 真实模型工具轨迹证据 | 未做 | 合成 HTTP 轨迹在 CI；真实轨迹待用户 Key |

## 本轮验收方式

- 远端 GitHub Actions：lint、3.10/3.12 JUnit、wheel 安装验证、Chromium 四档 UI。
- 同 SHA JUnit、wheel、UI 证据包下载到评审目录。
- 正式报告记录代码 SHA、同 SHA CI、主流程、工具轨迹、产物与 UI 索引、未完成项。
- 只有 Codex 可审核关闭；本仓不自行宣称通过。
