"""Failures a user should see as a sentence, not a stack trace."""

from askkdb.db.executor import QueryError
from askkdb.llm.base import LLMError
from askkdb.pipeline import UnanswerableError
from askkdb.safety.policy import PolicyViolationError
from askkdb.safety.question import InvalidQuestionError

USER_FACING = (
    LLMError,
    QueryError,
    UnanswerableError,
    PolicyViolationError,
    InvalidQuestionError,
)
