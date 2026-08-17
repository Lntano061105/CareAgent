from __future__ import annotations

import json
import re
import string
from dataclasses import dataclass, field
from typing import Any

from .metrics import MetricPipeline
from .model_gateway import NullTextModel, TextModel
from .models import AgentRequest, ToolCall, ToolResult
from .storage import HealthRepository
from .tools import ToolContext, ToolRegistry


DECLARATIVE_WORKFLOW = "declarative_workflow"
ALLOWED_OPERATIONS = {
    "state.put", "state.get", "state.increment", "state.append", "state.list", "tool.call", "respond"
}
ALLOWED_EXTRACTORS = {"none", "raw_request", "key_value_location", "location_query"}
ALLOWED_PERMISSIONS = {
    "state:read", "state:write", "health:read", "health:write", "external:weather"
}
FORBIDDEN_KEYS = {"code", "python", "shell", "command", "url", "secret", "api_key", "file_path", "import"}
HEALTH_WRITE_TOOLS = {
    "record_health_metrics",
    "update_health_profile",
    "record_medication",
    "parse_checkup_text",
    "record_lifestyle",
    "set_health_reminder",
}
CAPABILITY_PLAN_KEYS = {
    "user_goal",
    "required_tools",
    "required_permissions",
    "required_inputs",
    "success_criteria",
    "safety_rules",
    "test_journeys",
}
MANDATORY_PLAN_SAFETY_RULES = {
    "registered_tools_only",
    "least_privilege",
    "sandbox_before_activation",
    "no_unverified_completion_claim",
    "flat_response_placeholders_only",
}
ALLOWED_PLAN_JOURNEYS = {"complete_input", "missing_input", "original_request"}
ALLOWED_PLAN_EXPECTATIONS = {"tool_call", "follow_up", "state_or_response"}
ALLOWED_PLAN_JOURNEY_KEYS = {"name", "expected", "example_request", "original_request"}


class SkillSynthesisError(ValueError):
    pass


@dataclass(slots=True)
class WorkflowExecution:
    answer: str
    action: str
    data: dict[str, Any]
    tool_calls: list[ToolCall] = field(default_factory=list)
    evidence: list[ToolResult] = field(default_factory=list)


@dataclass(slots=True)
class PlannedWorkflow:
    plan: dict[str, Any]
    workflow: dict[str, Any]


def build_capability_plan(
    requirement: str,
    workflow: dict[str, Any],
    required_tools: list[str],
    tool_catalog: list[dict[str, Any]],
) -> dict[str, Any]:
    """Build the deterministic plan used only by trusted offline seed workflows."""

    catalog = {str(item.get("name")): item for item in tool_catalog}
    tool_permissions = {
        name: str(item.get("permission") or (
            "health:write" if name in HEALTH_WRITE_TOOLS else "health:read"
        ))
        for name, item in catalog.items()
    }
    permissions = _derived_workflow_permissions(workflow, tool_permissions)
    required_inputs = sorted({
        str(field)
        for tool_name in required_tools
        for field in catalog.get(tool_name, {}).get("input_fields", [])
    })
    journeys = [{
        "name": "complete_input" if required_tools else "original_request",
        "expected": "tool_call" if required_tools else "state_or_response",
    }]
    if required_inputs:
        journeys.append({"name": "missing_input", "expected": "follow_up"})
    return {
        "user_goal": requirement.strip()[:300] or str(workflow.get("description") or "完成用户任务"),
        "required_tools": list(required_tools),
        "required_permissions": sorted(permissions),
        "required_inputs": required_inputs,
        "success_criteria": [
            "完成用户提出的任务",
            "缺少必需信息时自然追问",
            "只有通过验证的候选可以执行",
        ],
        "safety_rules": sorted(MANDATORY_PLAN_SAFETY_RULES),
        "test_journeys": journeys,
    }


def _derived_workflow_permissions(
    workflow: dict[str, Any],
    tool_permissions: dict[str, str],
) -> set[str]:
    permissions: set[str] = set()
    for route in workflow.get("routes", []):
        for step in route.get("steps", []):
            op = str(step.get("op") or "")
            if op in {"state.put", "state.increment", "state.append"}:
                permissions.add("state:write")
            elif op in {"state.get", "state.list"}:
                permissions.add("state:read")
            elif op == "tool.call":
                permission = tool_permissions.get(str(step.get("tool") or ""))
                if permission:
                    permissions.add(permission)
    return permissions


def _workflow_tool_names(workflow: dict[str, Any]) -> set[str]:
    return {
        str(step.get("tool"))
        for route in workflow.get("routes", [])
        for step in route.get("steps", [])
        if step.get("op") == "tool.call"
    }


