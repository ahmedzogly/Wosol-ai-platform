"""WP-5 integration tests against isolated PostgreSQL 16, Redis 7, and local SSE mock HTTP."""
from __future__ import annotations

import base64
import json
import os
import sys
import threading
import time
import uuid
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[3]
if not (ROOT / "infra" / "migrations").is_dir():
    ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend" if (ROOT / "backend").is_dir() else ROOT
sys.path.insert(0, str(BACKEND))

from agents.graph import NumericVerificationError, SovereignAgent  # noqa: E402
from agents.hitl import HitlError, HitlQueue, HitlState  # noqa: E402
from agents.narrator import GatewayNarrator  # noqa: E402
from audit.hash_chain import payload_digest  # noqa: E402
from common.redis_client import RedisClient  # noqa: E402
from common.state_sync import RedisStateSync  # noqa: E402
from common.tenant_rate_limit import TenantRateLimiter  # noqa: E402
from db.audit_repo import AuditRepo  # noqa: E402
from db.connection import DirectFactory, PoolFactory, ensure_tenant  # noqa: E402
from db.repositories import HitlRepo, ProviderRepo  # noqa: E402
from gateway.crypto import generate_kek, seal  # noqa: E402
from gateway.engine import (  # noqa: E402
    HttpDiscovery,
    Provider,
    ProviderModel,
    Route,
    SovereignModelGateway,
)
from gateway.policy import Tier  # noqa: E402
from rag.acl import ACLPolicy, AclContext  # noqa: E402

pytestmark = pytest.mark.integration

WP5_DSN = os.getenv("WP5_TEST_DATABASE_DSN")
WP5_REDIS = os.getenv("WP5_TEST_REDIS_URL")
MODEL = "wp5-stream-mock"


def _require_isolated_endpoints() -> tuple[str, str]:
    if not WP5_DSN or not WP5_REDIS:
        raise RuntimeError("WP5_TEST_DATABASE_DSN and WP5_TEST_REDIS_URL are required for WP-5 tests")
    pg = urlsplit(WP5_DSN)
    rd = urlsplit(WP5_REDIS)
    if (pg.scheme not in {"postgres", "postgresql"} or pg.hostname != "127.0.0.1"
            or pg.port != 55433 or pg.path.lstrip("/") != "sovereign_test"):
        raise RuntimeError("refusing non-isolated PostgreSQL DSN for WP-5")
    if rd.scheme != "redis" or rd.hostname != "127.0.0.1" or rd.port != 56379:
        raise RuntimeError("refusing non-isolated Redis URL for WP-5")
    return WP5_DSN, WP5_REDIS


