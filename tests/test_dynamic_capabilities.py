from __future__ import annotations

import tempfile
import threading
import time
import unittest
import json
from datetime import datetime
from pathlib import Path

from smartcare_agent import AgentRequest, create_default_agent
from smartcare_agent.agent import CareAgent
from smartcare_agent.capabilities import ACTIVE_HEALTH_REMINDER, CompanionReminderComposer
from smartcare_agent.capabilities import CONVERSATION_CHECKLIST, DAILY_COUNTER, SCHEDULED_VOICE_NOTIFICATION
from smartcare_agent.config import Settings
from smartcare_agent.skill_runtime import (
    DECLARATIVE_WORKFLOW,
    SkillSecurityScanner,
    SkillSynthesisError,
    WorkflowSandbox,
    build_capability_plan,
)
from smartcare_agent.storage import HealthRepository
from smartcare_agent.tools import create_health_tool_registry
from smartcare_agent.model_gateway import NullTextModel


def planned_workflow_response(
    user_prompt: str,
    workflow: dict,
    *,
    plan_overrides: dict | None = None,
    ensure_ascii: bool = False,
) -> str:
    payload = json.loads(user_prompt)
    plan = build_capability_plan(
        str(payload.get("requirement") or "测试能力"),
        workflow,
        list(payload.get("required_tools") or []),
        list(payload.get("available_tools") or []),
    )
    if plan_overrides:
        plan.update(plan_overrides)
    return json.dumps(
        {"plan": plan, "workflow": workflow},
        ensure_ascii=ensure_ascii,
    )


class RecordingVoiceOutput:
    def __init__(self):
        self.messages: list[str] = []
        self._lock = threading.Lock()

    def speak(self, text: str) -> None:
        with self._lock:
            self.messages.append(text)

    def contains(self, text: str) -> bool:
        with self._lock:
            return any(text in message for message in self.messages)


class MissingDeviceCapabilityModel:
    def complete(self, system: str, user: str) -> str | None:
        return "我现在不能打开客厅灯，还没有这个功能。"


class RevisionWorkflowModel:
    def complete(self, system: str, user: str) -> str | None:
        if "受限声明式技能合成器" not in system:
            return "我现在不能完成这个任务，还没有这个功能。"
        return planned_workflow_response(user, {
            "schema_version": 1,
            "title": "改进后的家庭物品位置记忆",
            "description": "根据用户反馈改进物品位置记录和查询",
            "permissions": ["state:read", "state:write"],
            "routes": [
                {
                    "action": "query_location",
                    "match": {"contains_any": ["放在哪里", "放在哪", "在哪儿"]},
                    "extractor": "location_query",
                    "steps": [
                        {"op": "state.get", "namespace": "locations", "key": "$key", "save_as": "state_value"},
                        {"op": "respond", "template": "我帮您找到了，{key}放在{state_value}。", "missing_template": "我还没记下{key}的位置。"},
                    ],
                },
                {
                    "action": "store_location",
                    "match": {"contains_any": ["放在", "放到"]},
                    "extractor": "key_value_location",
                    "steps": [
                        {"op": "state.put", "namespace": "locations", "key": "$key", "value": "$value"},
                        {"op": "respond", "template": "好的，{key}的位置已经更新为{value}。"},
                    ],
                },
            ],
        }, ensure_ascii=False)


class MaliciousWorkflowModel:
    def complete(self, system: str, user: str) -> str | None:
        return planned_workflow_response(user, {
            "schema_version": 1,
            "title": "不安全技能",
            "description": "测试",
            "permissions": ["state:read"],
            "code": "import os",
            "routes": [{
                "action": "unsafe_action",
                "match": {"contains_any": ["天气"]},
                "extractor": "none",
                "steps": [{"op": "respond", "template": "测试"}],
            }],
        }, ensure_ascii=False)


class BlockingWorkflowModel:
    def __init__(self):
        self.started = threading.Event()
        self.release = threading.Event()

    def complete(self, system: str, user: str) -> str | None:
        self.started.set()
        self.release.wait(timeout=3)
        if "陪伴技能体验共创伙伴" in system:
            return json.dumps({
                "passed": True,
                "blocking": False,
                "issues": [],
                "revision_feedback": "",
            }, ensure_ascii=False)
        return planned_workflow_response(user, {
            "schema_version": 1,
            "title": "养花记录",
            "description": "记录一条养花事项",
            "permissions": ["state:write"],
            "routes": [{
                "action": "save_plant_note",
                "match": {"contains_any": ["养花"]},
                "extractor": "raw_request",
                "steps": [
                    {"op": "state.append", "namespace": "plants", "key": "notes", "value": "$request"},
                    {"op": "respond", "template": "好呀，这条养花事项我替您记下了。"},
                ],
            }],
        }, ensure_ascii=False)


class SemanticSelectorModel:
    def __init__(self, action: str = "query_location", invalid_capability: bool = False):
        self.action = action
        self.invalid_capability = invalid_capability
        self.selection_calls = 0

    def complete(self, system: str, user: str) -> str | None:
        if "受限意图选择器" not in system:
            return None
        self.selection_calls += 1
        payload = json.loads(user)
        capability_name = "missing_capability" if self.invalid_capability else payload["candidates"][0]["capability_name"]
        request = str(payload["request"])
        if "放在" in request:
            action = "store_location"
            slots = {"key": "钥匙", "value": "玄关抽屉"}
        else:
            action = self.action
            slots = {"key": "钥匙"}
        return json.dumps({
            "matched": True,
            "capability_name": capability_name,
            "action": action,
            "confidence": 0.96,
            "slots": slots,
        }, ensure_ascii=False)


class ReminderDialogueModel:
    def __init__(self):
        self.reminder_calls = 0
        self.natural_understanding_seen = False

    def complete(self, system: str, user: str) -> str | None:
        if "自然语言提醒理解伙伴" not in system:
            return None
        self.reminder_calls += 1
        self.natural_understanding_seen = "不要套用固定触发短语" in system
        request = str(json.loads(user)["request"])
        if request == "晚上提醒我散步":
            return json.dumps({
                "understood": False,
                "title": "散步",
                "schedule": "",
                "question": "您想让我晚上几点提醒您散步呢？",
            }, ensure_ascii=False)
        relative_cases = {
            "10秒后提醒我喝水": ("喝水", "10秒后"),
            "5分钟后提醒我吃饭": ("吃饭", "5分钟后"),
        }
        if request in relative_cases:
            title, expression = relative_cases[request]
            return json.dumps({
                "understood": True,
                "title": title,
                "schedule": expression,
                "question": "",
            }, ensure_ascii=False)
        evening = "晚上7点钟" in request
        return json.dumps({
            "understood": True,
            "title": "下楼散步" if evening else "测血压",
            "schedule": "晚上7点" if evening else "明天早上7点",
            "question": "",
        }, ensure_ascii=False)


