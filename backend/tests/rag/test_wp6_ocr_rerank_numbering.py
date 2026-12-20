"""WP-6 offline + local-mock HTTP verification suite (AC-P3-01..07)."""
from __future__ import annotations

import io
import json
import subprocess
import sys
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from gateway.engine import CostModel, ProviderModel, Route, SovereignModelGateway
from gateway.policy import PolicyViolation, Tier
from pg_state import _parse_any
from rag.acl import ACLPolicy, AclContext
from rag.chunker import chunk_document
from rag.ocr import CompositeOCRBackend, GatewayVisionOCRBackend, LocalHttpOCRBackend
from rag.pipeline import ArabicRagPipeline
from rag.ports import HashingEmbedder
from rag.reranker import CompositeReranker, GatewayReranker, LocalHttpReranker


def _make_scanned_arabic_pdf(label: str = "AR-SCAN-2026") -> bytes:
    """يولّد PDF مصوّراً حقيقياً (صورة فقط عبر Pillow + ReportLab) بلا أي طبقة نصية."""
    from PIL import Image, ImageDraw
    from pypdf import PdfReader
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas

    img = Image.new("RGB", (800, 320), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.rectangle([20, 20, 780, 300], outline=(30, 30, 30), width=4)
    draw.text((60, 120), f"SCANNED DOC {label}", fill=(10, 10, 10))
    img_buf = io.BytesIO()
    img.save(img_buf, format="PNG")
    img_buf.seek(0)

    pdf_buf = io.BytesIO()
    c = canvas.Canvas(pdf_buf, pagesize=(595, 842))
    c.drawImage(ImageReader(img_buf), 40, 480, width=515, height=206)
    c.showPage()
    c.save()
    pdf_bytes = pdf_buf.getvalue()

    # تأكيد أن الملف لا يحتوي أي طبقة نصية فعلياً
    reader = PdfReader(io.BytesIO(pdf_bytes))
    assert len(reader.pages) == 1
    assert (reader.pages[0].extract_text() or "").strip() == ""
    assert len(reader.pages[0].images) >= 1
    return pdf_bytes


class _MockService:
    """خادم HTTP محلي على 127.0.0.1 يحاكي OCR المحلي وvision_ocr وrerank."""

    def __init__(self) -> None:
        self.ocr_text = (
            "المادة 12: تبلغ قيمة غرامة التأخير 48,500 جنيه مصري عن كل شهر تأخير "
            "في عقد توريد الأجهزة الحكومية لعام 2026."
        )
        self.ocr_confidence = 0.94
        self.ocr_calls = 0
        self.vision_calls = 0
        self.rerank_calls = 0
        self.vision_status = 200
        self.rerank_scorer = None
        svc = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, _fmt, *_args):
                return

            def _send(self, code: int, payload: dict) -> None:
                raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
                if self.path.endswith("/ocr"):
                    svc.ocr_calls += 1
                    assert body.get("image_base64")
                    self._send(200, {
                        "text": svc.ocr_text,
                        "confidence": svc.ocr_confidence,
                        "engine": "mock-paddleocr-ar",
                    })
                elif self.path.endswith("/chat/completions"):
                    svc.vision_calls += 1
                    if svc.vision_status != 200:
                        self._send(svc.vision_status, {"error": "vision_error"})
                        return
                    self._send(200, {
                        "model": body.get("model", "vision-ocr-ar"),
                        "choices": [{
                            "message": {
                                "content": json.dumps({
                                    "text": svc.ocr_text,
                                    "confidence": svc.ocr_confidence,
                                }, ensure_ascii=False)
                            }
                        }],
                        "usage": {"prompt_tokens": 120, "completion_tokens": 60},
                    })
                elif self.path.endswith("/rerank"):
                    svc.rerank_calls += 1
                    query = str(body.get("query") or "")
                    docs = list(body.get("documents") or body.get("texts") or [])
                    if svc.rerank_scorer is not None:
                        scores = svc.rerank_scorer(query, docs)
                    else:
                        scores = [1.0 if "48,500" in d else 0.1 for d in docs]
                    self._send(200, {
                        "model": body.get("model", "BAAI/bge-reranker-v2-m3"),
                        "results": [{"index": i, "relevance_score": float(s)} for i, s in enumerate(scores)],
                        "usage": {"total_tokens": 42},
                    })
                else:
                    self._send(404, {"error": "not found"})

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base_url = f"http://127.0.0.1:{self._server.server_port}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


