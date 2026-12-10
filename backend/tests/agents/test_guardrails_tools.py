"""اختبارات ضوابط الوكيل 04: PII المصرية + الحساب الحتمي الآمن."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from agents.pii import (  # noqa: E402
    find_pii,
    is_valid_national_id,
    redact,
    redact_for_llm,
    summarize_hits,
)
from agents.tools.calc import CalcError, amortization, calculate, vat, with_vat  # noqa: E402


# -------------------------------- PII ----------------------------------
def _nid_with_valid_check(first13: str) -> str:
    weights = [2, 7, 6, 5, 4, 3, 2, 7, 6, 5, 4, 3, 2]
    total = sum(int(d) * w for d, w in zip(first13, weights))
    check = (11 - (total % 11)) % 11
    return first13 + str(check if check < 10 else 0)


VALID = _nid_with_valid_check("2900101123456")


def test_valid_national_id_is_detected_and_masked():
    assert is_valid_national_id(VALID)
    text = f"الموظف صاحب الرقم القومي {VALID} قدّم الطلب."
    out, hits = redact(text)
    assert "national_id" in summarize_hits(hits)
    assert VALID not in out
    assert out.startswith("الموظف صاحب الرقم القومي 29********")


def test_invalid_dates_and_governorates_are_not_flagged():
    assert not is_valid_national_id("29913011234567")   # شهر 13
    assert not is_valid_national_id("29002301234567")   # 30 فبراير
    assert not is_valid_national_id("29001091234567")   # محافظة 09 غير موجودة


def test_money_amounts_and_article_numbers_survive_redaction():
    text = "المادة 12: مبلغ 12,500 جنيه والمادة 350 من القانون."
    out, hits = redact(text)
    assert hits == []
    assert out == text


def test_mobile_and_iban_and_email_are_masked():
    text = "اتصل على 01012345678 أو +201112223334، الإيميل ahmed.ali@bank.com.eg، IBAN EG380019000500000000263180002"
    out, hits = redact(text)
    kinds = summarize_hits(hits)
    assert kinds["mobile"] == 2 and kinds["email"] == 1 and kinds["iban"] == 1
    assert "01012345678" not in out and "ahmed.ali@" not in out


def test_luhn_valid_card_is_masked_but_random_number_is_not():
    out1, h1 = redact("بطاقة 4111111111111111")
    out2, h2 = redact("كود الصنف 1234567890123456")
    assert any(h.kind == "card" for h in h1)
    assert not any(h.kind == "card" for h in h2)


def test_redact_for_llm_returns_clean_text_only():
    clean = redact_for_llm(f"رقمي {VALID} وهاتفي 01012345678")
    assert VALID not in clean and "01012345678" not in clean


def test_multiple_hits_are_replaced_right_to_left_without_shift():
    text = f"{VALID} و 01012345678 ونهاية"
    out, hits = redact(text)
    assert len(hits) == 2
    assert out.endswith("ونهاية")


# ------------------------------- الحساب --------------------------------
def test_basic_arithmetic_is_decimal_exact():
    assert calculate("(350000*0.14)+1250", 2).value == "50250.00"
    assert calculate("0.1+0.2", 2).value == "0.30"          # لا 0.30000000000004
    assert calculate("100/3", 4).value == "33.3333"
    assert calculate("2**10 - 1", 0).value == "1023"


def test_rounding_is_half_up_financial():
    assert calculate("2.5", 0).value == "3"
    assert calculate("round(2.345, 2)", 2).value == "2.35"


@pytest.mark.parametrize(
    "expr",
    [
        "__import__('os').system('id')",
        "open('/etc/passwd')",
        "(1).__class__",
        "eval('1+1')",
        "lambda x: x",
        "[1,2,3]",
        "{'a':1}",
        "x + 1",
        "9**9**9",
        "1/0",
        "'a'*5",
        "round(1,2,3)",
    ],
)
def test_dangerous_or_unsupported_expressions_are_rejected(expr):
    with pytest.raises(CalcError):
        calculate(expr)


def test_long_expression_is_rejected():
    with pytest.raises(CalcError):
        calculate("+".join(["1"] * 700))


def test_vat_helpers():
    assert vat("100000").value == "14000.00"
    assert with_vat("100000").value == "114000.00"


def test_amortization_matches_known_value():
    # 1,000,000 ج.م على 12% سنوياً لمدة 60 شهراً → قسط ≈ 22,244.45
    res = amortization(1_000_000, "0.12", 60)
    assert res["installment"] == "22244.45"
    assert res["interest"].startswith("334667")