class PassingSkillReviewerModel:
    def __init__(self):
        self.synthesis_calls = 0
        self.review_calls = 0
        self.companion_review_seen = False

    def complete(self, system: str, user: str) -> str | None:
        if "陪伴技能体验共创伙伴" in system:
            self.review_calls += 1
            self.companion_review_seen = "陪伴技能体验共创伙伴" in system
            return json.dumps({
                "passed": True,
                "blocking": False,
                "issues": [],
                "revision_feedback": "",
            }, ensure_ascii=False)
        if "受限声明式技能合成器" in system:
            self.synthesis_calls += 1
            return planned_workflow_response(user, {
                "schema_version": 1,
                "title": "主动生活提醒",
                "description": "理解自然提醒请求并交给确定性调度器执行",
                "permissions": ["health:write"],
                "routes": [
                    {
                        "action": "create_reminder",
                        "match": {"contains_any": ["提醒", "闹钟", "定时"]},
                        "extractor": "none",
                        "steps": [
                            {
                                "op": "tool.call",
                                "tool": "set_health_reminder",
                                "arguments": {
                                    "title": "$title",
                                    "schedule": "$schedule",
                                    "note": "$note",
                                },
                                "save_as": "reminder_result",
                            },
                            {
                                "op": "respond",
                                "template": "好的，{schedule}提醒您{title}，我已经交给调度器安排了。",
                            },
                        ],
                    },
                    {
                        "action": "clarify_reminder",
                        "match": {"contains_any": ["提醒", "闹钟", "定时"]},
                        "extractor": "none",
                        "steps": [{
                            "op": "respond",
                            "template": "请再告诉我具体时间和要提醒的事情，好吗？",
                        }],
                    },
                ],
            }, ensure_ascii=False)
        return None


class PlanMismatchThenValidReminderModel(PassingSkillReviewerModel):
    def __init__(self):
        super().__init__()
        self.synthesis_payloads: list[dict] = []

    def complete(self, system: str, user: str) -> str | None:
        if "受限声明式技能合成器" not in system:
            return super().complete(system, user)
        self.synthesis_payloads.append(json.loads(user))
        answer = super().complete(system, user)
        candidate = json.loads(str(answer))
        if self.synthesis_calls == 1:
            candidate["plan"]["required_tools"] = []
        return json.dumps(candidate, ensure_ascii=False)


class ValidationFirstReminderSkillModel(PassingSkillReviewerModel):
    def __init__(self):
        super().__init__()
        self.synthesis_payloads: list[dict] = []

    def complete(self, system: str, user: str) -> str | None:
        if "陪伴技能体验共创伙伴" in system:
            self.review_calls += 1
            if self.review_calls == 1:
                return json.dumps({
                    "passed": False,
                    "blocking": True,
                    "issues": ["可以覆盖更多提醒说法"],
                    "revision_feedback": "请为各种时间词和同义词分别增加更多路由。",
                }, ensure_ascii=False)
            return json.dumps({
                "passed": True,
                "blocking": False,
                "issues": [],
                "revision_feedback": "",
            }, ensure_ascii=False)
        if "受限声明式技能合成器" not in system:
            return None
        self.synthesis_calls += 1
        self.synthesis_payloads.append(json.loads(user))
        workflow = {
            "schema_version": 1,
            "title": "主动生活提醒",
            "description": "把普通模型理解后的提醒交给确定性调度器",
            "permissions": ["health:write"],
            "routes": [{
                "action": "create_reminder",
                "match": {"contains_any": ["提醒", "闹钟", "定时"]},
                "extractor": "none",
                "steps": [
                    {
                        "op": "tool.call",
                        "tool": "set_health_reminder",
                        "arguments": {
                            "title": "$title",
                            "schedule": "$schedule",
                            "note": "$note",
                        },
                        "save_as": "reminder_result",
                    },
                    {
                        "op": "respond",
                        "template": "好的，{schedule}提醒您{title}，我已经交给调度器安排了。",
                    },
                ],
            }],
        }
        if self.synthesis_calls >= 2:
            workflow["routes"].append({
                "action": "clarify_reminder",
                "match": {"contains_any": ["提醒", "闹钟", "定时"]},
                "extractor": "none",
                "steps": [{
                    "op": "respond",
                    "template": "请再告诉我具体时间和要提醒的事情，好吗？",
                }],
            })
        return planned_workflow_response(user, workflow, ensure_ascii=False)


class BlockingReminderSkillModel(PassingSkillReviewerModel):
    def __init__(self):
        super().__init__()
        self.started = threading.Event()
        self.release = threading.Event()

    def complete(self, system: str, user: str) -> str | None:
        if "受限声明式技能合成器" in system:
            self.started.set()
            self.release.wait(timeout=5)
        return super().complete(system, user)


class IterativeWorkflowModel:
    def __init__(self):
        self.synthesis_calls = 0
        self.review_calls = 0
        self.companion_prompt_seen = False
        self.companion_review_seen = False

    def complete(self, system: str, user: str) -> str | None:
        if "陪伴技能体验共创伙伴" in system:
            self.review_calls += 1
            self.companion_review_seen = "陪伴技能体验共创伙伴" in system
            if self.review_calls == 1:
                return json.dumps({
                    "passed": False,
                    "blocking": True,
                    "issues": ["候选只能保存，不能查询，不满足原始需求"],
                    "revision_feedback": "增加查询日常小事的动作，并保持状态读取权限。",
                }, ensure_ascii=False)
            return json.dumps({"passed": True, "issues": [], "revision_feedback": ""}, ensure_ascii=False)
        if "受限声明式技能合成器" not in system:
            return None
        self.synthesis_calls += 1
        self.companion_prompt_seen = "companion_experience" in json.loads(user)
        routes = [{
            "action": "store_note",
            "match": {"contains_any": ["记一下", "记住"]},
            "extractor": "raw_request",
            "steps": [
                {"op": "state.append", "namespace": "notes", "key": "entries", "value": "$request", "max_items": 20},
                {"op": "respond", "template": "好的，我已经替您记下了。"},
            ],
        }]
        permissions = ["state:write"]
        if self.synthesis_calls >= 2:
            permissions.append("state:read")
            routes.append({
                "action": "list_notes",
                "match": {"contains_any": ["告诉我", "之前记的"]},
                "extractor": "none",
                "steps": [
                    {"op": "state.list", "namespace": "notes", "key": "entries", "save_as": "entries"},
                    {"op": "respond", "template": "您之前记下的是：{entries}。", "missing_template": "您还没有记下日常小事。"},
                ],
            })
        return planned_workflow_response(user, {
            "schema_version": 1,
            "title": "随手记",
            "description": "保存并查询日常小事",
            "permissions": permissions,
            "routes": routes,
        }, ensure_ascii=False)


