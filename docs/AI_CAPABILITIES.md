# AI 能力：Run Harbor 0.2.0

## 目标任务

**“这次周报运行能不能交付？”** 用户选中一个任务（可带最近一次运行），让助手判断风险、解释依据、生成交接摘要；资料不足时，规划能力通过只读业务工具先查任务快照、产物和检查点，再决定下一步。

一个任务串起四项能力，业务对象是 `task_id` + `run_id`。

## 入口与代码路径

| 层 | 路径 |
| --- | --- |
| 业务规则/本地回退 | `app/domain.py`（`local_judgment`、`local_explanation`、`local_summary`、`local_plan`） |
| 助手用例 | `app/assistant.py`（`prepare`、`confirm`、`prepare_plan_round`、`apply_generate`） |
| 模型端口 | `app/ports.py`（`ModelPort`） |
| OpenAI 兼容适配器 | `app/model_client.py` |
| 持久化 | `app/adapters/sqlite_store.py`（`ai_runs`、`pending_ai`） |
| HTTP/页面 | `app/server.py`、`app/ui.py`（`/app/assistant`） |
| 配置/Key | `app/security.py`、`/app/settings/ai` |

## 四项能力

### 判断 judge

- **输入**：任务名、步骤清单、任务状态、最近运行状态/游标/尝试/错误、步骤状态、产物名/哈希、检查点游标。
- **输出**：`decision`（`low|medium|high`）、`label`、`score`（0–100）、`reasons`、`evidence`（`kind/ref/quote`）、`needs_review`。
- **代码校验**：decision 枚举、reasons 列表、evidence 列表；证据 `ref` 必须是当前任务/运行/产物/检查点之一（页面展示原始值，不伪造）。
- **页面**：助手页“判断”卡片；证据可展开。
- **本地回退**：`local_judgment` 根据失败/中断/产物缺失给出规则结论，标 `generated_by=local_rules_v1`。

### 解释 explain

- **输入**：判断所需上下文 + 当前运行/步骤/检查点。
- **输出**：`markdown`、`sources`（`kind/ref/label`）。
- **代码校验**：markdown 非空；sources 统一成列表；解释只引用输入中已有的对象。
- **页面**：助手页“解释”卡片和来源列表。
- **本地回退**：`local_explanation` 说明当前游标、失败步骤、检查点数量和示例数据标记。

### 生成 generate

- **输入**：任务、运行、产物；若存在 `weekly-data.json`，把其中总量/周数据一并放入上下文。
- **输出**：`markdown`（≤20000 字符）、`notes`。
- **代码校验**：markdown 非空、长度上限；数字要求沿用输入；保存时由 `domain.apply_generated_summary` 加“AI 生成摘要”边界和示例数据标记。
- **页面**：结果卡“保存为运行产物”；保存后产物名 `ai-summary.md`，步骤号 900，可在任务/运行产物区下载。
- **本地回退**：`local_summary` 生成规则摘要。

### 规划 plan（有界工具循环）

- **允许工具**：`task_snapshot`、`list_artifacts`、`checkpoint_status`，均为只读，不接受 shell、SQL、任意代码。
- **输入**：任务上下文 + 已有工具轨迹 `trace` + `allowed_tools`。
- **输出**：`{action:"tool"|"finish", tool, args, summary}`。
- **代码校验**：
  - 工具名必须在白名单；
  - `args.task_id` 必须等于当前 AI 任务；`checkpoint_status.run_id` 必须等于本次运行；
  - 每轮工具结果写入 `trace[].observation`，下一轮请求带上完整轨迹；
  - 最多 3 轮；达到上限标 `stop_reason=max_rounds`；
  - 模型返回 `finish` 时停止并保存 `summary`。
- **页面**：助手页显示轮次、动作、工具、观察摘要；每轮新增观察后重新生成外发范围并再次确认。
- **本地回退**：`local_plan` 按固定只读顺序给出可执行的三步计划，标 `local_rules_v1`，不冒充模型轨迹。

## 外发确认

1. `prepare` 创建 `ai_runs(status=awaiting_confirmation, mode=external)` 和 `pending_ai(status=pending)`。
2. 确认页展示：destination（Base URL）、model、字段清单、完整 `messages`、任务/运行 ID、生成时间。
3. 用户点“确认这次外发”后，`confirm` 先检查 AI 状态，再原子消费 `pending_ai`；同一确认第二次点击返回“已使用或已作废”。
4. 规划每轮 `prepare_plan_round` 新建一条 pending，确认页展示新增的工具观察；不能复用上一轮确认。
5. 模型调用失败/解析失败：AI 运行标 `failed`，错误写入 `response.error`，任务数据不变；用户可重新准备。

## Key 与隐私

- Base URL、模型名、Key 存在 `settings`；Key 用 Fernet 加密，密文前缀 `enc:`，密钥文件 `<data_dir>/.secret.key`。
- 页面和 API 只返回 `key_masked`，不返回原值；导出物不包含 Key。
- 保存配置不等于验证；`test_connection` 由用户主动点击，发送固定连接测试文本，不发送任务资料。
- 发送范围只包含当前任务上下文和用户补充说明；不发送数据库、Key、其他任务。
- 模型可连接地址未做组织级白名单；这是本轮未完成项。

## 失败与继续

| 情况 | 表现 | 继续方式 |
| --- | --- | --- |
| 未配置模型 | 四项能力走本地规则，标 `local_rules_v1` | 配置模型后重新准备 |
| Key 无效/限流/超时 | AI 运行失败，显示错误 | 修正设置或重新准备；不自动重发 |
| 模型返回非 JSON/字段无效 | 解析/校验失败，AI 运行失败 | 重新准备；可改用本地规则 |
| 工具越权 | 拒绝并标失败，写清“越过当前任务范围” | 重新准备，选择当前任务 |
| 规划达 3 轮 | `completed` + `stop_reason=max_rounds` | 查看轨迹，人工继续 |
| 确认重复点击 | 第二次返回“已使用或已作废” | 重新准备 |

## 证据边界

- 本轮 CI 使用合成 HTTP 模型响应验证协议、四能力解析、确认单次消费、规划工具轨迹和越权拒绝。
- 未使用真实模型 Key；真实模型效果、真实供应商差异、真实计费待用户接入后验证。
- 结果中的 `generated_by` 区分 `model` 与 `local_rules_v1`，不把本地规则说成模型输出。