@pytest.fixture()
def mock_svc():
    svc = _MockService()
    try:
        yield svc
    finally:
        svc.close()


def _make_gateway(mock_url: str, *, egress_mode: str = "egypt_sovereign",
                  provider_tier: Tier = Tier.EGYPT_SOVEREIGN,
                  audits: list[dict] | None = None):
    kek = uuid.uuid4().bytes + uuid.uuid4().bytes
    sink = audits.append if audits is not None else (lambda _rec: None)
    gw = SovereignModelGateway(
        kek,
        audit_sink=sink,
        allow_private_hosts=True,
        egress_mode=egress_mode,
        cost_model=CostModel(),
        resolver=lambda *_a, **_k: [(2, 1, 6, "", ("127.0.0.1", 0))],
    )
    tenant = str(uuid.uuid4())
    gw.tenant_max_tiers[tenant] = Tier.parse(egress_mode) if egress_mode != "restricted" else Tier.EGYPT_SOVEREIGN
    prov = gw.register_provider(
        slug="mock-local-gw",
        display_name="Mock Gateway Provider",
        base_url=f"{mock_url}/v1",
        api_key="sk-mock-local-only-0000",
        tier=provider_tier,
        tenant_id=tenant,
        auto_discover=False,
    )
    prov.models = [
        ProviderModel(model_name="vision-ocr-ar", supports_vision=True),
        ProviderModel(model_name="BAAI/bge-reranker-v2-m3"),
    ]
    prov.status = "active"
    gw.set_routes([
        Route("vision_ocr", 0, prov.id, "vision-ocr-ar", provider_tier,
              cost_in_per_1k=0.005, cost_out_per_1k=0.010, tenant_id=tenant),
        Route("rerank", 0, prov.id, "BAAI/bge-reranker-v2-m3", provider_tier,
              cost_in_per_1k=0.001, cost_out_per_1k=0.0, tenant_id=tenant),
    ])
    return gw, tenant, prov


# ===========================================================================
# AC-P3-01 & AC-P3-03: PDF عربي مصوّر + OCR محلي + تحذير جودة + استرجاع ذهبي
# ===========================================================================
def test_scanned_arabic_pdf_quarantined_without_ocr_and_indexed_with_local_ocr(mock_svc):
    pdf_bytes = _make_scanned_arabic_pdf("FIN-2026")
    policies = [ACLPolicy(resource_tag="finance:2026", allow_roles=("dept_admin",), dept_id="dept-finance")]
    ctx = AclContext(tenant_id="t-1", dept_id="dept-finance", roles=("dept_admin",))

    # 1) بدون OCR → quarantined (Fail-Closed)
    pipe_no_ocr = ArabicRagPipeline(collection_tag="finance:2026", embedder=HashingEmbedder(dim=128))
    rec_q = pipe_no_ocr.ingest(pdf_bytes, filename="ممسوح.pdf", tenant_id="t-1", acl_tags=["finance:2026"])
    assert rec_q.status == "quarantined"
    assert rec_q.ocr_used is False

    # 2) مع OCR محلي عالي الثقة (0.94) → indexed + ocr_used=True + قابل للاسترجاع بسؤال ذهبي
    mock_svc.ocr_confidence = 0.94
    ocr_backend = LocalHttpOCRBackend(mock_svc.base_url, engine="paddle", min_confidence=0.75)
    pipe_ocr = ArabicRagPipeline(collection_tag="finance:2026", embedder=HashingEmbedder(dim=128), ocr=ocr_backend)
    rec = pipe_ocr.ingest(pdf_bytes, filename="ممسوح.pdf", tenant_id="t-1", acl_tags=["finance:2026"])
    assert rec.status == "indexed"
    assert rec.ocr_used is True
    assert rec.ocr_confidence == pytest.approx(0.94)
    assert not any("تحذير جودة OCR" in w for w in rec.warnings)
    assert mock_svc.ocr_calls == 1

    hits = pipe_ocr.search("ما قيمة غرامة التأخير 48,500 جنيه", ctx=ctx, policies=policies, top_k=3)
    assert hits and "48,500" in hits[0].snippet

    # 3) ثقة منخفضة (0.52) → indexed مع تحذير جودة عربي صريح
    mock_svc.ocr_confidence = 0.52
    rec_low = pipe_ocr.ingest(pdf_bytes, filename="ممسوح_ضعيف.pdf", tenant_id="t-1", acl_tags=["finance:2026"])
    assert rec_low.status == "indexed"
    assert rec_low.ocr_used is True
    assert rec_low.ocr_confidence == pytest.approx(0.52)
    assert any("تحذير جودة OCR" in w and "0.52" in w for w in rec_low.warnings)
    print(
        f"WP6_SCANNED_PDF=without_ocr_status={rec_q.status},"
        f"with_ocr_status={rec.status},ocr_used={rec.ocr_used},"
        f"conf_high={rec.ocr_confidence},retrieved_hits={len(hits)},"
        f"conf_low={rec_low.ocr_confidence},low_conf_warning=true"
    )


