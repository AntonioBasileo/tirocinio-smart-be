"""Password validators added to those of Django."""

from typing import Any

from django.core.exceptions import ValidationError

MAX_PASSWORD_LENGTH = 128  # Contract: the same at registration, sign-in and reset.


class MaximumLengthValidator:
    def validate(self, password: str, user: Any = None) -> None:
        if len(password) > MAX_PASSWORD_LENGTH:
            raise ValidationError("La password è troppo lunga", code="password_too_long")

    def get_help_text(self) -> str:
        return f"La password può avere al massimo {MAX_PASSWORD_LENGTH} caratteri."
