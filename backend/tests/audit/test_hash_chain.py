"""اختبارات سلسلة التجزئة — Agent 06. تثبت أن أي تلاعب بسجل قديم يُكتشف فوراً."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from audit.hash_chain import (  # noqa: E402
    GENESIS_HASH,
    HashChainedLedger,
    canonical_json,
    payload_digest,
    verify_rows,
)


def _seeded_ledger() -> HashChainedLedger:
    led = HashChainedLedger()
    led.append(action="provider.create", tenant_id="t1", user_id="u1",
               provider_id="p1", sovereignty_tier="air_gapped",
               payload_digest=payload_digest({"slug": "onprem-vllm"}))
    led.append(action="route.denied", tenant_id="t1", user_id="u1",
               provider_id="p-cloud", sovereignty_tier="air_gapped",
               payload_digest=payload_digest({"reason": "NO_ELIGIBLE_PROVIDER"}))
    led.append(action="chat.completion", tenant_id="t1", user_id="u1",
               provider_id="p1", model_name="Qwen3-27B-FP8",
               sovereignty_tier="air_gapped", cost_egp=0.42,
               doc_ids=("d1", "d2"), payload_digest=payload_digest({"tokens": 812}))
    return led


def test_chain_links_to_genesis_and_is_valid():
    led = _seeded_ledger()
    rows = led.to_rows()
    assert rows[0]["prev_hash"] == GENESIS_HASH
    assert rows[1]["prev_hash"] == rows[0]["entry_hash"]
    valid, checked, broken = led.verify()
    assert (valid, checked, broken) == (True, 3, None)


def test_tampering_with_a_middle_record_is_detected():
    led = _seeded_ledger()
    rows = led.to_rows()
    rows[1]["cost_egp"] = 999_999.0          # محاولة تلاعب
    valid, checked, broken = verify_rows(rows)
    assert valid is False
    assert broken == 2                        # السجل الثاني هو أول حلقة مكسورة


def test_deleting_a_record_breaks_the_chain():
    led = _seeded_ledger()
    rows = led.to_rows()
    del rows[1]
    valid, _, broken = verify_rows(rows)
    assert valid is False and broken == 3


def test_canonical_json_is_key_order_independent():
    a = {"b": 1, "a": [1, 2], "c": {"z": True, "y": None}}
    b = {"c": {"y": None, "z": True}, "a": [1, 2], "b": 1}
    assert canonical_json(a) == canonical_json(b)


def test_payload_digest_hides_content_but_is_stable():
    d1 = payload_digest({"national_id": "29001011234567"})
    d2 = payload_digest({"national_id": "29001011234567"})
    assert d1 == d2 and len(d1) == 64
    assert "2900101" not in d1


def test_append_is_monotonic_and_head_hash_tracks_last_entry():
    led = _seeded_ledger()
    last = led.append(action="export.excel", tenant_id="t1", cost_egp=0)
    assert last.seq == 4
    assert led.head_hash == last.entry_hash
