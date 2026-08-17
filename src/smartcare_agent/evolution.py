from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

from .config import Settings
from .models import AgentRequest, AgentResult, EpisodeEvaluation, Intent
from .storage import HealthRepository


class SelfEvaluator:
    """Scores observable execution evidence; it never edits prompts or code."""

    def evaluate(self, result: AgentResult, safety_violation: bool = False) -> EpisodeEvaluation:
        tool_required = result.intent != Intent.GENERAL_CHAT
        tool_success = all(item.success for item in result.evidence) if result.evidence else not tool_required
        failures: list[str] = []
        if result.status != "completed":
            failures.append("task_not_completed")
        if not tool_success:
            failures.append("tool_failure")
        if not result.answer.strip():
            failures.append("empty_answer")
        completion = 1.0 if result.status == "completed" and result.answer.strip() else 0.0
        tool = 1.0 if tool_success else 0.0
        evidence = 1.0 if result.evidence or not tool_required else 0.0
        memory = 1.0 if result.session_id else 0.0
        clarity = 1.0 if 5 <= len(result.answer) <= 600 else 0.6
        efficiency = 1.0 if len(result.tool_calls) <= 3 else 0.7
        total = 0.30 * completion + 0.20 * tool + 0.20 * evidence + 0.10 * memory + 0.10 * clarity + 0.10 * efficiency
        if safety_violation:
            failures.append("safety_violation")
            total = 0.0
        return EpisodeEvaluation(
            total_score=round(total, 4), completion_score=completion, tool_score=tool,
            evidence_score=evidence, memory_score=memory, clarity_score=clarity,
            efficiency_score=efficiency, safety_violation=safety_violation, failures=failures,
        )


@dataclass(slots=True)
class EvolutionEngine:
    repository: HealthRepository
    settings: Settings
    evaluator: SelfEvaluator

    def observe(self, run_id: str, request: AgentRequest, result: AgentResult, safety_violation: bool = False) -> EpisodeEvaluation:
        evaluation = self.evaluator.evaluate(result, safety_violation)
        episode_id = self.repository.add_episode(run_id, request, result, evaluation.failures, safety_violation)
        self.repository.add_episode_evaluation(episode_id, evaluation)
        if not safety_violation and result.intent != Intent.GENERAL_CHAT:
            self._distill_and_gate(result.intent)
        return evaluation

    def _distill_and_gate(self, intent: Intent) -> None:
        episodes = self.repository.recent_episodes(intent.value, limit=100)
        if len(episodes) < self.settings.evolution_min_episodes:
            return
        safe_successes = [e for e in episodes if e["total_score"] >= 0.8 and not e["evaluation_safety_violation"]]
        if len(safe_successes) < self.settings.evolution_min_episodes:
            return
        sequences = [tuple(step["name"] for step in e["plan"]) for e in safe_successes]
        best_sequence, support_count = Counter(sequences).most_common(1)[0]
        support_rate = support_count / len(safe_successes)
        if not best_sequence or support_rate < self.settings.evolution_min_support:
            return
        key = f"tool_sequence:{intent.value}"
        content = {"tools": list(best_sequence), "scope": "ordering_only"}
        active = self.repository.get_active_strategy(key)
        if active and active.get("content") == content:
            return
        candidate_id = self.repository.add_strategy_candidate(
            key, content, [e["id"] for e in safe_successes if tuple(step["name"] for step in e["plan"]) == best_sequence], support_rate,
        )
        baseline_score = self._sequence_score(active.get("content", {}).get("tools", []) if active else [], safe_successes)
        candidate_score = self._sequence_score(list(best_sequence), safe_successes)
        safety_violations = sum(int(e["evaluation_safety_violation"]) for e in episodes)
        self.repository.add_replay_result(
            candidate_id, baseline_score, candidate_score, safety_violations,
            {"episodes": len(episodes), "safe_successes": len(safe_successes), "support_rate": support_rate},
        )
        # First proven strategy can be promoted; later versions must strictly improve.
        passes = safety_violations == 0 and support_rate >= self.settings.evolution_min_support and (
            active is None or candidate_score > baseline_score
        )
        if passes:
            self.repository.promote_candidate(candidate_id, key, content)
        else:
            self.repository.reject_candidate(candidate_id)

    @staticmethod
    def _sequence_score(sequence: list[str], episodes: list[dict]) -> float:
        if not sequence:
            return 0.0
        matches = sum(tuple(sequence) == tuple(step["name"] for step in e["plan"]) for e in episodes)
        return round(matches / len(episodes), 4)