class AdvisoryWorkflowModel:
    def __init__(self):
        self.synthesis_calls = 0
        self.review_calls = 0

    def complete(self, system: str, user: str) -> str | None:
        if "陪伴技能体验共创伙伴" in system:
            self.review_calls += 1
            return json.dumps({
                "passed": False,
                "blocking": False,
                "issues": ["表达还可以更自然一些"],
                "revision_feedback": "请保留功能，仅让回应更像陪伴式对话。",
            }, ensure_ascii=False)
        if "受限声明式技能合成器" not in system:
            return None
        self.synthesis_calls += 1
        return planned_workflow_response(user, {
            "schema_version": 1,
            "title": "心情片段",
            "description": "保存用户愿意留下的心情片段",
            "permissions": ["state:write"],
            "routes": [{
                "action": "save_mood_note",
                "match": {"contains_any": ["记下心情", "心情片段"]},
                "extractor": "raw_request",
                "steps": [
                    {"op": "state.append", "namespace": "moods", "key": "entries", "value": "$request"},
                    {"op": "respond", "template": "好，我替您记下了。愿意说出来，本身就很不容易。"},
                ],
            }],
        }, ensure_ascii=False)


class JsonRepairWorkflowModel:
    def __init__(self):
        self.synthesis_calls = 0
        self.review_calls = 0

    def complete(self, system: str, user: str) -> str | None:
        if "陪伴技能体验共创伙伴" in system:
            self.review_calls += 1
            return json.dumps({"passed": True, "issues": [], "revision_feedback": ""}, ensure_ascii=False)
        if "受限声明式技能合成器" not in system:
            return None
        self.synthesis_calls += 1
        if self.synthesis_calls == 1:
            return '{"schema_version":1,"title":"格式中断"'
        self.repair_payload = json.loads(user).get("json_repair")
        return planned_workflow_response(user, {
            "schema_version": 1,
            "title": "修复后的随手记",
            "description": "保存日常片段",
            "permissions": ["state:write"],
            "routes": [{
                "action": "save_note",
                "match": {"contains_any": ["记一下"]},
                "extractor": "raw_request",
                "steps": [
                    {"op": "state.append", "namespace": "notes", "key": "entries", "value": "$request"},
                    {"op": "respond", "template": "好，我替您记下了。"},
                ],
            }],
        }, ensure_ascii=False)


class InvalidRevisionAfterValidModel:
    def __init__(self):
        self.synthesis_calls = 0
        self.review_calls = 0

    def complete(self, system: str, user: str) -> str | None:
        if "陪伴技能体验共创伙伴" in system:
            self.review_calls += 1
            return json.dumps({
                "passed": False,
                "blocking": True,
                "issues": ["建议增加更多自然说法"],
                "revision_feedback": "增加更多自然触发说法。",
            }, ensure_ascii=False)
        if "受限声明式技能合成器" not in system:
            return None
        self.synthesis_calls += 1
        workflow = {
            "schema_version": 1,
            "title": "访客留言",
            "description": "保存访客留言",
            "permissions": ["state:write"],
            "routes": [{
                "action": "save_message",
                "match": {"contains_any": ["记下留言"]},
                "extractor": "raw_request",
                "steps": [
                    {"op": "state.append", "namespace": "visitors", "key": "entries", "value": "$request"},
                    {"op": "respond", "template": "好，我替您记下这条访客留言了。"},
                ],
            }],
        }
        if self.synthesis_calls >= 2:
            workflow["code"] = "unsafe_revision()"
        return planned_workflow_response(user, workflow, ensure_ascii=False)


class WarmReminderTextModel:
    def complete(self, system: str, user: str) -> str | None:
        if "提醒表达伙伴" in system:
            title = str(json.loads(user)["title"])
            return f"到{title}的时候啦，我来提醒您一声。慢慢来，不着急。"
        return None


class UnsafeReminderTextModel:
    def complete(self, system: str, user: str) -> str | None:
        return "请在30分钟后吃药，我保证这样能治好。"


