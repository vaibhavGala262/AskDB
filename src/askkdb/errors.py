"""Failures a user should see as a sentence, not a stack trace.

Most problems are not exceptions: a run ends with a status and a message. These are the
ones that stop a run from getting that far.
"""

from askkdb.agent.service import RunBusyError, UnknownRunError
from askkdb.db.connection import DatabaseUnavailableError
from askkdb.followup import FollowUpError
from askkdb.llm.base import LLMError
from askkdb.safety.question import InvalidQuestionError
from askkdb.semantic.layer import SemanticLayerError

USER_FACING = (
    LLMError,
    DatabaseUnavailableError,
    FollowUpError,
    InvalidQuestionError,
    RunBusyError,
    SemanticLayerError,
    UnknownRunError,
)