# ===========================================================================
# AC-P3-02: vision_ocr عبر البوابة + سيادة + ميزانية + Fail-Closed
# ===========================================================================
def test_vision_ocr_via_gateway_budget_audit_and_sovereignty(mock_svc):
    audits: list[dict] = []
    gw, tenant, _prov = _make_gateway(mock_svc.base_url, egress_mode="air_gapped",
                                      provider_tier=Tier.AIR_GAPPED, audits=audits)
    gw.set_budget(tenant, 10.0)
    pdf_bytes = _make_scanned_arabic_pdf("GW-VISION")

    composite = CompositeOCRBackend(gateway_ocr=GatewayVisionOCRBackend(gw, min_confidence=0.75))
    pipe = ArabicRagPipeline(collection_tag="legal", embedder=HashingEmbedder(dim=128), ocr=composite)
    rec = pipe.ingest(pdf_bytes, filename="عقد_مصوّر.pdf", tenant_id=tenant, acl_tags=["legal"])
    assert rec.status == "indexed"
    assert rec.ocr_used is True
    assert mock_svc.vision_calls == 1
    assert any(a["action"] == "vision_ocr.completion" and a["cost_egp"] > 0 for a in audits)
    assert gw.budget_status(tenant)["spent_egp"] > 0

    # فشل HTTP يعيد تحرير الحجز ويحجر المستند (Fail-Closed)
    spent_before = gw.budget_status(tenant)["spent_egp"]
    mock_svc.vision_status = 500
    rec_fail = pipe.ingest(pdf_bytes, filename="عقد_فاشل.pdf", tenant_id=tenant, acl_tags=["legal"])
    assert rec_fail.status == "quarantined"
    assert gw.budget_status(tenant)["spent_egp"] == pytest.approx(spent_before)
    assert gw.budget_status(tenant)["reserved_egp"] == 0.0

    # منع السيادة عند طلب air_gapped مع مزوّد egypt_sovereign فقط
    mock_svc.vision_status = 200
    audits_sov: list[dict] = []
    gw_sov, tenant_sov, _ = _make_gateway(mock_svc.base_url, egress_mode="air_gapped",
                                          provider_tier=Tier.AIR_GAPPED, audits=audits_sov)
    with pytest.raises(PolicyViolation):
        gw_sov.vision_ocr(image_bytes=b"png", requested_tier=Tier.EGYPT_SOVEREIGN, tenant_id=tenant_sov)


