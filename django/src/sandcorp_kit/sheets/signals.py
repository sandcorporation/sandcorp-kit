"""sheets 신호(spec/events.md).

`sheets.import.committed` = `import_committed` — 가져오기를 확정한 트랜잭션 안에서 보낸다.
인자: `job`(ImportJob, `status=committed`), `spec`(SheetSpec), `principal`(via=import).
"""

from django.dispatch import Signal

import_committed = Signal()
