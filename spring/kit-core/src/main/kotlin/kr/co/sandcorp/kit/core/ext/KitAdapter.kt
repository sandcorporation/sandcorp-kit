package kr.co.sandcorp.kit.core.ext

import kr.co.sandcorp.kit.core.clock.KitClock
import java.time.Instant

/** 어댑터가 받는 계정 하나 — (자리, 어댑터, 별칭)과 불변 계정 `id`. 비밀은 담지 않는다. */
data class AccountRef(val slot: String, val adapter: String, val alias: String, val id: String)

enum class HealthStatus(val wire: String) { OK("ok"), DEGRADED("degraded"), DOWN("down"), UNKNOWN("unknown") }

/** 어댑터 health 결과 — `detail` 은 사람용 한 줄(비밀·응답 본문 없음). */
data class Health(val status: HealthStatus, val detail: String = "", val checkedAt: Instant = KitClock.now())

/** health 읽기 응답의 HTTP 상태 → 결과. 2xx `ok`, 429 `degraded`, 그 밖 `down`. */
fun statusHealth(status: Int): Health = when {
    status in 200..299 -> Health(HealthStatus.OK, "HTTP $status")
    status == 429 -> Health(HealthStatus.DEGRADED, "HTTP 429")
    else -> Health(HealthStatus.DOWN, "HTTP $status")
}

/**
 * 어댑터 클래스의 선언 — 클래스 수준이라 인스턴스 없이 읽는다(Python 의 `ClassVar`).
 * 이 표지가 없으면 「fake 선언이 없다」로 공통 해석 경계 ④가 거부한다.
 */
@Target(AnnotationTarget.CLASS)
@Retention(AnnotationRetention.RUNTIME)
annotation class AdapterSpec(
    val fake: Boolean,
    val capabilities: Array<String> = [],
    val requiredOptions: Array<String> = [],
    /** 운영 도구가 보이는 이름(없으면 클래스 이름). */
    val name: String = "",
)

/**
 * 구현 기반 클래스. 인스턴스는 공통 해석 경계([KitSlotResolver])만 만든다 —
 * 경계 밖에서 만들면 시험(`testing`)이 아닌 한 [AdapterOutsideBoundary].
 * 생성자는 `(options, account)` 두 인자로 고정한다.
 */
abstract class KitAdapter(options: Map<String, Any?>, val account: AccountRef) {
    val options: Map<String, Any?> = options.toMap()

    init {
        if (!Making.active.get() && !KitRuntime.testing) {
            throw AdapterOutsideBoundary("어댑터 ${javaClass.name} 를 공통 해석 경계 밖에서 만든다 — KitSlotResolver.resolve")
        }
    }

    /** 계정 옵션 하나를 문자열로. */
    fun option(key: String, default: String = ""): String = options[key]?.toString() ?: default

    /** 근거 있는 읽기 엔드포인트가 없으면 `unknown`. fake 는 `ok`. */
    open fun health(): Health =
        Health(if (adapterSpec(javaClass)?.fake == true) HealthStatus.OK else HealthStatus.UNKNOWN)

    internal object Making {
        val active: ThreadLocal<Boolean> = ThreadLocal.withInitial { false }
    }
}

fun adapterSpec(type: Class<*>): AdapterSpec? = generateSequence(type) { it.superclass }.firstNotNullOfOrNull { it.getAnnotation(AdapterSpec::class.java) }

/** ⑥ — 공통 해석 경계가 인스턴스를 만드는 유일한 길. */
internal fun makeAdapter(type: Class<out KitAdapter>, options: Map<String, Any?>, account: AccountRef): KitAdapter {
    val constructor = try {
        type.getConstructor(Map::class.java, AccountRef::class.java)
    } catch (e: NoSuchMethodException) {
        throw AdapterMismatch("${type.name}: 생성자 (options: Map, account: AccountRef) 가 없다")
    }
    KitAdapter.Making.active.set(true)
    try {
        return constructor.newInstance(options, account)
    } catch (e: java.lang.reflect.InvocationTargetException) {
        throw e.targetException
    } finally {
        KitAdapter.Making.active.set(false)
    }
}
