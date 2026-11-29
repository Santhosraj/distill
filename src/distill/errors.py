class DistillError(Exception):
    """Base class for errors distill reports to the user as a message, not a traceback."""


class ConfigError(DistillError):
    pass


class LLMError(DistillError):
    pass


class LLMTruncated(LLMError):
    """The model stopped because it ran out of room (context window or max_tokens).
    Retrying the same request cannot help; a smaller request can."""


class ReviewError(DistillError):
    pass
