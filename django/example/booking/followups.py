"""구독자가 낸 후속 작업 처리기 — 배달 밖(Outbox 워커)이라 메일을 보낼 수 있다."""

from django.core.mail import send_mail

from booking.subscribers import IMPORT_SUMMARY
from sandcorp_kit.core import outbox
from sandcorp_kit.core.models import Outbox

SUMMARY_TO = "office@academy.test"


class ImportSummaryHandler:
    def send(self, row: Outbox) -> None:
        payload = row.payload
        job = payload.get("job") if isinstance(payload, dict) else None
        send_mail("명단 가져오기 완료", f"가져오기 {job} 가 반영됐다.", None, [SUMMARY_TO])

    def lookup(self, row: Outbox) -> outbox.Seen:
        return outbox.Seen.UNKNOWN  # 메일은 다시 조회할 수 없다

    def failed(self, row: Outbox, error: str) -> None:
        pass


outbox.register(IMPORT_SUMMARY, ImportSummaryHandler())
