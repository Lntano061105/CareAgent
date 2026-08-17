from __future__ import annotations

import json
import unittest
from datetime import datetime

from smartcare_agent.model_gateway import NullTextModel
from smartcare_agent.models import AgentRequest, Intent
from smartcare_agent.planner import RuleBasedPlanner
from smartcare_agent.reminder_interpreter import ReminderInterpreter
from smartcare_agent.tools import create_health_tool_registry


class StaticModel:
    def __init__(self, response: str | None = None, error: Exception | None = None):
        self.response = response
        self.error = error
        self.system = ""
        self.user = ""

    def complete(self, system: str, user: str) -> str | None:
        self.system = system
        self.user = user
        if self.error is not None:
            raise self.error
        return self.response


def reminder_json(
    title: str = "喝水",
    schedule: str = "5分钟后",
    understood: bool = True,
    question: str = "",
    **extra: object,
) -> str:
    return json.dumps({
        "understood": understood,
        "title": title,
        "schedule": schedule,
        "question": question,
        **extra,
    }, ensure_ascii=False)


class ReminderInterpreterTests(unittest.TestCase):
    def test_dialogue_model_returns_direct_reminder_understanding(self):
        model = StaticModel(reminder_json("下楼散步", "晚上7点"))
        result = ReminderInterpreter(model).interpret("晚上7点钟提醒我下楼散步")
        self.assertEqual(result.status, "matched")
        self.assertEqual(result.title, "下楼散步")
        self.assertEqual(result.schedule, "晚上7点")
        self.assertIn("不要套用固定触发短语", model.system)

    def test_no_action_slot_or_ambiguity_structure_is_requested(self):
        model = StaticModel(reminder_json())
        ReminderInterpreter(model).interpret("五分钟后提醒我喝水")
        self.assertNotIn("\"action\"", model.system)
        self.assertNotIn("\"slots\"", model.system)
        self.assertNotIn("\"ambiguous\"", model.system)

    def test_extra_model_fields_do_not_block_a_valid_reminder(self):
        model = StaticModel(reminder_json(
            "下楼散步",
            "每天晚上7点",
            action="legacy",
            slots={"old": True},
            ambiguous=True,
        ))
        result = ReminderInterpreter(model).interpret("晚上7点提醒我下楼散步")
        self.assertEqual(result.status, "matched")
        self.assertEqual(result.title, "下楼散步")
        self.assertEqual(result.schedule, "晚上7点")

    def test_model_can_semantically_rephrase_title_without_source_span_binding(self):
        model = StaticModel(reminder_json("服用晚间药物", "晚上9点"))
        result = ReminderInterpreter(model).interpret("晚上九点叫我把晚上的药吃了")
        self.assertEqual(result.status, "matched")
        self.assertEqual(result.title, "服用晚间药物")

    def test_incomplete_request_returns_natural_question(self):
        model = StaticModel(reminder_json("散步", "", False, "您想让我晚上几点提醒您散步呢？"))
        result = ReminderInterpreter(model).interpret("晚上提醒我散步")
        self.assertEqual(result.status, "clarify")
        self.assertEqual(result.question, "您想让我晚上几点提醒您散步呢？")

    def test_missing_values_get_a_default_follow_up(self):
        model = StaticModel(reminder_json("", "", True, ""))
        result = ReminderInterpreter(model).interpret("提醒我")
        self.assertEqual(result.status, "clarify")
        self.assertIn("什么时间", result.question)

    def test_fenced_json_is_accepted(self):
        model = StaticModel("```json\n" + reminder_json() + "\n```")
        result = ReminderInterpreter(model).interpret("五分钟后提醒我喝水")
        self.assertEqual(result.status, "matched")

    def test_invalid_json_uses_rule_fallback_signal(self):
        result = ReminderInterpreter(StaticModel("不是JSON")).interpret("五分钟后提醒我喝水")
        self.assertEqual(result.status, "unavailable")

    def test_null_model_uses_rule_fallback_signal(self):
        result = ReminderInterpreter(NullTextModel()).interpret("五分钟后提醒我喝水")
        self.assertEqual(result.status, "unavailable")

    def test_model_exception_uses_rule_fallback_signal(self):
        result = ReminderInterpreter(StaticModel(error=RuntimeError("offline"))).interpret("五分钟后提醒我喝水")
        self.assertEqual(result.status, "unavailable")

    def test_planner_validates_model_schedule_before_tool_call(self):
        planner = RuleBasedPlanner(
            object(),
            create_health_tool_registry(),
            ReminderInterpreter(StaticModel(reminder_json("下楼散步", "晚上7点"))),
        )
        request = AgentRequest(
            "晚上7点钟提醒我下楼散步",
            timestamp=datetime(2026, 8, 15, 18, 0).timestamp(),
        )
        plan = planner.plan(request, Intent.REMINDER)
        self.assertEqual(plan.steps[0].name, "set_health_reminder")
        self.assertEqual(plan.steps[0].arguments["title"], "下楼散步")
        self.assertEqual(plan.steps[0].arguments["schedule"], "晚上7点")
        self.assertEqual(
            plan.steps[0].arguments["interpretation_source"],
            "dialogue_model_reminder_understanding",
        )

    def test_rule_fallback_handles_point_clock_without_title_fragment(self):
        planner = RuleBasedPlanner(
            object(),
            create_health_tool_registry(),
            ReminderInterpreter(NullTextModel()),
        )
        plan = planner.plan(
            AgentRequest("晚上7点钟提醒我下楼散步"),
            Intent.REMINDER,
        )
        self.assertEqual(plan.steps[0].arguments["title"], "下楼散步")
        self.assertEqual(plan.steps[0].arguments["schedule"], "晚上7点")
