"""gpt6sol-enh-platform-dev: two data feeds the agents were missing (diagnosis ``cs22-demo-gpt6sol-besteffort-diagnosis.md``).

* SC-5: the screening envelope sent the goods with an empty ``unit`` and ``currency`` because the extraction stores the quantity and the amounts as bare decimals (the printed text, with the
  unit and the code, is in ``original_text``). The TBML price band needs both, so it skipped the line. The unit and the currency are now read from the stored extraction; nothing is invented.
* RL-2: the release agent never saw the settlement instruction of the presentation (the draft's payee) because the approved case carried none. The workflow now sends the reviewed payee text.
"""

from __future__ import annotations

import pytest

from flow_world import D1, REF, FlowWorld
from tf_workflow.services import rules


def f(doc_type: str, field_id: str, value: str, original: str | None = None, status: str = "confirmed") -> dict:
    return {"declared_type": doc_type, "field_id": field_id, "value_text": value, "original_text": original, "review_status": status}


INVOICE = [f("commercial_invoice", "quantity", "15000", "15,000 kg"), f("commercial_invoice", "unit_price", "6.60", "USD 6.60 per kg"), f("commercial_invoice", "total_amount", "99000.00", "USD 99,000.00")]


# ------------------------------------------------------------------------------------------------ unit and currency of the goods
@pytest.mark.parametrize("original, unit", [("15,000 kg", "kg"), ("15000 KGM", "KGM"), ("1 000 pcs", "pcs"), ("٢٠٬٠٠٠ kg", "kg"), ("12.5 m2 net", "m2"), ("15,000", ""), ("kg", ""), (None, "")])
def test_the_unit_is_what_is_printed_after_the_quantity(original, unit):
    assert rules.goods_unit([f("commercial_invoice", "quantity", "15000", original)]) == unit


def test_an_edited_quantity_has_no_unit_from_the_stale_printed_text_but_one_in_the_value_itself():
    assert rules.goods_unit([f("commercial_invoice", "quantity", "14000", "15,000 kg", "edited")]) == ""
    assert rules.goods_unit([f("commercial_invoice", "quantity", "14000 kg", "15,000 kg", "edited")]) == ""      # the envelope builder reads a unit inside the value itself; this is only the fallback


def test_the_currency_comes_from_the_total_then_the_unit_price_then_the_currency_column():
    assert rules.goods_currency(INVOICE) == "USD"
    assert rules.goods_currency([f("commercial_invoice", "unit_price", "6.60", "EUR 6.60 per kg")]) == "EUR"
    assert rules.goods_currency([{**f("commercial_invoice", "total_amount", "99000.00", "99,000.00"), "currency": "AED"}]) == "AED"
    assert rules.goods_currency([f("commercial_invoice", "total_amount", "99000.00", None)]) == ""
    assert rules.goods_currency([f("commercial_invoice", "total_amount", "99000.00", "USD 99,000.00", "edited")]) == ""      # printed text is stale after an edit: unknown, never guessed


def test_only_empty_goods_values_are_filled_and_nothing_else_changes():
    entities = {"parties": [{"party_ref": "P-01"}], "goods": [{"goods_ref": "G-01", "quantity": "15000", "unit": "", "unit_price": "6.60", "currency": ""}]}
    out = rules.complete_goods_units(entities, INVOICE)
    assert out["goods"] == [{"goods_ref": "G-01", "quantity": "15000", "unit": "kg", "unit_price": "6.60", "currency": "USD"}] and out["parties"] == entities["parties"]
    kept = rules.complete_goods_units({"goods": [{"goods_ref": "G-01", "unit": "pcs", "currency": "EUR"}]}, INVOICE)
    assert kept["goods"] == [{"goods_ref": "G-01", "unit": "pcs", "currency": "EUR"}]
    assert rules.complete_goods_units({"goods": []}, INVOICE) == {"goods": []}


def test_a_stored_extraction_in_the_normalised_shape_reaches_the_screening_envelope_with_unit_and_currency():
    """SC-5 end to end through ``build_envelope``: ``value_text`` ``15000`` / ``6.60`` / ``99000.00``, printed text in ``original_text``."""
    w = FlowWorld()
    w.seed_case(invoice_total="99000.00")
    r = w.sql.raw
    r.execute("UPDATE v_extracted_field SET value_text = '15000', original_text = '15,000 kg' WHERE field_id = 'quantity'")
    r.execute("UPDATE v_extracted_field SET value_text = '6.60', original_text = 'USD 6.60 per kg' WHERE field_id = 'unit_price'")
    r.execute("UPDATE v_extracted_field SET original_text = 'USD 99,000.00' WHERE field_id = 'total_amount'")
    r.commit()
    out = w.ops.build_envelope({"presentation_ref": REF, "agent": "tf-screening", "step_id": "STEP-SCR-01"})
    goods = out["envelope"]["untrusted_entities"]["goods"]
    assert len(goods) == 1 and (goods[0]["quantity"], goods[0]["unit"], goods[0]["unit_price"], goods[0]["currency"]) == ("15000", "kg", "6.60", "USD")


def test_an_extraction_that_prints_no_unit_keeps_the_unit_empty():
    w = FlowWorld()
    w.seed_case(invoice_total="99000.00")
    w.sql.raw.execute("UPDATE v_extracted_field SET value_text = '15000', original_text = '15000' WHERE field_id = 'quantity'")
    w.sql.raw.commit()
    goods = w.ops.build_envelope({"presentation_ref": REF, "agent": "tf-screening", "step_id": "STEP-SCR-01"})["envelope"]["untrusted_entities"]["goods"]
    assert goods[0]["unit"] == ""