# ===========================================================================
# AC-P3-04: تفعيل Reranker وقياس قبل/بعد (MRR / Recall@k) مع hard negatives
# ===========================================================================
def test_reranker_mrr_and_recall_before_after_on_arabic_hard_negatives(mock_svc):
    # مجموعة عربية مع hard negatives تتكرر فيها كلمات السؤال السطحية لتغلب الاسترجاع اللفظي/Hashing،
    # بينما يحتوي المقطع الصحيح على الحكم الدقيق (مرادفات وصياغة قانونية مختصرة) فيرفعه Reranker.
    corpus = [
        ("D1_rel", "تُمنح العاملة عطلة وضع بأجر كامل لمدة 120 يوماً وتُصرف ثلاث مرات طوال مدة الخدمة."),
        ("D1_hn1", "إجازة الأمومة مدفوعة الأجر في القطاع المالي تخضع لمراجعة جدول إجازة الأمومة في القطاع المالي سنوياً."),
        ("D1_hn2", "القطاع المالي ينظم طلبات إجازة الأمومة مدفوعة الأجر وحساب رصيد إجازة الأمومة الإدارية."),
        ("D1_hn3", "شروط تمديد إجازة الأمومة في القطاع المالي بدون أجر تتطلب موافقة المدير المباشر."),

        ("D2_rel", "سقف قرض المركبات الكهربائية محدد بمبلغ 2,500,000 جنيه وعائد متناقص 18% على سبع سنوات."),
        ("D2_hn1", "الحد الأقصى لتمويل السيارات الكهربائية ونسبة الفائدة يراجع دورياً ضمن عروض تمويل السيارات الكهربائية."),
        ("D2_hn2", "شروط الحد الأقصى لتمويل السيارات الكهربائية ونسبة الفائدة للعملاء الجدد تُعلن في الفروع."),
        ("D2_hn3", "حملة تمويل السيارات الكهربائية ونسبة الفائدة التنافسية تشمل خصومات التأمين."),

        ("D3_rel", "يُنهى اتفاق استئجار البنية السحابية بإخطار خطي مسجل قبل 60 يوماً من تاريخ الإنهاء."),
        ("D3_hn1", "مدة الإشعار لفسخ عقد توريد الخوادم السحابية تخضع لبند الإشعار لفسخ عقد توريد الخوادم السحابية العام."),
        ("D3_hn2", "إجراءات مدة الإشعار لفسخ عقد توريد الخوادم السحابية تراجع من لجنة المشتريات."),
        ("D3_hn3", "نموذج الإشعار لفسخ عقد توريد الخوادم السحابية متاح لدى إدارة العقود."),

        ("D4_rel", "يُستقطع 5% عند المنبع من مقابل أتعاب الخبراء والمشورة الفنية قبل سداد الفاتورة."),
        ("D4_hn1", "نسبة ضريبة الاستقطاع من المنبع على الاستشارات التقنية تُدرج في نموذج ضريبة الاستقطاع من المنبع."),
        ("D4_hn2", "مراجعة نسبة ضريبة الاستقطاع من المنبع على الاستشارات التقنية تتم شهرياً بالحسابات."),
        ("D4_hn3", "تقرير ضريبة الاستقطاع من المنبع على الاستشارات التقنية يُرفع للمراجعة المالية."),

        ("D5_rel", "تُحفظ ملفات المراقبة والأمن غير القابلة للمحو لعشر سنوات كاملة (10 سنوات) داخل حدود البلاد."),
        ("D5_hn1", "سجلات التدقيق الأمنية داخل القطر المصري تُفهرس مع سجلات التدقيق الأمنية داخل القطر المصري الدورية."),
        ("D5_hn2", "نسخة احتياطية من سجلات التدقيق الأمنية داخل القطر المصري تُراجع أسبوعياً."),
        ("D5_hn3", "سياسة سجلات التدقيق الأمنية داخل القطر المصري تحدد مسؤوليات فريق الحوكمة."),
    ]
    queries = [
        ("ما مدة إجازة الأمومة مدفوعة الأجر في القطاع المالي؟", "D1_rel", "120 يوماً"),
        ("كم الحد الأقصى لتمويل السيارات الكهربائية ونسبة الفائدة؟", "D2_rel", "2,500,000"),
        ("ما مدة الإشعار لفسخ عقد توريد الخوادم السحابية؟", "D3_rel", "60 يوماً"),
        ("ما نسبة ضريبة الاستقطاع من المنبع على الاستشارات التقنية؟", "D4_rel", "5%"),
        ("كم سنة يُحتفظ بسجلات التدقيق الأمنية داخل القطر المصري؟", "D5_rel", "10 سنوات"),
    ]

    # ربط نقاط rerank بحيث يرفع المقطع الذي يحمل الإجابة الدقيقة (تمثيل mock لنموذج bge-reranker-v2-m3).
    key_markers = [m for _, _, m in queries]
    mock_svc.rerank_scorer = lambda q, docs: [
        0.97 if any(m in d and m == next(mk for qq, _, mk in queries if qq == q) for m in key_markers) else 0.12
        for d in docs
    ]

    policies = [ACLPolicy(resource_tag="kb", allow_roles=("employee",))]
    ctx = AclContext(tenant_id="t-rerank", dept_id=None, roles=("employee",))
    reranker = LocalHttpReranker(mock_svc.base_url, model_id="BAAI/bge-reranker-v2-m3")
    pipe = ArabicRagPipeline(collection_tag="kb", embedder=HashingEmbedder(dim=128), reranker=reranker)
    for doc_id, text in corpus:
        pipe.ingest(text.encode("utf-8"), filename=f"{doc_id}.txt", tenant_id="t-rerank",
                    document_id=doc_id, acl_tags=["kb"])

    def _eval(use_rerank: bool) -> dict[str, float]:
        rr_sum = 0.0
        r1 = 0
        r3 = 0
        for q, expected_doc, _ in queries:
            hits = pipe.search(q, ctx=ctx, policies=policies, top_k=5, use_rerank=use_rerank)
            ids = [h.document_id for h in hits]
            if expected_doc in ids:
                rank = ids.index(expected_doc) + 1
                rr_sum += 1.0 / rank
                if rank <= 1:
                    r1 += 1
                if rank <= 3:
                    r3 += 1
        n = len(queries)
        return {"mrr": round(rr_sum / n, 4), "recall1": round(r1 / n, 4), "recall3": round(r3 / n, 4)}

    before = _eval(False)
    after = _eval(True)
    assert mock_svc.rerank_calls == len(queries)
    assert after["mrr"] > before["mrr"]
    assert after["mrr"] == 1.0 and after["recall1"] == 1.0
    print(
        f"WP6_RERANK_BENCH=basis=pipeline_mock_http,queries={len(queries)},"
        f"mrr_before={before['mrr']},mrr_after={after['mrr']},"
        f"recall1_before={before['recall1']},recall1_after={after['recall1']},"
        f"recall3_before={before['recall3']},recall3_after={after['recall3']}"
    )

    # تحقق مسار GatewayReranker أيضاً
    audits: list[dict] = []
    gw, tenant, _ = _make_gateway(mock_svc.base_url, egress_mode="air_gapped",
                                  provider_tier=Tier.AIR_GAPPED, audits=audits)
    gw_rr = CompositeReranker(gateway_reranker=GatewayReranker(gw), fail_open_in_dev=False)
    scores = gw_rr.rerank(queries[0][0], [corpus[1][1], corpus[0][1]], tenant_id=tenant)
    assert scores is not None and scores[1] > scores[0]
    assert any(a["action"] == "rerank.completion" for a in audits)

    # التراجع الآمن في التطوير عند غياب أي مزوّد
    assert CompositeReranker(fail_open_in_dev=True).rerank("سؤال", ["نص"], tenant_id=tenant) is None


