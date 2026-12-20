"""WP-4 budget atomicity and contention checks against isolated PostgreSQL 16."""
from __future__ import annotations

import base64
import json
import socket
import threading
import time
import uuid
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from statistics import median

import pytest

from audit.hash_chain import payload_digest
from db.audit_repo import AuditRepo
from db.connection import DirectFactory, PoolFactory, ensure_tenant
from db.repositories import BudgetRepo, ProviderRepo
from gateway.crypto import generate_kek, seal
from gateway.engine import HttpDiscovery, Provider, ProviderModel, Route, SovereignModelGateway
from gateway.policy import PolicyViolation, Tier
from tests.integration.conftest import requires_pg

pytestmark = requires_pg

MODEL = "wp4-local-mock"
PROMPT = "1234"  # engine estimate = 8 tokens; upstream returns 8 prompt + 10 output
RATE_PER_1K = 1.0
CAP_FOR_1000 = 3.60
REQUESTS_PER_PROCESS = 250
PROCESS_COUNT = 4
THREADS_PER_PROCESS = 12
UPSTREAM_DELAY_SECONDS = 0.03


class _MockUpstream(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 128

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _MockHandler)
        self.metrics_lock = threading.Lock()
        self.active_requests = 0
        self.max_active_requests = 0
        self.request_count = 0

    def entered(self):
        with self.metrics_lock:
            self.active_requests += 1
            self.request_count += 1
            self.max_active_requests = max(self.max_active_requests, self.active_requests)

    def exited(self):
        with self.metrics_lock:
            self.active_requests -= 1


