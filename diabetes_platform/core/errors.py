"""Errors whose messages are safe to display to the user."""


class AppError(Exception):
    def __init__(self, message, status=503):
        super().__init__(message)
        self.status = status


class PredictionUnavailable(AppError):
    pass


class ModelUnavailable(AppError):
    pass


class ModelOverloaded(ModelUnavailable):
    """No provider request was sent because the local admission budget is full."""
