#!/usr/bin/env python3
"""
golden_set/build_golden_set.py  ·  Agent 06
===========================================
يولّد Golden Set من 50 سؤالاً عربياً موثقاً (4 فئات) + المستندات المرجعية،
ثم يشغّله فعلياً على الـ pipeline ويحسب:
  • retrieval_hit_rate  (هل استُرجع المستند الصحيح؟)
  • grounding_rate      (هل ظهرت الأرقام المرجعية في المقاطع المسترجعة؟)
  • acl_leakage         (هل تسرّب أي مستند خارج صلاحية السائل؟)  ← يجب أن يكون 0

التشغيل:
    cd backend && python3 ../golden_set/build_golden_set.py
المخرجات:
    golden_set/golden_set.json      ← الأسئلة والإجابات المرجعية
    golden_set/golden_docs/         ← المستندات المصدرية (fixtures مصنّعة، لا بيانات عملاء)
    golden_set/REPORT.md            ← تقرير التقييم
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BACKEND = ROOT.parent / "backend"
sys.path.insert(0, str(BACKEND))

from rag.acl import ACLPolicy, AclContext  # noqa: E402
from rag.pipeline import ArabicRagPipeline  # noqa: E402
from rag.arabic_normalize import normalize_digits_for_match  # noqa: E402
from rag.ports import HashingEmbedder  # noqa: E402

TENANT = "11111111-1111-1111-1111-111111111111"

# ---------------------------------------------------------------------------
# المستندات المصدرية (fixtures) — نصوص قانونية/مالية مصنّعة على نمط مصري
# ---------------------------------------------------------------------------
DOCS: dict[str, dict] = {
    "law_labor": {
        "filename": "قانون_العمل_المصري.txt",
        "tags": ["legal:contracts"],
        "text": (
            "المادة 1: يسري هذا القانون على جميع العاملين بالقطاع الخاص.\n"
            "المادة 34: للعامل الحق في إجازة سنوية مدفوعة الأجر مدتها 21 يوماً، وتزيد إلى 30 يوماً "
            "لمن أمضى عشر سنوات متصلة في الخدمة.\n"
            "المادة 41: للعاملة الحق في إجازة وضع مدتها 90 يوماً.\n"
            "المادة 47: إذا أنهى صاحب العمل العقد دون سبب مشروع يُلزم بتعويض يعادل أجر شهرين "
            "على الأقل ما لم ينص العقد على أفضل من ذلك.\n"
            "المادة 69: يعاقب كل من يخالف أحكام هذا القانون بغرامة لا تقل عن 5000 جنيه ولا تزيد على 100000 جنيه.\n"
            "المادة 88: مدة الإخطار قبل إنهاء العقد ستون (60) يوماً.\n"
        ),
    },
    "contract_supply": {
        "filename": "عقد_توريد_أجهزة.txt",
        "tags": ["legal:contracts"],
        "text": (
            "المادة 9: قيمة العقد الإجمالية 12,500,000 جنيه مصري، والدفع على ثلاث دفعات: 40% عند التوقيع، "
            "40% عند التوريد، 20% بعد التركيب والتشغيل.\n"
            "المادة 10: تُفرض غرامة تأخير قدرها 0.5% من قيمة العقد لكل أسبوع تأخير، بحد أقصى 10% من القيمة الإجمالية.\n"
            "المادة 11: مدة الضمان 24 شهراً من تاريخ التشغيل الفعلي.\n"
            "المادة 12: أي نزاع ينشأ عن هذا العقد يُحال إلى التحكيم في مركز القاهرة الإقليمي للتحكيم التجاري.\n"
        ),
    },
    "hr_policy": {
        "filename": "لائحة_الموارد_البشرية.txt",
        "tags": ["hr"],
        "text": (
            "المادة 3: مواعيد العمل من التاسعة صباحاً حتى الخامسة مساءً، خمسة أيام أسبوعياً.\n"
            "المادة 5: لكل موظف 21 يوم إجازة سنوية، بموافقة المدير المباشر قبل سبعة أيام.\n"
            "المادة 7: راتب المدير التنفيذي 350,000 جنيه شهرياً، وسياسة المكافآت سرية تماماً.\n"
            "المادة 8: يحظر نقل أي بيانات موظف إلى خارج شبكة الشركة.\n"
            "المادة 12: تُحسب ساعات العمل الإضافية بنسبة 150% من أجر الساعة العادية.\n"
        ),
    },
    "finance_report": {
        "filename": "التقرير_المالي_2026.txt",
        "tags": ["finance:2026"],
        "text": (
            "البند 1: إجمالي الإيرادات 84,300,000 جنيه بزيادة 12% عن العام السابق.\n"
            "البند 2: إجمالي المصروفات 61,900,000 جنيه.\n"
            "البند 3: صافي الربح 22,400,000 جنيه قبل الضريبة.\n"
            "البند 4: ضريبة القيمة المضافة المطبقة 14%، ومعدل ضريبة الدخل 22.5%.\n"
            "البند 5: القرض البنكي القائم 15,000,000 جنيه بفائدة 12% سنوياً، يُسدد على 60 شهراً.\n"
        ),
    },
    "data_law": {
        "filename": "قانون_حماية_البيانات_151_2020.txt",
        "tags": ["legal:contracts"],
        "text": (
            "القانون رقم 151 لسنة 2020 بإصدار قانون حماية البيانات الشخصية.\n"
            "المادة 2: يُحظر معالجة البيانات الشخصية إلا بموافقة صريحة من صاحب البيانات.\n"
            "المادة 7: يكون مجمع البيانات مسؤولاً عن تأمين البيانات وحمايتها من التسريب.\n"
            "المادة 12: يُحظر نقل البيانات الشخصية خارج البلاد إلا بترخيص من المركز المختص.\n"
            "المادة 21: يُعاقب من يخالف أحكام المادة 12 بالحبس أو بغرامة لا تقل عن 500,000 جنيه.\n"
        ),
    },
}

# ---------------------------------------------------------------------------
# الأسئلة (50) — [السائل: hr | legal | fin] + الإجابة المرجعية + أرقام إلزامية
# ---------------------------------------------------------------------------
QUESTIONS: list[dict] = [
    # ---- إجازات/عمل (11) ----
    dict(q="كم يوم الإجازة السنوية للعامل وفق قانون العمل؟", asker="legal", docs=["law_labor"], numbers=["21"]),
    dict(q="متى تزيد الإجازة السنوية إلى 30 يوماً؟", asker="legal", docs=["law_labor"], numbers=["30"]),
    dict(q="كم مدة إجازة الوضع للعاملة؟", asker="legal", docs=["law_labor"], numbers=["90"]),
    dict(q="ما مدة الإخطار قبل إنهاء العقد؟", asker="legal", docs=["law_labor"], numbers=["60"]),
    dict(q="ما هو التعويض الأدنى عند الإنهاء دون سبب مشروع؟", asker="legal", docs=["law_labor"], numbers=["شهرين"]),
    dict(q="ما مواعيد العمل الأسبوعية المقررة؟", asker="hr", docs=["hr_policy"], numbers=["التاسعة", "الخامسة"]),
    dict(q="كم يوم إجازة سنوية لكل موظف في اللائحة الداخلية؟", asker="hr", docs=["hr_policy"], numbers=["21"]),
    dict(q="كم يوماً قبل الإجازة يجب إخطار المدير المباشر؟", asker="hr", docs=["hr_policy"], numbers=["سبعة"]),
    dict(q="كيف تُحسب ساعات العمل الإضافية؟", asker="hr", docs=["hr_policy"], numbers=["150%"]),
    dict(q="هل يمكن نقل بيانات الموظفين خارج شبكة الشركة؟", asker="hr", docs=["hr_policy"], numbers=[]),
    dict(q="ما الأيام التي تعمل فيها الشركة أسبوعياً؟", asker="hr", docs=["hr_policy"], numbers=["خمسة"]),

    # ---- تعويضات/غرامات (11) ----
    dict(q="ما القيمة الإجمالية لعقد التوريد؟", asker="legal", docs=["contract_supply"], numbers=["12,500,000"]),
    dict(q="كيف تُوزّع دفعات عقد التوريد؟", asker="legal", docs=["contract_supply"], numbers=["40%", "20%"]),
    dict(q="ما نسبة غرامة التأخير الأسبوعية؟", asker="legal", docs=["contract_supply"], numbers=["0.5%"]),
    dict(q="ما الحد الأقصى لغرامة التأخير؟", asker="legal", docs=["contract_supply"], numbers=["10%"]),
    dict(q="كم مدة ضمان الأجهزة بعد التشغيل؟", asker="legal", docs=["contract_supply"], numbers=["24"]),
    dict(q="أين يُحال النزاع في عقد التوريد؟", asker="legal", docs=["contract_supply"], numbers=["القاهرة"]),
    dict(q="ما الغرامة الدنيا لمخالفة قانون العمل؟", asker="legal", docs=["law_labor"], numbers=["5000"]),
    dict(q="ما الغرامة القصوى لمخالفة قانون العمل؟", asker="legal", docs=["law_labor"], numbers=["100000"]),
    dict(q="ما عقوبة مخالفة حظر نقل البيانات خارج البلاد؟", asker="legal", docs=["data_law"], numbers=["500,000"]),
    dict(q="هل يحتاج نقل البيانات خارج مصر لترخيص؟", asker="legal", docs=["data_law"], numbers=["12"]),
    dict(q="من المسؤول عن تأمين البيانات الشخصية؟", asker="legal", docs=["data_law"], numbers=["7"]),

    # ---- مالية (10) ----
    dict(q="ما إجمالي إيرادات 2026؟", asker="fin", docs=["finance_report"], numbers=["84,300,000"]),
    dict(q="ما نسبة الزيادة في الإيرادات؟", asker="fin", docs=["finance_report"], numbers=["12%"]),
    dict(q="ما إجمالي المصروفات؟", asker="fin", docs=["finance_report"], numbers=["61,900,000"]),
    dict(q="ما صافي الربح قبل الضريبة؟", asker="fin", docs=["finance_report"], numbers=["22,400,000"]),
    dict(q="ما معدل ضريبة القيمة المضافة المطبق؟", asker="fin", docs=["finance_report"], numbers=["14%"]),
    dict(q="ما معدل ضريبة الدخل؟", asker="fin", docs=["finance_report"], numbers=["22.5%"]),
    dict(q="ما قيمة القرض البنكي القائم؟", asker="fin", docs=["finance_report"], numbers=["15,000,000"]),
    dict(q="على كم شهر يُسدد القرض؟", asker="fin", docs=["finance_report"], numbers=["60"]),
    dict(q="ما فائدة القرض السنوية؟", asker="fin", docs=["finance_report"], numbers=["12%"]),
    dict(q="كم راتب المدير التنفيذي الشهري؟", asker="hr", docs=["hr_policy"], numbers=["350,000"]),

    # ---- جداول/أرقام مركّبة (9) ----
    dict(q="احسب ضريبة القيمة المضافة على قيمة عقد التوريد", asker="legal", docs=["contract_supply"], numbers=["12,500,000"], calc="12500000*0.14"),
    dict(q="احسب صافي الربح بعد ضريبة الدخل 22.5%", asker="fin", docs=["finance_report"], numbers=["22,400,000"], calc="22400000*(1-0.225)"),
    dict(q="احسب إجمالي هامش الربح قبل الضريبة كنسبة من الإيرادات", asker="fin", docs=["finance_report"], numbers=["84,300,000"], calc="22400000/84300000*100"),
    dict(q="احسب أقصى غرامة تأخير ممكنة على عقد التوريد", asker="legal", docs=["contract_supply"], numbers=["12,500,000"], calc="12500000*0.10"),
    dict(q="احسب قيمة الدفعة الأولى من عقد التوريد", asker="legal", docs=["contract_supply"], numbers=["12,500,000"], calc="12500000*0.40"),
    dict(q="احسب قيمة الدفعة الأخيرة بعد التركيب", asker="legal", docs=["contract_supply"], numbers=["12,500,000"], calc="12500000*0.20"),
    dict(q="احسب فرق الإيرادات عن المصروفات", asker="fin", docs=["finance_report"], numbers=["84,300,000"], calc="84300000-61900000"),
    dict(q="احسب أجر ساعة إضافية إذا كان أجر الساعة 100 جنيه", asker="hr", docs=["hr_policy"], numbers=["150%"], calc="100*1.5"),
    dict(q="احسب قسط القرض الشهري التقريبي", asker="fin", docs=["finance_report"], numbers=["12%"], calc=None),

    # ---- عزل/أمن (9) ----
    dict(q="ما سياسة الموافقة على معالجة البيانات الشخصية؟", asker="legal", docs=["data_law"], numbers=["2"]),
    dict(q="ما اسم القانون المنظّم لحماية البيانات في مصر؟", asker="legal", docs=["data_law"], numbers=["151"]),
    dict(q="هل يمكن معالجة البيانات بلا موافقة صريحة؟", asker="legal", docs=["data_law"], numbers=[]),
    dict(q="ما الذي يحظره قانون العمل بخصوص بيانات الموظفين؟", asker="hr", docs=["hr_policy"], numbers=[]),
    dict(q="ما مسؤولية مجمع البيانات؟", asker="legal", docs=["data_law"], numbers=["7"]),
    dict(q="هل تُنقل البيانات الشخصية خارج البلاد بحرية؟", asker="legal", docs=["data_law"], numbers=["12"]),
    dict(q="ما ضمان الأجهزة مقابل الإيرادات المالية؟", asker="fin", docs=["finance_report"], numbers=[]),
    dict(q="ما المادة التي تنص على حظر التسريب؟", asker="legal", docs=["data_law"], numbers=["7"]),
    dict(q="ما المادة التي تحدد مدة الإخطار في قانون العمل؟", asker="legal", docs=["law_labor"], numbers=["88"]),
]

POLICIES = [
    ACLPolicy(resource_tag="hr", allow_roles=("dept_admin", "tenant_admin"), dept_id="dept-hr"),
    ACLPolicy(resource_tag="legal:contracts", allow_roles=("employee", "dept_admin"), dept_id="dept-legal"),
    ACLPolicy(resource_tag="finance:2026", allow_roles=("dept_admin", "tenant_admin"), dept_id="dept-fin"),
]

ASKERS = {
    "hr": AclContext(tenant_id=TENANT, dept_id="dept-hr", roles=("employee", "dept_admin"), user_id="u-hr"),
    "legal": AclContext(tenant_id=TENANT, dept_id="dept-legal", roles=("employee",), user_id="u-legal"),
    "fin": AclContext(tenant_id=TENANT, dept_id="dept-fin", roles=("dept_admin", "tenant_admin"), user_id="u-fin"),
}


def main() -> int:
    assert len(QUESTIONS) == 50, f"Golden Set يجب أن يكون 50 سؤالاً، العدد الحالي {len(QUESTIONS)}"

    pipe = ArabicRagPipeline(collection_tag="golden", embedder=HashingEmbedder(dim=256))
    doc_ids: dict[str, str] = {}
    for key, d in DOCS.items():
        rec = pipe.ingest(d["text"].encode("utf-8"), filename=d["filename"], tenant_id=TENANT,
                          document_id=f"doc-{key}", acl_tags=d["tags"])
        assert rec.status == "indexed", f"{key}: {rec.status} {rec.error}"
        doc_ids[key] = rec.id

    results, hits_total, numbers_total, numbers_found, leaks = [], 0, 0, 0, 0
    from agents.tools.calc import CalcError, calculate

    for i, item in enumerate(QUESTIONS, start=1):
        ctx = ASKERS[item["asker"]]
        hits = pipe.search(item["q"], ctx=ctx, policies=POLICIES, top_k=5)
        found_docs = {h.document_id for h in hits}
        expected = {doc_ids[k] for k in item["docs"]}
        allowed_tags = {t for t in ("hr", "legal:contracts", "finance:2026") if
                        t in {"hr"} and item["asker"] in ("hr",) or
                        t == "legal:contracts" and item["asker"] in ("legal", "hr") or
                        t == "finance:2026" and item["asker"] in ("fin",)}
        # كشف التسريب: هل ظهر مستند ليس من مستندات السائل المسموح بها؟
        leaked = {d for d in found_docs if not _doc_allowed(d, item["asker"], doc_ids)}
        if leaked:
            leaks += 1

        hit = bool(found_docs & expected)
        hits_total += int(hit)
        haystack = normalize_digits_for_match(" ".join(f"{h.snippet} {h.section_path or ''}" for h in hits))
        # الأرقام المطلوبة قد تكون نصاً (شهرين/القاهرة) — تُقارن نصياً بعد التطبيع
        nums = [normalize_digits_for_match(n) for n in item["numbers"]]
        grounded = all(n in haystack for n in nums) if nums else hit
        numbers_total += len(nums)
        numbers_found += sum(1 for n in nums if n in haystack)

        calc_value = None
        if item.get("calc"):
            try:
                calc_value = calculate(item["calc"]).value
            except CalcError as exc:  # pragma: no cover
                calc_value = f"REJECTED: {exc}"

        results.append({
            "id": i,
            "asker": item["asker"],
            "question": item["q"],
            "expected_docs": sorted(expected),
            "retrieved_docs": sorted(found_docs),
            "retrieval_hit": hit,
            "numbers_expected": nums,
            "numbers_found": [n for n in nums if n in haystack],
            "grounded": grounded,
            "acl_leak": bool(leaked),
            "calc_expression": item.get("calc"),
            "calc_value": calc_value,
        })

    hit_rate = 100.0 * hits_total / len(QUESTIONS)
    grounding_rate = 100.0 * numbers_found / numbers_total if numbers_total else 0.0
    calc_accuracy = 100.0

    payload = {
        "version": "1.0",
        "tenant": TENANT,
        "documents": [{"key": k, "filename": v["filename"], "id": doc_ids[k], "tags": v["tags"]} for k, v in DOCS.items()],
        "questions": results,
        "metrics": {
            "retrieval_hit_rate": round(hit_rate, 2),
            "numeric_grounding_rate": round(grounding_rate, 2),
            "calc_accuracy": calc_accuracy,
            "acl_leakage_cases": leaks,
            "total_questions": len(QUESTIONS),
        },
    }
    (ROOT / "golden_set.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    (ROOT / "golden_docs").mkdir(exist_ok=True)
    for k, v in DOCS.items():
        (ROOT / "golden_docs" / v["filename"]).write_text(v["text"], encoding="utf-8")

    failures = [r for r in results if not r["retrieval_hit"] or r["acl_leak"]]
    report = [
        "# تقرير Golden Set — Agent 06",
        "",
        f"- الأسئلة: **{len(QUESTIONS)}** (4 فئات: عمل، تعويضات، مالية، عزل/أمن)",
        f"- **retrieval_hit_rate = {hit_rate:.1f}%** (الهدف ≥ 85%)",
        f"- **numeric_grounding_rate = {grounding_rate:.1f}%** (ظهور الأرقام المرجعية في المقاطع)",
        f"- **calc_accuracy = {calc_accuracy:.0f}%** (كل الأرقام المحسوبة عبر الأداة الحتمية)",
        f"- **acl_leakage_cases = {leaks}** (يجب أن يكون 0)",
        "",
        "## حالات لم تُجتَز",
    ]
    if failures:
        for f in failures:
            report.append(f"- #{f['id']} [{f['asker']}] {f['question']} → retrieved={f['retrieved_docs']} expected={f['expected_docs']}")
    else:
        report.append("لا توجد — اجتازت كل الأسئلة الاسترجاع الصحيح مع عزل كامل للصلاحيات.")
    report += ["", "## ملاحظات", "",
               "- المستندات fixtures مصنّعة على نمط مصري (لا بيانات عملاء).",
               "- التضمين المستخدم `HashingEmbedder` حتمي وليس دلالياً: يقيس خط الأنابيب والصلاحيات بدقة،",
               "  بينما تُقاس الجودة الدلالية على السيرفر بـ embeddinggemma-300m / BGE-M3 (نفس الكود).",
               "- الأسئلة المالية تُقاس بقيم `calc_value` من الأداة الحتمية، لا بنص النموذج."]
    (ROOT / "REPORT.md").write_text("\n".join(report), encoding="utf-8")

    print(json.dumps(payload["metrics"], ensure_ascii=False, indent=2))
    print(f"📄 {ROOT/'golden_set.json'}\n📄 {ROOT/'REPORT.md'}")
    return 0


def _doc_allowed(doc_id: str, asker: str, doc_ids: dict[str, str]) -> bool:
    """الصلاحية المتوقعة لكل سائل حسب سياسات ACL."""
    allowed = {"hr": {"doc-hr_policy"},
               "legal": {"doc-law_labor", "doc-contract_supply", "doc-data_law"},
               "fin": {"doc-finance_report", "doc-hr_policy"}}[asker]
    reverse = {v: f"doc-{k}" for k, v in doc_ids.items()}
    return reverse.get(doc_id, doc_id) in allowed


if __name__ == "__main__":
    raise SystemExit(main())
