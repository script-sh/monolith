from __future__ import annotations

from typing import ClassVar, Final

from src.app.core.errors.base import (
    ConflictError,
    NotFoundError,
    PayloadTooLargeError,
    RequestTimeoutError,
    ServiceUnavailableError,
    TooManyRequestsError,
    UnsupportedMediaTypeError,
    ValidationError,
)

STREAM_RETRY: Final = 10


class ChatNotFoundError(NotFoundError):
    code = "chat_not_found"

    def __init__(self) -> None:
        super().__init__("No such chat.")


class SessionEndedError(ConflictError):
    code = "session_ended"

    def __init__(self) -> None:
        super().__init__("This chat has ended; start a new one.")


class AssistantDisabledError(ConflictError):
    code = "assistant_disabled"

    def __init__(self) -> None:
        super().__init__("The assistant is switched off in this workspace.")


class AssistantUnavailableError(ServiceUnavailableError):
    code = "assistant_unavailable"

    def __init__(self) -> None:
        super().__init__("The assistant is not set up on this server.")


class AssistantRateLimitedError(TooManyRequestsError):
    code = "assistant_rate_limited"

    def __init__(self, retry_after_seconds: int) -> None:
        super().__init__("Too many messages; wait before sending another.", retry_after_seconds)


class TooManyStreamsError(TooManyRequestsError):
    code = "too_many_streams"

    def __init__(self, limit: int) -> None:
        super().__init__(
            f"At most {limit} chat streams may be open at once; close one first.", STREAM_RETRY
        )


class InvalidMessageError(ValidationError):
    code = "invalid_message"
    field: ClassVar[str | None] = "text"

    def __init__(self) -> None:
        super().__init__("A message needs some text.")


class InvalidContextError(ValidationError):
    code = "invalid_context"
    field: ClassVar[str | None] = "context"

    def __init__(self, reason: str) -> None:
        super().__init__(f"The page context is not a destination of the assistant: {reason}.")


class InvalidTitleError(ValidationError):
    code = "invalid_title"
    field: ClassVar[str | None] = "title"

    def __init__(self) -> None:
        super().__init__("A title needs 1 to 200 characters.")


class TranscriptionUnavailableError(ServiceUnavailableError):
    code = "transcription_unavailable"

    def __init__(self) -> None:
        super().__init__("Dictation is not available here.")


class DictationRateLimitedError(TooManyRequestsError):
    code = "dictation_rate_limited"

    def __init__(self, retry_after_seconds: int) -> None:
        super().__init__("Too many dictations; wait before sending another.", retry_after_seconds)


class DictationBusyError(ServiceUnavailableError):
    code = "dictation_busy"
    retry_after_seconds = 5

    def __init__(self) -> None:
        super().__init__("Dictation is busy; try again in a few seconds.")


class AudioUploadTimeoutError(RequestTimeoutError):
    code = "audio_upload_timeout"

    def __init__(self) -> None:
        super().__init__("The recording did not arrive in time.")


class AudioTooLargeError(PayloadTooLargeError):
    code = "payload_too_large"

    def __init__(self) -> None:
        super().__init__("The recording is too large.")


class InvalidAudioFormError(ValidationError):
    code = "invalid_audio_form"

    def __init__(self) -> None:
        super().__init__("Send one audio file in a field named audio.")


class UnsupportedAudioError(UnsupportedMediaTypeError):
    code = "unsupported_audio"

    def __init__(self) -> None:
        super().__init__("This kind of recording is not supported.")


class AudioUnreadableError(ValidationError):
    code = "audio_unreadable"

    def __init__(self) -> None:
        super().__init__("The recording could not be read.")


class AudioTooShortError(ValidationError):
    code = "audio_too_short"

    def __init__(self) -> None:
        super().__init__("The recording is too short.")


class AudioTooLongError(ValidationError):
    code = "audio_too_long"

    def __init__(self) -> None:
        super().__init__("Recordings are limited to 2 minutes.")


class ModeUnavailableError(ValidationError):
    code = "assistant_mode_unavailable"
    field: ClassVar[str | None] = "mode"

    def __init__(self) -> None:
        super().__init__("This mode is not available.")


class TargetsNeedPlaybookError(ValidationError):
    code = "assistant_targets_need_playbook"
    field: ClassVar[str | None] = "targets"

    def __init__(self) -> None:
        super().__init__("Targets apply only in Playbook mode.")
