import pytest
from pydantic import ValidationError

from askkdb.clarify import Clarification
from askkdb.evaluation import load_items
from askkdb.semantic.layer import load_definitions


@pytest.mark.parametrize(
    ("question", "metrics"),
    [
        ("What was our revenue?", ["net_revenue"]),
        ("Total SALES by country", ["net_revenue"]),
        ("Compare gross revenue with revenue", ["gross_sales", "net_revenue"]),
        ("monthly recurring revenue by plan", ["recurring_revenue"]),
        ("revenue and more revenue", ["net_revenue"]),
        ("How many salespeople are there?", []),
        ("How many orders?", []),
    ],
)
def test_business_words_are_recognised(question: str, metrics: list[str]) -> None:
    assert load_definitions().mentioned(question) == metrics


@pytest.mark.parametrize(
    "question",
    [
        "Who were our best 2 customers last month?",
        "top five new customers",
        "Who is our biggest client?",
        "What are the most popular products?",
    ],
)
def test_vague_words_are_noticed(question: str) -> None:
    assert load_definitions().unclear_in(question) is not None


@pytest.mark.parametrize(
    "question",
    [
        "Top 3 customers by number of orders",
        "best customers by sign-up date",
        "Which 2 customers brought in the most revenue?",
        "our most valuable customers in terms of MRR",
        "Who are the top customers who spent over 100?",
        "What is the top product category by units?",
        "How many customers do we have?",
        "the best day for customers",
    ],
)
def test_clear_questions_are_not_queried(question: str) -> None:
    assert load_definitions().unclear_in(question) is None


@pytest.mark.parametrize("split", ["dev", "held_out", "hard"])
def test_built_in_rules_never_ask_about_a_clear_evaluation_question(split: str) -> None:
    definitions = load_definitions()
    clear = [item.question for item in load_items(split) if item.answer is None]
    assert clear
    assert [q for q in clear if definitions.unclear_in(q)] == []


@pytest.mark.parametrize(
    ("reply", "meaning"),
    [("2", "b"), ("0", "0"), ("3", "3"), ("²", "²"), ("the second", "the second")],
)
def test_an_answer_is_a_number_or_free_text(reply: str, meaning: str) -> None:
    assert Clarification(question="?", options=["a", "b"]).read(reply) == meaning


@pytest.mark.parametrize("options", [[], ["a"], ["a", "a "], ["a", ""], list("abcde")])
def test_a_clarification_must_offer_a_real_choice(options: list[str]) -> None:
    with pytest.raises(ValidationError):
        Clarification(question="?", options=options)