@pytest.fixture(scope="session", autouse=True)
def wp5_env():
    import psycopg
    from psycopg.rows import dict_row

    dsn, redis_url = _require_isolated_endpoints()
    with psycopg.connect(dsn, row_factory=dict_row, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("SELECT current_database() AS db, current_setting('server_version_num')::int AS ver")
        info = cur.fetchone()
        assert info["db"] == "sovereign_test"
        assert 160000 <= info["ver"] < 170000
        cur.execute("SELECT to_regclass('public.audit_log') AS audit_log")
        if cur.fetchone()["audit_log"] is None:
            cur.execute("CREATE EXTENSION IF NOT EXISTS vector")
            contract = (ROOT / "contracts" / "db_schema.sql").read_text(encoding="utf-8")
            contract_sql = "\n".join(
                line for line in contract.splitlines() if not line.lstrip().startswith("\\"))
            cur.execute(contract_sql, prepare=False)
        for migration in sorted((ROOT / "infra" / "migrations").glob("*.sql")):
            cur.execute(migration.read_text(encoding="utf-8"), prepare=False)
    rd = RedisClient(redis_url)
    assert rd.ping() is True
    rd.close()
    yield dsn, redis_url


class _SseMockServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 64

    def __init__(self, chunks: list[str], delay_s: float = 0.1) -> None:
        super().__init__(("127.0.0.1", 0), _SseMockHandler)
        self.chunks = chunks
        self.delay_s = delay_s


class _SseMockHandler(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        size = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(size) or b"{}")
        model = payload.get("model", MODEL)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        for idx, text in enumerate(self.server.chunks):
            if idx > 0:
                time.sleep(self.server.delay_s)
            frame = json.dumps({
                "model": model,
                "choices": [{"delta": {"content": text}, "index": 0}],
            }, ensure_ascii=False)
            self.wfile.write(f"data: {frame}\n\n".encode("utf-8"))
            self.wfile.flush()
        usage_frame = json.dumps({
            "model": model,
            "choices": [],
            "usage": {"prompt_tokens": 20, "completion_tokens": len(self.server.chunks) * 4},
        })
        self.wfile.write(f"data: {usage_frame}\n\n".encode("utf-8"))
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()

    def log_message(self, _format, *_args):
        return


@contextmanager
def _sse_upstream(chunks: list[str], delay_s: float = 0.1):
    server = _SseMockServer(chunks, delay_s=delay_s)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


class _Hit:
    def __init__(self, snippet: str, filename: str = "عقد.txt", page: int = 1) -> None:
        self.snippet = snippet
        self.filename = filename
        self.page = page
        self.score = 0.95


class _StaticRetriever:
    def __init__(self, hits):
        self._hits = hits

    def search(self, *_args, **_kwargs):
        return self._hits


class _MemoryAudit:
    def __init__(self):
        self.entries = []

    def append(self, **fields):
        self.entries.append(fields)


def _setup_streaming_gateway(dsn: str, port: int, tenant: str, kek: bytes) -> SovereignModelGateway:
    factory = DirectFactory(dsn)
    gw = SovereignModelGateway(
        kek,
        transport=HttpDiscovery(timeout=15),
        allow_private_hosts=True,
        budget_repository=None,
        egress_mode="air_gapped",
    )
    gw.set_budget(tenant, 100.0)
    provider_id = str(uuid.uuid4())
    gw.providers[provider_id] = Provider(
        id=provider_id,
        slug="wp5-mock-sse",
        display_name="WP-5 Mock SSE",
        base_url=f"http://127.0.0.1:{port}/v1",
        tier=Tier.AIR_GAPPED,
        status="active",
        sealed=seal("local-test-key", kek, provider_slug="wp5-mock-sse", tenant_id=None),
        models=[ProviderModel(MODEL)],
    )
    gw.set_routes([Route("chat_fast", 0, provider_id, MODEL, Tier.AIR_GAPPED,
                         cost_in_per_1k=0.005, cost_out_per_1k=0.010)])
    # Keep factory unused check quiet
    del factory
    return gw


def test_sse_streaming_ttfb_under_20_percent_of_total(wp5_env):
    dsn, _ = wp5_env
    tenant = str(uuid.uuid4())
    kek = base64.b64decode(generate_kek())
    chunks = [
        "البند ", "ينص ", "على ", "نسبة ", "1.5% ",
        "أسبوعياً ", "من ", "2,400,000 ", "ج.م ", "كحد أقصى.",
    ]
    with _sse_upstream(chunks, delay_s=0.10) as server:
        gw = _setup_streaming_gateway(dsn, server.server_port, tenant, kek)
        audit = _MemoryAudit()
        agent = SovereignAgent(
            gateway=gw,
            retriever=_StaticRetriever([_Hit("نسبة 1.5% أسبوعياً من 2,400,000 ج.م.")]),
            audit=audit,
            narrator=GatewayNarrator(gateway=gw),
        )
        ctx = AclContext(tenant, "dept-legal", ("employee",), "u-1")
        started = time.perf_counter()
        first_token_s = None
        tokens = []
        done_ev = None
        for ev in agent.run(
            message="ما السياسة المعتمدة؟",
            ctx=ctx,
            policies=[ACLPolicy(resource_tag="public")],
            tenant_id=tenant,
            requested_tier="air_gapped",
        ):
            if ev.type == "token":
                if first_token_s is None:
                    first_token_s = time.perf_counter() - started
                tokens.append(ev.data["text"])
            elif ev.type == "done":
                done_ev = ev.data
        total_s = time.perf_counter() - started

    assert first_token_s is not None
    assert done_ev is not None
    assert done_ev["numeric_verified"] is True
    ratio = first_token_s / total_s
    assert ratio < 0.20, f"TTFB ratio too high: {ratio:.4f}"
    print(
        f"WP5_SSE_TTFB=ttfb_ms={first_token_s*1000:.2f},"
        f"total_ms={total_s*1000:.2f},ratio_pct={ratio*100:.2f},chunks={len(tokens)}"
    )


def test_sse_number_gate_blocks_hallucination_over_real_http(wp5_env):
    dsn, _ = wp5_env
    tenant = str(uuid.uuid4())
    kek = base64.b64decode(generate_kek())
    chunks = ["المبلغ ", "المستحق ", "هو ", "987,", "654 ", "ج.م ", "بالكامل."]
    with _sse_upstream(chunks, delay_s=0.02) as server:
        gw = _setup_streaming_gateway(dsn, server.server_port, tenant, kek)
        audit = _MemoryAudit()
        agent = SovereignAgent(
            gateway=gw,
            retriever=_StaticRetriever([_Hit("المبلغ المعتمد 48,000.00 ج.م.")]),
            audit=audit,
            narrator=GatewayNarrator(gateway=gw),
        )
        ctx = AclContext(tenant, "dept-legal", ("employee",), "u-1")
        events = list(agent.run(
            message="ما السياسة المعتمدة؟",
            ctx=ctx,
            policies=[ACLPolicy(resource_tag="public")],
            tenant_id=tenant,
            requested_tier="air_gapped",
        ))
    emitted = "".join(ev.data["text"] for ev in events if ev.type == "token")
    assert "987" not in emitted
    assert "654" not in emitted
    assert "9" not in emitted
    assert not any(ev.type == "done" for ev in events)
    err = next(ev for ev in events if ev.type == "error")
    assert err.data["code"] == NumericVerificationError.code


def test_migration_006_seeds_sovereigneg_routes_idempotently(wp5_env):
    dsn, _ = wp5_env
    factory = DirectFactory(dsn)
    tenant = str(uuid.uuid4())
    ensure_tenant(factory, tenant, slug=f"wp5-rt-{tenant[:8]}", max_tier="egypt_sovereign")
    provider_id = str(uuid.uuid4())
    kek = base64.b64decode(generate_kek())
    sealed = seal("sk-sovereigneg-test-only-1234", kek,
                  provider_slug="sovereigneg", tenant_id=tenant)

    repo = ProviderRepo(factory)
    repo.upsert_provider(
        provider_id=provider_id, tenant_id=tenant, slug="sovereigneg",
        display_name="SovereignEG", base_url="https://93.184.216.34/v1",
        sovereignty_tier="egypt_sovereign",
        sealed_ct=sealed.ct, sealed_nonce=sealed.nonce, sealed_tag=sealed.tag,
        key_fingerprint=sealed.fingerprint, status="active",
    )
    repo.set_status(provider_id, "active", None)
    repo.replace_models(provider_id, [
        {"model_name": "SovereignEG/Qwen3.8-27B-FP8"},
        {"model_name": "SovereignEG/embeddinggemma-300m", "dim": 768},
    ])
    # Seed a legacy short chat_fast route and NO chat_reasoning route.
    repo.replace_routes(tenant, [{
        "task_profile": "chat_fast", "priority": 0, "provider_id": provider_id,
        "model_name": "Qwen3.8-27B-FP8", "min_tier": "egypt_sovereign",
        "is_enabled": True, "cost_in_per_1k": 0.005, "cost_out_per_1k": 0.010,
    }])

    migration_sql = (ROOT / "infra" / "migrations" / "006_model_routes_and_hitl.sql").read_text(encoding="utf-8")
    # Run migration twice to prove strict idempotency.
    with factory.transaction() as conn, conn.cursor() as cur:
        cur.execute(migration_sql, prepare=False)
    with factory.transaction() as conn, conn.cursor() as cur:
        cur.execute(migration_sql, prepare=False)

    routes = repo.routes(tenant)
    tenant_routes = [r for r in routes if str(r["tenant_id"]) == tenant]
    by_profile = {r["task_profile"]: r for r in tenant_routes}
    assert len(tenant_routes) == 3
    assert by_profile["chat_reasoning"]["model_name"] == "SovereignEG/Qwen3.8-27B-FP8"
    assert float(by_profile["chat_reasoning"]["cost_in_per_1k"]) == pytest.approx(0.005)
    assert float(by_profile["chat_reasoning"]["cost_out_per_1k"]) == pytest.approx(0.010)
    assert by_profile["chat_fast"]["model_name"] == "SovereignEG/Qwen3.8-27B-FP8"
    assert by_profile["embedding"]["model_name"] == "SovereignEG/embeddinggemma-300m"

    # Gateway backed by PostgreSQL loads exact model_routes without synthesizing in-memory routes.
    gw = SovereignModelGateway(kek, repo=repo, egress_mode="egypt_sovereign")
    assert not any(r.automatic for r in gw.routes)


def test_redis_pubsub_syncs_provider_across_workers_under_5s(wp5_env):
    dsn, redis_url = wp5_env
    factory_a = DirectFactory(dsn)
    factory_b = DirectFactory(dsn)
    tenant = str(uuid.uuid4())
    ensure_tenant(factory_a, tenant, slug=f"wp5-sync-{tenant[:8]}", max_tier="egypt_sovereign")
    kek = base64.b64decode(generate_kek())

    channel = f"wosol:wp5:sync:{uuid.uuid4().hex[:8]}"
    sync_a = RedisStateSync(redis_url, channel=channel, worker_id="worker-a")
    sync_b = RedisStateSync(redis_url, channel=channel, worker_id="worker-b")
    try:
        gw_a = SovereignModelGateway(kek, repo=ProviderRepo(factory_a), state_sync=sync_a,
                                     egress_mode="egypt_sovereign")
        gw_b = SovereignModelGateway(kek, repo=ProviderRepo(factory_b), state_sync=sync_b,
                                     egress_mode="egypt_sovereign")
        synced_event = threading.Event()
        sync_started_at: list[float] = []
        sync_done_at: list[float] = []

        def on_invalidate(_payload):
            gw_b.reload_from_repo()
            sync_done_at.append(time.perf_counter())
            synced_event.set()

        assert sync_a.start(lambda _payload: gw_a.reload_from_repo()) is True
        assert sync_b.start(on_invalidate) is True

        sync_started_at.append(time.perf_counter())
        added = gw_a.register_provider(
            slug=f"peer-{uuid.uuid4().hex[:6]}",
            display_name="Synced Peer Provider",
            base_url="https://93.184.216.34/v1",
            api_key="sk-sync-test-123456",
            tier=Tier.EGYPT_SOVEREIGN,
            tenant_id=tenant,
            auto_discover=False,
        )
        assert synced_event.wait(timeout=5.0), "Worker B did not receive Pub/Sub invalidation within 5s"
        elapsed_ms = (sync_done_at[0] - sync_started_at[0]) * 1000
        assert elapsed_ms <= 5000.0
        assert added.id in gw_b.providers
        print(f"WP5_REDIS_SYNC_MS={elapsed_ms:.2f}")
    finally:
        sync_a.close()
        sync_b.close()


def test_redis_shared_rate_limiter_across_workers_and_tenant_isolation(wp5_env):
    _, redis_url = wp5_env
    prefix = f"wp5:rl:{uuid.uuid4().hex[:8]}:"
    tenant_a = f"tenant-a-{uuid.uuid4().hex[:6]}"
    tenant_b = f"tenant-b-{uuid.uuid4().hex[:6]}"
    worker_a = TenantRateLimiter(
        rate_per_second=0.05, burst=6, redis_client=RedisClient(redis_url), key_prefix=prefix)
    worker_b = TenantRateLimiter(
        rate_per_second=0.05, burst=6, redis_client=RedisClient(redis_url), key_prefix=prefix)
    try:
        outcomes_a = [worker_a.allow(tenant_a) if i % 2 == 0 else worker_b.allow(tenant_a)
                      for i in range(10)]
        allowed_a = sum(outcomes_a)
        denied_a = len(outcomes_a) - allowed_a
        assert allowed_a == 6, f"expected shared burst=6, got {allowed_a}"
        assert denied_a == 4

        # Tenant B retains an independent quota on the same Redis cluster.
        outcomes_b = [worker_b.allow(tenant_b) for _ in range(7)]
        assert sum(outcomes_b) == 6
        assert outcomes_b[-1] is False
        print(f"WP5_SHARED_RL=tenant_a_allowed={allowed_a},tenant_a_denied={denied_a},tenant_b_allowed=6,burst=6")
    finally:
        worker_a.close()
        worker_b.close()


def _hitl_consume_worker(dsn: str, request_id: str, tenant_id: str, barrier_count: int, worker_idx: int):
    factory = PoolFactory(dsn, min_size=1, max_size=barrier_count)
    try:
        class _PgAudit:
            def __init__(self):
                self._repo = AuditRepo(factory)

            def append(self, **fields):
                self._repo.append_with_retry(
                    action=str(fields["action"]),
                    tenant_id=fields.get("tenant_id"),
                    user_id=None,
                    payload_digest=str(fields.get("payload_digest") or payload_digest(fields)),
                )

        queue = HitlQueue(audit=_PgAudit(), repo=HitlRepo(factory))

        def attempt(idx: int):
            try:
                queue.execute(request_id, runner=lambda r: f"ran-{worker_idx}-{idx}",
                              actor=f"actor-{worker_idx}-{idx}")
                return ("ok", None)
            except HitlError as exc:
                return ("denied", str(exc))

        with ThreadPoolExecutor(max_workers=barrier_count) as pool:
            return list(pool.map(attempt, range(barrier_count)))
    finally:
        factory.close()


def test_hitl_atomic_consume_allows_exactly_one_across_two_processes(wp5_env):
    dsn, _ = wp5_env
    factory = DirectFactory(dsn)
    tenant = str(uuid.uuid4())
    ensure_tenant(factory, tenant, slug=f"wp5-hitl-{tenant[:8]}", max_tier="egypt_sovereign")

    audit_repo = AuditRepo(factory)

    class _PgAudit:
        def append(self, **fields):
            audit_repo.append_with_retry(
                action=str(fields["action"]),
                tenant_id=fields.get("tenant_id"),
                user_id=None,
                payload_digest=str(fields.get("payload_digest") or payload_digest(fields)),
            )

    queue = HitlQueue(audit=_PgAudit(), repo=HitlRepo(factory))
    req = queue.request(tool="export", arguments={"format": "xlsx"},
                        requested_by="u-fin", tenant_id=tenant, reason="تصدير تقرير")
    queue.approve(req.id, approver="u-admin", note="معتمد")

    with ProcessPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_hitl_consume_worker, dsn, req.id, tenant, 6, 0)
        f2 = pool.submit(_hitl_consume_worker, dsn, req.id, tenant, 6, 1)
        results = f1.result(timeout=60) + f2.result(timeout=60)

    oks = [r for r in results if r[0] == "ok"]
    denied = [r for r in results if r[0] == "denied"]
    assert len(oks) == 1, f"expected exactly 1 execution, got {len(oks)}"
    assert len(denied) == 11
    assert all("استهلاك" in (msg or "") for _, msg in denied)
    assert queue.get(req.id).state is HitlState.CONSUMED

    with factory.connection() as conn, conn.cursor() as cur:
        cur.execute("SELECT consumed_at FROM hitl_requests WHERE id = %s", (req.id,))
        assert cur.fetchone()["consumed_at"] is not None
        cur.execute("SELECT count(*) AS n FROM audit_log WHERE tenant_id = %s AND action = 'hitl.executed'",
                    (tenant,))
        executed_audits = cur.fetchone()["n"]
        cur.execute("SELECT count(*) AS n FROM audit_log WHERE tenant_id = %s AND action = 'hitl.consume.denied'",
                    (tenant,))
        denied_audits = cur.fetchone()["n"]
    assert executed_audits == 1
    assert denied_audits == 11
    print(
        f"WP5_HITL_CONCURRENT=attempts={len(results)},succeeded={len(oks)},"
        f"denied={len(denied)},executed_audits={executed_audits},denied_audits={denied_audits}"
    )
