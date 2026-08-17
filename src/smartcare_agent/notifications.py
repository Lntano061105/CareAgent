from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Protocol

from .speech import VoiceOutput
from .storage import HealthRepository


@dataclass(frozen=True, slots=True)
class NotificationMessage:
    id: str
    user_id: str
    event_type: str
    content: str
    created_at: float


class NotificationOutput(Protocol):
    """A replaceable delivery channel for persisted system notifications."""

    channel: str

    def deliver(self, message: NotificationMessage) -> None: ...


@dataclass(slots=True)
class VoiceNotificationOutput:
    voice_output: VoiceOutput
    channel: str = field(default="voice", init=False)

    def deliver(self, message: NotificationMessage) -> None:
        self.voice_output.speak(message.content)


@dataclass(slots=True)
class NotificationService:
    """Persists once, then dispatches through optional independent outputs.

    Text delivery is always queued for a UI consumer. Voice is only attempted
    when a deployment explicitly injects a voice adapter.
    """

    repository: HealthRepository
    outputs: tuple[NotificationOutput, ...] = ()

    def publish(self, user_id: str, content: str, event_type: str) -> str:
        notification_id = self.repository.add_notification(
            user_id,
            "notification",
            event_type,
            content,
        )
        self.repository.add_notification_delivery(notification_id, "text")
        message = NotificationMessage(
            id=notification_id,
            user_id=user_id,
            event_type=event_type,
            content=content,
            created_at=time.time(),
        )
        for output in self.outputs:
            self.repository.add_notification_delivery(notification_id, output.channel)
            try:
                output.deliver(message)
                self.repository.update_notification_channel_delivery(
                    notification_id,
                    output.channel,
                    "delivered",
                )
                # Preserve the historical aggregate status while channel-level
                # delivery remains the authoritative evidence.
                self.repository.update_notification_delivery(notification_id, "delivered")
            except Exception as exc:
                self.repository.update_notification_channel_delivery(
                    notification_id,
                    output.channel,
                    "failed",
                    str(exc),
                )
        return notification_id

    def has_output(self, channel: str) -> bool:
        return any(output.channel == channel for output in self.outputs)


def create_notification_service(
    repository: HealthRepository,
    voice_output: VoiceOutput | None = None,
) -> NotificationService:
    outputs: tuple[NotificationOutput, ...] = (
        (VoiceNotificationOutput(voice_output),) if voice_output is not None else ()
    )
    return NotificationService(repository, outputs)
