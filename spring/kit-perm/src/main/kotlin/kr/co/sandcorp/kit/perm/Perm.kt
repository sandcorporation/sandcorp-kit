package kr.co.sandcorp.kit.perm

import jakarta.persistence.Column
import jakarta.persistence.Convert
import jakarta.persistence.Entity
import jakarta.persistence.EntityManager
import jakarta.persistence.GeneratedValue
import jakarta.persistence.GenerationType
import jakarta.persistence.Id
import jakarta.persistence.Table
import jakarta.persistence.UniqueConstraint
import jakarta.persistence.criteria.CriteriaBuilder
import jakarta.persistence.criteria.CriteriaQuery
import jakarta.persistence.criteria.Predicate
import jakarta.persistence.criteria.Root
import kr.co.sandcorp.kit.audit.AuditRecorder
import kr.co.sandcorp.kit.core.errors.FieldErrors
import kr.co.sandcorp.kit.core.errors.KitConfigError
import kr.co.sandcorp.kit.core.errors.NotPermitted
import kr.co.sandcorp.kit.core.errors.Unauthenticated
import kr.co.sandcorp.kit.core.scopes.Scopes
import kr.co.sandcorp.kit.core.tenancy.MembershipStatus
import kr.co.sandcorp.kit.core.tenancy.Principal
import kr.co.sandcorp.kit.core.tenancy.SESSION_ISSUER
import kr.co.sandcorp.kit.core.tenancy.TenantOwned
import kr.co.sandcorp.kit.core.tenancy.TenantRuntime
import org.springframework.boot.context.properties.ConfigurationProperties
import org.springframework.data.jpa.domain.Specification
import java.time.Instant
import kr.co.sandcorp.kit.core.clock.KitClock

const val ROLE_READ = "role.read"
const val ROLE_MANAGE = "role.manage"
const val MEMBER_MANAGE = "member.manage"
const val OWNER = "owner"
val SYSTEM_KEYS = listOf("owner", "admin", "staff", "viewer")
val ROLE_KEY = Regex("[a-z][a-z0-9_]{0,62}")

@Converter
class StringListConverter : jakarta.persistence.AttributeConverter<List<String>, String> {
    override fun convertToDatabaseColumn(attribute: List<String>?): String = AuditRecorder.MAPPER.writeValueAsString(attribute.orEmpty())

    @Suppress("UNCHECKED_CAST")
    override fun convertToEntityAttribute(dbData: String?): List<String> =
        if (dbData.isNullOrEmpty()) emptyList() else AuditRecorder.MAPPER.readValue(dbData, List::class.java) as List<String>
}

private typealias Converter = jakarta.persistence.Converter

/** 역할. `tenantId` 가 비면 전역 역할(코드 선언, 화면에서 고치지 못한다). `scopes` 는 정렬한 패턴 목록(겹침 없음). */
@Entity
@Table(name = "kit_perm_role", uniqueConstraints = [UniqueConstraint(name = "kit_perm_role_unique", columnNames = ["tenant_id", "key"])])
class Role(
    @Id @GeneratedValue(strategy = GenerationType.IDENTITY) var id: Long? = null,
    @Column(name = "tenant_id", length = 26) var tenantId: String? = null,
    @Column(name = "`key`", length = 63, nullable = false) var key: String = "",
    @Column(length = 200, nullable = false) var name: String = "",
    @Column(nullable = false, columnDefinition = "text") @Convert(converter = StringListConverter::class) var scopes: List<String> = emptyList(),
    @Column(nullable = false) var system: Boolean = false,
) : TenantOwned {
    val isGlobal: Boolean get() = tenantId == null
    override val ownerTenantId: String? get() = tenantId
}

@Entity
@Table(name = "kit_perm_roleassignment", uniqueConstraints = [UniqueConstraint(name = "kit_perm_assignment_unique", columnNames = ["membership_id", "role_id"])])
class RoleAssignment(
    @Id @GeneratedValue(strategy = GenerationType.IDENTITY) var id: Long? = null,
    @Column(name = "membership_id", nullable = false) var membershipId: Long = 0,
    @Column(name = "role_id", nullable = false) var roleId: Long = 0,
    @Column(name = "granted_by_id", length = 64) var grantedById: String? = null,
    @Column(name = "granted_at", nullable = false) var grantedAt: Instant = Instant.EPOCH,
)

/** 역할 선언 하나 — 이름·스코프. 기본 역할 넷(`owner`·`admin`·`staff`·`viewer`)은 언제나 있다. */
class RoleDeclaration(var name: String? = null, var scopes: List<String>? = null)

