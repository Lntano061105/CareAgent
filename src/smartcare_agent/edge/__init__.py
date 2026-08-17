"""Edge inference adapters for the competition hardware layer."""

from .kws import KeywordSpotter, MockKwsBackend, SophonKwsBackend

__all__ = ["KeywordSpotter", "MockKwsBackend", "SophonKwsBackend"]