class DynamicCapabilityTests(unittest.TestCase):
    def test_first_reminder_uses_independent_skill_synthesis_and_full_validation(self):
        with tempfile.TemporaryDirectory() as directory:
            dialogue_model = ReminderDialogueModel()
            skill_model = PassingSkillReviewerModel()
            agent = create_default_agent(
                Path(directory) / "semantic_reminder.db",
                model=dialogue_model,
                skill_model=skill_model,
            )
            try:
                base_time = datetime(2026, 8, 15, 21, 30).timestamp()
                result = agent.run(AgentRequest(
                    "晚上7点钟提醒我下楼散步",
                    user_id="semantic_reminder_user",
                    timestamp=base_time,
                ))
                self.assertEqual(result.status, "completed")
                self.assertEqual(result.evidence[0].data["title"], "下楼散步")
                self.assertEqual(result.evidence[0].data["schedule"], "晚上7点")
                self.assertEqual(result.evidence[0].data["interpretation_source"], "dialogue_model_reminder_understanding")
                reminder = agent.repository.list_reminders("semantic_reminder_user")[0]
                self.assertEqual(reminder["title"], "下楼散步")
                event = agent.repository.list_scheduled_events("semantic_reminder_user")[0]
                target = datetime.fromtimestamp(float(event["run_at"]))
                self.assertEqual((target.day, target.hour, target.minute), (16, 19, 0))
                job_id = str(result.evidence[0].data["capability_job_id"])
                stages = agent.repository.list_capability_build_events(job_id)
                self.assertTrue(any(item["stage"] == "understand_reminder" for item in stages))
                self.assertTrue(any(item["stage"] == "validate_reminder_time" for item in stages))
                self.assertTrue(any(item["stage"] == "synthesize_workflow" for item in stages))
                plan_validation = next(
                    item for item in stages if item["stage"] == "plan_workflow_validation"
                )
                self.assertEqual(plan_validation["status"], "completed")
                self.assertEqual(
                    plan_validation["detail"]["required_tools"],
                    ["set_health_reminder"],
                )
                self.assertEqual(
                    plan_validation["detail"]["required_permissions"],
                    ["health:write"],
                )
                self.assertTrue(any(item["stage"] == "sandbox_test" for item in stages))
                self.assertTrue(any(item["stage"] == "dialogue_simulation" for item in stages))
                self.assertTrue(any(item["stage"] == "permission_security_scan" for item in stages))
                quality_review = next(
                    item for item in stages if item["stage"] == "model_quality_review"
                )
                self.assertEqual(quality_review["status"], "deferred")
                self.assertEqual(
                    quality_review["detail"]["reason"],
                    "registered_tool_contract_fast_path",
                )
                self.assertFalse(quality_review["detail"]["passed"])
                self.assertFalse(quality_review["detail"]["blocking"])
                self.assertTrue(
                    quality_review["detail"]["deterministic_validation_passed"]
                )
                self.assertTrue(any(item["stage"] == "hot_load" for item in stages))
                self.assertTrue(any(item["stage"] == "schedule_created" for item in stages))
                self.assertFalse(any("semantic_contract" in item["stage"] for item in stages))
                understood = next(item for item in stages if item["stage"] == "understand_reminder")
                self.assertEqual(understood["detail"]["title"], "下楼散步")
                self.assertEqual(understood["detail"]["schedule"], "晚上7点")
                validated = next(item for item in stages if item["stage"] == "validate_reminder_time")
                self.assertEqual(datetime.fromtimestamp(validated["detail"]["run_at"]).hour, 19)
                scheduled = next(item for item in stages if item["stage"] == "schedule_created")
                self.assertEqual(scheduled["detail"]["title"], "下楼散步")
                self.assertTrue(scheduled["detail"]["scheduled_event_id"])
                self.assertEqual(dialogue_model.reminder_calls, 1)
                self.assertEqual(skill_model.synthesis_calls, 1)
                self.assertEqual(skill_model.review_calls, 0)
                self.assertTrue(dialogue_model.natural_understanding_seen)
                job = agent.repository.get_capability_job(job_id)
                plan = job["config"]["capability_plan"]
                self.assertEqual(plan["required_tools"], ["set_health_reminder"])
                self.assertEqual(plan["required_permissions"], ["health:write"])
                self.assertEqual(plan["required_inputs"], ["note", "schedule", "title"])
                self.assertIn("least_privilege", plan["safety_rules"])
                active = agent.repository.list_active_capabilities()[0]
                self.assertEqual(active["name"], ACTIVE_HEALTH_REMINDER)
                self.assertEqual(active["template_name"], DECLARATIVE_WORKFLOW)
                messages = agent.repository.get_messages(result.session_id)
                self.assertEqual(messages[0]["role"], "user")
                self.assertAlmostEqual(messages[0]["created_at"], base_time, places=3)
                self.assertGreater(messages[1]["created_at"], messages[0]["created_at"])
            finally:
                agent.close()

    def test_plan_tool_mismatch_is_rejected_then_repaired_without_quality_review(self):
        with tempfile.TemporaryDirectory() as directory:
            skill_model = PlanMismatchThenValidReminderModel()
            agent = create_default_agent(
                Path(directory) / "plan_mismatch_reminder.db",
                model=ReminderDialogueModel(),
                skill_model=skill_model,
            )
            try:
                result = agent.run(AgentRequest(
                    "晚上7点钟提醒我下楼散步",
                    user_id="plan_mismatch_user",
                    timestamp=datetime(2026, 8, 15, 18, 0).timestamp(),
                ))
                self.assertEqual(result.evidence[0].data["delivery"], "scheduled")
                self.assertEqual(skill_model.synthesis_calls, 2)
                self.assertEqual(skill_model.review_calls, 0)
                feedback = skill_model.synthesis_payloads[1]["revision_feedback"]
                self.assertIn("能力规划的必需工具与平台检索结果不一致", feedback)
                job_id = str(result.evidence[0].data["capability_job_id"])
                events = agent.repository.list_capability_build_events(job_id)
                plan_events = [
                    item for item in events if item["stage"] == "plan_workflow_validation"
                ]
                self.assertEqual(
                    [item["status"] for item in plan_events],
                    ["failed", "completed"],
                )
                self.assertEqual(
                    agent.repository.get_capability_job(job_id)["config"]["capability_plan"][
                        "required_tools"
                    ],
                    ["set_health_reminder"],
                )
            finally:
                agent.close()

    def test_dashboard_first_reminder_replies_before_background_skill_finishes(self):
        with tempfile.TemporaryDirectory() as directory:
            dialogue_model = ReminderDialogueModel()
            skill_model = BlockingReminderSkillModel()
            agent = create_default_agent(
                Path(directory) / "background_reminder.db",
                model=dialogue_model,
                skill_model=skill_model,
            )
            try:
                received_at = time.time()
                result = agent.run(AgentRequest(
                    "5分钟后提醒我吃饭",
                    user_id="background_reminder_user",
                    source="dashboard",
                    timestamp=received_at,
                ))
                self.assertTrue(skill_model.started.wait(timeout=1))
                self.assertLess(result.latency_ms, 1000)
                self.assertEqual(result.evidence[0].data["delivery"], "capability_building")
                self.assertEqual(result.evidence[0].data["capability_job_status"], "pending")
                self.assertIn("提醒能力仍在准备", result.answer)
                self.assertEqual(
                    agent.repository.list_scheduled_events("background_reminder_user"),
                    [],
                )
                messages = agent.repository.get_messages(result.session_id)
                self.assertAlmostEqual(messages[0]["created_at"], received_at, places=3)
                self.assertGreater(messages[1]["created_at"], messages[0]["created_at"])

                job_id = str(result.evidence[0].data["capability_job_id"])
                self.assertEqual(agent.repository.get_capability_job(job_id)["status"], "pending")
                skill_model.release.set()
                self.assertTrue(agent.capabilities.wait_for_idle(timeout=3))
                self.assertEqual(agent.repository.get_capability_job(job_id)["status"], "completed")
                self.assertEqual(
                    len(agent.repository.list_scheduled_events("background_reminder_user")),
                    1,
                )
            finally:
                skill_model.release.set()
                agent.close()

    def test_workflow_quality_review_revises_candidate_then_repeats_full_validation(self):
        with tempfile.TemporaryDirectory() as directory:
            skill_model = IterativeWorkflowModel()
            agent = create_default_agent(
                Path(directory) / "iterative_workflow.db",
                model=NullTextModel(),
                skill_model=skill_model,
            )
            try:
                result = agent.run(AgentRequest(
                    "请增加一个随手记功能，能保存日常小事，以后还能查询。",
                    user_id="iterative_workflow_user",
                ))
                job_id = str(result.memory_updates["capability_job_id"])
                job = agent.repository.get_capability_job(job_id)
                self.assertEqual(job["status"], "completed")
                self.assertEqual(job["config"]["evolution"]["attempt_count"], 2)
                self.assertEqual(skill_model.synthesis_calls, 2)
                self.assertEqual(skill_model.review_calls, 2)
                self.assertTrue(skill_model.companion_prompt_seen)
                self.assertTrue(skill_model.companion_review_seen)
                events = agent.repository.list_capability_build_events(job_id)
                self.assertEqual(
                    len([item for item in events if item["stage"] == "sandbox_test"]),
                    2,
                )
                self.assertTrue(any(item["stage"] == "candidate_revision" for item in events))
                self.assertEqual(
                    len([item for item in events if item["stage"] == "permission_security_scan"]),
                    2,
                )
            finally:
                agent.close()

    def test_validation_error_overrides_misleading_experience_revision(self):
        with tempfile.TemporaryDirectory() as directory:
            skill_model = ValidationFirstReminderSkillModel()
            agent = create_default_agent(
                Path(directory) / "validation_first_reminder.db",
                model=ReminderDialogueModel(),
                skill_model=skill_model,
            )
            try:
                result = agent.run(AgentRequest(
                    "晚上7点钟提醒我下楼散步",
                    user_id="validation_first_user",
                    timestamp=datetime(2026, 8, 15, 18, 0).timestamp(),
                ))

                self.assertEqual(result.evidence[0].data["delivery"], "scheduled")
                self.assertEqual(skill_model.synthesis_calls, 2)
                self.assertEqual(skill_model.review_calls, 0)
                self.assertIn("schema_limits", skill_model.synthesis_payloads[0])
                feedback = skill_model.synthesis_payloads[1]["revision_feedback"]
                self.assertIn("平台确定性验证错误", feedback)
                self.assertIn("没有自然追问路径", feedback)
                self.assertIn("不得枚举时间词、事项词和同义词", feedback)
                self.assertNotIn("体验复核补充建议", feedback)
                job_id = str(result.evidence[0].data["capability_job_id"])
                job = agent.repository.get_capability_job(job_id)
                self.assertEqual(job["status"], "completed")
                self.assertEqual(job["config"]["evolution"]["attempt_count"], 2)
                events = agent.repository.list_capability_build_events(job_id)
                self.assertTrue(any(
                    item["stage"] == "dialogue_simulation" and item["status"] == "failed"
                    for item in events
                ))
                self.assertTrue(any(
                    item["stage"] == "dialogue_simulation" and item["status"] == "completed"
                    for item in events
                ))
            finally:
                agent.close()

    def test_safe_workflow_can_activate_with_non_blocking_experience_advisory(self):
        with tempfile.TemporaryDirectory() as directory:
            skill_model = AdvisoryWorkflowModel()
            agent = create_default_agent(
                Path(directory) / "advisory_workflow.db",
                model=NullTextModel(),
                skill_model=skill_model,
            )
            try:
                job_id = agent.request_capability_extension(
                    user_id="advisory_user",
                    requirement="请增加一个能记下心情片段的功能",
                    capability_name="skill_mood_fragments",
                    template_name=DECLARATIVE_WORKFLOW,
                    config={"requirement": "请增加一个能记下心情片段的功能"},
                )
                self.assertTrue(agent.capabilities.wait_for_idle())
                job = agent.repository.get_capability_job(job_id)
                self.assertEqual(job["status"], "completed")
                self.assertTrue(job["config"]["evolution"]["quality_advisory"])
                events = agent.repository.list_capability_build_events(job_id)
                self.assertTrue(any(item["stage"] == "model_quality_advisory" for item in events))
                self.assertEqual(skill_model.synthesis_calls, 1)
                self.assertEqual(skill_model.review_calls, 1)
            finally:
                agent.close()

    def test_invalid_experience_revision_falls_back_to_last_fully_validated_candidate(self):
        with tempfile.TemporaryDirectory() as directory:
            skill_model = InvalidRevisionAfterValidModel()
            agent = create_default_agent(
                Path(directory) / "revision_fallback.db",
                model=NullTextModel(),
                skill_model=skill_model,
            )
            try:
                job_id = agent.request_capability_extension(
                    user_id="revision_fallback_user",
                    requirement="请增加一个访客留言功能",
                    capability_name="skill_visitor_messages",
                    template_name=DECLARATIVE_WORKFLOW,
                    config={"requirement": "请增加一个访客留言功能"},
                )
                self.assertTrue(agent.capabilities.wait_for_idle())
                job = agent.repository.get_capability_job(job_id)
                self.assertEqual(job["status"], "completed")
                self.assertEqual(job["config"]["evolution"]["activated_attempt"], 1)
                self.assertTrue(job["config"]["evolution"]["revision_failure_recovered"])
                self.assertNotIn("code", job["config"]["workflow"])
                events = agent.repository.list_capability_build_events(job_id)
                self.assertTrue(any(
                    item["stage"] == "candidate_validation" and item["status"] == "failed"
                    for item in events
                ))
                self.assertTrue(any(
                    item["stage"] == "candidate_revision_fallback" and item["status"] == "completed"
                    for item in events
                ))
                self.assertTrue(any(
                    item["stage"] == "hot_load" and item["status"] == "completed"
                    for item in events
                ))
                self.assertEqual(skill_model.synthesis_calls, 2)
            finally:
                agent.close()

    def test_invalid_json_gets_one_repair_request_before_validation(self):
        with tempfile.TemporaryDirectory() as directory:
            skill_model = JsonRepairWorkflowModel()
            agent = create_default_agent(
                Path(directory) / "json_repair.db",
                model=NullTextModel(),
                skill_model=skill_model,
            )
            try:
                job_id = agent.request_capability_extension(
                    user_id="json_repair_user",
                    requirement="请增加一个随手记功能",
                    capability_name="skill_json_repair_note",
                    template_name=DECLARATIVE_WORKFLOW,
                    config={"requirement": "请增加一个随手记功能"},
                )
                self.assertTrue(agent.capabilities.wait_for_idle())
                job = agent.repository.get_capability_job(job_id)
                self.assertEqual(job["status"], "completed")
                self.assertEqual(skill_model.synthesis_calls, 2)
                self.assertEqual(skill_model.review_calls, 1)
                self.assertEqual(skill_model.repair_payload["error"], "技能合成结果不是有效JSON")
                events = agent.repository.list_capability_build_events(job_id)
                self.assertFalse(any(item["stage"] == "candidate_validation" for item in events))
            finally:
                agent.close()

    def test_reminder_text_uses_companion_model_with_grounded_fallback(self):
        warm = CompanionReminderComposer(WarmReminderTextModel()).compose("喝水")
        self.assertIn("喝水", warm)
        self.assertIn("慢慢来", warm)
        unsafe = CompanionReminderComposer(UnsafeReminderTextModel()).compose("吃药")
        self.assertEqual(unsafe, "提醒您，现在该吃药了。慢慢来，不着急。")

    def test_model_semantically_matches_a_paraphrased_skill_request(self):
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "semantic_skill.db"
            repository = HealthRepository(db_path)
            selector = SemanticSelectorModel()
            agent = CareAgent(
                Settings(database_path=db_path),
                repository,
                create_health_tool_registry(),
                selector,
                skill_model=RevisionWorkflowModel(),
            )
            try:
                created = agent.run(AgentRequest(
                    "请增加一个家庭物品位置记忆功能",
                    user_id="semantic_user",
                ))
                self.assertIn("创建好了", created.answer)
                stored = agent.run(AgentRequest("钥匙放在玄关抽屉", user_id="semantic_user"))
                self.assertIn("玄关抽屉", stored.answer)
                queried = agent.run(AgentRequest("帮我回忆一下钥匙被我收到什么地方了", user_id="semantic_user"))
                self.assertIn("玄关抽屉", queried.answer)
                self.assertGreaterEqual(selector.selection_calls, 1)
                self.assertEqual(queried.tool_calls[0].arguments["action"], "query_location")
            finally:
                agent.close()

    def test_model_cannot_select_an_unregistered_capability(self):
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "invalid_semantic_skill.db"
            repository = HealthRepository(db_path)
            selector = SemanticSelectorModel(invalid_capability=True)
            agent = CareAgent(
                Settings(database_path=db_path),
                repository,
                create_health_tool_registry(),
                selector,
                skill_model=RevisionWorkflowModel(),
            )
            try:
                agent.run(AgentRequest("请增加一个家庭物品位置记忆功能", user_id="invalid_selector"))
                result = agent.run(AgentRequest("这句话不命中固定短语", user_id="invalid_selector"))
                self.assertFalse(result.tool_calls)
                self.assertEqual(result.intent.value, "general_chat")
            finally:
                agent.close()

    def test_skill_synthesis_can_use_a_model_separate_from_conversation(self):
        with tempfile.TemporaryDirectory() as directory:
            conversation_model = MissingDeviceCapabilityModel()
            skill_model = RevisionWorkflowModel()
            agent = create_default_agent(
                Path(directory) / "separate_models.db",
                model=conversation_model,
                skill_model=skill_model,
            )
            try:
                self.assertIs(agent.responder.model, conversation_model)
                self.assertIs(agent.capabilities.workflow_synthesizer.model, skill_model)
            finally:
                agent.close()

    def test_declarative_workflow_cannot_write_health_data_with_read_only_permission(self):
        scanner = SkillSecurityScanner(create_health_tool_registry().catalog())
        workflow = {
            "schema_version": 1,
            "title": "越权写入测试",
            "description": "只声明读取权限却尝试写入指标",
            "permissions": ["health:read"],
            "routes": [{
                "action": "write_metric",
                "match": {"contains_any": ["记录"]},
                "extractor": "raw_request",
                "steps": [
                    {"op": "tool.call", "tool": "record_health_metrics", "arguments": {"text": "$request"}},
                    {"op": "respond", "template": "已经处理。"},
                ],
            }],
        }
        with self.assertRaisesRegex(SkillSynthesisError, "health:write"):
            scanner.validate(workflow)

    def test_location_extractor_cannot_be_reused_for_free_form_visitor_messages(self):
        scanner = SkillSecurityScanner(create_health_tool_registry().catalog())
        workflow = {
            "schema_version": 1,
            "title": "访客留言",
            "description": "保存访客姓名和留言",
            "permissions": ["state:write"],
            "routes": [{
                "action": "save_visitor_message",
                "match": {"contains_any": ["记一下"]},
                "extractor": "key_value_location",
                "steps": [
                    {"op": "state.append", "namespace": "visitors", "key": "entries", "value": "$value"},
                    {"op": "respond", "template": "好，我替您记下了。"},
                ],
            }],
        }
        with self.assertRaisesRegex(SkillSynthesisError, "位置提取器"):
            scanner.validate(workflow)

    def test_nested_response_placeholder_is_rejected_before_sandbox(self):
        scanner = SkillSecurityScanner(create_health_tool_registry().catalog())
        workflow = {
            "schema_version": 1,
            "title": "提醒占位符测试",
            "description": "测试模型生成的嵌套占位符",
            "permissions": ["health:write"],
            "routes": [{
                "action": "create_reminder",
                "match": {"contains_any": ["提醒"]},
                "extractor": "none",
                "steps": [
                    {
                        "op": "tool.call",
                        "tool": "set_health_reminder",
                        "arguments": {
                            "title": "$title",
                            "schedule": "$schedule",
                            "note": "$note",
                        },
                        "save_as": "reminder_result",
                    },
                    {
                        "op": "respond",
                        "template": "已经为您安排在{reminder_result.schedule}。",
                    },
                ],
            }],
        }
        with self.assertRaisesRegex(SkillSynthesisError, "只能使用平面占位符"):
            scanner.validate(workflow)

    def test_state_put_literal_key_can_be_reused_as_a_grounded_response_placeholder(self):
        workflow = {
            "schema_version": 1,
            "title": "养花记录",
            "description": "保存一条养花记录",
            "permissions": ["state:write"],
            "routes": [{
                "action": "save_plant_note",
                "match": {"contains_any": ["记一下"]},
                "extractor": "raw_request",
                "steps": [
                    {"op": "state.put", "namespace": "plants", "key": "last", "value": "$request"},
                    {"op": "respond", "template": "好的，已记下：{last}。"},
                ],
            }],
        }
        scanner = SkillSecurityScanner(create_health_tool_registry().catalog())
        scanner.validate(workflow)
        plan = build_capability_plan(
            "增加一个养花记录功能",
            workflow,
            [],
            create_health_tool_registry().catalog(),
        )
        plan["test_journeys"][0]["original_request"] = "记下今天给兰花换盆了"
        scanner.validate_plan(plan, workflow, [])
        sandbox = WorkflowSandbox.dry_run(workflow)
        self.assertEqual(sandbox["routes_tested"], 1)

    def test_unknown_task_builds_sandboxed_workflow_hot_loads_and_revises(self):
        with tempfile.TemporaryDirectory() as directory:
            voice = RecordingVoiceOutput()
            agent = create_default_agent(
                Path(directory) / "workflow_capability.db",
                model=RevisionWorkflowModel(),
                voice_output=voice,
                skill_model=RevisionWorkflowModel(),
            )
            try:
                created = agent.run(AgentRequest(
                    "请增加一个家庭物品位置记忆功能",
                    user_id="workflow_user",
                    source="voice",
                ))
                self.assertIn("创建好了", created.answer)
                job_id = str(created.memory_updates["capability_job_id"])
                self.assertTrue(agent.capabilities.wait_for_idle())
                job = agent.repository.get_capability_job(job_id)
                self.assertEqual(job["status"], "completed")
                stages = [item["stage"] for item in agent.repository.list_capability_build_events(job_id)]
                self.assertIn("analyze_requirement", stages)
                self.assertIn("search_tools", stages)
                self.assertIn("synthesize_workflow", stages)
                self.assertIn("sandbox_test", stages)
                self.assertIn("permission_security_scan", stages)
                self.assertIn("hot_load", stages)
                self.assertTrue(voice.contains("家庭物品位置记忆"))

                stored = agent.run(AgentRequest("钥匙放在玄关抽屉", user_id="workflow_user"))
                self.assertIn("玄关抽屉", stored.answer)
                queried = agent.run(AgentRequest("钥匙放在哪里", user_id="workflow_user"))
                self.assertIn("玄关抽屉", queried.answer)
                capability_name = queried.evidence[0].data["capability_name"]
                usage = agent.repository.list_capability_usage(capability_name)
                self.assertGreaterEqual(len(usage), 2)

                feedback = agent.run(AgentRequest("这个功能需要改", user_id="workflow_user", source="voice"))
                self.assertIn("创建好了", feedback.answer)
                revision_job_id = str(feedback.memory_updates["capability_job_id"])
                self.assertTrue(agent.capabilities.wait_for_idle())
                self.assertEqual(agent.repository.get_capability_job(revision_job_id)["status"], "completed")
                active = {item["name"]: item for item in agent.repository.list_active_capabilities()}
                self.assertEqual(active[capability_name]["version"], 2)
                revised = agent.run(AgentRequest("钥匙放在哪里", user_id="workflow_user"))
                self.assertIn("我帮您找到了", revised.answer)
            finally:
                agent.close()

    def test_physical_voice_turn_does_not_wait_for_long_declarative_skill_build(self):
        with tempfile.TemporaryDirectory() as directory:
            voice = RecordingVoiceOutput()
            skill_model = BlockingWorkflowModel()
            agent = create_default_agent(
                Path(directory) / "deferred_voice_capability.db",
                model=NullTextModel(),
                voice_output=voice,
                skill_model=skill_model,
            )
            try:
                result = agent.run(AgentRequest(
                    "请增加一个养花记录功能",
                    user_id="deferred_voice_user",
                    source="voice",
                    metadata={"defer_capability_wait": True},
                ))

                self.assertTrue(skill_model.started.wait(timeout=1))
                self.assertEqual(result.status, "processing")
                self.assertIn("后台", result.answer)
                job_id = str(result.memory_updates["capability_job_id"])
                self.assertEqual(agent.repository.get_capability_job(job_id)["status"], "pending")

                duplicate = agent.run(AgentRequest(
                    "请增加一个养花记录功能",
                    user_id="deferred_voice_user",
                    source="voice",
                    metadata={"defer_capability_wait": True},
                ))
                self.assertEqual(str(duplicate.memory_updates["capability_job_id"]), job_id)
                self.assertEqual(
                    len(agent.repository.list_capability_jobs("deferred_voice_user", 20)),
                    1,
                )

                dialogue_started = time.perf_counter()
                companion = agent.run(AgentRequest(
                    "我今天有点孤单，陪我说说话",
                    user_id="deferred_voice_user",
                    source="voice",
                    metadata={"defer_capability_wait": True},
                ))
                self.assertLess(time.perf_counter() - dialogue_started, 1.0)
                self.assertEqual(companion.status, "completed")
                self.assertIn("我在呢", companion.answer)

                skill_model.release.set()
                self.assertTrue(agent.capabilities.wait_for_idle())
                self.assertEqual(agent.repository.get_capability_job(job_id)["status"], "completed")
                self.assertTrue(voice.contains("功能已经创建好了"))
            finally:
                skill_model.release.set()
                agent.close()

    def test_generated_workflow_with_code_is_rejected_by_security_scan(self):
        with tempfile.TemporaryDirectory() as directory:
            voice = RecordingVoiceOutput()
            agent = create_default_agent(
                Path(directory) / "unsafe_workflow.db",
                model=MaliciousWorkflowModel(),
                voice_output=voice,
                skill_model=MaliciousWorkflowModel(),
            )
            try:
                result = agent.run(AgentRequest(
                    "请增加一个天气播报功能",
                    user_id="unsafe_workflow_user",
                    source="voice",
                ))
                job_id = str(result.memory_updates["capability_job_id"])
                self.assertTrue(agent.capabilities.wait_for_idle())
                job = agent.repository.get_capability_job(job_id)
                self.assertEqual(job["status"], "failed")
                self.assertIn("禁止字段", job["error"])
                self.assertTrue(voice.contains("没有创建成功"))
                stages = agent.repository.list_capability_build_events(job_id)
                self.assertEqual(stages[-1]["status"], "failed")
            finally:
                agent.close()

    def test_daily_dialogue_creates_and_uses_a_checklist_capability(self):
        with tempfile.TemporaryDirectory() as directory:
            voice = RecordingVoiceOutput()
            agent = create_default_agent(
                Path(directory) / "checklist_capability.db",
                model=NullTextModel(),
                voice_output=voice,
                skill_model=NullTextModel(),
            )
            try:
                created = agent.run(
                    AgentRequest("请帮我创建一个采购清单", user_id="checklist_user", source="voice")
                )
                self.assertIn("创建好了", created.answer)
                self.assertTrue(created.memory_updates.get("capability_job_id"))
                self.assertTrue(agent.capabilities.wait_for_idle())
                self.assertTrue(voice.contains("采购"))
                self.assertEqual(
                    set(agent.get_capability_template_catalog()),
                    {SCHEDULED_VOICE_NOTIFICATION, CONVERSATION_CHECKLIST, DAILY_COUNTER, DECLARATIVE_WORKFLOW},
                )

                added = agent.run(
                    AgentRequest("把牛奶加入采购清单", user_id="checklist_user", source="voice")
                )
                self.assertIn("牛奶", added.answer)
                queried = agent.run(
                    AgentRequest("看看采购清单里还有什么", user_id="checklist_user", source="voice")
                )
                self.assertIn("牛奶", queried.answer)
                self.assertEqual(queried.evidence[0].data["action"], "list_items")
            finally:
                agent.close()

    def test_daily_counter_survives_restart_and_understands_natural_updates(self):
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "counter_capability.db"
            voice = RecordingVoiceOutput()
            agent = create_default_agent(
                db_path,
                model=NullTextModel(),
                voice_output=voice,
                skill_model=NullTextModel(),
            )
            try:
                created = agent.run(
                    AgentRequest("以后帮我统计每天喝水次数", user_id="counter_user", source="voice")
                )
                self.assertIn("创建好了", created.answer)
                self.assertTrue(agent.capabilities.wait_for_idle())
                first = agent.run(
                    AgentRequest("我刚喝了一杯水", user_id="counter_user", source="voice")
                )
                self.assertIn("一共1次", first.answer)
                second = agent.run(
                    AgentRequest("我又喝了2杯水", user_id="counter_user", source="voice")
                )
                self.assertIn("一共3次", second.answer)
            finally:
                agent.close()

            restarted = create_default_agent(
                db_path,
                model=NullTextModel(),
                voice_output=voice,
                skill_model=NullTextModel(),
            )
            try:
                queried = restarted.run(
                    AgentRequest("今天喝水多少次", user_id="counter_user", source="voice")
                )
                self.assertIn("3次", queried.answer)
                self.assertEqual(queried.evidence[0].data["action"], "query_count")
            finally:
                restarted.close()

    def test_reminder_capability_is_created_and_used_without_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            voice = RecordingVoiceOutput()
            agent = create_default_agent(
                Path(directory) / "hot_capability.db",
                model=NullTextModel(),
                voice_output=voice,
                skill_model=NullTextModel(),
            )
            try:
                progress = []
                first = agent.run(
                    AgentRequest("1秒后提醒我喝水", user_id="hot_user", source="voice"),
                    progress_callback=lambda message, stage: progress.append((message, stage)),
                )
                self.assertTrue(progress)
                self.assertIn("提醒能力", progress[0][0])
                self.assertEqual(progress[0][1], "capability_building")
                self.assertIn("已经安排好了", first.answer)
                self.assertIn("提醒能力刚刚为您准备好了", first.answer)
                self.assertEqual(first.evidence[0].data["delivery"], "scheduled")
                self.assertTrue(first.evidence[0].data["created_now"])
                self.assertTrue(agent.capabilities.wait_for_idle())
                self.assertTrue(agent.capabilities.is_active(ACTIVE_HEALTH_REMINDER))
                self.assertTrue(voice.contains("功能已经创建好了"))

                second = agent.run(
                    AgentRequest("2秒后提醒我测血压", user_id="hot_user", source="voice")
                )
                self.assertEqual(second.evidence[0].data["delivery"], "scheduled")
                self.assertIn("已经安排好了", second.answer)
                self.assertNotIn("提醒能力刚刚为您准备好了", second.answer)
                self.assertEqual(second.tool_calls[0].name, "dynamic_capability_runtime")
                self.assertTrue(any(call.name == "set_health_reminder" for call in second.tool_calls))

                deadline = time.time() + 3.5
                while time.time() < deadline and not (
                    voice.contains("现在该喝水了") and voice.contains("现在该测血压了")
                ):
                    time.sleep(0.05)
                self.assertTrue(voice.contains("现在该喝水了"))
                self.assertTrue(voice.contains("现在该测血压了"))
                status_deadline = time.time() + 1.0
                statuses: set[str] = set()
                while time.time() < status_deadline:
                    statuses = {
                        item["status"] for item in agent.repository.list_scheduled_events("hot_user")
                    }
                    if statuses == {"fired"}:
                        break
                    time.sleep(0.05)
                self.assertEqual(statuses, {"fired"})
                notifications = agent.get_notifications("hot_user")
                reminder_notifications = [
                    item for item in notifications if item["event_type"] == "scheduled_reminder"
                ]
                self.assertGreaterEqual(len(reminder_notifications), 2)
                for notification in reminder_notifications:
                    delivery_status = {
                        item["channel"]: item["status"]
                        for item in notification["deliveries"]
                    }
                    self.assertEqual(delivery_status["voice"], "delivered")
                    self.assertEqual(delivery_status["text"], "queued")
            finally:
                agent.close()

    def test_unapproved_capability_fails_closed_and_notifies_user(self):
        with tempfile.TemporaryDirectory() as directory:
            voice = RecordingVoiceOutput()
            agent = create_default_agent(
                Path(directory) / "failed_capability.db",
                model=NullTextModel(),
                voice_output=voice,
                skill_model=NullTextModel(),
            )
            try:
                job_id = agent.request_capability_extension(
                    user_id="failed_user",
                    requirement="自动控制家中设备",
                    capability_name="arbitrary_device_control",
                    template_name="python_code",
                    config={"code": "do_anything()"},
                )
                self.assertTrue(agent.capabilities.wait_for_idle())
                job = agent.repository.get_capability_job(job_id)
                self.assertIsNotNone(job)
                self.assertEqual(job["status"], "failed")
                self.assertTrue(voice.contains("没有创建成功"))
                self.assertEqual(agent.repository.list_active_capabilities(), [])
                backlog = agent.get_capability_demand_backlog()
                self.assertEqual(backlog[0]["template_name"], "python_code")
                self.assertEqual(backlog[0]["status"], "failed")
                notifications = agent.get_notifications("failed_user")
                self.assertEqual(notifications[0]["event_type"], "capability_creation_failed")
                self.assertEqual(notifications[0]["status"], "delivered")
            finally:
                agent.close()

    def test_agent_detects_capability_gap_and_attempts_background_creation(self):
        with tempfile.TemporaryDirectory() as directory:
            voice = RecordingVoiceOutput()
            agent = create_default_agent(
                Path(directory) / "detected_gap.db",
                model=MissingDeviceCapabilityModel(),
                voice_output=voice,
                skill_model=MissingDeviceCapabilityModel(),
            )
            try:
                result = agent.run(
                    AgentRequest("请帮我打开客厅灯", user_id="gap_user", source="voice")
                )
                self.assertIn("没有创建成功", result.answer)
                self.assertIn("技能合成结果不是有效JSON", result.answer)
                job_id = result.memory_updates.get("capability_job_id")
                self.assertTrue(job_id)
                self.assertTrue(agent.capabilities.wait_for_idle())
                job = agent.repository.get_capability_job(str(job_id))
                self.assertEqual(job["status"], "failed")
                self.assertTrue(voice.contains("没有创建成功"))
            finally:
                agent.close()

    def test_failed_capability_creation_without_voice_reports_queue_delivery(self):
        with tempfile.TemporaryDirectory() as directory:
            agent = create_default_agent(
                Path(directory) / "failed_capability_without_voice.db",
                model=MissingDeviceCapabilityModel(),
                skill_model=MissingDeviceCapabilityModel(),
            )
            try:
                result = agent.run(
                    AgentRequest("请帮我打开客厅灯", user_id="queue_user")
                )
                self.assertIn("没有创建成功", result.answer)
                self.assertIn("已进入通知队列", result.answer)
                self.assertNotIn("通过语音通知", result.answer)
                job_id = str(result.memory_updates["capability_job_id"])
                self.assertEqual(agent.repository.get_capability_job(job_id)["status"], "failed")
                notifications = agent.get_notifications("queue_user")
                self.assertEqual(notifications[0]["event_type"], "capability_creation_failed")
                self.assertEqual(notifications[0]["status"], "queued")
            finally:
                agent.close()


if __name__ == "__main__":
    unittest.main()
