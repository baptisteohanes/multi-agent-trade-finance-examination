"""The credit's charges clause (MT700 field 71D) and the payment instruction's ``charge_bearer``.

A letter of credit says who pays which bank charges in field 71D (free text). The payment instruction carries the ISO 20022 ``ChargeBearer`` code. The mapping is a banking
rule, not a model judgement, so it lives here as code: the release agent's instructions state it in words, and the workflow's post-check (``runtime/post_checks.py``) calls
:func:`charge_bearer_for_clause` to prove that the submitted bearer is the one the credit's own clause gives.

=====================================================================  ======  ====================================================
what the clause says                                                   code    basis
=====================================================================  ======  ====================================================
all charges for the beneficiary's account                              CRED    ``beneficiary_account``
all charges for the applicant's / ordering party's account             DEBT    ``applicant_account``
each party pays its own bank, or the charges outside the issuing       SHAR    ``split``
bank's country are for the beneficiary (UCP 600 art. 37 practice)
no clause at all (field 71D absent or blank)                           SHAR    ``absent_default``: a stated default, not an ambiguity
a clause that names both parties without a split, or a condition       none    ``contradictory`` / ``unmappable``: a person decides
("except", "unless", "not"), or no charges wording at all
=====================================================================  ======  ====================================================

Standard library only (the module is vendored into the workflow package with the rest of ``tfdemo_common``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

SHAR, CRED, DEBT = "SHAR", "CRED", "DEBT"
BEARERS = (SHAR, CRED, DEBT)
DEFAULT_BEARER = SHAR                    # UCP 600 art. 37 practice: a credit that is silent on charges leaves each party to pay its own bank's charges

ABSENT = "absent_default"
BENEFICIARY_ACCOUNT = "beneficiary_account"
APPLICANT_ACCOUNT = "applicant_account"
SPLIT = "split"
CONTRADICTORY = "contradictory"
UNMAPPABLE = "unmappable"

_APOSTROPHES = str.maketrans({"\u2019": "'", "\u2018": "'", "\u00b4": "'", "`": "'"})
_CHARGE_WORDS = re.compile(r"\b(?:CHARGES?|FEES?|COMMISSIONS?|EXPENSES?|COSTS?)\b")
_CONDITIONAL = re.compile(r"\b(?:EXCEPT|EXCEPTING|EXCLUDING|UNLESS|OTHER THAN|NOT|BUT)\b")
_OUTSIDE_COUNTRY = re.compile(r"\bOUTSIDE\b(?:\s+OF)?(?:\s+THE)?\s+(?:COUNTRY\s+OF\s+(?:THE\s+)?ISSUING\s+BANK|ISSUING\s+BANK'?S?\s+COUNTRY|APPLICANT'?S?\s+COUNTRY)(?P<tail>.*)")
_OWN_BANK = re.compile(r"\bEACH\s+(?:PARTY|SIDE)\b|\bOWN\s+(?:BANKS?|CHARGES)\b|\b(?:THEIR|ITS|HIS|HER)\s+OWN\b|\bSHARED?\b|\bSPLIT\b")
_BENEFICIARY = re.compile(r"\bBENEFICIAR(?:Y|IES)\b")
_APPLICANT = re.compile(r"\b(?:APPLICANT|ORDERING\s+(?:PARTY|CUSTOMER)|OPENER|BUYER|IMPORTER)\b")


@dataclass(frozen=True)
class ChargeMapping:
    """``bearer`` is ``None`` when a person has to decide (``basis`` says why)."""

    bearer: str | None
    basis: str

    @property
    def mappable(self) -> bool:
        return self.bearer is not None

    @property
    def defaulted(self) -> bool:
        return self.basis == ABSENT


def normalise_clause(clause: str | None) -> str:
    """Upper case, straight apostrophes, one space between words, no trailing full stop."""
    return re.sub(r"\s+", " ", str(clause or "").translate(_APOSTROPHES).upper()).strip().rstrip(".").strip()


def charge_bearer_for_clause(clause: str | None) -> ChargeMapping:
    """The ``charge_bearer`` the credit's charges clause gives. ``None``, an empty or a blank clause is the stated default (``SHAR``), never an ambiguity."""
    text = normalise_clause(clause)
    if not text:
        return ChargeMapping(DEFAULT_BEARER, ABSENT)
    if not _CHARGE_WORDS.search(text) or _CONDITIONAL.search(text):
        return ChargeMapping(None, UNMAPPABLE)                                   # no charges wording, or a condition this rule does not interpret: a person reads it
    outside = _OUTSIDE_COUNTRY.search(text)
    if outside is not None:                                                      # "charges outside the issuing bank's country are for the beneficiary": the standard shared clause
        tail = outside.group("tail")
        if _BENEFICIARY.search(tail) and not _APPLICANT.search(tail):
            return ChargeMapping(SHAR, SPLIT)
        return ChargeMapping(None, CONTRADICTORY)
    if _OWN_BANK.search(text):
        return ChargeMapping(SHAR, SPLIT)
    beneficiary, applicant = bool(_BENEFICIARY.search(text)), bool(_APPLICANT.search(text))
    if beneficiary and applicant:
        return ChargeMapping(None, CONTRADICTORY)
    if beneficiary:
        return ChargeMapping(CRED, BENEFICIARY_ACCOUNT)
    if applicant:
        return ChargeMapping(DEBT, APPLICANT_ACCOUNT)
    return ChargeMapping(None, UNMAPPABLE)