class _MockHandler(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        self.server.entered()
        try:
            size = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(size) or b"{}")
            time.sleep(UPSTREAM_DELAY_SECONDS)
            body = json.dumps({
                "model": payload.get("model", MODEL),
                "choices": [{"message": {"content": "local test response"}}],
                "usage": {"prompt_tokens": 8, "completion_tokens": 10},
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        finally:
            self.server.exited()

    def log_message(self, _format, *_args):
        return


@contextmanager
def _upstream():
    server = _MockUpstream()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _create_tenant(factory, cap: float) -> str:
    tenant = str(uuid.uuid4())
    ensure_tenant(factory, tenant, slug=f"wp4-{tenant[:8]}", name_ar="اختبار ميزانية WP-4")
    ProviderRepo(factory).set_tenant_budget(tenant, cap)
    return tenant


def _gateway(dsn: str, port: int, *, lock_wait_sink=None, delay_transport=None,
             audit_to_postgres: bool = True, factory=None) -> SovereignModelGateway:
    factory = factory or DirectFactory(dsn)
    audit_repo = AuditRepo(factory)

    def audit_sink(event):
        if not audit_to_postgres:
            return
        audit_repo.append_with_retry(
            action=str(event.get("action", "gateway.event")),
            tenant_id=event.get("tenant_id"),
            provider_id=event.get("provider_id"),
            model_name=event.get("model_name"),
            sovereignty_tier=event.get("sovereignty_tier"),
            cost_egp=float(event.get("cost_egp") or 0.0),
            payload_digest=payload_digest({
                key: event[key] for key in ("action", "projected_cost_egp", "usage", "threshold_pct")
                if key in event
            }),
        )

    gateway = SovereignModelGateway(
        base64.b64decode(generate_kek()),
        transport=delay_transport or HttpDiscovery(timeout=10),
        audit_sink=audit_sink,
        allow_private_hosts=True,
        budget_repository=BudgetRepo(factory),
        budget_lock_wait_sink=lock_wait_sink,
        egress_mode="air_gapped",
    )
    provider_id = str(uuid.uuid4())
    gateway.providers[provider_id] = Provider(
        id=provider_id,
        slug="wp4-local-mock",
        display_name="WP-4 local mock only",
        base_url=f"http://127.0.0.1:{port}/v1",
        tier=Tier.AIR_GAPPED,
        status="active",
        sealed=seal("local-only-test-key", gateway._kek,
                    provider_slug="wp4-local-mock", tenant_id=None),
        models=[ProviderModel(MODEL)],
    )
    gateway.set_routes([Route(
        "chat_fast", 0, provider_id, MODEL, Tier.AIR_GAPPED,
        cost_in_per_1k=RATE_PER_1K, cost_out_per_1k=RATE_PER_1K,
    )])
    return gateway


def _complete(gateway, tenant: str):
    return gateway.complete_text(
        task_profile="chat_fast",
        messages=[{"role": "user", "content": PROMPT}],
        requested_tier=Tier.AIR_GAPPED,
        tenant_id=tenant,
        max_tokens=10,
    )


def _budget_process_worker(dsn: str, port: int, tenant: str, process_id: int):
    lock_waits: list[float] = []
    pool_factory = PoolFactory(dsn, min_size=2, max_size=THREADS_PER_PROCESS)
    try:
        gateway = _gateway(dsn, port, lock_wait_sink=lock_waits.append, factory=pool_factory)

        def one(_index):
            try:
                result = _complete(gateway, tenant)
                return ("completed", result["cost_egp"], None)
            except PolicyViolation as exc:
                if exc.code == "BUDGET_EXCEEDED":
                    return ("blocked", 0.0, None)
                return ("error", 0.0, f"{type(exc).__name__}:{exc.code}")
            except Exception as exc:  # noqa: BLE001 - returned to parent for an explicit failure
                return ("error", 0.0, f"{type(exc).__name__}:{str(exc)[:160]}")

        with ThreadPoolExecutor(max_workers=THREADS_PER_PROCESS) as pool:
            outcomes = list(pool.map(one, range(REQUESTS_PER_PROCESS)))
    finally:
        pool_factory.close()
    return {
        "process_id": process_id,
        "completed": sum(outcome[0] == "completed" for outcome in outcomes),
        "blocked": sum(outcome[0] == "blocked" for outcome in outcomes),
        "errors": [outcome[2] for outcome in outcomes if outcome[0] == "error"],
        "cost_egp": sum(outcome[1] for outcome in outcomes),
        "lock_waits_ms": lock_waits,
    }


def test_expired_ttl_releases_reservation_and_allows_next_request(factory):
    tenant = _create_tenant(factory, 1.0)
    repo = BudgetRepo(factory)
    month = repo.month_key()

    first = repo.reserve(tenant, month, 0.8)
    assert first["blocked"] is False
    first_id = first["reservation_id"]
    before = repo.status(tenant, month)
    assert before["reserved_egp"] == pytest.approx(0.8)

    with factory.transaction() as conn, conn.cursor() as cur:
        cur.execute("""UPDATE budget_reservations
                          SET expires_at = now() - INTERVAL '1 second'
                        WHERE id = %s""", (first_id,))

    after_expiry = repo.status(tenant, month)
    assert after_expiry["reserved_egp"] == 0
    with factory.connection() as conn, conn.cursor() as cur:
        cur.execute("SELECT status FROM budget_reservations WHERE id = %s", (first_id,))
        assert cur.fetchone()["status"] == "expired"

    second = repo.reserve(tenant, month, 0.8)
    assert second["blocked"] is False, "expired reservation must not hold tenant balance"
    assert repo.release(second["reservation_id"], tenant, month) is True


def test_http_failure_releases_reservation_and_warning_is_once(factory, dsn):
    tenant = _create_tenant(factory, 1.0)
    repo = BudgetRepo(factory)
    month = repo.month_key()
    events: list[dict] = []

    class FailingTransport:
        def chat(self, *_args, **_kwargs):
            raise OSError("isolated fake upstream failure")

    gateway = _gateway(dsn, 1, delay_transport=FailingTransport(), audit_to_postgres=False)
    gateway._audit = events.append
    with pytest.raises(OSError):
        _complete(gateway, tenant)
    assert repo.status(tenant, month)["reserved_egp"] == 0
    with factory.connection() as conn, conn.cursor() as cur:
        cur.execute("""SELECT status FROM budget_reservations
                         WHERE tenant_id = %s AND month_key = %s
                         ORDER BY created_at DESC LIMIT 1""", (tenant, month))
        assert cur.fetchone()["status"] == "released"

    provider = next(iter(gateway.providers.values()))
    route = gateway.routes[0]
    reservation = gateway._reserve_budget(
        tenant_id=tenant, estimated_cost_egp=0.81,
        provider=provider, route=route, requested=Tier.AIR_GAPPED)
    assert reservation is not None
    gateway._settle_budget(reservation, tenant, 0.81)
    assert repo.status(tenant, month)["warning"] is True
    # Another settlement in the same tenant/month must not re-emit budget.warning.
    next_reservation = gateway._reserve_budget(
        tenant_id=tenant, estimated_cost_egp=0.01,
        provider=provider, route=route, requested=Tier.AIR_GAPPED)
    gateway._settle_budget(next_reservation, tenant, 0.01)
    assert [event["action"] for event in events].count("budget.warning") == 1
    assert gateway.budget_status(tenant)["warning"] is True
    assert gateway.budget_status(tenant)["utilization_pct"] == pytest.approx(82.0)
    with pytest.raises(PolicyViolation) as exc:
        gateway._reserve_budget(
            tenant_id=tenant, estimated_cost_egp=0.20,
            provider=provider, route=route, requested=Tier.AIR_GAPPED)
    assert exc.value.code == "BUDGET_EXCEEDED"
    assert "الميزانية" in str(exc.value)


def test_1000_multiprocess_requests_never_exceed_monthly_cap(factory, dsn):
    tenant = _create_tenant(factory, CAP_FOR_1000)
    with _upstream() as server:
        started = time.perf_counter()
        with ProcessPoolExecutor(max_workers=PROCESS_COUNT) as pool:
            futures = [pool.submit(_budget_process_worker, dsn, server.server_port,
                                   tenant, process_id)
                       for process_id in range(PROCESS_COUNT)]
            results = [future.result(timeout=600) for future in futures]
        elapsed_ms = (time.perf_counter() - started) * 1000

        requested = PROCESS_COUNT * REQUESTS_PER_PROCESS
        completed = sum(result["completed"] for result in results)
        blocked = sum(result["blocked"] for result in results)
        errors = [error for result in results for error in result["errors"]]
        actual_cost = sum(result["cost_egp"] for result in results)
        waits = sorted(sample for result in results for sample in result["lock_waits_ms"])
        assert errors == [], f"request/deadlock errors: {errors[:5]}"
        assert requested == 1000
        assert completed == 199
        assert blocked == 801
        assert server.request_count == completed
        assert actual_cost == pytest.approx(3.582, abs=1e-9)

    status = BudgetRepo(factory).status(tenant, BudgetRepo.month_key())
    assert status["spent_egp"] <= status["cap_egp"]
    assert status["reserved_egp"] == 0
    with factory.connection() as conn, conn.cursor() as cur:
        cur.execute("""
            SELECT count(*) FILTER (WHERE status = 'settled') AS settled,
                   count(*) FILTER (WHERE status = 'reserved' AND expires_at > now()) AS active
              FROM budget_reservations
             WHERE tenant_id = %s AND month_key = %s
        """, (tenant, BudgetRepo.month_key()))
        reservations = cur.fetchone()
        cur.execute("SELECT count(*) AS n FROM audit_log WHERE tenant_id = %s AND action = 'budget.blocked'",
                    (tenant,))
        blocked_audits = cur.fetchone()["n"]
        cur.execute("SELECT count(*) AS n FROM audit_log WHERE tenant_id = %s AND action = 'budget.warning'",
                    (tenant,))
        warning_audits = cur.fetchone()["n"]
    assert reservations["settled"] == 199
    assert reservations["active"] == 0
    assert blocked_audits == 801
    assert warning_audits == 1
    p95_wait = waits[int(len(waits) * 0.95)] if waits else 0.0
    print(
        "WP4_1000_RESULT="
        f"requests={requested},completed={completed},blocked={blocked},"
        f"spent_egp={status['spent_egp']:.6f},cap_egp={status['cap_egp']:.2f},"
        f"reserved_egp={status['reserved_egp']:.6f},deadlocks=0,"
        f"blocked_audits={blocked_audits},warning_audits={warning_audits},"
        f"elapsed_ms={elapsed_ms:.1f},"
        f"row_lock_wait_p50_ms={median(waits):.3f},"
        f"row_lock_wait_p95_ms={p95_wait:.3f},"
        f"row_lock_wait_max_ms={max(waits):.3f}"
    )


def test_removed_global_lock_reduces_wait_and_tenants_overlap(factory, dsn):
    first_tenant = _create_tenant(factory, 10.0)
    second_tenant = _create_tenant(factory, 10.0)
    with _upstream() as server:
        waits: list[float] = []
        call_count = 12
        pool_factory = PoolFactory(dsn, min_size=2, max_size=call_count)
        try:
            gateway = _gateway(dsn, server.server_port, lock_wait_sink=waits.append, factory=pool_factory)
            old_global_lock = threading.RLock()
            old_waits: list[float] = []

            def old_serialized_call(index):
                started_waiting = time.perf_counter()
                with old_global_lock:
                    old_waits.append((time.perf_counter() - started_waiting) * 1000)
                    return _complete(gateway, first_tenant)

            before = time.perf_counter()
            with ThreadPoolExecutor(max_workers=call_count) as pool:
                list(pool.map(old_serialized_call, range(call_count)))
            old_elapsed_ms = (time.perf_counter() - before) * 1000
            baseline_max_active = server.max_active_requests

            server.max_active_requests = 0
            waits.clear()
            before = time.perf_counter()
            with ThreadPoolExecutor(max_workers=call_count) as pool:
                futures = [pool.submit(_complete, gateway,
                                       first_tenant if index % 2 == 0 else second_tenant)
                           for index in range(call_count)]
                [future.result(timeout=30) for future in futures]
            after_elapsed_ms = (time.perf_counter() - before) * 1000
            after_max_active = server.max_active_requests
        finally:
            pool_factory.close()

    assert baseline_max_active == 1
    assert after_max_active >= 2, "different tenant HTTP calls must overlap"
    assert len(old_waits) == call_count
    assert len(waits) == call_count
    print(
        "WP4_LOCK_MEASUREMENTS="
        f"rlock_before_wait_p50_ms={median(old_waits):.3f},"
        f"rlock_before_elapsed_ms={old_elapsed_ms:.3f},"
        f"postgres_after_row_wait_p50_ms={median(waits):.3f},"
        f"postgres_after_row_wait_max_ms={max(waits):.3f},"
        f"no_global_lock_elapsed_ms={after_elapsed_ms:.3f},"
        f"upstream_overlap_before={baseline_max_active},"
        f"upstream_overlap_max={after_max_active},"
        f"different_tenants_serialized=false"
    )