def test_composite_reranker_skips_gateway_without_route_denied_when_unconfigured():
    from gateway.crypto import generate_kek
    from gateway.engine import SovereignModelGateway
    from rag.reranker import RerankerUnavailable

    audits: list[dict] = []
    gw = SovereignModelGateway(generate_kek(), audit_sink=audits.append, egress_mode="egypt_sovereign")
    tenant = "11111111-1111-1111-1111-111111111111"
    gw.tenant_max_tiers[tenant] = Tier.EGYPT_SOVEREIGN

    rr_dev = CompositeReranker(gateway_reranker=GatewayReranker(gw), fail_open_in_dev=True)
    assert rr_dev.rerank("سؤال", ["مقطع"], tenant_id=tenant) is None
    assert not any(a.get("action") == "route.denied" for a in audits)
    assert gw.has_enabled_route("rerank", tenant) is False

    rr_prod = CompositeReranker(gateway_reranker=GatewayReranker(gw), fail_open_in_dev=False)
    with pytest.raises(RerankerUnavailable):
        rr_prod.rerank("سؤال", ["مقطع"], tenant_id=tenant)


# ===========================================================================
# AC-P3-05 & AC-P3-06: فصل تقرير الجودة الدلالية عن سلامة الأنابيب وجاهزية golden-live
# ===========================================================================
def test_semantic_eval_refuses_hashing_and_golden_live_plan_is_ready():
    runner = str(ROOT / "golden_set" / "runner_rc2a.py")

    # 1) semantic-eval بلا --live يُرفض صراحةً (المادة 8)
    bad = subprocess.run([sys.executable, runner, "--gate", "semantic-eval"],
                         capture_output=True, text=True, check=False)
    assert bad.returncode != 0
    assert "HashingEmbedder" in (bad.stderr + bad.stdout)

    # 2) --dry-run-plan يؤكد 50 + 15 = 65 حالة بحالة PENDING_EXTERNAL بلا طلبات مدفوعة
    plan_proc = subprocess.run([sys.executable, runner, "--gate", "golden-live", "--dry-run-plan"],
                               capture_output=True, text=True, check=True)
    plan = json.loads(plan_proc.stdout)
    assert plan["status"] == "PENDING_EXTERNAL"
    assert plan["golden_questions_count"] == 50
    assert plan["adversarial_cases_count"] == 15
    assert plan["total_planned_cases"] == 65
    assert plan["network_used"] is False
    assert plan["paid_requests_sent"] == 0
    assert plan["baseline_exists"] is True

    # 3) smoke-offline مُوسوم صراحةً كسلامة أنابيب لا جودة دلالية
    smoke_proc = subprocess.run([sys.executable, runner, "--gate", "smoke-offline"],
                                capture_output=True, text=True, check=True)
    smoke = json.loads(smoke_proc.stdout)
    assert smoke["report_type"] == "pipeline-sanity"
    assert smoke["semantic_quality_valid"] is False
    assert smoke["embedder_kind"] == "hashing"


