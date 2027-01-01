"""Pricing rules."""
from __future__ import annotations

from abc import ABC, abstractmethod

VAT = 0.2


class Rule(ABC):
    @abstractmethod
    def adjust(self, amount: float) -> float: ...


class VatRule(Rule):
    def adjust(self, amount: float) -> float:
        return with_vat(amount)


def with_vat(amount: float) -> float:
    return amount * (1 + VAT)
