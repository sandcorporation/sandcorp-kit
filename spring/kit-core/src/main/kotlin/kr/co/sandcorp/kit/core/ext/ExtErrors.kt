package kr.co.sandcorp.kit.core.ext

import kr.co.sandcorp.kit.core.errors.KeyLookupError
import kr.co.sandcorp.kit.core.errors.KitConfigError
import kr.co.sandcorp.kit.core.errors.ValueLookupError

/**
 * 코어 확장의 경계 오류(M0.1) — 모두 설정 오류([KitConfigError]) 아래.
 * 호출자가 고칠 수 없으므로 공개 경계는 `internal_error`·운영 알림으로 답한다.
 */

/** Django `ImproperlyConfigured` 에 해당 — 벡터가 이 이름으로 오류 갈래를 가리킨다. */
open class ImproperlyConfigured(message: String = "", cause: Throwable? = null) : KitConfigError(message, cause)

/** 같은 키에 다른 값(identity 가 다름). `ValueError` 도 되는 오류. */
class RegistryConflict(message: String = "") : KitConfigError(message), ValueLookupError

/** 앱 적재가 끝난 뒤 Registry 를 만들거나 등록했다. */
class RegistrySealed(val registry: String, val created: Boolean) :
    ImproperlyConfigured("$registry: 봉인 뒤 ${if (created) "새 Registry" else "등록"} — 등록은 앱 적재 때(각 모듈 자동 설정에서)")

/** `override`·`isolated()` 는 `TESTING` 일 때만. */
class TestingOnly(message: String = "") : KitConfigError(message)

/** 자리·바인딩·어댑터·계정 선언이 틀렸다(경계 ①–④). */
open class SlotMisconfigured(message: String = "", cause: Throwable? = null) : KitConfigError(message, cause)

class UnknownSlot(message: String = "") : SlotMisconfigured(message)

/** keyed 자리의 모르는 키. `KeyError` 도 되는 오류. */
class UnknownKey(message: String = "") : SlotMisconfigured(message), KeyLookupError

class UnknownAdapter(message: String = "") : SlotMisconfigured(message)

class UnknownAccount(message: String = "") : SlotMisconfigured(message)

/** `required` 자리(키)가 비었다 — fake 로 떨어지지 않는다. */
class SlotEmpty(message: String = "") : SlotMisconfigured(message)

/** 고른 어댑터 클래스를 불러오지 못했다(필요한 extras 이름을 메시지에). */
class AdapterImportError(message: String = "", cause: Throwable? = null) : SlotMisconfigured(message, cause)

/** 어댑터가 자리 인터페이스·능력·fake 선언·계정 옵션 규약을 어겼다(경계 ④). */
class AdapterMismatch(message: String = "") : SlotMisconfigured(message)

/** `DEMO_MODE` 인데 fake 아닌 어댑터(경계 ⑤). */
class DemoModeViolation(message: String = "") : SlotMisconfigured(message)

/** 「fake 허용」(`demoMode`·`allowFake`·`testing`) 없이 fake 어댑터(경계 ⑤). */
class FakeNotAllowed(message: String = "") : SlotMisconfigured(message)

/** 다중 테넌트에서 `perTenant` 자리를 문맥 테넌트 없이 해석했다(경계 ②). */
class SlotTenantRequired(message: String = "") : SlotMisconfigured(message)

/** 해석·기록 해석의 테넌트가 계정 `tenants` 밖이다(경계 ②). */
class BindingNotAllowed(message: String = "") : SlotMisconfigured(message)

/** 단일 테넌트에서 테넌트 바인딩을 쓰려 했다 — 해석이 읽지 않으므로 효과가 없다. */
class SingleTenantBinding(message: String = "") : SlotMisconfigured(message)

/** 기록이 고정한 (어댑터, 계정 id)가 설정에 없다 — 다른 계정으로 대신하지 않는다. */
class RecordedAccountMissing(message: String = "") : SlotMisconfigured(message)

/** 어댑터 인스턴스를 공통 해석 경계 밖에서 만들었다(`testing` 아님). */
class AdapterOutsideBoundary(message: String = "") : KitConfigError(message)
