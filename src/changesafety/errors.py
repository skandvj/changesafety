"""Error types. Each maps to exactly one CLI exit code."""


class ChangeSafetyError(Exception):
    exit_code = 3
    kind = "tool_error"


class ToolError(ChangeSafetyError):
    """Git is missing, timed out, or returned something unexpected."""


class InputError(ChangeSafetyError):
    """Invalid usage, repository, revision, or tracked path."""

    exit_code = 4
    kind = "invalid_input"


class ConfigError(InputError):
    """Missing or invalid manifest."""

    kind = "invalid_config"