# ------------------------------------------------------------------------------------------------ the presented settlement instruction
PAYEE = "Pay to the order of Orion Offshore Bank Ltd, account SYN-ACC-XX-777701, BIC SYNOKYGEXXX"


def test_the_payee_text_is_the_reviewed_value_of_the_draft_one_line_per_draft():
    fields = [f("draft", "payee", PAYEE), f("draft", "payee", "Pay to the order of ourselves"), f("draft", "payee", PAYEE), f("draft", "drawer_name", "Al Noor Trading LLC"), f("commercial_invoice", "payee", "x")]
    assert rules.presentation_instructions(fields) == PAYEE    # the self-order line is not presented (see the self-order tests below)
    assert rules.presentation_instructions([f("draft", "payee", "  Pay   to  A \n\n B ")]) == "Pay to A B"
    assert rules.presentation_instructions([f("draft", "payee", "")]) == "" and rules.presentation_instructions([]) == ""
    assert len(rules.presentation_instructions([f("draft", "payee", "x" * 5000)])) == 4000


def _with_draft(w: FlowWorld, payee: str | None) -> None:
    if payee is not None:
        w.sql.raw.execute("INSERT INTO v_extracted_field VALUES (?, ?, 'draft', 'payee', 1, ?, ?, NULL, 0.97, 'confirmed', '2026-11-20 06:00:00.000000', 'accepted')", (REF, D1, payee, payee))
        w.sql.raw.commit()


RL2_PAYEE = "Pay to the order of Gulf Marine Supplies FZE, account SYN-ACC-XX-555501"


@pytest.mark.parametrize("text", ["Pay to the order of ourselves", "PAY TO THE ORDER OF OURSELVES.", "  pay   to the order of\nourselves ;", "To our order", "Pay to our order", "Payable to the order of the drawer",
                                  "Pay to the order of drawer", "Pay to ourselves", "to ourselves", "Pay to the drawer"])
def test_a_self_order_payee_text_is_not_presented(text):
    assert rules.is_self_order_payee(text)
    assert rules.presentation_instructions([f("draft", "payee", text)]) == ""


@pytest.mark.parametrize("text", [RL2_PAYEE, PAYEE, "Pay to the order of ourselves, then to Orion Offshore Bank Ltd", "Pay to the order of ourselves and Gulf Marine Supplies FZE", "SYN-ACC-XX-555501 SYNOKYGEXXX", "Pay to the order of the drawer's bank", ""])
def test_a_third_party_account_or_mixed_payee_text_is_still_presented(text):
    assert not rules.is_self_order_payee(text)
    assert rules.presentation_instructions([f("draft", "payee", text)]) == " ".join(text.split())


def test_a_self_order_line_is_dropped_next_to_a_third_party_line_and_an_empty_value_stays_empty():
    assert rules.presentation_instructions([f("draft", "payee", "Pay to the order of ourselves"), f("draft", "payee", RL2_PAYEE)]) == RL2_PAYEE
    assert rules.presentation_instructions([f("draft", "payee", "")]) == "" and rules.presentation_instructions([]) == ""


def test_the_approved_case_omits_a_self_order_payee_and_keeps_a_third_party_one():
    w = FlowWorld()
    w.seed_case()
    _with_draft(w, "Pay to the order of ourselves")
    assert w.ops.create_approved_case({"presentation_ref": REF})["status"] == "created"
    assert "instructions_presentation" not in w.bank.approved_calls[0]
    w2 = FlowWorld()
    w2.seed_case()
    _with_draft(w2, RL2_PAYEE)
    w2.ops.create_approved_case({"presentation_ref": REF})
    assert w2.bank.approved_calls[0]["instructions_presentation"] == RL2_PAYEE


def test_the_approved_case_carries_the_draft_payee_text():
    w = FlowWorld()
    w.seed_case()
    _with_draft(w, PAYEE)
    assert w.ops.create_approved_case({"presentation_ref": REF})["status"] == "created"
    body = w.bank.approved_calls[0]
    assert body["instructions_presentation"] == PAYEE
    assert set(body) == {"presentation_ref", "credit_ref", "amount", "currency", "settlement_ref", "instructions_presentation"}


def test_a_presentation_without_a_draft_payee_sends_no_instruction_text():
    w = FlowWorld()
    w.seed_case()
    assert w.ops.create_approved_case({"presentation_ref": REF})["status"] == "created"
    assert "instructions_presentation" not in w.bank.approved_calls[0]


def test_a_rejected_payee_field_is_not_sent_and_an_examiners_edit_is():
    w = FlowWorld()
    w.seed_case()
    _with_draft(w, PAYEE)
    w.sql.raw.execute("INSERT INTO v_extracted_field VALUES (?, ?, 'draft', 'payee', 1, 'Pay to the order of Gulf Marine Supplies FZE', ?, NULL, 0.97, 'edited', '2026-11-20 07:00:00.000000', 'accepted')", (REF, D1, PAYEE))
    w.sql.raw.commit()
    w.ops.create_approved_case({"presentation_ref": REF})
    assert w.bank.approved_calls[0]["instructions_presentation"] == "Pay to the order of Gulf Marine Supplies FZE"
    w2 = FlowWorld()
    w2.seed_case()
    _with_draft(w2, PAYEE)
    w2.sql.raw.execute("INSERT INTO v_extracted_field VALUES (?, ?, 'draft', 'payee', 1, '', ?, NULL, 0.97, 'rejected', '2026-11-20 07:00:00.000000', 'accepted')", (REF, D1, PAYEE))
    w2.sql.raw.commit()
    w2.ops.create_approved_case({"presentation_ref": REF})
    assert "instructions_presentation" not in w2.bank.approved_calls[0]
