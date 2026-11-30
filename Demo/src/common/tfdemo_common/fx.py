"""Fixed synthetic FX table and the G4 limit conversion (Details section 5).

The rates are labelled "synthetic, not a market rate": USD 1.0; AED 3.6725 per USD; EUR 0.92 per USD (units of the currency per one USD).
The approval service and the payment hub both enforce G4 with this module; the workflow does not decide alone.

G4 applies when the payment converted to USD is **strictly greater** than ``G4_LIMIT_USD`` (default 100,000). The comparison is exact
(``amount > limit * rate``, no rounding): 367,250.00 AED is exactly 100,000 USD and does not need G4; 367,250.01 AED does.
Amounts are ``Decimal`` (or ``int`` / ``str``); floats are refused so binary rounding can never decide a gate.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, localcontext
from typing import Iterable, Mapping, Tuple, Union

G4_LIMIT_USD_DEFAULT = Decimal("100000")
SYNTHETIC_LABEL = "synthetic, not a market rate"
DEFAULT_RATES: Mapping[str, Decimal] = {
    "USD": Decimal("1"),
    "AED": Decimal("3.6725"),
    "EUR": Decimal("0.92"),
}

Number = Union[Decimal, int, str]


class UnknownCurrency(ValueError):
    pass


def _dec(value: Number, what: str) -> Decimal:
    if isinstance(value, bool) or isinstance(value, float):
        raise TypeError(f"{what} must be Decimal, int or str, not {type(value).__name__}")
    try:
        result = Decimal(value)
    except Exception as exc:
        raise ValueError(f"{what} is not a number") from exc
    if not result.is_finite():
        raise ValueError(f"{what} must be finite")
    return result


class FxTable:
    def __init__(self, rates: Mapping[str, Number] | None = None) -> None:
        source = DEFAULT_RATES if rates is None else rates
        self._rates: dict[str, Decimal] = {}
        for ccy, rate in source.items():
            value = _dec(rate, f"rate for {ccy}")
            if value <= 0:
                raise ValueError(f"rate for {ccy} must be positive")
            self._rates[str(ccy).upper()] = value

    @classmethod
    def default(cls) -> "FxTable":
        return cls()

    @classmethod
    def from_rows(cls, rows: Iterable[Tuple[str, Number]]) -> "FxTable":
        """Build from ``dir.fx_rate`` rows ``(currency, units_per_usd)``."""
        return cls({ccy.strip().upper(): rate for ccy, rate in rows})

    label = SYNTHETIC_LABEL

    def units_per_usd(self, currency: str) -> Decimal:
        try:
            return self._rates[currency.strip().upper()]
        except KeyError:
            raise UnknownCurrency(currency) from None

    def exact_usd(self, amount: Number, currency: str) -> Decimal:
        """Unrounded USD equivalent (28 significant digits)."""
        value = _dec(amount, "amount")
        if value < 0:
            raise ValueError("amount must not be negative")
        with localcontext() as ctx:
            ctx.prec = 40
            return value / self.units_per_usd(currency)

    def to_usd(self, amount: Number, currency: str) -> Decimal:
        """USD equivalent rounded half-up to cents, for display and storage. Never use it for the G4 decision."""
        return self.exact_usd(amount, currency).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    def requires_g4(self, amount: Number, currency: str, limit_usd: Number = G4_LIMIT_USD_DEFAULT) -> bool:
        """True when the USD equivalent exceeds the limit. Exact: compares ``amount`` with ``limit * rate``."""
        value = _dec(amount, "amount")
        if value < 0:
            raise ValueError("amount must not be negative")
        limit = _dec(limit_usd, "limit")
        with localcontext() as ctx:
            ctx.prec = 40
            return value > limit * self.units_per_usd(currency)
