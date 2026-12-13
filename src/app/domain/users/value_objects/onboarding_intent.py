from enum import StrEnum


class OnboardingIntent(StrEnum):
    """How a person says they mean to use the product; they may change it at any time."""

    SOLO = "solo"
    TEAM = "team"
    COMPANY = "company"
