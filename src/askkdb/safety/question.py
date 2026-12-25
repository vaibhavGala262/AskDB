"""Cheap checks on the question, before any tokens are spent."""

import re

MAX_QUESTION_LENGTH = 1000
_CONTROL_CHARACTERS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class InvalidQuestionError(ValueError):
    """The question cannot be processed. The message is safe to show."""


def clean_question(text: str) -> str:
    """Tidy a question or reject it.

    There is no attempt to block "malicious" wording. Such filters are easy to get
    around, and a hostile question can still only produce SQL the policy allows.
    """
    text = _CONTROL_CHARACTERS.sub("", text).strip()
    if not text:
        raise InvalidQuestionError("Please type a question.")
    if len(text) > MAX_QUESTION_LENGTH:
        raise InvalidQuestionError(f"Please keep it under {MAX_QUESTION_LENGTH} characters.")
    return text
