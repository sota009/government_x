"""Exception types. Each maps to one CLI exit code."""


class RunnerError(Exception):
    """Base class; `exit_code` is what the CLI returns."""

    exit_code = 1


class PreconditionError(RunnerError):
    """Nothing was claimed or changed (bad issue, bad arguments, ...)."""

    exit_code = 2


class ClaimConflict(RunnerError):
    """Somebody else holds the issue. Nothing of theirs was touched."""

    exit_code = 3


class FactoryFailure(RunnerError):
    """The run failed after the claim; the claim is released again."""

    exit_code = 4

    def __init__(self, phase, message, findings=None):
        super().__init__(message)
        self.phase = phase
        self.findings = list(findings or [])


class ResumeNeeded(RunnerError):
    """Work is pushed but the PR is missing; rerun the same command."""

    exit_code = 5


class UnsafeOutput(FactoryFailure):
    """Model output that the host refuses to write."""

    def __init__(self, message, findings=None):
        super().__init__("validate", message, findings)


class IssueFormatError(PreconditionError):
    """The issue body does not have the required sections."""
