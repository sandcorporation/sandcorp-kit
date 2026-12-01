"""storage 의 Slot(M0.1) — 어댑터 모듈은 import 하지 않는다(이름표는 점 경로 문자열)."""

from sandcorp_kit.core.ext import Slot, Slots
from sandcorp_kit.storage.backends import SERVER_COPY, StorageBackend

# 단수 자리. 테넌트는 키 접두어(`<tenant>/…`)로 갈리므로 테넌트 바인딩(`per_tenant`)이 없다.
# 바인딩이 없으면 암묵 fake — `DEMO_MODE`·`ALLOW_FAKE`·`TESTING` 밖에서는 해석이 거부된다.
backend: Slot[StorageBackend] = Slot(
    "storage.backend",
    StorageBackend,
    fake="fake",
    adapters={
        "local": "sandcorp_kit.storage.local.LocalStorage",
        "s3": "sandcorp_kit.storage.s3.S3Storage",
        "fake": "sandcorp_kit.storage.fake.FakeStorage",
    },
    capabilities=(SERVER_COPY,),
)

SLOTS = Slots("storage", [backend])
