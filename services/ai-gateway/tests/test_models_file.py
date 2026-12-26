"""The models chosen in ai-gateway/models.auto.tfvars must be ones the service can use.

The service refuses to work with a model it has no price for, because it could not count the
spending. Without this test that would show only after the change was live.
"""

import re
from pathlib import Path

from service.prices import PRICES

FILE = Path(__file__).resolve().parents[3] / "ai-gateway" / "models.auto.tfvars"


def chosen(text):
    lines = [line.split("#", 1)[0] for line in text.splitlines()]
    return re.findall(r'=\s*"([^"]*)"', "\n".join(lines))


def test_every_chosen_model_has_a_price():
    models = chosen(FILE.read_text(encoding="utf-8"))
    assert models, "no model found in the file"
    assert [model for model in models if model not in PRICES] == []


def test_comments_are_not_read_as_choices():
    assert chosen('a = "x"\n# b = "y"\nc = "z" # d = "w"') == ["x", "z"]
