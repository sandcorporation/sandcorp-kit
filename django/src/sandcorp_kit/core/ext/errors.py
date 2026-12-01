"""코어 확장의 경계 오류(M0.1) — 모두 설정 오류(`KitConfigError`) 아래.

호출자가 고칠 수 없으므로 공개 경계는 `internal_error`·운영 알림으로 답한다(M0.2 ① 「설정 오류」).
"""

from __future__ import annotations

from sandcorp_kit.core.errors import KitConfigError, NotPermitted, Rejected


class SlotMisconfigured(KitConfigError):
    """자리·바인딩·어댑터·계정 선언이 틀렸다(경계 ①–④)."""


class UnknownSlot(SlotMisconfigured):
    pass


class UnknownKey(SlotMisconfigured, KeyError):
    """keyed 자리의 모르는 키. `KeyError` 도 상속한다 — 지금 `KeyError` 를 잡는 호출이 그대로."""

    def __str__(self) -> str:  # KeyError 의 repr 따옴표 대신 메시지 그대로
        return str(self.args[0]) if self.args else ""


class UnknownAdapter(SlotMisconfigured):
    pass


class UnknownAccount(SlotMisconfigured):
    pass


class SlotEmpty(SlotMisconfigured):
    """`required` 자리(키)가 비었다 — fake 로 떨어지지 않는다."""


class AdapterImportError(SlotMisconfigured):
    """고른 어댑터 모듈을 import 하지 못했다(필요한 extras 이름을 메시지에)."""


class AdapterMismatch(SlotMisconfigured):
    """어댑터가 자리 인터페이스·능력·fake 선언·계정 옵션 규약을 어겼다(경계 ④)."""


class DemoModeViolation(SlotMisconfigured):
    """`DEMO_MODE` 인데 fake 아닌 어댑터(경계 ⑤)."""


class FakeNotAllowed(SlotMisconfigured):
    """「fake 허용」(`DEMO_MODE`·`ALLOW_FAKE`·`TESTING`) 없이 fake 어댑터(경계 ⑤)."""


class SlotTenantRequired(SlotMisconfigured):
    """다중 테넌트에서 `per_tenant` 자리를 문맥 테넌트 없이 해석했다(경계 ②) — 설정 바인딩으로
    떨어지지 않는다."""


class BindingNotAllowed(SlotMisconfigured):
    """해석·기록 해석의 테넌트가 계정 `TENANTS` 밖이다(경계 ② — DB 복원·직접 수정 행 등)."""


class SingleTenantBinding(SlotMisconfigured):
    """단일 테넌트(`TENANCY=single`)에서 테넌트 바인딩을 쓰려 했다 — 해석이 읽지 않으므로 효과가
    없다. 자리는 설정 `SLOTS` 로 바꾼다."""


class RecordedAccountMissing(SlotMisconfigured):
    """기록이 고정한 (어댑터, 계정 `ID`)가 설정에 없다 — 다른 계정으로 대신하지 않는다."""


class InvalidBinding(Rejected):
    """`bind()` 입력이 경계 ①·③–⑤를 지나지 못한다(사람의 입력)."""

    code = "invalid_binding"
    status = 400


class AccountNotAllowed(NotPermitted):
    """`bind()` — 그 테넌트가 계정 `TENANTS` 밖이다. 보안 기록에 남는다."""

    code = "account_not_allowed"
    status = 403
    security = True


class RegistryConflict(KitConfigError, ValueError):
    """같은 키에 다른 값(identity 가 다름). `ValueError` 도 상속한다."""


class AdapterOutsideBoundary(KitConfigError):
    """어댑터 인스턴스를 공통 해석 경계 밖에서 만들었다(`TESTING` 아님) — `slot.resolve` 로."""


class TestingOnly(KitConfigError):
    """`override`·`isolated()` 는 `TESTING` 일 때만."""

    __test__ = False  # pytest 가 시험 클래스로 모으지 않게
