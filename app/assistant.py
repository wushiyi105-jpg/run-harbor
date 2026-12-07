"""Four AI capabilities over registered, read-only business tools.

Every external model call is represented by a pending confirmation row.  The
row records the exact messages, destination, model, key fingerprint and config
generation the user is about to send; confirming consumes it once and reserves
a UTC daily budget slot in the same transaction.  Multi-step planning creates a
fresh confirmation for each round because each round adds a new observation.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from . import domain
from .model_client import OpenAIChatClient
from .security import KeyVault


class AssistantError(ValueError):
    pass


class Assistant:
    def __init__(self, store):
        self.store = store
        self.vault = KeyVault(store.data_dir)

    # ---------- configuration ----------

    def config(self):
        settings = self.store.all_settings()
        raw_key = self.vault.decrypt(settings.get("ai_key", ""))
        try:
            limit = int(settings.get("ai_daily_limit", domain.MAX_AI_ATTEMPTS_PER_DAY))
        except (TypeError, ValueError):
            limit = domain.MAX_AI_ATTEMPTS_PER_DAY
        return {
            "base_url": settings.get("ai_base_url", ""),
            "model": settings.get("ai_model", ""),
            "configured": bool(raw_key and settings.get("ai_base_url") and settings.get("ai_model")),
            "model_ready": bool(raw_key and settings.get("ai_base_url") and settings.get("ai_model")),
            "key_masked": self.vault.mask(raw_key),
            "verified_at": settings.get("ai_verified_at", ""),
            "status": settings.get("ai_key_status", "unverified" if raw_key else "unconfigured"),
            "config_version": int(settings.get("ai_config_version", "0") or 0),
            "key_fingerprint": settings.get("ai_key_fingerprint", "") or "",
            "daily_limit": max(1, limit),
            "used_today": self.store.count_ai_attempts(),
        }

    @staticmethod
    def _fingerprint(raw_key):
        return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()

    def save_config(self, base_url, model, api_key=None, clear=False):
        base_url = str(base_url or "").strip()
        model = str(model or "").strip()
        if clear:
            self.store.save_ai_config(None, None, None, "", clear=True)
            return self.config()
        if base_url:
            OpenAIChatClient(base_url, model or "placeholder", "placeholder")
        encrypted = self.vault.encrypt(api_key) if api_key else None
        fingerprint = self._fingerprint(api_key) if api_key else None
        self.store.save_ai_config(
            base_url if base_url else None,
            model if model else None,
            encrypted,
            fingerprint,
            clear=False,
        )
        return self.config()

    def client(self, config=None):
        if config is None:
            cfg = self.config()
            settings = self.store.all_settings()
            raw_key = self.vault.decrypt(settings.get("ai_key", ""))
            if not raw_key:
                raise AssistantError("尚未配置 API Key")
            return OpenAIChatClient(cfg["base_url"], cfg["model"], raw_key)
        raw_key = self.vault.decrypt(config.get("encrypted_key", ""))
        if not raw_key:
            raise AssistantError("确认快照中的 API Key 已不可用")
        return OpenAIChatClient(config["base_url"], config["model"], raw_key)

    def test_connection(self):
        client = self.client()
        result = client.chat(
            [
                {"role": "system", "content": "只回复 JSON：{\"ok\": true}"},
                {"role": "user", "content": "连接测试"},
            ],
            timeout=15,
        )
        self.store.set_setting("ai_key_status", "verified")
        self.store.set_setting("ai_verified_at", domain.now_iso())
        return {"ok": True, "model": result.get("model"), "content": result.get("content", "")[:200]}

    # ---------- prepare / confirm ----------

    def prepare(self, capability, task_id, run_id=None, instruction=""):
        if capability not in domain.CAPABILITIES:
            raise AssistantError("未知的 AI 能力")
        task, run, steps, artifacts, checkpoints = self._context(task_id, run_id)
        local = self._local_result(capability, task, run, steps, artifacts, checkpoints)
        cfg = self.config()
        if not cfg["configured"]:
            local = dict(local)
            local.update(
                {
                    "draft": True,
                    "formal": False,
                    "generated_by": "local_rules_v1",
                    "notice": "模型任务不可用，等待配置；本次只是明确标注的本地规则草稿，不能发布正式周报",
                }
            )
            ai = self.store.create_ai_run(
                task_id,
                run["id"] if run else None,
                capability,
                "completed",
                "local-draft",
                response=local,
                trace=local.get("trace") if capability == "plan" else None,
            )
            return {"mode": "local_draft", "ai_run": ai, "result": local, "pending": None}
        messages = self._messages(capability, task, run, steps, artifacts, checkpoints, instruction)
        ai = self.store.create_ai_run(
            task_id,
            run["id"] if run else None,
            capability,
            "awaiting_confirmation",
            "external",
            destination=cfg["base_url"],
            request={"messages": messages, "model": cfg["model"]},
            trace=[] if capability == "plan" else None,
            config_version=cfg["config_version"],
            key_fingerprint=cfg["key_fingerprint"],
        )
        scope = self._scope(cfg, messages, capability, task, run)
        pending = self.store.create_pending_ai(
            task_id,
            ai["id"],
            capability,
            cfg["base_url"],
            scope,
            domain.digest(scope),
            config_version=cfg["config_version"],
            key_fingerprint=cfg["key_fingerprint"],
            model=cfg["model"],
        )
        return {"mode": "external", "ai_run": ai, "pending": pending, "result": None}

    def confirm(self, pending_id):
        pending = self.store.get_pending_ai(pending_id)
        if not pending:
            raise AssistantError("确认请求不存在")
        ai = self.store.get_ai_run(pending.get("ai_run_id") or "")
        if not ai:
            raise AssistantError("AI 任务不存在")
        if ai["status"] != "awaiting_confirmation":
            raise AssistantError("该 AI 任务当前不可确认")
        scope = pending.get("scope") or {}
        try:
            consumed = self.store.consume_pending_ai(
                pending_id,
                expected_config_version=scope.get("config_version"),
                expected_key_fingerprint=scope.get("key_fingerprint"),
                expected_destination=scope.get("destination"),
                expected_model=scope.get("model"),
                expected_scope_digest=pending.get("digest"),
            )
        except Exception as exc:  # noqa: BLE001 - persisted and shown to the user
            self.store.invalidate_pending_ai(pending_id, str(exc))
            raise AssistantError(str(exc)) from None
        ai = consumed["ai"]
        attempt = consumed["attempt"]
        messages = scope.get("messages") or []
        try:
            response = self.client(consumed["config"]).chat(messages)
            parsed = self._parse_json(response["content"])
            checked = self._validate(ai["capability"], parsed, ai, expected=self._expected_binding(ai, messages))
        except Exception as exc:  # noqa: BLE001 - persisted and shown to the user
            self.store.update_ai_attempt(attempt["id"], "failed", str(exc))
            self.store.update_ai_run(
                ai["id"],
                expected_status="sending",
                expected_attempt_id=attempt["id"],
                status="failed",
                response={"error": str(exc)[:700]},
                finished_at=domain.now_iso(),
            )
            raise AssistantError(str(exc)) from None
        self.store.update_ai_attempt(attempt["id"], "success")
        if ai["capability"] == "plan":
            trace = list(ai.get("trace") or [])
            trace.append({"round": len(trace) + 1, **checked})
            if checked["action"] == "finish":
                trace[-1]["stop_reason"] = "model_finished"
                updated = self.store.update_ai_run(
                    ai["id"],
                    expected_status="sending",
                    expected_attempt_id=attempt["id"],
                    status="completed",
                    trace=trace,
                    response={"stop_reason": "model_finished"},
                    finished_at=domain.now_iso(),
                )
            else:
                try:
                    observation = self._run_tool(checked["tool"], checked.get("args") or {}, ai)
                except Exception as exc:  # noqa: BLE001 - a rejected tool call is persisted
                    self.store.update_ai_run(
                        ai["id"],
                        expected_status="sending",
                        expected_attempt_id=attempt["id"],
                        status="failed",
                        response={"error": str(exc)[:700]},
                        trace=trace,
                        finished_at=domain.now_iso(),
                    )
                    raise AssistantError(str(exc)) from None
                trace[-1]["observation"] = observation
                if len(trace) >= 3:
                    trace[-1]["stop_reason"] = "max_rounds"
                    updated = self.store.update_ai_run(
                        ai["id"],
                        expected_status="sending",
                        expected_attempt_id=attempt["id"],
                        status="completed",
                        trace=trace,
                        response={"stop_reason": "max_rounds"},
                        finished_at=domain.now_iso(),
                    )
                else:
                    updated = self.store.update_ai_run(
                        ai["id"],
                        expected_status="sending",
                        expected_attempt_id=attempt["id"],
                        status="awaiting_next",
                        trace=trace,
                        response={"next": "confirm_next"},
                    )
            return {"ai_run": updated, "trace": updated.get("trace") or []}
        updated = self.store.update_ai_run(
            ai["id"],
            expected_status="sending",
            expected_attempt_id=attempt["id"],
            status="completed",
            response=checked,
            trace=checked.get("sources") if ai["capability"] == "explain" else None,
            finished_at=domain.now_iso(),
        )
        return {"ai_run": updated, "result": checked}

    def cancel_pending(self, pending_id):
        return self.store.cancel_pending_ai(pending_id)

    def prepare_plan_round(self, ai_run_id):
        ai = self.store.get_ai_run(ai_run_id)
        if not ai or ai["capability"] != "plan":
            raise AssistantError("规划任务不存在")
        if ai["status"] != "awaiting_next":
            raise AssistantError("当前规划没有待继续的模型轮次")
        cfg = self.config()
        if not cfg["configured"]:
            raise AssistantError("未配置模型，无法继续外发规划")
        task, run, steps, artifacts, checkpoints = self._context(ai["task_id"], ai.get("run_id"))
        messages = self._messages("plan", task, run, steps, artifacts, checkpoints, "", trace=ai.get("trace") or [])
        scope = self._scope(cfg, messages, "plan", task, run)
        pending = self.store.start_plan_round(
            ai["id"],
            task["id"],
            "plan",
            cfg["base_url"],
            scope,
            domain.digest(scope),
            config_version=cfg["config_version"],
            key_fingerprint=cfg["key_fingerprint"],
            model=cfg["model"],
            request={"messages": messages, "model": cfg["model"]},
        )
        return {"pending": pending, "ai_run": self.store.get_ai_run(ai["id"])}

    def apply_generate(self, ai_run_id):
        """Publish the formal weekly report only after model generation + judgment."""
        ai = self.store.get_ai_run(ai_run_id)
        if not ai or ai["capability"] != "generate" or ai["status"] != "completed":
            raise AssistantError("没有可发布的模型生成结果")
        draft = str((ai.get("response") or {}).get("markdown", "")).strip()
        if not draft or (ai.get("response") or {}).get("generated_by") != "model":
            raise AssistantError("正式报告只接受模型生成的摘要；本地规则草稿不能发布")
        task = self.store.get_task(ai["task_id"])
        if not task:
            raise AssistantError("任务不存在")
        if not ai.get("run_id"):
            raise AssistantError("模型生成未绑定当前运行；请选择运行后重新生成摘要")
        run = self.store.get_run(ai["run_id"])
        if not run or run["task_id"] != task["id"]:
            raise AssistantError("生成结果绑定的运行不存在或不属于该任务")
        data_artifact = next((a for a in self.store.list_artifacts(run_id=run["id"]) if a["name"] == "weekly-data.json"), None)
        if not data_artifact:
            raise AssistantError("正式报告需要当前运行先完成数据步骤")
        draft_artifact = next(
            (a for a in self.store.list_artifacts(run_id=run["id"]) if a["name"] == "weekly-summary.draft.md"),
            None,
        )
        if not draft_artifact:
            raise AssistantError("正式报告需要当前运行先完成摘要草稿步骤")
        summary_digest = domain.digest(draft)
        core = domain.core_digest(
            task,
            run,
            data_artifact["sha256"],
            draft_artifact["sha256"],
            summary_digest,
        )
        judgments = [
            item
            for item in self.store.list_ai_runs(task["id"], limit=60)
            if item["capability"] == "judge"
            and item["status"] == "completed"
            and item.get("run_id") == run["id"]
            and (item.get("response") or {}).get("generate_ai_run_id") == ai["id"]
        ]
        if not judgments:
            raise AssistantError("正式报告需要当前摘要的模型判断；请先运行「判断」能力")
        latest = judgments[0]
        verdict = latest.get("response") or {}
        if verdict.get("summary_digest") != summary_digest or verdict.get("core_digest") != core:
            raise AssistantError("模型判断绑定的是旧摘要或旧运行状态，请重新判断")
        if verdict.get("decision") == "high":
            raise AssistantError("模型判断为 high，不能发布正式报告")
        if verdict.get("decision") not in ("low", "medium"):
            raise AssistantError("模型判断 verdict 非法，不能发布正式报告")
        data = json.loads(Path(data_artifact["path"]).read_text(encoding="utf-8"))
        generate_payload = self._message_payload((ai.get("request") or {}).get("messages") or [])
        if generate_payload.get("weekly_data") != data:
            raise AssistantError("模型生成未绑定当前运行数据；请重新生成摘要")
        summary = domain.apply_generated_summary(task["name"], draft, data)
        gate = {
            "provider": "byok",
            "model": (ai.get("request") or {}).get("model") or "",
            "generate_ai_run_id": ai["id"],
            "judge_ai_run_id": latest["id"],
            "verdict": verdict["decision"],
            "reason": str(verdict.get("label") or verdict.get("decision")),
            "summary_digest": summary_digest,
            "core_digest": core,
            "data_sha256": data_artifact["sha256"],
            "draft_summary_sha256": draft_artifact["sha256"],
            "judged_at": verdict.get("checked_at") or latest.get("finished_at"),
        }
        report, manifest = domain.build_report(task["name"], data, summary, gate=gate, draft=False)
        contents = {
            "weekly-summary.md": summary,
            "weekly-report.md": report,
            "weekly-report.json": json.dumps(manifest, ensure_ascii=False, indent=2),
        }
        artifacts = self.store.publish_model_bundle(task["id"], run["id"], contents)
        self.store.finalize_model_publication(run["id"])
        self.store.cleanup_run_storage(run["id"])
        published = next(item for item in artifacts if item["name"] == "weekly-report.json")
        self.store.add_event(
            f"模型发布正式周报：{gate['model']} / {gate['verdict']} / judge {latest['id']}",
            task_id=task["id"],
            run_id=run["id"],
        )
        return published

    # ---------- context and prompts ----------

    def _context(self, task_id, run_id=None):
        task = self.store.get_task(task_id)
        if not task:
            raise AssistantError("任务不存在")
        run = None
        if run_id:
            run = self.store.get_run(run_id)
            if not run:
                raise AssistantError("运行不存在")
            if run["task_id"] != task["id"]:
                raise AssistantError("运行不属于当前任务")
        if run is None and task.get("latest_run_id"):
            run = self.store.get_run(task["latest_run_id"])
        steps = self.store.get_steps(run["id"]) if run else []
        artifacts = self.store.list_artifacts(run_id=run["id"]) if run else self.store.list_artifacts(task_id=task["id"])
        checkpoints = self.store.get_checkpoints(run["id"]) if run else []
        return task, run, steps, artifacts, checkpoints

    def _messages(self, capability, task, run, steps, artifacts, checkpoints, instruction, trace=None):
        data = next((a for a in artifacts if a["name"] == "weekly-data.json"), None)
        draft_summary = next((a for a in artifacts if a["name"] == "weekly-summary.draft.md"), None)
        latest_generated = self._latest_completed_generate(task["id"], run["id"] if run else None)
        payload = {
            "capability": capability,
            "task": {"id": task["id"], "name": task["name"], "steps": task["steps"], "status": task["status"]},
            "run": {
                "id": run["id"],
                "status": run["status"],
                "cursor": run["cursor"],
                "attempt": run["attempt"],
                "last_error": run.get("last_error"),
            }
            if run
            else None,
            "steps": [{"idx": s["idx"], "name": s["name"], "status": s["status"], "error": s.get("error")} for s in steps],
            "artifacts": [{"name": a["name"], "bytes": a["bytes"], "sha256": a["sha256"]} for a in artifacts],
            "checkpoints": [{"cursor": c["cursor"], "sha": c["sha"]} for c in checkpoints],
            "instruction": str(instruction or "")[:2000],
        }
        if data:
            payload["weekly_data"] = json.loads(Path(data["path"]).read_text(encoding="utf-8"))
        if run and data and draft_summary:
            model_digest = (latest_generated.get("response") or {}).get("summary_digest", "") if latest_generated else ""
            payload["current"] = {
                "data_sha256": data["sha256"],
                "draft_summary_sha256": draft_summary["sha256"],
                "core_digest": domain.core_digest(task, run, data["sha256"], draft_summary["sha256"], model_digest or ""),
            }
        if capability == "judge" and latest_generated:
            response = latest_generated.get("response") or {}
            payload["pending_summary"] = {
                "generate_ai_run_id": latest_generated["id"],
                "summary_digest": response.get("summary_digest") or domain.digest(response.get("markdown", "")),
                "markdown": response.get("markdown", "")[:12000],
            }
        if capability == "plan":
            payload["trace"] = trace or []
            payload["allowed_tools"] = ["task_snapshot", "list_artifacts", "checkpoint_status"]
        system = (
            "你是 Run Harbor 的业务助手。只返回一个 JSON 对象，不要 Markdown 代码围栏。"
            "不得编造未在输入中出现的数字、文件名或状态。"
            "判断: {decision: low|medium|high, label, score:0-100, reasons:[], evidence:[{kind,ref,quote}], needs_review:[]}；"
            "若输入有 pending_summary，必须基于该模型摘要判断，不能另写摘要。"
            "解释: {markdown, sources:[{kind,ref,label}]}。"
            "生成: {markdown, notes:[]}，数字必须沿用输入；此摘要将进入正式周报，只有模型生成并再次判断后才能发布。"
            "规划: {action: tool|finish, tool, args, summary}；只能使用 allowed_tools，不能请求 shell、SQL 或任意代码；"
            "已有足够信息时返回 finish。"
        )
        return [
            {"role": "system", "content": system},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ]

    def _latest_completed_generate(self, task_id, run_id):
        if not task_id or not run_id:
            return None
        for item in self.store.list_ai_runs(task_id, limit=60):
            response = item.get("response") or {}
            if (
                item["capability"] == "generate"
                and item["status"] == "completed"
                and item.get("run_id") == run_id
                and response.get("generated_by") == "model"
                and response.get("markdown")
            ):
                return item
        return None

    def _message_payload(self, messages):
        try:
            return json.loads(messages[-1]["content"])
        except (IndexError, KeyError, TypeError, ValueError):
            return {}

    def _expected_binding(self, ai, messages):
        if ai["capability"] != "judge":
            return {}
        payload = self._message_payload(messages)
        pending = payload.get("pending_summary") or {}
        current = payload.get("current") or {}
        if not pending.get("generate_ai_run_id") or not pending.get("summary_digest") or not current.get("core_digest"):
            return {}
        return {
            "generate_ai_run_id": pending["generate_ai_run_id"],
            "summary_digest": pending["summary_digest"],
            "core_digest": current["core_digest"],
        }

    def _scope(self, cfg, messages, capability, task, run):
        return {
            "capability": capability,
            "destination": cfg["base_url"],
            "model": cfg["model"],
            "config_version": cfg["config_version"],
            "key_fingerprint": cfg["key_fingerprint"],
            "task_id": task["id"],
            "run_id": run["id"] if run else None,
            "messages": messages,
            "messages_digest": domain.digest(messages),
            "fields": ["任务名称", "步骤清单", "运行状态", "产物名称与哈希", "检查点游标"],
            "generated_at": domain.now_iso(),
        }

    # ---------- local fallbacks ----------

    def _local_result(self, capability, task, run, steps, artifacts, checkpoints):
        if capability == "judge":
            return domain.local_judgment(task, steps or [{"name": name, "status": "pending"} for name in task["steps"]])
        if capability == "explain":
            return domain.local_explanation(task, run, steps, checkpoints)
        if capability == "generate":
            data = next((a for a in artifacts if a["name"] == "weekly-data.json"), None)
            payload = json.loads(Path(data["path"]).read_text(encoding="utf-8")) if data else {
                "weeks": [{"week": "暂无数据", "reports": 0, "blocked": 0, "hours": 0}],
                "totals": {"reports": 0, "blocked": 0, "hours": 0},
            }
            summary = domain.local_summary(task["name"], payload)
            return {"markdown": summary["markdown"], "notes": ["本地规则生成；运行数据步骤后可获得数字。"], "generated_by": "local_rules_v1"}
        return domain.local_plan(task, steps, artifacts, checkpoints)

    # ---------- validation and tools ----------

    def _parse_json(self, content):
        text = content.strip()
        if text.startswith("```"):
            text = text.strip("`")
            if text.lower().startswith("json"):
                text = text[4:]
        try:
            value = json.loads(text)
        except ValueError:
            start, end = text.find("{"), text.rfind("}")
            if start < 0 or end <= start:
                raise AssistantError("模型没有返回 JSON 对象") from None
            try:
                value = json.loads(text[start : end + 1])
            except ValueError:
                raise AssistantError("模型返回的 JSON 无法解析") from None
        if not isinstance(value, dict):
            raise AssistantError("模型返回的顶层必须是对象")
        return value

    def _validate(self, capability, value, ai, expected=None):
        expected = expected or {}
        if capability == "judge":
            if value.get("decision") not in ("low", "medium", "high"):
                raise AssistantError("判断结果 decision 无效")
            if not isinstance(value.get("reasons"), list):
                raise AssistantError("判断结果缺少 reasons")
            value["generated_by"] = "model"
            value["checked_at"] = domain.now_iso()
            if expected:
                value["generate_ai_run_id"] = expected["generate_ai_run_id"]
                value["summary_digest"] = expected["summary_digest"]
                value["core_digest"] = expected["core_digest"]
            return value
        if capability == "explain":
            if not isinstance(value.get("markdown"), str) or not value["markdown"].strip():
                raise AssistantError("解释结果缺少 markdown")
            if not isinstance(value.get("sources"), list):
                value["sources"] = []
            value["generated_by"] = "model"
            return value
        if capability == "generate":
            if not isinstance(value.get("markdown"), str) or not value["markdown"].strip():
                raise AssistantError("生成结果缺少 markdown")
            if len(value["markdown"]) > 20000:
                raise AssistantError("生成内容超过 20000 字符")
            value["markdown"] = value["markdown"].strip()
            value["generated_by"] = "model"
            value["summary_digest"] = domain.digest(value["markdown"])
            value["formal_candidate"] = True
            return value
        if capability == "plan":
            action = value.get("action")
            if action == "finish":
                if not isinstance(value.get("summary"), str) or not value["summary"].strip():
                    raise AssistantError("规划结束缺少 summary")
                return {"action": "finish", "summary": value["summary"][:1000]}
            if action != "tool":
                raise AssistantError("规划 action 必须是 tool 或 finish")
            tool = value.get("tool")
            if tool not in ("task_snapshot", "list_artifacts", "checkpoint_status"):
                raise AssistantError("模型请求了未登记的工具")
            args = value.get("args") or {}
            if not isinstance(args, dict):
                raise AssistantError("工具参数必须是对象")
            return {"action": "tool", "tool": tool, "args": args}
        raise AssistantError("未知能力")

    def _run_tool(self, tool, args, ai):
        task_id = args.get("task_id") or ai["task_id"]
        if task_id != ai["task_id"]:
            raise AssistantError("工具参数越过了当前任务范围")
        task = self.store.get_task(ai["task_id"])
        if tool == "task_snapshot":
            runs = self.store.list_runs(task_id, limit=1)
            run = runs[0] if runs else None
            steps = self.store.get_steps(run["id"]) if run else []
            return {
                "task": {"id": task["id"], "name": task["name"], "status": task["status"]},
                "steps": [{"name": s["name"], "status": s["status"]} for s in steps],
                "last_error": run.get("last_error") if run else None,
            }
        if tool == "list_artifacts":
            artifacts = self.store.list_artifacts(task_id=task_id)
            return {"count": len(artifacts), "artifacts": [{"name": a["name"], "sha256": a["sha256"]} for a in artifacts]}
        if tool == "checkpoint_status":
            run_id = args.get("run_id") or ai.get("run_id")
            if run_id != ai.get("run_id"):
                raise AssistantError("检查点工具只能读取本次运行")
            checkpoints = self.store.get_checkpoints(run_id) if run_id else []
            return {"count": len(checkpoints), "cursors": [c["cursor"] for c in checkpoints]}
        raise AssistantError("工具未登记")
