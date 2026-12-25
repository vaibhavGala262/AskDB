import pytest

from askkdb.safety.question import MAX_QUESTION_LENGTH, InvalidQuestionError, clean_question


def test_question_is_tidied() -> None:
    assert clean_question("  how\x00 many\x1b?\n") == "how many?"


@pytest.mark.parametrize("bad", ["", "   ", "\x00", "x" * (MAX_QUESTION_LENGTH + 1)])
def test_unusable_question_is_rejected(bad: str) -> None:
    with pytest.raises(InvalidQuestionError):
        clean_question(bad)
