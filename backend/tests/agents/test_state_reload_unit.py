"""اختبارات بقاء المزوّدات والمجموعات والاعتماد البشري بعد إعادة تهيئة AppState / PgRag."""
from __future__ import annotations

import contextlib
import datetime as _dt
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


class _FakeProviderRepo:
    def __init__(self, db: dict) -> None:
        self.db = db

    def upsert_provider(self, *, provider_id, tenant_id, slug, display_name, base_url,
                        sovereignty_tier, sealed_ct, sealed_nonce, sealed_tag,
                        key_fingerprint, allowed_hosts=(), extra_body=None, status="draft"):
        for pid, row in self.db["providers"].items():
            if tenant_id is not None and row["tenant_id"] == tenant_id and row["slug"] == slug:
                provider_id = pid
                break
        self.db["providers"][provider_id] = {
            "id": provider_id, "tenant_id": tenant_id, "slug": slug,
            "display_name": display_name, "base_url": base_url,
            "sovereignty_tier": sovereignty_tier,
            "api_key_ct": sealed_ct, "api_key_nonce": sealed_nonce, "api_key_tag": sealed_tag,
            "key_fingerprint": key_fingerprint, "allowed_hosts": list(allowed_hosts),
            "extra_body": dict(extra_body or {}), "status": status,
            "last_check_at": None, "last_check_error": None,
        }
        return provider_id

    def set_status(self, provider_id, status, error=None):
        row = self.db["providers"][provider_id]
        row["status"] = status
        row["last_check_error"] = error
        row["last_check_at"] = _dt.datetime.now(tz=_dt.timezone.utc)

    def replace_models(self, provider_id, models):
        self.db["models"][provider_id] = list(models)
        return len(models)

    def list_all(self):
        return list(self.db["providers"].values())

    def all_models(self):
        return dict(self.db["models"])

    def replace_routes(self, tenant_id, routes):
        self.db["routes"][tenant_id] = list(routes)
        return len(routes)

    def all_routes(self):
        out = []
        for items in self.db["routes"].values():
            out.extend(items)
        return out

    def set_tenant_budget(self, tenant_id, cap_egp):
        self.db["budgets"][tenant_id] = float(cap_egp)

    def tenant_budgets(self):
        return dict(self.db["budgets"])

    def all_month_spend(self):
        return dict(self.db["spend"])

    def tenant_max_tier(self, tenant_id):
        return self.db["tenant_tiers"].get(tenant_id)

    def tenant_max_tiers(self):
        return dict(self.db["tenant_tiers"])


class _FakeHitlRepo:
    def __init__(self, db: dict) -> None:
        self.db = db

    def save(self, req, *, ttl_s=86_400):
        self.db["hitl"][req.id] = req

    def load_all(self):
        return list(self.db["hitl"].values())


class _FakeAclRepo:
    def __init__(self, db: dict) -> None:
        self.db = db

    def ensure_defaults(self, tenant_id, defaults):
        if tenant_id not in self.db["policies"]:
            self.db["policies"][tenant_id] = list(defaults)
        return list(self.db["policies"][tenant_id])


class _FakeRag:
    def __init__(self, db: dict) -> None:
        self.db = db
        self.aliases = dict(db["aliases"])

    def ingest(self, data, *, filename, tenant_id, document_id=None, mime_type="", acl_tags=()):
        if document_id:
            self.aliases[document_id] = document_id
            self.db["aliases"][document_id] = document_id
        return type("Rec", (), {"id": document_id or "doc-1", "status": "indexed", "chunks": 1, "pages": 1})()


def test_app_state_reload_preserves_providers_hitl_and_budget(monkeypatch):
    """إعادة تهيئة AppState تحفظ المزوّدات وطلبات HITL والميزانيات من قاعدة البيانات."""
    import app as app_mod
    from audit.hash_chain import HashChainedLedger
    from gateway.policy import Tier

    shared_db = {
        "providers": {}, "models": {}, "routes": {},
        "budgets": {}, "spend": {app_mod.DEMO_TENANT: 12.5},
        "tenant_tiers": {app_mod.DEMO_TENANT: "egypt_sovereign"},
        "hitl": {}, "policies": {}, "aliases": {},
    }

    class FakeBoot:
        def __init__(self):
            self.factory = object()
            self.ledger = HashChainedLedger()
            self.rag = _FakeRag(shared_db)
            self.providers = _FakeProviderRepo(shared_db)
            self.hitl = _FakeHitlRepo(shared_db)
            self.acl_policies = _FakeAclRepo(shared_db)

    monkeypatch.setattr(app_mod, "boot_pg", lambda **_kw: FakeBoot())
    monkeypatch.setenv("PROVIDER_KEY_ENC_KEY", "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=")
    monkeypatch.setenv("EGRESS_MODE", "egypt_sovereign")

    first = app_mod.AppState()
    added = first.gateway.register_provider(
        slug="persisted-eg", display_name="Persisted Provider",
        base_url="https://93.184.216.34/v1", api_key="sk-persist-123456",
        tier=Tier.EGYPT_SOVEREIGN, tenant_id=app_mod.DEMO_TENANT, auto_discover=False,
    )
    req = first.hitl.request(tool="export", arguments={"fmt": "xlsx"},
                             requested_by="u-fin", tenant_id=app_mod.DEMO_TENANT)
    first.gateway.set_budget(app_mod.DEMO_TENANT, 9_500.0)

    # محاكاة إعادة تشغيل الخادم بتهيئة AppState جديد فوق نفس القاعدة
    second = app_mod.AppState()
    assert added.id in second.gateway.providers
    assert second.gateway.providers[added.id].slug == "persisted-eg"
    assert second.gateway.budget_cap_egp[app_mod.DEMO_TENANT] == 9_500.0
    assert second.gateway.spent_egp[app_mod.DEMO_TENANT] == 12.5
    assert any(r.id == req.id for r in second.hitl.pending(tenant_id=app_mod.DEMO_TENANT))


def test_pgrag_loads_collections_on_startup():
    """PgRag.load_collections يحمّل المجموعات الموجودة في القاعدة عند الإقلاع."""
    from pg_state import PgRag

    collection_rows = [
        {"id": "c1111111-1111-1111-1111-111111111111",
         "tenant_id": "11111111-1111-1111-1111-111111111111", "resource_tag": "finance:2026",
         "embedding_model_id": "embeddinggemma-300m", "embedding_dim": 1024},
        {"id": "c2222222-2222-2222-2222-222222222222",
         "tenant_id": "11111111-1111-1111-1111-111111111111", "resource_tag": "hr",
         "embedding_model_id": "embeddinggemma-300m", "embedding_dim": 768},
    ]

    class FakeCur:
        def execute(self, sql, params=None):
            self.sql = sql
        def fetchall(self):
            return list(collection_rows)
        def __enter__(self): return self
        def __exit__(self, *a): return False

    class FakeConn:
        def cursor(self): return FakeCur()
        def __enter__(self): return self
        def __exit__(self, *a): return False

    class FakeFactory:
        @contextlib.contextmanager
        def connection(self):
            yield FakeConn()
        @contextlib.contextmanager
        def transaction(self):
            yield FakeConn()

    rag = PgRag(FakeFactory(), tenant_id="11111111-1111-1111-1111-111111111111")
    rag.load_collections()
    assert "finance:2026" in rag._collections
    assert rag._collections["finance:2026"].embedding_dim == 1024
    assert rag._collections["hr"].embedding_dim == 768
