from __future__ import annotations

import json
from typing import Optional

from . import pricing
from .pricing import Rule, VatRule as Default


class Checkout:
    def __init__(self, rule: Optional[Rule] = None):
        self.rule: Rule = rule or Default()

    @property
    def label(self) -> str:
        return json.dumps({"kind": "checkout"})

    def total(self, amount: float) -> float:
        def inner(x):
            return pricing.with_vat(x)
        return self.rule.adjust(amount) + inner(0)


def quick_total(amount: float) -> float:
    co = Checkout()
    return co.total(amount)
