from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, Sequence


class KwsBackend(Protocol):
    def infer(self, features: Sequence[float]) -> Sequence[float]: ...


@dataclass(slots=True)
class KeywordSpotter:
    """Backend-independent wake-word decision with debounce.

    Audio feature extraction intentionally lives in the device application because
    it must match the training pipeline exactly.  This class receives one flattened
    feature window and applies the same temporal decision rule in mock and TPU runs.
    """

    backend: KwsBackend
    labels: tuple[str, ...] = ("background", "smartcare")
    threshold: float = 0.8
    required_hits: int = 2
    _hits: int = 0

    def process(self, features: Sequence[float]) -> str | None:
        scores = list(self.backend.infer(features))
        if len(scores) != len(self.labels):
            raise ValueError("KWS output size does not match labels")
        index = max(range(len(scores)), key=scores.__getitem__)
        is_wake = self.labels[index] != "background" and float(scores[index]) >= self.threshold
        self._hits = self._hits + 1 if is_wake else 0
        if self._hits >= self.required_hits:
            self._hits = 0
            return self.labels[index]
        return None


@dataclass(slots=True)
class MockKwsBackend:
    scores: tuple[float, ...] = (0.05, 0.95)

    def infer(self, features: Sequence[float]) -> Sequence[float]:
        return self.scores


class SophonKwsBackend:
    """Thin adapter for a TPU-MLIR compiled `.bmodel`.

    The `sophon.sail` dependency is imported lazily so the core and unit tests run
    on a normal development machine.  Tensor shape and preprocessing parameters
    must be exported together with the trained model.
    """

    def __init__(self, model_path: str | Path, device_id: int = 0):
        try:
            import numpy as np
            import sophon.sail as sail
        except ImportError as exc:
            raise RuntimeError("Sophon runtime is required on the target device") from exc
        self._np = np
        self._engine = sail.Engine(str(model_path), device_id, sail.IOMode.SYSIO)
        self._graph = self._engine.get_graph_names()[0]
        self._input = self._engine.get_input_names(self._graph)[0]
        self._output = self._engine.get_output_names(self._graph)[0]
        self._shape = tuple(self._engine.get_input_shape(self._graph, self._input))

    def infer(self, features: Sequence[float]) -> Sequence[float]:
        tensor = self._np.asarray(features, dtype=self._np.float32).reshape(self._shape)
        outputs = self._engine.process(self._graph, {self._input: tensor})
        return outputs[self._output].reshape(-1).tolist()
