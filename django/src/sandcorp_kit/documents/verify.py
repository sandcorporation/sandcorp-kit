"""서명 증거 검증(`kit_documents verify <파일>`) — 완료본이 기록과 같은지 본다.

① 파일 해시가 서명 요청에 기록된 완료본 해시와 같은가 ② 저장소에 남은 완료본·원본이 기록 해시와
같은가 ③ 원본 해시가 요청에 묶인 해시·서명 때 남긴 해시와 같은가 ④ 감사 기록에 요청·코드 확인·
열람·서명·완료가 있고 완료 기록의 해시가 같은가(감사 보관 기간이 지난 일의 기록은 지워졌을 수 있어
없어도 실패가 아니고, 보고서에 적는다) ⑤ 감사 해시 사슬이 이어지는가.

통과해도 증명하는 것은 「서명 링크를 받은 연락처를 쥔 사람이 코드를 확인하고 서명했다」까지다.
서명자의 실명 신원 확인이 아니고 공동인증서 기반 전자서명도 아니다 — 보고서에 그대로 적는다.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

from sandcorp_kit.audit import chain
from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.audit.retention import retention
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import NotFound
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.scoped import get_scoped
from sandcorp_kit.documents import signing
from sandcorp_kit.documents.models import Document, Signature, SignRequest
from sandcorp_kit.storage import service as storage
from sandcorp_kit.storage.models import StoredFile

REQUIRED_ACTIONS = (
    "documents.sign.requested",
    "documents.sign.code_verified",
    "documents.sign.viewed",
    "documents.sign.signed",
    "documents.sign.completed",
)


@dataclass(frozen=True, slots=True)
class Item:
    name: str
    ok: bool
    detail: str = ""


@dataclass(slots=True)
class Report:
    request: str = ""
    tenant: str = ""
    items: list[Item] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return bool(self.items) and all(item.ok for item in self.items)

    def add(self, name: str, ok: bool, detail: str = "") -> None:
        self.items.append(Item(name, ok, detail))

    def lines(self) -> list[str]:
        out = [f"요청 {self.request or '-'} 테넌트 {self.tenant or '-'}"]
        out += [
            f"{'ok' if i.ok else 'FAIL'} {i.name}" + (f": {i.detail}" if i.detail else "")
            for i in self.items
        ]
        out.append(f"결과: {'통과' if self.ok else '실패'}")
        out.append(f"한계: {signing.LIMITS_TEXT}")
        return out


def _find(digest: str, request_id: str, tenant_slug: str) -> tuple[Tenant, SignRequest] | None:
    tenants = Tenant.objects.order_by("pk")
    for tenant in tenants.filter(slug=tenant_slug) if tenant_slug else tenants:
        with with_tenant(tenant):
            found = SignRequest.objects.filter(pk=request_id) if request_id else None
            if found is None:
                found = SignRequest.objects.filter(completed_sha256=digest)
            req = found.first()
        if req is not None:
            return tenant, req
    return None


def _stored_hash(file_id: str | None) -> str | None:
    if file_id is None:
        return None
    try:
        return hashlib.sha256(storage.read_bytes(get_scoped(StoredFile, file_id))).hexdigest()
    except (StoredFile.DoesNotExist, NotFound):
        return None


def _expired(req: SignRequest) -> set[str]:
    """그 일이 감사 보관 기간보다 앞서 감사 행이 지워졌을 수 있는 동작."""
    span = retention()
    if span is None:
        return set()
    cutoff = now() - span
    times = (
        req.created_at,
        req.code_verified_at,
        req.viewed_at,
        req.decided_at,
        req.completed_at,
    )
    return {a for a, at in zip(REQUIRED_ACTIONS, times, strict=True) if at and at < cutoff}


def verify(data: bytes, *, request_id: str = "", tenant_slug: str = "") -> Report:
    """`data`(완료본 PDF 바이트)를 기록과 대조한다. 요청을 못 찾으면 한 항목짜리 실패 보고서."""
    digest = hashlib.sha256(data).hexdigest()
    report = Report(request=request_id)
    hit = _find(digest, request_id, tenant_slug)
    if hit is None:
        report.add("기록", False, "이 파일의 해시와 맞는 서명 요청이 없다")
        return report
    tenant, req = hit
    report.request, report.tenant = req.pk, tenant.slug
    with with_tenant(tenant):
        report.add("서명 완료", req.status == SignRequest.Status.SIGNED, req.status)
        report.add(
            "완료본 해시",
            bool(req.completed_sha256) and digest == req.completed_sha256,
            "" if digest == req.completed_sha256 else "파일 해시가 기록과 다르다",
        )
        kept = _stored_hash(req.completed_file_id)
        report.add(
            "보관한 완료본",
            kept is not None and kept == req.completed_sha256,
            "" if kept == req.completed_sha256 else "저장소의 완료본이 없거나 기록과 다르다",
        )
        doc = Document.objects.filter(pk=req.document_id).first()
        original = _stored_hash(None if doc is None else doc.file_id)
        sig = Signature.objects.filter(request_id=req.pk).first()
        bound = {req.document_sha256, original, None if sig is None else sig.document_sha256}
        if doc is not None:
            bound.add(doc.sha256)
        report.add(
            "원본 해시",
            original is not None and bound == {original},
            "" if bound == {original} else "원본·요청·서명·문서의 해시가 서로 다르다",
        )
        rows = {
            row.action: row
            for row in AuditEvent.objects.filter(
                tenant_id=tenant.pk, target_type=signing.AUDIT_TARGET, target_id=req.pk
            ).order_by("at", "chain_seq")
        }
        expired = _expired(req)
        missing = [a for a in REQUIRED_ACTIONS if a not in rows and a not in expired]
        purged = [a for a in REQUIRED_ACTIONS if a not in rows and a in expired]
        detail = ", ".join(missing)
        if purged and not missing:
            detail = "보관 기간이 지나 지워져 확인하지 않음 — " + ", ".join(purged)
        report.add("감사 기록", not missing, detail)
        done = rows.get("documents.sign.completed")
        recorded = (
            None if done is None else (done.changes.get("completed_sha256") or [None, None])[1]
        )
        if done is None and "documents.sign.completed" in expired:
            report.add("감사 기록의 완료본 해시", True, "보관 기간이 지나 지워져 확인하지 않음")
        else:
            report.add(
                "감사 기록의 완료본 해시",
                recorded == req.completed_sha256 and bool(recorded),
                "" if recorded == req.completed_sha256 else "감사 기록과 다르다",
            )
        broken = [
            str(brk)
            for _name, _count, brk in chain.verify(chain.chain_name("change", tenant.pk))
            if brk is not None
        ]
        report.add("감사 해시 사슬", not broken, "; ".join(broken))
    return report