class WorkflowSynthesizer:
    """Produces JSON workflows; generated source code is never accepted or executed."""

    def __init__(self, model: TextModel, tool_catalog: list[dict[str, Any]]):
        self.model = model
        self.tool_catalog = tool_catalog

    def synthesize(
        self,
        requirement: str,
        existing_workflow: dict[str, Any] | None = None,
        feedback: str | None = None,
        required_tools: list[str] | None = None,
    ) -> PlannedWorkflow:
        if (
            isinstance(self.model, NullTextModel)
            and required_tools
            and "set_health_reminder" in required_tools
            and not existing_workflow
        ):
            # Offline unit tests and installations without any configured model
            # still exercise the same schema, sandbox and permission pipeline.
            # A configured skill model never takes this fallback path.
            workflow = self._offline_reminder_workflow()
            return PlannedWorkflow(
                build_capability_plan(requirement, workflow, list(required_tools), self.tool_catalog),
                workflow,
            )
        deterministic = self._deterministic_workflow(requirement)
        if deterministic and not existing_workflow:
            return PlannedWorkflow(
                build_capability_plan(
                    requirement,
                    deterministic,
                    list(required_tools or []),
                    self.tool_catalog,
                ),
                deterministic,
            )
        required_tool_contracts = [
            {
                "name": str(item.get("name")),
                "permission": str(item.get("permission") or ""),
                "input_fields": list(item.get("input_fields", [])),
            }
            for item in self.tool_catalog
            if str(item.get("name")) in set(required_tools or [])
        ]
        prompt = {
            "requirement": requirement,
            "available_tools": self.tool_catalog,
            "required_tools": list(required_tools or []),
            "required_tool_contracts": required_tool_contracts,
            "existing_workflow": existing_workflow,
            "revision_feedback": feedback,
            "companion_experience": {
                "relationship": "像熟悉、可靠、有分寸的生活陪伴者，不像客服或数据库播报器",
                "response_flow": "先自然承接用户，再说明完成结果；合适时加一句不虚构事实的关心",
                "spoken_style": "短句、口语化、称呼自然，不堆字段名、步骤编号或固定套话",
                "boundaries": "不诊断、不新增健康事实、不虚构已经执行的动作或未来承诺",
            },
            "output_schema": {
                "plan": {
                    "user_goal": "one concise sentence describing the user's actual goal",
                    "required_tools": "must exactly equal top-level required_tools",
                    "required_permissions": "exact least-privilege permissions used by workflow",
                    "required_inputs": "exact union of required_tool_contracts.input_fields",
                    "success_criteria": ["2 to 6 observable task outcomes"],
                    "safety_rules": sorted(MANDATORY_PLAN_SAFETY_RULES),
                    "test_journeys": [{
                        "name": "complete_input|missing_input|original_request",
                        "expected": "tool_call|follow_up|state_or_response",
                        "example_request": "optional short synthetic user utterance; never executed",
                    }],
                },
                "workflow": {
                    "schema_version": 1,
                    "title": "short Chinese title",
                    "description": "what the skill does",
                    "permissions": [
                        "state:read", "state:write", "health:read", "health:write", "external:weather"
                    ],
                    "routes": [{
                        "action": "stable_action_name",
                        "match": {"contains_all": [], "contains_any": [], "not_contains": []},
                        "extractor": "none|raw_request|key_value_location|location_query",
                        "steps": [
                            {"op": "state.put", "namespace": "name", "key": "$key", "value": "$value"},
                            {"op": "state.get", "namespace": "name", "key": "$key", "save_as": "state_value"},
                            {"op": "state.increment", "namespace": "name", "key": "$key", "amount": 1, "save_as": "count"},
                            {"op": "state.append", "namespace": "name", "key": "entries", "value": "$request", "max_items": 20},
                            {"op": "state.list", "namespace": "name", "key": "entries", "save_as": "entries"},
                            {"op": "tool.call", "tool": "registered tool name", "arguments": {"text": "$request"}, "save_as": "tool_result"},
                            {"op": "respond", "template": "...{key}...", "missing_template": "optional"},
                        ],
                    }],
                },
            },
            "schema_limits": {
                "routes": "1到8条；优先最小充分设计，相同执行行为不得按同义词复制成多条路由",
                "match_phrases": "contains_all、contains_any、not_contains各自最多12条；通常每组1到3个代表性示例即可",
                "steps": "每条路由1到8步并以respond结束",
                "semantic_routing": (
                    "match短语只是普通对话模型语义选择和离线回退的少量提示，不是自然语言枚举表；"
                    "时间、事项、城市等运行参数由普通对话模型提供"
                ),
                "missing_inputs": (
                    "必需工具有运行时参数时，通常用一条工具执行路由加一条不调用工具的自然追问路由，"
                    "不要为每个同义词或每种参数缺失组合复制路由"
                ),
            },
            "extractor_contracts": {
                "none": "不提取内容，只执行固定查询或状态动作",
                "raw_request": "自由文本记录专用，value为完整用户原话；留言、故事、日记、备忘等必须使用它",
                "key_value_location": "仅用于“物品放在某位置”这一类家庭物品位置记录，不得用于留言或普通键值文本",
                "location_query": "仅用于询问某件物品放在哪里",
            },
            "response_placeholders": {
                "always": ["request"],
                "raw_request": ["value"],
                "key_value_location": ["key", "value"],
                "location_query": ["key"],
                "state.put": "key为last这类固定英文标识时，后续respond可使用{last}回显写入值",
                "state.get": "只能使用save_as声明的名称，默认state_value",
                "state.increment": "只能使用save_as声明的名称，默认count",
                "state.append_or_list": "只能使用save_as声明的名称，默认entries",
                "tool.call": "只能使用save_as声明的名称，默认tool_result",
            },
            "runtime_tool_arguments": (
                "available_tools中的input_fields是工具运行时参数。凡是参数来自用户本轮原话，"
                "必须在tool.call.arguments中使用同名$占位符，例如location写成$location；"
                "不得把当前示例里的城市、日期或事项写死。普通对话模型会在每次使用技能时"
                "从用户原话提取这些参数。缺少必需参数时，应另设一条只追问必要信息的respond路由。"
            ),
        }
        system_prompt = (
            "你是SmartCare受限声明式技能合成器，也是居家老人的陪伴式功能设计伙伴。"
            "在同一次返回中先给出结构化plan，再给出与plan严格一致的workflow；不要分成两次模型调用。"
            "plan要明确用户真实目标、必需工具、最小权限、必需输入、可观察成功条件、安全规则和测试旅程。"
            "required_tools必须与输入完全一致；required_permissions必须是workflow实际操作所需的最小权限；"
            "required_inputs必须与必需工具契约中的input_fields完全一致。"
            "安全规则只能使用output_schema列出的固定标识，模型规划不能替代平台沙箱和权限检查。"
            "先理解用户为什么需要这项能力、什么时候会使用、怎样回应才自然，再设计可复用工作流。"
            "技能不仅要完成任务，还要让用户感到被听懂：回复先自然承接，再清楚说明结果；"
            "合适时可以增加一句不依赖医学事实的轻柔关心，但不要每条回复套用同一句话。"
            "只输出一个包含plan和workflow的JSON对象，不输出Markdown或额外字段。"
            "只能使用给定schema、操作、提取器和available_tools；不得输出代码、正则表达式、URL、密钥、文件路径、Shell或网络调用。"
            "state.append和state.list可用于安全地保存与读取多条文本。"
            "自由文本记录必须使用raw_request；key_value_location和location_query只能处理家庭物品位置，"
            "不要为了去掉‘记一下’等口语前缀而改用位置提取器，也不要编造schema中不存在的提取器。"
            "回复模板只能引用已经存在的平面占位符；禁止{result.schedule}或{result[key]}这类属性、索引访问；"
            "state.put使用固定英文key时，该key可在后续respond中回显写入值。"
            "工具参数来自用户本轮原话时，必须使用available_tools中input_fields对应的同名$占位符，"
            "不得把需求示例里的城市、日期、数值或事项固化进技能。缺少必需参数时要设计自然追问路由。"
            "match触发短语只提供少量代表性例句，由普通对话模型进行语义命中；不得枚举时间词、事项词或同义词。"
            "工作流最多8条路由，每个match列表最多12个短语；优先使用最小充分结构并合并重复行为。"
            "所有面向用户的回复模板使用自然敬语“您”，避免字段播报、命令口吻、机械固定措辞、"
            "医疗诊断、未完成动作和未来承诺。"
            "required_tools列出的工具是完成原始任务所必需的，候选必须至少有一条路由实际调用每个必需工具；"
            "如果工具存在必需运行时参数，还必须同时设计参数完整时的执行路径和参数缺失时的自然追问路径。"
            "每个route必须以respond结束。不能实现的请求返回 {\"unsupported\":\"原因\"}。"
        )
        repair: dict[str, str] | None = None
        last_error = "没有生成可验证的声明式工作流"
        for output_attempt in range(2):
            request_payload = dict(prompt)
            if repair:
                request_payload["json_repair"] = repair
            answer = self.model.complete(
                system_prompt
                + (
                    "上一次输出无法解析。请只修复JSON格式和schema形状，不要放宽权限、沙箱或安全要求。"
                    if repair
                    else ""
                ),
                json.dumps(request_payload, ensure_ascii=False),
            )
            if not answer:
                last_error = "技能模型没有返回候选"
                repair = {"error": last_error}
                continue
            cleaned = answer.strip()
            if cleaned.startswith("```"):
                cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.IGNORECASE)
            try:
                candidate = json.loads(cleaned)
            except json.JSONDecodeError:
                last_error = "技能合成结果不是有效JSON"
                repair = {
                    "error": last_error,
                    "invalid_output_excerpt": cleaned[:2000],
                }
                continue
            if not isinstance(candidate, dict):
                last_error = "技能合成结果不是JSON对象"
                repair = {"error": last_error}
                continue
            if candidate.get("unsupported"):
                raise SkillSynthesisError(str(candidate["unsupported"]))
            if set(candidate) != {"plan", "workflow"}:
                last_error = "技能合成结果必须且只能包含plan和workflow"
                repair = {"error": last_error}
                continue
            plan = candidate.get("plan")
            workflow = candidate.get("workflow")
            if not isinstance(plan, dict) or not isinstance(workflow, dict):
                last_error = "技能规划或工作流不是JSON对象"
                repair = {"error": last_error}
                continue
            return PlannedWorkflow(plan, workflow)
        raise SkillSynthesisError(last_error)

    @staticmethod
    def _offline_reminder_workflow() -> dict[str, Any]:
        return {
            "schema_version": 1,
            "title": "主动生活提醒",
            "description": "理解不同提醒说法，保存事项并交给确定性调度器按时通知",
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
                            "template": "好的，{schedule}提醒您{title}，我已经记下并交给调度器安排了。",
                        },
                    ],
                },
                {
                    "action": "clarify_reminder",
                    "match": {"contains_any": ["提醒", "闹钟", "定时"]},
                    "extractor": "none",
                    "steps": [
                        {
                            "op": "respond",
                            "template": "我听出您想设提醒。请再告诉我具体时间和要提醒的事情，好吗？",
                        },
                    ],
                },
            ],
        }

    @staticmethod
    def _deterministic_workflow(requirement: str) -> dict[str, Any] | None:
        if not ("位置" in requirement or ("东西" in requirement and "放" in requirement)):
            return None
        return {
            "schema_version": 1,
            "title": "家庭物品位置记忆",
            "description": "记录家庭物品的存放位置，并在之后的对话中查询",
            "permissions": ["state:read", "state:write"],
            "routes": [
                {
                    "action": "query_location",
                    "match": {"contains_any": ["放在哪里", "放在哪", "在哪儿", "什么地方"]},
                    "extractor": "location_query",
                    "steps": [
                        {"op": "state.get", "namespace": "locations", "key": "$key", "save_as": "state_value"},
                        {
                            "op": "respond",
                            "template": "我记得，{key}放在{state_value}。",
                            "missing_template": "我还没有记下{key}放在哪里。您告诉我以后，我会替您记住。",
                        },
                    ],
                },
                {
                    "action": "store_location",
                    "match": {"contains_any": ["放在", "放到"]},
                    "extractor": "key_value_location",
                    "steps": [
                        {"op": "state.put", "namespace": "locations", "key": "$key", "value": "$value"},
                        {"op": "respond", "template": "好的，我记住了：{key}放在{value}。"},
                    ],
                },
            ],
        }


