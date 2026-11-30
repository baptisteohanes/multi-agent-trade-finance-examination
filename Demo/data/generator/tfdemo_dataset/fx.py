"""Fixed synthetic FX table and the G4 decision (Details section 5). Decimal only; floats are refused so rounding can never decide a gate."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from .common import reference

LABEL = "synthetic, not a market rate"


def _dec(value) -> Decimal:
    if isinstance(value, float):
        raise TypeError("floats are not accepted for money")
    return Decimal(str(value))


class FxTable:
    def __init__(self, data: dict | None = None) -> None:
        data = data or reference("fx_rates")
        self.rates = {r["currency"]: Decimal(r["units_per_usd"]) for r in data["rows"]}
        self.g4_limit_usd = Decimal(data["g4_limit_usd"])

    def exact_usd(self, amount, currency: str) -> Decimal:
        return _dec(amount) / self.rates[currency]

    def to_usd(self, amount, currency: str) -> Decimal:
        return self.exact_usd(amount, currency).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    def requires_g4(self, amount, currency: str) -> bool:
        """amount > limit * rate, no rounding."""
        return _dec(amount) > self.g4_limit_usd * self.rates[currency]
