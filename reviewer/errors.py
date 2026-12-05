class ReviewerError(Exception):
    """Base class; the message is safe to print."""


class PreconditionError(ReviewerError):
    """The environment is not usable (wrong account, missing CLI). Stop."""


class GitHubError(ReviewerError):
    """A GitHub call failed; usually temporary. Retry on the next cycle."""


class ModelError(ReviewerError):
    """Codex failed or returned something unusable. Retry with backoff."""