class WorkflowQualityReviewer:
    """Invites the skill model to co-design usability without executing its suggestions."""

    def __init__(self, model: TextModel):
        self.model = model

    def review(
        self,
        requirement: str,
        workflow: dict[str, Any],
        validation_report: dict[str, Any],
        attempt: int,
    ) -> dict[str, Any]:
        answer = self.model.complete(
            (
                "你是SmartCare陪伴技能体验共创伙伴。请结合原始需求、候选工作流和隔离试用结果，"
                "一起把功能改得更好用、更自然、更有陪伴感，而不是按固定句式挑错或追求文案完美。"
                "重点看任务是否完整、不同自然说法能否命中、槽位是否干净、回复是否先承接再说明结果、"
                "是否存在机械套话、遗漏动作、虚假承诺或权限不一致。passed表示已经足够好用，不要求完美；"
                "只有任务不完整、明显误解或安全边界问题才返回false。一般文案偏好写成建议并保持passed=true。"
                "blocking只有在原始需求中的核心保存/查询等动作缺失、候选实际无法使用或存在安全问题时才为true；"
                "触发短语还可增加、raw_request会保留‘记一下’等口语前缀、回复还可润色，都属于非阻断建议。"
                "自由文本记录只能使用raw_request，不能建议改用位置提取器或不存在的提取器。"
                "使用工具时还要检查：来自用户原话的参数是否使用同名$占位符而非写死示例值，"
                "缺少必需参数时是否有自然追问路径。"
                "不要建议按时间词、事项词或同义词复制路由；match只是语义选择提示，"
                "通常一条执行路由和一条缺参追问路由已经足够。"
                "validation_report中的dialogue_simulation是模拟老人连续说法后的确定性结果；"
                "如果模拟显示必需工具未调用、参数完整时仍追问或缺参时没有追问，必须blocking=true并要求修订。"
                "你不能执行工作流，也不能扩大DSL、工具或权限。"
                "需要改进时，给下一轮合成器具体、面向体验的修订意见；安全扫描失败绝不能建议绕过。"
                "只输出JSON：{\"passed\":true,\"blocking\":false,\"issues\":[],\"revision_feedback\":\"\"}。"
            ),
            json.dumps(
                {
                    "requirement": requirement,
                    "candidate_workflow": workflow,
                    "validation_report": validation_report,
                    "attempt": attempt,
                },
                ensure_ascii=False,
            ),
        )
        if not answer:
            return {
                "status": "unavailable",
                "passed": bool(validation_report.get("passed")),
                "issues": [],
                "revision_feedback": "",
            }
        cleaned = answer.strip()
        if cleaned.startswith("```"):
            cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.IGNORECASE)
        try:
            review = json.loads(cleaned)
        except json.JSONDecodeError:
            return {
                "status": "unavailable",
                "passed": bool(validation_report.get("passed")),
                "issues": ["技能模型未返回可用的质量审查JSON"],
                "revision_feedback": "",
            }
        if not isinstance(review, dict) or set(review) - {"passed", "blocking", "issues", "revision_feedback"}:
            return {
                "status": "invalid",
                "passed": False,
                "issues": ["技能模型质量审查包含未知字段"],
                "revision_feedback": "",
            }
        issues = review.get("issues") if isinstance(review.get("issues"), list) else []
        return {
            "status": "completed",
            "passed": bool(review.get("passed")) and bool(validation_report.get("passed")),
            "blocking": bool(review.get("blocking")) and bool(validation_report.get("passed")),
            "issues": [str(item)[:300] for item in issues if str(item).strip()][:10],
            "revision_feedback": str(review.get("revision_feedback") or "")[:1200],
        }


