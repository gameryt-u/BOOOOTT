"""Domain specific exceptions mapped to friendly Discord embeds."""

from __future__ import annotations


class TitanCloudError(Exception):
    """Base class for expected, user-facing errors."""


class AdminOnly(TitanCloudError):
    pass


class SuperuserOnly(TitanCloudError):
    pass


class OwnerOnly(TitanCloudError):
    pass


class NotFoundError(TitanCloudError):
    pass


class AmbiguousInstance(TitanCloudError):
    def __init__(self, matches: list[str]) -> None:
        self.matches = matches
        super().__init__("Multiple instances match that ID: " + ", ".join(matches))


class MaintenanceError(TitanCloudError):
    pass


class BlockedError(TitanCloudError):
    pass


class QuotaError(TitanCloudError):
    pass


class ValidationError(TitanCloudError):
    pass


class FeatureDisabled(TitanCloudError):
    pass


class DeployError(TitanCloudError):
    def __init__(self, stage: str, message: str, detail: str = "") -> None:
        self.stage = stage
        self.message = message
        self.detail = detail
        super().__init__(f"{stage}: {message}")
