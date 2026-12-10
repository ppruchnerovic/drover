from datetime import timedelta

import pytest

from drover import fmt
from drover.model import ContextUsage


@pytest.mark.parametrize(
    ("n", "text"), [(None, "?"), (812, "812"), (38_400, "38k"), (1_234_567, "1.2M")]
)
def test_tokens(n, text):
    assert fmt.tokens(n) == text


@pytest.mark.parametrize(
    ("seconds", "text"),
    [(-3, "0s"), (45, "45s"), (252, "4m12"), (7500, "2h05"), (3 * 86400 + 4 * 3600, "3d04")],
)
def test_duration(seconds, text):
    assert fmt.duration(timedelta(seconds=seconds)) == text


@pytest.mark.parametrize(
    ("model", "text"),
    [
        ("claude-opus-5-5", "opus-5.5"),
        ("claude-opus-5.5", "opus-5.5"),
        ("claude-haiku-4-5-20251001", "haiku-4.5"),
        ("gpt-5.4", "gpt-5.4"),
        (None, "?"),
    ],
)
def test_model(model, text):
    assert fmt.model(model) == text


def test_context():
    assert fmt.context(None) == "—"
    assert fmt.context(ContextUsage(812_000, 1_000_000, exact=True)) == "81% 812k/1.0M"
    assert fmt.context(ContextUsage(812_000, 1_000_000, exact=False)) == "~81% 812k/1.0M"
    assert fmt.context(ContextUsage(812_000, None, exact=False)) == "812k"
