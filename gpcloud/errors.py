"""Domain specific exceptions mapped to friendly Discord embeds."""

from __future__ import annotations


class GPCloudError(Exception):
    """Base class for expected, user-facing errors."""


class AdminOnly(GPCloudError):
    pass


class SuperuserOnly(GPCloudError):
    pass


class OwnerOnly(GPCloudError):
    pass


class NotFoundError(GPCloudError):
    pass


class AmbiguousInstance(GPCloudError):
    def __init__(self, matches: list[str]) -> None:
        self.matches = matches
        super().__init__("Multiple instances match that ID: " + ", ".join(matches))


class MaintenanceError(GPCloudError):
    pass


class BlockedError(GPCloudError):
    pass


class QuotaError(GPCloudError):
    pass


class ValidationError(GPCloudError):
    pass


class FeatureDisabled(GPCloudError):
    pass


class DeployError(GPCloudError):
    def __init__(self, stage: str, message: str, detail: str = "") -> None:
        self.stage = stage
        self.message = message
        self.detail = detail
        super().__init__(f"{stage}: {message}")
