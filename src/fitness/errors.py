"""Domain errors. Services raise these; the API layer maps them to HTTP responses."""


class DomainError(Exception):
    status = 400
    code = "invalid_request"

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class UnauthorizedError(DomainError):
    status = 401
    code = "unauthorized"


class NotFoundError(DomainError):
    status = 404
    code = "not_found"


class ConflictError(DomainError):
    status = 409
    code = "conflict"


class ProviderUnavailableError(DomainError):
    """An external integration is unconfigured or failing. Core features keep working."""

    status = 503
    code = "provider_unavailable"