/** `sandcorp.kit.perm.roles.<키>.{name,scopes}` — 역할 선언(spec/modules/perm.md 「역할 선언」). */
@ConfigurationProperties("sandcorp.kit.perm")
class PermProperties {
    var roles: Map<String, RoleDeclaration> = emptyMap()
}

class RoleSpec(val key: String, val name: String, val scopes: Set<String>) {
    val system: Boolean get() = key in SYSTEM_KEYS
}

private val DEFAULTS = mapOf(
    "owner" to ("소유자" to listOf(Scopes.ALL)),
    "admin" to ("관리자" to listOf(ROLE_READ, ROLE_MANAGE, MEMBER_MANAGE, "audit.read")),
    "staff" to ("직원" to emptyList()),
    "viewer" to ("열람자" to emptyList()),
)

/** 선언 → 키 → 역할(기본 역할 넷이 먼저, 나머지는 선언 순서). 틀린 선언은 시작 오류다. */
fun declaredRoles(declared: Map<String, RoleDeclaration>): Map<String, RoleSpec> {
    val out = LinkedHashMap<String, RoleSpec>()
    for (key in SYSTEM_KEYS + declared.keys.filter { it !in SYSTEM_KEYS }) {
        val (defaultName, defaultScopes) = DEFAULTS[key] ?: (key to emptyList())
        val entry = declared[key]
        val scopes = entry?.scopes ?: defaultScopes
        if (!ROLE_KEY.matches(key)) throw KitConfigError("perm.roles: 역할 키가 틀렸다 '$key'")
        Scopes.invalidPatterns(scopes).takeIf { it.isNotEmpty() }?.let { throw KitConfigError("perm.roles[$key]: 틀린 스코프 $it") }
        if (key == OWNER && scopes.toSet() != setOf(Scopes.ALL)) throw KitConfigError("perm.roles[owner]: owner 의 스코프는 ['*'] 로 고정이다")
        out[key] = RoleSpec(key, entry?.name ?: defaultName, Scopes.normalize(scopes))
    }
    return out
}

/** 거부 까닭: 테넌트·스코프·객체 규칙. */
enum class DenyReason(val wire: String) { TENANT("tenant"), SCOPE("scope"), RULE("rule") }

sealed interface Decision {
    data object Allowed : Decision

    class Denied(val reason: DenyReason) : Decision
}

/** 객체 규칙 — 같은 뜻의 두 함수 짝(`test` 한 객체 판단, `filter` 같은 판단을 쿼리 조건으로). */
class ObjectRule<T : Any>(val name: String, val scope: String, val type: Class<T>, val test: (Principal, T) -> Boolean, val filter: (Principal) -> Specification<T>)

/** `@rule` 짝 등록소. 같은 (스코프, 모델)에 규칙이 여럿이면 모두 통과해야 한다(AND). 규칙은 스코프 검사를 통과한 뒤에만 불린다. */
class PermRules {
    private val rules = LinkedHashMap<Pair<String, Class<*>>, MutableList<ObjectRule<*>>>()

    @Synchronized
    fun <T : Any> register(name: String, scope: String, type: Class<T>, test: (Principal, T) -> Boolean, filter: (Principal) -> Specification<T>) {
        if (!Scopes.isScope(scope)) throw KitConfigError("rule: 구체 스코프가 아니다: '$scope'")
        val bucket = rules.getOrPut(scope to type) { mutableListOf() }
        bucket.removeAll { it.name == name } // 다시 불러도 한 번만
        bucket += ObjectRule(name, scope, type, test, filter)
    }

    @Synchronized
    fun unregister(name: String) {
        rules.values.forEach { bucket -> bucket.removeAll { it.name == name } }
    }

    @Suppress("UNCHECKED_CAST")
    @Synchronized
    fun <T : Any> forScope(scope: String, type: Class<T>): List<ObjectRule<T>> =
        rules.entries.filter { (key, _) -> key.first == scope && key.second.isAssignableFrom(type) }.flatMap { it.value as List<ObjectRule<T>> }
}

/** 허가 판단(spec/modules/perm.md 「판단」): 스코프 → 객체 규칙 → 테넌트. `check` 는 판단만 하고 기록하지 않는다(버튼 표시 등). */
class Perm(private val rules: PermRules, private val recorder: AuditRecorder) {
    fun check(principal: Principal, scope: String, obj: Any? = null): Decision {
        if (!Scopes.has(principal.scopes, scope)) return Decision.Denied(DenyReason.SCOPE)
        if (obj != null) {
            val all = rules.forScope(scope, obj.javaClass)
            if (!all.all { it.test(principal, obj) }) return Decision.Denied(DenyReason.RULE)
            val owner = (obj as? TenantOwned)?.ownerTenantId
            if (owner != null && owner != principal.tenantId) return Decision.Denied(DenyReason.TENANT)
        }
        return Decision.Allowed
    }