class SkillSecurityScanner:
    def __init__(self, tool_catalog: list[dict[str, Any]]):
        self.tool_names = {item["name"] for item in tool_catalog}
        self.tool_permissions = {
            item["name"]: str(item.get("permission") or (
                "health:write" if item["name"] in HEALTH_WRITE_TOOLS else "health:read"
            ))
            for item in tool_catalog
        }
        self.tool_input_fields = {
            item["name"]: tuple(str(field) for field in item.get("input_fields", []))
            for item in tool_catalog
        }

    def validate(self, workflow: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(workflow, dict) or workflow.get("schema_version") != 1:
            raise SkillSynthesisError("工作流schema版本无效")
        serialized = json.dumps(workflow, ensure_ascii=False)
        if len(serialized) > 12000:
            raise SkillSynthesisError("工作流超过安全大小限制")
        if FORBIDDEN_KEYS.intersection(_nested_keys(workflow)):
            raise SkillSynthesisError("工作流包含禁止字段")
        permissions = workflow.get("permissions", [])
        if not isinstance(permissions, list) or not set(permissions).issubset(ALLOWED_PERMISSIONS):
            raise SkillSynthesisError("工作流请求了未授权权限")
        title = str(workflow.get("title", "")).strip()
        if not title or len(title) > 40:
            raise SkillSynthesisError("工作流标题无效")
        routes = workflow.get("routes")
        if not isinstance(routes, list) or not 1 <= len(routes) <= 8:
            raise SkillSynthesisError("工作流路由数量无效")
        for route in routes:
            self._validate_route(route, permissions, workflow)
        used_permissions = {
            self.tool_permissions[str(step.get("tool"))]
            for route in routes
            for step in route.get("steps", [])
            if step.get("op") == "tool.call" and str(step.get("tool")) in self.tool_permissions
        }
        unused_tool_permissions = {
            str(permission)
            for permission in permissions
            if str(permission).startswith(("health:", "external:"))
            and permission not in used_permissions
        }
        if unused_tool_permissions:
            names = "、".join(sorted(unused_tool_permissions))
            raise SkillSynthesisError(f"工作流声明了{names}权限，但没有对应的工具调用")
        return workflow

    def validate_plan(
        self,
        plan: dict[str, Any],
        workflow: dict[str, Any],
        required_tools: list[str],
    ) -> dict[str, Any]:
        if not isinstance(plan, dict) or set(plan) != CAPABILITY_PLAN_KEYS:
            raise SkillSynthesisError("能力规划字段不完整或包含未知字段")
        if FORBIDDEN_KEYS.intersection(_nested_keys(plan)):
            raise SkillSynthesisError("能力规划包含禁止字段")
        if len(json.dumps(plan, ensure_ascii=False)) > 6000:
            raise SkillSynthesisError("能力规划超过安全大小限制")
        user_goal = plan.get("user_goal")
        if not isinstance(user_goal, str) or not 1 <= len(user_goal.strip()) <= 300:
            raise SkillSynthesisError("能力规划的用户目标无效")

        plan_tools = plan.get("required_tools")
        if not self._valid_identifier_list(plan_tools, allowed=self.tool_names):
            raise SkillSynthesisError("能力规划包含未注册工具或无效工具名")
        if set(plan_tools) != set(required_tools):
            raise SkillSynthesisError("能力规划的必需工具与平台检索结果不一致")
        used_tools = _workflow_tool_names(workflow)
        if used_tools != set(plan_tools):
            raise SkillSynthesisError("能力规划与工作流实际调用的工具不一致")

        derived_permissions = _derived_workflow_permissions(workflow, self.tool_permissions)
        plan_permissions = plan.get("required_permissions")
        if not self._valid_identifier_list(plan_permissions, allowed=ALLOWED_PERMISSIONS):
            raise SkillSynthesisError("能力规划包含无效权限")
        workflow_permissions = workflow.get("permissions", [])
        if set(plan_permissions) != derived_permissions or set(workflow_permissions) != derived_permissions:
            raise SkillSynthesisError("能力规划与工作流没有遵循最小权限原则")

        plan_inputs = plan.get("required_inputs")
        if not self._valid_identifier_list(plan_inputs):
            raise SkillSynthesisError("能力规划包含无效必需输入")
        expected_inputs = {
            field
            for tool_name in plan_tools
            for field in self.tool_input_fields.get(tool_name, ())
        }
        if set(plan_inputs) != expected_inputs:
            raise SkillSynthesisError("能力规划的必需输入与工具契约不一致")

        criteria = plan.get("success_criteria")
        if (
            not isinstance(criteria, list)
            or not 2 <= len(criteria) <= 6
            or any(not isinstance(item, str) or not 2 <= len(item.strip()) <= 200 for item in criteria)
        ):
            raise SkillSynthesisError("能力规划的成功条件无效")
        safety_rules = plan.get("safety_rules")
        if not isinstance(safety_rules, list) or set(safety_rules) != MANDATORY_PLAN_SAFETY_RULES:
            raise SkillSynthesisError("能力规划没有完整声明固定安全规约")

        journeys = plan.get("test_journeys")
        if not isinstance(journeys, list) or not 1 <= len(journeys) <= 4:
            raise SkillSynthesisError("能力规划的测试旅程无效")
        journey_pairs: set[tuple[str, str]] = set()
        for journey in journeys:
            if (
                not isinstance(journey, dict)
                or not {"name", "expected"}.issubset(journey)
                or not set(journey).issubset(ALLOWED_PLAN_JOURNEY_KEYS)
                or {"example_request", "original_request"}.issubset(journey)
            ):
                raise SkillSynthesisError("能力规划的测试旅程字段无效")
            name = str(journey.get("name") or "")
            expected = str(journey.get("expected") or "")
            if name not in ALLOWED_PLAN_JOURNEYS or expected not in ALLOWED_PLAN_EXPECTATIONS:
                raise SkillSynthesisError("能力规划的测试旅程取值无效")
            example = journey.get("example_request", journey.get("original_request"))
            if example is not None and (
                not isinstance(example, str) or not 1 <= len(example.strip()) <= 300
            ):
                raise SkillSynthesisError("能力规划的测试示例无效")
            journey_pairs.add((name, expected))
        if plan_tools and ("complete_input", "tool_call") not in journey_pairs:
            raise SkillSynthesisError("能力规划缺少参数完整时的工具调用测试")
        if expected_inputs and ("missing_input", "follow_up") not in journey_pairs:
            raise SkillSynthesisError("能力规划缺少参数不完整时的自然追问测试")
        if not plan_tools and ("original_request", "state_or_response") not in journey_pairs:
            raise SkillSynthesisError("能力规划缺少原始请求测试")
        return {
            "user_goal": user_goal.strip(),
            "required_tools": sorted(plan_tools),
            "required_permissions": sorted(plan_permissions),
            "required_inputs": sorted(plan_inputs),
            "success_criteria_count": len(criteria),
            "safety_rules": sorted(safety_rules),
            "test_journeys": journeys,
            "consistent": True,
        }

    @staticmethod
    def _valid_identifier_list(
        value: Any,
        *,
        allowed: set[str] | None = None,
    ) -> bool:
        if not isinstance(value, list) or len(value) != len(set(value)):
            return False
        if any(not isinstance(item, str) or not re.fullmatch(r"[a-z][a-z0-9_:]{0,63}", item) for item in value):
            return False
        return allowed is None or set(value).issubset(allowed)

    def _validate_route(
        self,
        route: dict[str, Any],
        permissions: list[str],
        workflow: dict[str, Any],
    ) -> None:
        if not isinstance(route, dict) or not re.fullmatch(r"[a-z][a-z0-9_]{1,39}", str(route.get("action", ""))):
            raise SkillSynthesisError("工作流action无效")
        match = route.get("match", {})
        if not isinstance(match, dict):
            raise SkillSynthesisError("工作流match无效")
        for key in ("contains_all", "contains_any", "not_contains"):
            phrases = match.get(key, [])
            if not isinstance(phrases, list) or len(phrases) > 12:
                raise SkillSynthesisError("触发短语配置无效")
            if any(not isinstance(item, str) or not 1 <= len(item) <= 30 for item in phrases):
                raise SkillSynthesisError("触发短语超出限制")
        extractor = str(route.get("extractor", "none"))
        if extractor not in ALLOWED_EXTRACTORS:
            raise SkillSynthesisError("使用了未授权提取器")
        if extractor in {"key_value_location", "location_query"}:
            semantic_scope = json.dumps(
                {
                    "title": workflow.get("title"),
                    "description": workflow.get("description"),
                    "action": route.get("action"),
                    "match": route.get("match"),
                },
                ensure_ascii=False,
            ).lower()
            if not any(term in semantic_scope for term in ("位置", "存放", "放在", "物品", "location")):
                raise SkillSynthesisError("位置提取器只能用于家庭物品位置技能")
        steps = route.get("steps")
        if not isinstance(steps, list) or not 1 <= len(steps) <= 8 or steps[-1].get("op") != "respond":
            raise SkillSynthesisError("每条路由必须包含有限步骤并以respond结束")
        allowed_placeholders = self._allowed_response_placeholders(route)
        for step in steps:
            op = step.get("op")
            if op not in ALLOWED_OPERATIONS:
                raise SkillSynthesisError("工作流包含未授权操作")
            if op.startswith("state."):
                required = "state:write" if op in {"state.put", "state.increment", "state.append"} else "state:read"
                if required not in permissions:
                    raise SkillSynthesisError("状态操作缺少声明权限")
            if op == "tool.call" and str(step.get("tool", "")) not in self.tool_names:
                raise SkillSynthesisError("工作流引用了未注册工具")
            if op == "tool.call":
                required = self.tool_permissions[str(step.get("tool"))]
                if required not in permissions:
                    raise SkillSynthesisError(f"工具调用缺少{required}权限")
                tool_name = str(step.get("tool"))
                arguments = step.get("arguments", {})
                if not isinstance(arguments, dict):
                    raise SkillSynthesisError("工具参数配置无效")
                input_fields = self.tool_input_fields.get(tool_name, ())
                if input_fields:
                    unknown = set(arguments) - set(input_fields)
                    missing = set(input_fields) - set(arguments)
                    if unknown or missing:
                        raise SkillSynthesisError("工具参数与注册声明不一致")
                    for field_name in input_fields:
                        if arguments.get(field_name) != f"${field_name}":
                            raise SkillSynthesisError(
                                f"工具参数{field_name}必须由本轮用户原话动态提供，不能写死"
                            )
            if op == "respond":
                for field in ("template", "missing_template"):
                    value = step.get(field)
                    if value is not None and (not isinstance(value, str) or len(value) > 300):
                        raise SkillSynthesisError("回复模板无效")
                    if isinstance(value, str) and "你" in value:
                        raise SkillSynthesisError("回复模板未使用老人友好的敬语")
                    if isinstance(value, str):
                        self._validate_response_placeholders(value, allowed_placeholders)

    @staticmethod
    def _allowed_response_placeholders(route: dict[str, Any]) -> set[str]:
        allowed = {"request", *runtime_input_names(route)}
        extractor = str(route.get("extractor", "none"))
        if extractor == "raw_request":
            allowed.add("value")
        elif extractor in {"key_value_location", "location_query"}:
            allowed.add("key")
            if extractor == "key_value_location":
                allowed.add("value")
        for step in route.get("steps", []):
            op = str(step.get("op") or "")
            if op == "state.put":
                key = step.get("key")
                if isinstance(key, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,39}", key):
                    allowed.add(key)
            elif op == "state.get":
                allowed.add(str(step.get("save_as", "state_value")))
            elif op == "state.increment":
                allowed.add(str(step.get("save_as", "count")))
            elif op in {"state.append", "state.list"}:
                allowed.add(str(step.get("save_as", "entries")))
            elif op == "tool.call":
                allowed.add(str(step.get("save_as", "tool_result")))
        return allowed

    @staticmethod
    def _validate_response_placeholders(template: str, allowed: set[str]) -> None:
        try:
            parsed = string.Formatter().parse(template)
            for _, field_name, format_spec, conversion in parsed:
                if field_name is None:
                    continue
                if (
                    not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,39}", field_name)
                    or format_spec
                    or conversion
                ):
                    raise SkillSynthesisError("回复模板只能使用平面占位符")
                if field_name not in allowed:
                    raise SkillSynthesisError(f"回复模板引用了未声明占位符：{field_name}")
        except SkillSynthesisError:
            raise
        except ValueError as exc:
            raise SkillSynthesisError("回复模板包含无效占位符") from exc


