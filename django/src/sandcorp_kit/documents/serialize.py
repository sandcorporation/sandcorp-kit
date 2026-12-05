"""발행자에게 보이는 문서·서명 요청의 직렬화 — ninja 없이 import 된다(앱의 뷰도 쓴다)."""

from __future__ import annotations

from sandcorp_kit.documents import signing
from sandcorp_kit.documents.models import Document, SignRequest
from sandcorp_kit.privacy.masking import mask_name


def document_json(doc: Document) -> dict[str, object]:
    """데이터 스냅숏(`data`)은 싣지 않는다 — 금액·이름이 들어 있다."""
    return {
        "id": doc.pk,
        "type": doc.type,
        "number": doc.number,
        "ref": doc.ref,
        "status": doc.status,
        "template_version": doc.template_version,
        "sha256": doc.sha256,
        "pages": doc.pages,
        "created_at": doc.created_at.isoformat(),
        "issued_at": None if doc.issued_at is None else doc.issued_at.isoformat(),
        "void_at": None if doc.void_at is None else doc.void_at.isoformat(),
        "void_reason": doc.void_reason,
        "render_error": doc.render_error,
    }


def request_json(req: SignRequest) -> dict[str, object]:
    """발행자에게 보이는 요청 — 이름·연락처는 가린 힌트만(둘 다 secret), 토큰·해시·코드는 없다."""
    return {
        "id": req.pk,
        "document": req.document_id,
        "document_sha256": req.document_sha256,
        "document_revision": req.document_revision,
        "signer_name": mask_name(req.signer_name),
        "contact_kind": req.contact_kind,
        "contact_hint": signing.mask_contact(req.contact_kind, req.signer_contact),
        "status": req.status,
        "expires_at": req.expires_at.isoformat(),
        "created_at": req.created_at.isoformat(),
        "viewed_at": None if req.viewed_at is None else req.viewed_at.isoformat(),
        "decided_at": None if req.decided_at is None else req.decided_at.isoformat(),
        "completed": req.completed_file_id is not None,
        "completed_sha256": req.completed_sha256,
        "delivered_at": None if req.delivered_at is None else req.delivered_at.isoformat(),
    }