    /**
     * `check(principal, scope, obj)` 이 허가하는 행만 남기는 JPA 조건(같은 판단, 쿼리로). 스코프가 없으면 아무것도 안 남기고,
     * 객체 규칙의 쿼리 조건을 모두 걸며, 테넌트 행이면 주체의 테넌트 행만. 기록하지 않는다(목록에서 안 보이는 것은 거부가 아니다).
     */
    fun <T : Any> filter(principal: Principal, scope: String, type: Class<T>): Specification<T> {
        if (!Scopes.has(principal.scopes, scope)) return Specification { _, _, cb -> cb.disjunction() }
        val parts = rules.forScope(scope, type).map { it.filter(principal) }
        val tenant = principal.tenantId
        val scoped = if (kr.co.sandcorp.kit.core.tenancy.TenantScoped::class.java.isAssignableFrom(type)) {
            Specification<T> { root, _, cb -> cb.equal(root.get<String>("tenantId"), tenant) }
        } else {
            null
        }
        return Specification { root: Root<T>, query: CriteriaQuery<*>?, cb: CriteriaBuilder ->
            val predicates: List<Predicate> = (parts + listOfNotNull(scoped)).mapNotNull { it.toPredicate(root, checkNotNull(query), cb) }
            cb.and(*predicates.toTypedArray())
        }
    }

    /** 거부면 보안 기록(action=[scope], reason=거부 까닭)을 남기고 403 `insufficient_scope`. 테넌트 없는 주체는 문맥 테넌트를 요구한다. */
    fun require(principal: Principal, scope: String, obj: Any? = null, targetType: String = "", targetId: Any? = "") {
        if (principal.tenantId == null) TenantRuntime.current()
        val decision = check(principal, scope, obj)
        if (decision is Decision.Denied) throw recorder.deny(scope, targetType, targetId, reason = decision.reason.wire)
    }
}

/** 요청 주체 — 없으면 401 `unauthenticated`. */
fun requirePrincipal(principal: Principal?): Principal = principal ?: throw Unauthenticated("로그인이 필요하다")

/** 컨트롤러 메서드에 거는 스코프 요구 — 로그인이 없으면 401, 스코프가 없으면 403 과 보안 기록. */
@Target(AnnotationTarget.FUNCTION, AnnotationTarget.CLASS)
@Retention(AnnotationRetention.RUNTIME)
annotation class RequireScope(val value: String)

/** 세션 주체에 실효 스코프를 채운다(spec/modules/perm.md 「실효 스코프」). */
class EffectiveScopes(private val em: EntityManager) {
    /** 멤버십의 역할 스코프 합집합. 비활성 멤버십·다른 테넌트의 역할은 빈 몫이다. */
    fun ofMembership(membershipId: Long): Set<String> {
        val rows = em.createQuery(
            "select r.scopes from RoleAssignment a, Role r, Membership m where a.membershipId = :m and a.roleId = r.id and m.id = a.membershipId " +
                "and m.status = :active and (r.tenantId is null or r.tenantId = m.tenantId)",
            List::class.java,
        ).setParameter("m", membershipId).setParameter("active", MembershipStatus.ACTIVE).resultList
        @Suppress("UNCHECKED_CAST")
        return Scopes.normalize((rows as List<List<String>>).flatten())
    }

    /** 사용자 위임 토큰의 실효 스코프 — 토큰 스코프 ∩ 사용자의 현재 역할 스코프. 위임은 권한을 늘리지 못한다. */
    fun delegated(tokenScopes: Iterable<String>, membershipId: Long): Set<String> = Scopes.intersect(tokenScopes, ofMembership(membershipId))

    fun withScopes(principal: Principal): Principal {
        if (principal.iss != SESSION_ISSUER) return principal
        return principal.copy(scopes = principal.membershipId?.let(::ofMembership) ?: emptySet())
    }
}

/** 시험·도구용 — 지금 시각. */
internal fun now(): Instant = KitClock.now()

/** 역할 보호 규칙 위반(권한 상승 경계) — 403 `role_protected`, 보안 기록에 남는다. */
class RoleProtected(message: String = "", code: String? = null, fields: FieldErrors = emptyMap(), extra: Map<String, String> = emptyMap()) :
    NotPermitted(message, code, fields, extra) {
    override val defaultCode: String get() = "role_protected"
    override val security: Boolean get() = true
}
