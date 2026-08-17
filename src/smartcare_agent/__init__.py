"""SmartCare Agent public API."""

from .agent import CareAgent, create_default_agent
from .models import AgentRequest, AgentResult, HealthMeasurement
from .speech import SynthesizedVoiceOutput, VoiceOutput

__all__ = [
    "AgentRequest",
    "AgentResult",
    "CareAgent",
    "HealthMeasurement",
    "SynthesizedVoiceOutput",
    "VoiceOutput",
    "create_default_agent",
]

__version__ = "0.1.0"