class WorkflowSandbox:
    """Dry-runs every route with in-memory state and never invokes a real tool."""

    SAMPLE_TEXT = {
        "none": "测试请求",
        "raw_request": "测试请求",
        "key_value_location": "钥匙放在玄关抽屉",
        "location_query": "钥匙放在哪里",
    }

    @classmethod
    def dry_run(cls, workflow: dict[str, Any]) -> dict[str, Any]:
        results: list[dict[str, Any]] = []
        for route in workflow["routes"]:
            extractor = str(route.get("extractor", "none"))
            slots = _extract_slots(extractor, cls.SAMPLE_TEXT[extractor])
            if extractor not in {"none", "raw_request"} and not slots:
                raise SkillSynthesisError(f"沙箱无法执行提取器：{extractor}")
            values: dict[str, Any] = {
                "request": cls.SAMPLE_TEXT[extractor],
                **slots,
                "state_value": "测试位置",
                "count": 1,
                "entries": ["测试记录"],
            }
            values.update({
                field: cls._sample_runtime_value(field)
                for field in runtime_input_names(route)
            })
            for step in route["steps"]:
                op = step["op"]
                if op == "state.put":
                    raw_key = step.get("key")
                    if isinstance(raw_key, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,39}", raw_key):
                        values[raw_key] = _resolve(step.get("value"), values)
                elif op == "state.get":
                    values[str(step.get("save_as", "state_value"))] = "测试内容"
                elif op == "state.increment":
                    values[str(step.get("save_as", "count"))] = 1
                elif op in {"state.append", "state.list"}:
                    values[str(step.get("save_as", "entries"))] = ["测试记录"]
                elif op == "tool.call":
                    values[str(step.get("save_as", "tool_result"))] = {"status": "sandbox_stub"}
                elif op == "respond":
                    template = str(step.get("template", ""))
                    try:
                        output = template.format_map(_SafeValues(values))
                    except (KeyError, ValueError) as exc:
                        raise SkillSynthesisError("回复模板包含无效占位符") from exc
                    if not output.strip():
                        raise SkillSynthesisError("沙箱产生了空回复")
            results.append({"action": route["action"], "status": "passed"})
        return {"routes_tested": len(results), "results": results, "isolation": "in_memory_no_tool_execution"}

    @classmethod
    def simulate_dialogue(
        cls,
        workflow: dict[str, Any],
        requirement: str,
        required_tools: list[str],
        tool_catalog: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Simulate missing-input and complete-input turns without invoking real tools."""

        catalog = {str(item.get("name")): item for item in tool_catalog}
        routes = list(workflow.get("routes", []))
        journeys: list[dict[str, Any]] = []
        for tool_name in required_tools:
            spec = catalog.get(tool_name)
            if spec is None:
                raise SkillSynthesisError(f"模拟对话找不到必需注册工具：{tool_name}")
            tool_routes = [
                route
                for route in routes
                if any(
                    step.get("op") == "tool.call" and step.get("tool") == tool_name
                    for step in route.get("steps", [])
                )
            ]
            if not tool_routes:
                raise SkillSynthesisError(f"模拟用户完成任务失败：没有路由调用必需工具{tool_name}")
            input_fields = [str(item) for item in spec.get("input_fields", [])]
            complete_route = next((
                route for route in tool_routes
                if set(input_fields).issubset(runtime_input_names(route))
            ), None)
            if complete_route is None:
                raise SkillSynthesisError(
                    f"模拟用户补充信息后仍无法执行：{tool_name}缺少动态参数路径"
                )
            samples = {field: cls._sample_runtime_value(field) for field in input_fields}
            completed_text = cls._complete_user_text(requirement, samples)
            journeys.append({
                "turn": "complete_input",
                "user": completed_text,
                "selected_action": complete_route.get("action"),
                "slots": samples,
                "expected_tool": tool_name,
                "tool_called": True,
                "result": "passed_with_stubbed_tool",
            })
            if input_fields:
                followup_route = next((
                    route
                    for route in routes
                    if not any(step.get("op") == "tool.call" for step in route.get("steps", []))
                    and any(step.get("op") == "respond" for step in route.get("steps", []))
                ), None)
                if followup_route is None:
                    fields = "、".join(input_fields)
                    raise SkillSynthesisError(
                        f"模拟用户缺少{fields}时没有自然追问路径"
                    )
                response_step = next(
                    step for step in followup_route.get("steps", []) if step.get("op") == "respond"
                )
                journeys.insert(len(journeys) - 1, {
                    "turn": "missing_input",
                    "user": requirement,
                    "selected_action": followup_route.get("action"),
                    "assistant": str(response_step.get("template") or ""),
                    "tool_called": False,
                    "result": "follow_up_required",
                })
        if not required_tools:
            journeys.append({
                "turn": "original_request",
                "user": requirement,
                "routes_available": [str(route.get("action")) for route in routes],
                "result": "route_smoke_passed",
            })
        return {
            "passed": True,
            "mode": "multi_turn_stubbed_user_simulation",
            "real_tool_execution": False,
            "required_tools": list(required_tools),
            "journeys": journeys,
        }

    @staticmethod
    def _sample_runtime_value(field: str) -> str:
        samples = {
            "location": "深圳",
            "metric_type": "blood_pressure",
            "text": "测试内容",
            "title": "下楼散步",
            "schedule": "5分钟后",
            "note": "5分钟后提醒我下楼散步",
        }
        return samples.get(field, f"测试{field}")

    @staticmethod
    def _complete_user_text(requirement: str, samples: dict[str, str]) -> str:
        prefix = "，".join(samples.values())
        return f"{prefix}，{requirement}" if prefix else requirement


class WorkflowRuntime:
    def __init__(self, repository: HealthRepository, registry: ToolRegistry, metric_pipeline: MetricPipeline):
        self.repository = repository
        self.registry = registry
        self.metric_pipeline = metric_pipeline

    def execute(
        self,
        user_id: str,
        capability_name: str,
        workflow: dict[str, Any],
        text: str,
        source: str = "text",
        selected_action: str | None = None,
        semantic_slots: dict[str, str] | None = None,
    ) -> WorkflowExecution | None:
        candidates = [
            route for route in workflow.get("routes", [])
            if (selected_action is not None and route.get("action") == selected_action)
            or (selected_action is None and _route_matches(route.get("match", {}), text))
        ]
        candidates.sort(key=lambda route: _route_specificity(route.get("match", {}), text), reverse=True)
        for route in candidates:
            values: dict[str, Any] = {
                "request": text,
                **_extract_slots(str(route.get("extractor", "none")), text),
                **(semantic_slots or {}),
            }
            if route.get("extractor") not in {None, "none", "raw_request"} and len(values) == 1:
                continue
            missing = False
            trace: list[dict[str, Any]] = []
            tool_calls: list[ToolCall] = []
            evidence: list[ToolResult] = []
            for step in route.get("steps", []):
                op = str(step.get("op"))
                if op == "state.put":
                    key = _resolve(step.get("key"), values)
                    value = _resolve(step.get("value"), values)
                    self.repository.upsert_capability_state(user_id, capability_name, _state_key(step, key), value)
                    raw_key = step.get("key")
                    if isinstance(raw_key, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,39}", raw_key):
                        values[raw_key] = value
                    trace.append({"op": op, "key": key})
                elif op == "state.get":
                    key = _resolve(step.get("key"), values)
                    value = self.repository.get_capability_state(user_id, capability_name, _state_key(step, key))
                    values[str(step.get("save_as", "state_value"))] = value
                    missing = value is None
                    trace.append({"op": op, "key": key, "found": not missing})
                elif op == "state.increment":
                    key = _resolve(step.get("key"), values)
                    state_key = _state_key(step, key)
                    current = int(self.repository.get_capability_state(user_id, capability_name, state_key, 0))
                    current += int(step.get("amount", 1))
                    self.repository.upsert_capability_state(user_id, capability_name, state_key, current)
                    values[str(step.get("save_as", "count"))] = current
                    trace.append({"op": op, "key": key, "value": current})
                elif op == "state.append":
                    key = _resolve(step.get("key"), values)
                    state_key = _state_key(step, key)
                    entries = list(self.repository.get_capability_state(user_id, capability_name, state_key, []))
                    entries.append(_resolve(step.get("value"), values))
                    max_items = max(1, min(int(step.get("max_items", 20)), 100))
                    entries = entries[-max_items:]
                    self.repository.upsert_capability_state(user_id, capability_name, state_key, entries)
                    values[str(step.get("save_as", "entries"))] = entries
                    trace.append({"op": op, "key": key, "count": len(entries)})
                elif op == "state.list":
                    key = _resolve(step.get("key"), values)
                    entries = list(self.repository.get_capability_state(
                        user_id, capability_name, _state_key(step, key), []
                    ))
                    values[str(step.get("save_as", "entries"))] = entries
                    missing = not entries
                    trace.append({"op": op, "key": key, "count": len(entries)})
                elif op == "tool.call":
                    args = {str(key): _resolve(value, values) for key, value in dict(step.get("arguments", {})).items()}
                    request = AgentRequest(text=text, user_id=user_id, source=source)
                    call = ToolCall(str(step.get("tool")), args)
                    result = self.registry.execute(
                        call,
                        ToolContext(request, self.repository, self.metric_pipeline),
                    )
                    tool_calls.append(call)
                    evidence.append(result)
                    if not result.success:
                        missing = True
                    values[str(step.get("save_as", "tool_result"))] = result.data
                    trace.append({"op": op, "tool": step.get("tool"), "success": result.success})
                elif op == "respond":
                    template = str(step.get("missing_template") if missing and step.get("missing_template") else step.get("template", ""))
                    answer = template.format_map(_SafeValues(values))
                    return WorkflowExecution(
                        answer,
                        str(route["action"]),
                        {"trace": trace, "slots": values},
                        tool_calls,
                        evidence,
                    )
        return None


def runtime_input_names(route: dict[str, Any]) -> set[str]:
    """Return declared runtime placeholders used as registered-tool arguments."""
    names: set[str] = set()
    for step in route.get("steps", []):
        if step.get("op") != "tool.call" or not isinstance(step.get("arguments"), dict):
            continue
        for value in step["arguments"].values():
            if isinstance(value, str) and re.fullmatch(r"\$[a-z][a-z0-9_]{1,39}", value):
                names.add(value[1:])
    return names


def _route_matches(match: dict[str, Any], text: str) -> bool:
    all_terms = match.get("contains_all", [])
    any_terms = match.get("contains_any", [])
    denied = match.get("not_contains", [])
    return (
        all(term in text for term in all_terms)
        and (not any_terms or any(term in text for term in any_terms))
        and not any(term in text for term in denied)
    )


def _route_specificity(match: dict[str, Any], text: str) -> tuple[int, int]:
    matched = [
        term
        for key in ("contains_all", "contains_any")
        for term in match.get(key, [])
        if term in text
    ]
    return (max((len(term) for term in matched), default=0), len(matched))


def _extract_slots(extractor: str, text: str) -> dict[str, str]:
    if extractor == "raw_request":
        return {"value": text}
    if extractor == "key_value_location":
        match = re.search(r"(?:请)?(?:帮我)?(?:记住)?(.{1,30}?)(?:放在|放到)(.{1,50}?)[。！!？?]?$", text)
        return {"key": match.group(1).strip(" ，。"), "value": match.group(2).strip(" ，。")} if match else {}
    if extractor == "location_query":
        match = re.search(r"(.{1,30}?)(?:放在)?(?:哪里|哪儿|什么地方|在哪)[？?。]?$", text)
        if not match:
            return {}
        key = re.sub(r"^(?:请问|你记得|还记得|帮我查一下)", "", match.group(1)).strip(" ，。")
        return {"key": key}
    return {}


def _resolve(value: Any, values: dict[str, Any]) -> Any:
    if isinstance(value, str) and value.startswith("$"):
        return values.get(value[1:])
    if isinstance(value, str):
        return value.format_map(_SafeValues(values))
    return value


def _state_key(step: dict[str, Any], key: Any) -> str:
    namespace = re.sub(r"[^a-zA-Z0-9_-]", "", str(step.get("namespace", "default")))[:30] or "default"
    return f"workflow:{namespace}:{str(key)[:80]}"


def _nested_keys(value: Any) -> set[str]:
    if isinstance(value, dict):
        result = {str(key).lower() for key in value}
        for child in value.values():
            result.update(_nested_keys(child))
        return result
    if isinstance(value, list):
        result: set[str] = set()
        for child in value:
            result.update(_nested_keys(child))
        return result
    return set()


class _SafeValues(dict[str, Any]):
    def __getitem__(self, key: str) -> Any:
        value = super().__getitem__(key)
        if isinstance(value, list):
            return "、".join(str(item) for item in value)
        if isinstance(value, dict):
            return json.dumps(value, ensure_ascii=False)
        return value

    def __missing__(self, key: str) -> str:
        raise KeyError(key)
