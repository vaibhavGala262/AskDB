import pytest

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
