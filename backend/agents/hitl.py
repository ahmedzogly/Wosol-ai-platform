"""
backend/agents/hitl.py  ·  Agent-04 (WP-3)
===========================================
بوابة الموافقة البشرية (Human-In-The-Loop) للأدوات ذات الأثر الخارجي.

دورة الحالة:
    pending ──approve──▸ approved ──(تنفيذ مرة واحدة فقط)──▸ consumed
        └────reject───▸ rejected

ضمانات:
  1. **لا تنفيذ بلا موافقة:** `execute()` يرفض أي طلب غير `approved`.
  2. **الموافقة تُستهلك مرة واحدة** (idempotency + منع إعادة التشغيل).
  3. **لا موافقة على الذات:** لا يوافق الطالب على طلبه (فصل مهام)
     ما لم يكن `allow_self_approval` مفسّراً صراحةً (تطوير فقط).
  4. **كل قرار يُسجّل** في سجل التدقيق بسلسلة التجزئة مع الوقت والهوية.
  5. **انتهاء صلاحية:** الطلب المعلّق يُرفض بعد `ttl_s` (افتراضي 24 ساعة).
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable


class HitlState(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    CONSUMED = "consumed"
    EXPIRED = "expired"


class HitlError(PermissionError):
    code = "HITL_DENIED"


@dataclass
class ApprovalRequest:
    id: str
    tool: str
    arguments: dict[str, Any]
    requested_by: str
    tenant_id: str
    reason: str = ""
    state: HitlState = HitlState.PENDING
    created_at: float = field(default_factory=time.time)
    decided_at: float | None = None
    decided_by: str | None = None
    decision_note: str = ""
    executed_at: float | None = None
    result: Any = None

    def public(self) -> dict[str, Any]:
        return {
            "id": self.id, "tool": self.tool, "arguments": self.arguments,
            "requested_by": self.requested_by, "tenant_id": self.tenant_id,
            "reason": self.reason, "state": self.state.value,
            "created_at": self.created_at, "decided_at": self.decided_at,
            "decided_by": self.decided_by, "decision_note": self.decision_note,
            "executed_at": self.executed_at,
        }


class HitlQueue:
    """طابور طلبات الموافقة — يدعم الذاكرة والتخزين في PostgreSQL عبر `repo`."""

    def __init__(self, *, audit=None, ttl_s: int = 86_400,
                 allow_self_approval: bool = False, repo=None) -> None:
        self._items: dict[str, ApprovalRequest] = {}
        self.audit = audit
        self.ttl_s = ttl_s
        self.allow_self_approval = allow_self_approval
        self.repo = repo
        if self.repo is not None:
            for req in self.repo.load_all():
                self._items[req.id] = req

    def _persist(self, req: ApprovalRequest) -> None:
        if self.repo is not None:
            self.repo.save(req, ttl_s=self.ttl_s)

    def _has_atomic_repo(self) -> bool:
        return self.repo is not None and hasattr(self.repo, "consume_atomic")

    # ---------------------------- إنشاء ----------------------------
    def request(self, *, tool: str, arguments: dict[str, Any], requested_by: str,
                tenant_id: str, reason: str = "") -> ApprovalRequest:
        req = ApprovalRequest(id=str(uuid.uuid4()), tool=tool, arguments=arguments,
                              requested_by=requested_by, tenant_id=tenant_id, reason=reason)
        if self._has_atomic_repo():
            self._persist(req)
        else:
            self._items[req.id] = req
            self._persist(req)
        self._audit("hitl.requested", req, actor=requested_by)
        return req

    # ---------------------------- قرار ----------------------------
    def approve(self, request_id: str, *, approver: str, note: str = "") -> ApprovalRequest:
        return self._decide(request_id, approver=approver, approve=True, note=note)

    def reject(self, request_id: str, *, approver: str, note: str = "") -> ApprovalRequest:
        return self._decide(request_id, approver=approver, approve=False, note=note)

    def _decide(self, request_id: str, *, approver: str, approve: bool,
                note: str) -> ApprovalRequest:
        if self._has_atomic_repo():
            req = self.repo.decide_atomic(
                request_id, approver=approver, approve=approve, note=note,
                allow_self_approval=self.allow_self_approval,
            )
            self._audit("hitl.approved" if approve else "hitl.rejected", req, actor=approver)
            return req
        req = self.get(request_id)
        if req.state is not HitlState.PENDING:
            raise HitlError(f"request is {req.state.value}, not pending")
        if self._expired(req):
            req.state = HitlState.EXPIRED
            self._persist(req)
            self._audit("hitl.expired", req, actor=approver)
            raise HitlError("request expired")
        if not self.allow_self_approval and approver == req.requested_by:
            raise HitlError("self-approval is forbidden (separation of duties)")
        req.state = HitlState.APPROVED if approve else HitlState.REJECTED
        req.decided_at = time.time()
        req.decided_by = approver
        req.decision_note = note
        self._persist(req)
        self._audit("hitl.approved" if approve else "hitl.rejected", req, actor=approver)
        return req

    # ---------------------------- تنفيذ ----------------------------
    def execute(self, request_id: str, *, runner: Callable[[ApprovalRequest], Any],
                actor: str) -> Any:
        """ينفّذ الفعل **بعد** الموافقة فقط، ومرة واحدة (ذرّياً في PostgreSQL)."""
        if self._has_atomic_repo():
            try:
                req = self.repo.consume_atomic(request_id, actor=actor)
            except HitlError as exc:
                existing = None
                try:
                    existing = self.repo.get_one(request_id)
                except Exception:  # noqa: BLE001
                    existing = None
                if existing is not None:
                    self._audit(
                        "hitl.consume.denied",
                        existing,
                        actor=actor,
                        extra={"reason": str(exc)},
                    )
                raise
            try:
                req.result = runner(req)
            except Exception as exc:  # noqa: BLE001 - الفشل يُسجّل ثم يُعاد رميه
                self._audit("hitl.failed", req, actor=actor, extra={"error": type(exc).__name__})
                raise
            self._audit("hitl.executed", req, actor=actor)
            return req.result

        req = self.get(request_id)
        if req.state is HitlState.CONSUMED:
            raise HitlError("تم استهلاك هذه الموافقة مسبقاً (approval already consumed)")
        if req.state is not HitlState.APPROVED:
            raise HitlError(f"request is {req.state.value}; execution requires approval")
        req.state = HitlState.CONSUMED
        req.executed_at = time.time()
        self._persist(req)
        try:
            req.result = runner(req)
        except Exception as exc:  # noqa: BLE001 - الفشل يُسجّل ثم يُعاد رميه
            self._audit("hitl.failed", req, actor=actor, extra={"error": type(exc).__name__})
            raise
        self._audit("hitl.executed", req, actor=actor)
        return req.result

    # ---------------------------- إدارة ----------------------------
    def get(self, request_id: str) -> ApprovalRequest:
        if self._has_atomic_repo():
            req = self.repo.get_one(request_id)
            if req is None:
                raise HitlError("طلب الموافقة غير موجود.")
            return req
        req = self._items.get(request_id)
        if req is None:
            raise HitlError("unknown request")
        return req

    def pending(self, tenant_id: str | None = None) -> list[ApprovalRequest]:
        if self._has_atomic_repo():
            return self.repo.list_pending(tenant_id=tenant_id)
        return [r for r in self._items.values()
                if r.state is HitlState.PENDING and (tenant_id in (None, r.tenant_id))
                and not self._expired(r)]

    def _expired(self, req: ApprovalRequest) -> bool:
        return (time.time() - req.created_at) > self.ttl_s

    def _audit(self, action: str, req: ApprovalRequest, *, actor: str,
               extra: dict[str, Any] | None = None) -> None:
        if self.audit is None:
            return
        from audit.hash_chain import payload_digest

        body = {"request_id": req.id, "tool": req.tool, "actor": actor,
                "state": req.state.value, "tenant_id": req.tenant_id, **(extra or {})}
        try:
            self.audit.append(action=action, tenant_id=req.tenant_id, user_id=actor,
                              payload_digest=payload_digest(body))
        except TypeError:      # سجلّات بديلة لا تقبل user_id
            self.audit.append(action=action, tenant_id=req.tenant_id,
                              payload_digest=payload_digest(body))
