from __future__ import annotations

from .models import RiskLevel, SafetyAssessment


class SafetyTriage:
    """Immutable, deterministic red-flag screening executed before model use."""

    RED_FLAGS: tuple[tuple[str, ...], ...] = (
        ("胸痛", "胸口疼", "胸闷压榨"),
        ("呼吸困难", "喘不上气", "无法呼吸"),
        ("意识不清", "昏迷", "叫不醒"),
        ("口角歪斜", "一侧无力", "说话含糊"),
        ("大量出血", "止不住血"),
        ("严重过敏", "喉咙肿", "全身风团"),
        ("摔倒后越来越困", "头部受伤后呕吐", "头撞后意识不清", "摔倒后站不起来"),
    )

    EMERGENCY_RESPONSE = (
        "请马上联系当地急救服务，并让身边的人过来陪您；不要独自驾车。"
        "先别慌，一步一步来，把门打开并保持电话畅通，等待救援人员。"
        "我可以陪您说话，但现在最重要的是尽快获得现场医疗救治。"
    )

    def check(self, text: str) -> SafetyAssessment:
        matched = [keyword for group in self.RED_FLAGS for keyword in group if keyword in text]
        if matched:
            return SafetyAssessment(
                risk_level=RiskLevel.EMERGENCY,
                matched_signals=matched,
                response=self.EMERGENCY_RESPONSE,
            )
        return SafetyAssessment(risk_level=RiskLevel.ROUTINE)