# ===========================================================================
# AC-P3-07: إصلاح ترقيم أوراق XLSX وصفحات/أقسام DOCX في _parse_any
# ===========================================================================
def test_parse_any_xlsx_preserves_exact_sheet_numbers_and_names():
    from openpyxl import Workbook

    wb = Workbook()
    ws1 = wb.active
    ws1.title = "الملخص"
    ws1.append(["بند", "قيمة"])
    ws1.append(["مقدمة قصيرة جداً", 10])

    ws2 = wb.create_sheet("قائمة الدخل")
    ws2.append(["البند", "القيمة"])
    for i in range(15):
        ws2.append([f"إيراد تشغيلي تفصيلي رقم {i}", 100000 + i])

    ws3 = wb.create_sheet("التدفقات")
    ws3.append(["البند", "القيمة"])
    ws3.append(["صافي التدفق النقدي النهائي 999888", 999888])

    buf = io.BytesIO()
    wb.save(buf)

    parsed = _parse_any(buf.getvalue(), "تقارير.xlsx", "")
    assert len(parsed.pages) == 3
    assert [(p.page, p.section_path) for p in parsed.pages] == [
        (1, "ورقة 1: الملخص"),
        (2, "ورقة 2: قائمة الدخل"),
        (3, "ورقة 3: التدفقات"),
    ]
    assert "مقدمة قصيرة جداً" in parsed.pages[0].text
    assert "999888" not in parsed.pages[1].text
    assert "999888" in parsed.pages[2].text

    chunks = chunk_document(parsed, acl_tags=("finance:2026",), embedding_model_id="m")
    target = next(c for c in chunks if "999888" in c.content)
    assert target.page == 3
    assert "ورقة 3: التدفقات" in (target.section_path or "")
    print(f"WP6_XLSX_NUMBERING=sheets={len(parsed.pages)},target_page={target.page},section={target.section_path}")


def test_parse_any_docx_explicit_breaks_and_estimated_pages():
    import docx
    from docx.enum.section import WD_SECTION
    from docx.enum.text import WD_BREAK

    # أ) فواصل صفحات وأقسام صريحة
    d = docx.Document()
    p1 = d.add_paragraph("بند الصفحة الأولى 111000: سياسة الإجازات السنوية.")
    p1.add_run().add_break(WD_BREAK.PAGE)
    d.add_paragraph("بند الصفحة الثانية 222000: ضوابط التعاقد الخارجي.")
    d.add_section(WD_SECTION.NEW_PAGE)
    d.add_paragraph("بند القسم الثاني 333000: لائحة المخاطر الائتمانية.")
    buf = io.BytesIO()
    d.save(buf)

    parsed = _parse_any(buf.getvalue(), "سياسة.docx", "")
    assert len(parsed.pages) == 3
    assert parsed.pages[0].page == 1 and "111000" in parsed.pages[0].text
    assert parsed.pages[1].page == 2 and "222000" in parsed.pages[1].text
    assert parsed.pages[2].page == 3 and "333000" in parsed.pages[2].text
    assert "قسم 2" in (parsed.pages[2].section_path or "")

    # ب) DOCX طويل بلا فواصل صريحة → estimated_page موسوم بوضوح + تحذير
    d_long = docx.Document()
    for i in range(40):
        d_long.add_paragraph(f"فقرة طويلة رقم {i}: " + ("تفاصيل إجرائية عربية كاملة للتحقق " * 6))
    buf_long = io.BytesIO()
    d_long.save(buf_long)

    parsed_long = _parse_any(buf_long.getvalue(), "مطوّل.docx", "")
    assert len(parsed_long.pages) >= 2
    assert all((p.location_meta or {}).get("is_estimated") is True for p in parsed_long.pages)
    assert all("صفحة تقديرية" in (p.section_path or "") for p in parsed_long.pages)
    assert parsed_long.warnings and any("estimated_page" in w for w in parsed_long.warnings)
    print(
        f"WP6_DOCX_NUMBERING=explicit_pages={len(parsed.pages)},"
        f"estimated_pages={len(parsed_long.pages)},estimated_warning=true"
    )
