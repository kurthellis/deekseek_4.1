"""Application error types mapped to HTTP responses and UI messages."""


class AppError(Exception):
    """Base class for expected, user-facing failures."""

    default_code = "ERROR"
    default_status = 400

    def __init__(self, message, code=None, details=None, status=None):
        super().__init__(message)
        self.message = message
        self.code = code or self.default_code
        self.details = details
        self.status = status or self.default_status

    def to_dict(self):
        payload = {"code": self.code, "message": self.message}
        if self.details is not None:
            payload["details"] = self.details
        return payload


class ValidationError(AppError):
    default_code = "VALIDATION_ERROR"
    default_status = 400


class NotFoundError(AppError):
    default_code = "NOT_FOUND"
    default_status = 404


class ConflictError(AppError):
    """A well-formed request that conflicts with current business state."""

    default_code = "CONFLICT"
    default_status = 409
