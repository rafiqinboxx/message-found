class ValidationHarnessError(Exception):
    """Base error for a user-actionable harness failure."""


class ConfigError(ValidationHarnessError):
    """Raised for an invalid experiment configuration."""


class CredentialError(ValidationHarnessError):
    """Raised when required API credentials are unavailable."""


class PlannerError(ValidationHarnessError):
    """Raised when the research planner cannot produce a valid strategy."""


class YouTubeAPIError(ValidationHarnessError):
    """Raised when the YouTube Data API cannot complete a request."""
