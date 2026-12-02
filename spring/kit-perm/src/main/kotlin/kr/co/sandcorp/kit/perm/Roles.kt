package kr.co.sandcorp.kit.perm

import jakarta.persistence.EntityManager
import jakarta.persistence.LockModeType
import kr.co.sandcorp.kit.audit.AuditRecorder
import kr.co.sandcorp.kit.core.clock.KitClock
import kr.co.sandcorp.kit.core.errors.InvalidArgs
import kr.co.sandcorp.kit.core.errors.NotFound
import kr.co.sandcorp.kit.core.scopes.Scopes
import kr.co.sandcorp.kit.core.tenancy.Membership
import kr.co.sandcorp.kit.core.tenancy.MembershipStatus
import kr.co.sandcorp.kit.core.tenancy.Principal
import kr.co.sandcorp.kit.core.tenancy.TenantRuntime
import org.springframework.context.ApplicationEventPublisher
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.transaction.support.TransactionTemplate

/** `perm.role.changed` — 역할이 만들어지거나 고쳐지거나 배정·해제됐다(트랜잭션 안에서 동기). Outbox 비동기 판은 S05. */
class RoleChanged(val tenantId: String, val change: String, val role: String, val membershipId: Long?)

enum class ProtectionRule(val wire: String, val message: String) {
    GLOBAL_ROLE("global_role", "전역·기본 역할은 고칠 수 없다 — 복제해서 쓴다"),
    SELF_ROLE("self_role", "자기 역할은 배정·해제·편집할 수 없다"),
    OWNER_ONLY("owner_only", "owner 역할은 owner 만 배정·해제할 수 있다"),
    DELEGATION_CEILING("delegation_ceiling", "자기 권한보다 넓은 역할은 배정·편집할 수 없다"),
    LAST_OWNER("last_owner", "마지막 owner 는 강등·비활성할 수 없다"),
}

/** 트랜잭션 안에서 판정한 위반 — 롤백된 **뒤** 보안 기록으로 남는다(같은 연결에 쓰는 DB 에서도 막히지 않게). */
private class Violation(val rule: ProtectionRule, val action: String, val role: Role? = null, val membershipId: Long? = null) : RuntimeException(rule.wire)

/**
 * 역할 서비스 — 복제·고치기·배정·해제·멤버십 비활성(spec/modules/perm.md 「보호 규칙」). 보호 규칙은 권한 상승 경계다.
 * 어기면 403 `role_protected` 와 보안 기록(action=동작 스코프, reason=규칙 이름)을 남긴다. 걸리는 순서(여럿이면 앞의 것):
 * `global_role` → `self_role` → `owner_only` → `delegation_ceiling` → `last_owner`. `system`·`job` 주체(운영 명령)는
 * 사람이 아니므로 `self_role` 에 걸리지 않고 `owner_only` 에서 owner 로 본다.
 */
class Roles(
    private val em: EntityManager,
    private val transactions: PlatformTransactionManager,
    private val recorder: AuditRecorder,
    private val perm: Perm,
    private val events: ApplicationEventPublisher,
) {
    private fun <T> atomic(block: () -> T): T = TransactionTemplate(transactions).execute { block() }!!

    /** 위반을 롤백 뒤 보안 기록으로. */
    private fun <T> recorded(block: () -> T): T = try {
        atomic(block)
    } catch (v: Violation) {
        val meta = buildMap<String, Any?> {
            v.role?.let { put("role", it.key) }
            v.membershipId?.let { put("membership", it) }
        }
        throw recorder.refuse(RoleProtected(v.rule.message), v.action, v.rule.wire, "role", v.role?.id ?: "", meta)
    }

    private fun tenantId(): String = TenantRuntime.current().id

    // --- 조회 ---

    /** 전역 역할 다음 테넌트 역할, 키 순. */
    fun visibleRoles(tenantId: String): List<Role> =
        em.createQuery("select r from Role r where r.tenantId is null or r.tenantId = :t", Role::class.java).setParameter("t", tenantId).resultList
            .sortedWith(compareBy({ it.tenantId != null }, { it.key }))

    /** 문맥 테넌트에서 보이는 역할(테넌트 역할이 전역 역할보다 먼저). 없으면 404. */
    fun findRole(key: String): Role = visibleRoles(tenantId()).filter { it.key == key }.minByOrNull { it.tenantId == null } ?: throw NotFound("역할이 없다")

    fun findMembership(id: Long): Membership =
        em.createQuery("select m from Membership m where m.id = :id and m.tenantId = :t", Membership::class.java).setParameter("id", id).setParameter("t", tenantId()).resultList.firstOrNull()
            ?: throw NotFound("멤버십이 없다")

    fun roleKeys(membershipId: Long): List<String> =
        em.createQuery("select r.key from RoleAssignment a, Role r where a.membershipId = :m and a.roleId = r.id", String::class.java).setParameter("m", membershipId).resultList.sorted()

    fun listRoles(principal: Principal): List<Role> {
        perm.require(principal, ROLE_READ)
        return visibleRoles(tenantId())
    }

    // --- 판단 도우미 ---

    private fun isMachine(p: Principal) = p.kind.wire == "system" || p.kind.wire == "job"

    private fun isSelf(p: Principal, m: Membership) = p.userId != null && m.userId == p.userId

    private fun holdsOwner(membershipId: Long): Boolean = em.createQuery(
        "select count(a) from RoleAssignment a, Role r, Membership m where a.membershipId = :m and a.roleId = r.id and m.id = a.membershipId and m.status = :active " +
            "and r.tenantId is null and r.key = :owner",
        Long::class.javaObjectType,
    ).setParameter("m", membershipId).setParameter("active", MembershipStatus.ACTIVE).setParameter("owner", OWNER).singleResult.toLong() > 0

    private fun isOwner(p: Principal): Boolean = isMachine(p) || (p.membershipId != null && holdsOwner(p.membershipId!!))

    private fun holds(p: Principal, role: Role): Boolean = p.membershipId != null &&
        em.createQuery("select count(a) from RoleAssignment a where a.membershipId = :m and a.roleId = :r", Long::class.javaObjectType)
            .setParameter("m", p.membershipId).setParameter("r", role.id).singleResult.toLong() > 0

    private fun isOwnerRole(role: Role) = role.tenantId == null && role.key == OWNER

    /** 테넌트의 owner 배정 행 전체를 id 순으로 잠근다(두 owner 가 동시에 서로 강등해도 하나만 성공하게). */
    private fun lockOwnerAssignments(tenantId: String): List<RoleAssignment> {
        val owner = em.createQuery("select r.id from Role r where r.tenantId is null and r.key = :k", Long::class.javaObjectType).setParameter("k", OWNER).resultList.map { it.toLong() }
        if (owner.isEmpty()) return emptyList()
        return em.createQuery(
            "select a from RoleAssignment a where a.roleId in :roles and a.membershipId in (select m.id from Membership m where m.tenantId = :t) order by a.id",
            RoleAssignment::class.java,
        ).setParameter("roles", owner).setParameter("t", tenantId).setLockMode(LockModeType.PESSIMISTIC_WRITE).resultList
    }

    private fun guardLastOwner(action: String, membership: Membership, role: Role) {
        val others = lockOwnerAssignments(membership.tenantId).map { it.membershipId }.toSortedSet() - membership.id!!
        val statuses = if (others.isEmpty()) emptyList() else em.createQuery("select m from Membership m where m.id in :ids order by m.id", Membership::class.java)
            .setParameter("ids", others).setLockMode(LockModeType.PESSIMISTIC_WRITE).resultList.map { it.status }
        if (MembershipStatus.ACTIVE !in statuses) throw Violation(ProtectionRule.LAST_OWNER, action, role, membership.id)
    }

    private fun changed(tenantId: String, change: String, role: Role, membershipId: Long? = null) {
        events.publishEvent(RoleChanged(tenantId, change, role.key, membershipId))
    }

    // --- 배정 ---

    /** 멤버십에 역할을 더한다. 이미 있으면 그대로. 결과 역할 키 목록. */
    fun assign(principal: Principal, membershipId: Long, key: String): List<String> {
        perm.require(principal, MEMBER_MANAGE)
        return recorded {
            val membership = findMembership(membershipId)
            val role = findRole(key)
            if (isSelf(principal, membership)) throw Violation(ProtectionRule.SELF_ROLE, MEMBER_MANAGE, role, membership.id)
            if (isOwnerRole(role) && !isOwner(principal)) throw Violation(ProtectionRule.OWNER_ONLY, MEMBER_MANAGE, role, membership.id)
            if (!Scopes.coversAll(principal.scopes, role.scopes)) throw Violation(ProtectionRule.DELEGATION_CEILING, MEMBER_MANAGE, role, membership.id)
            val before = roleKeys(membershipId)
            val exists = em.createQuery("select count(a) from RoleAssignment a where a.membershipId = :m and a.roleId = :r", Long::class.javaObjectType)
                .setParameter("m", membershipId).setParameter("r", role.id).singleResult.toLong() > 0
            if (!exists) em.persist(RoleAssignment(null, membershipId, role.id!!, principal.userId, KitClock.now()))
            em.flush()
            val after = roleKeys(membershipId)
            if (!exists) {
                recorder.recordChange("perm.role.assigned", "membership", membershipId, mapOf("roles" to (before to after)), mapOf("role" to role.key))
                changed(membership.tenantId, "assigned", role, membershipId)
            }
            after
        }
    }

    /** 멤버십에서 역할을 뺀다. 없으면 그대로. 결과 역할 키 목록. */
    fun unassign(principal: Principal, membershipId: Long, key: String): List<String> {
        perm.require(principal, MEMBER_MANAGE)
        return recorded {
            val membership = findMembership(membershipId)
            val role = findRole(key)
            if (isSelf(principal, membership)) throw Violation(ProtectionRule.SELF_ROLE, MEMBER_MANAGE, role, membership.id)
            val ownerRole = isOwnerRole(role)
            if (ownerRole && !isOwner(principal)) throw Violation(ProtectionRule.OWNER_ONLY, MEMBER_MANAGE, role, membership.id)
            if (ownerRole) guardLastOwner(MEMBER_MANAGE, membership, role)
            val before = roleKeys(membershipId)
            val deleted = em.createQuery("delete from RoleAssignment a where a.membershipId = :m and a.roleId = :r").setParameter("m", membershipId).setParameter("r", role.id).executeUpdate()
            val after = roleKeys(membershipId)
            if (deleted > 0) {
                recorder.recordChange("perm.role.unassigned", "membership", membershipId, mapOf("roles" to (before to after)), mapOf("role" to role.key))
                changed(membership.tenantId, "unassigned", role, membershipId)
            }
            after
        }
    }

    /** 멤버십을 `disabled` 로. owner 멤버십이면 `owner_only`·`last_owner` 가 걸린다. */
    fun disable(principal: Principal, membershipId: Long): Membership {
        perm.require(principal, MEMBER_MANAGE)
        return recorded {
            val membership = findMembership(membershipId)
            val owner = em.createQuery("select r from Role r where r.tenantId is null and r.key = :k", Role::class.java).setParameter("k", OWNER).resultList.firstOrNull()
            if (isSelf(principal, membership)) throw Violation(ProtectionRule.SELF_ROLE, MEMBER_MANAGE, owner, membership.id)
            if (owner != null && holdsOwner(membership.id!!)) {
                if (!isOwner(principal)) throw Violation(ProtectionRule.OWNER_ONLY, MEMBER_MANAGE, owner, membership.id)
                guardLastOwner(MEMBER_MANAGE, membership, owner)
            }
            if (membership.status != MembershipStatus.DISABLED) {
                val before = membership.status
                membership.status = MembershipStatus.DISABLED
                em.flush()
                recorder.recordChange("perm.membership.disabled", "membership", membership.id, mapOf("status" to (before to membership.status)))
            }
            membership
        }
    }

    // --- 역할 편집 ---

    private fun cleanScopes(scopes: List<Any?>): Set<String> {
        if (!scopes.all { it is String }) throw InvalidArgs("스코프는 문자열 배열이다", fields = mapOf("scopes" to listOf("invalid_scope")))
        val values = scopes.map { it as String }
        if (Scopes.invalidPatterns(values).isNotEmpty()) throw InvalidArgs("틀린 스코프가 있다", fields = mapOf("scopes" to listOf("invalid_scope")))
        return Scopes.normalize(values)
    }

    private fun cleanName(name: Any?): String {
        if (name !is String || name.isBlank() || name.length > 200) throw InvalidArgs("이름은 1–200자", fields = mapOf("name" to listOf("invalid")))
        return name.trim()
    }

    /** 보이는 역할을 테넌트 역할로 복제한다. 새 키는 전역·테넌트 역할과 겹칠 수 없다. */
    fun clone(principal: Principal, sourceKey: String, key: String, name: Any?): Role {
        perm.require(principal, ROLE_MANAGE)
        if (!ROLE_KEY.matches(key)) throw InvalidArgs("역할 키가 틀렸다", fields = mapOf("key" to listOf("invalid")))
        val cleanName = cleanName(name)
        return recorded {
            val tenant = tenantId()
            val source = findRole(sourceKey)
            if (visibleRoles(tenant).any { it.key == key }) throw InvalidArgs("이미 있는 역할 키다", fields = mapOf("key" to listOf("taken")))
            if (!Scopes.coversAll(principal.scopes, source.scopes)) throw Violation(ProtectionRule.DELEGATION_CEILING, ROLE_MANAGE, source)
            val role = Role(null, tenant, key, cleanName, source.scopes.sorted(), false).also { em.persist(it) }
            em.flush()
            recorder.recordChange("perm.role.created", "role", role.id, mapOf("key" to (null to key), "scopes" to (null to role.scopes)), mapOf("from" to source.key))
            changed(tenant, "created", role)
            role
        }
    }

    /** 테넌트 역할의 스코프·이름을 고친다. */
    fun update(principal: Principal, key: String, scopes: List<Any?>?, name: Any? = null): Role {
        perm.require(principal, ROLE_MANAGE)
        val wanted = scopes?.let(::cleanScopes)
        val cleanName = name?.let(::cleanName)
        return recorded {
            val role = findRole(key)
            if (role.isGlobal || role.system) throw Violation(ProtectionRule.GLOBAL_ROLE, ROLE_MANAGE, role)
            if (holds(principal, role)) throw Violation(ProtectionRule.SELF_ROLE, ROLE_MANAGE, role)
            if (wanted != null && !Scopes.coversAll(principal.scopes, wanted)) throw Violation(ProtectionRule.DELEGATION_CEILING, ROLE_MANAGE, role)
            val changes = linkedMapOf<String, Pair<Any?, Any?>>()
            if (wanted != null && wanted.sorted() != role.scopes) {
                changes["scopes"] = role.scopes to wanted.sorted()
                role.scopes = wanted.sorted()
            }
            if (cleanName != null && cleanName != role.name) {
                changes["name"] = role.name to cleanName
                role.name = cleanName
            }
            if (changes.isNotEmpty()) {
                em.flush()
                recorder.recordChange("perm.role.updated", "role", role.id, changes)
                changed(tenantId(), "updated", role)
            }
            role
        }
    }

    // --- 선언 동기화 ---

    /** 선언한 전역 역할을 DB 로 옮긴다(시작 때). 선언에서 빠진 전역 역할은 배정이 없을 때만 지운다(사람의 권한을 조용히 없애지 않는다). */
    fun syncGlobal(specs: Map<String, RoleSpec>) {
        atomic {
            for (spec in specs.values) {
                val found = em.createQuery("select r from Role r where r.tenantId is null and r.key = :k", Role::class.java).setParameter("k", spec.key).resultList.firstOrNull()
                if (found == null) {
                    em.persist(Role(null, null, spec.key, spec.name, spec.scopes.sorted(), spec.system))
                } else {
                    found.name = spec.name
                    found.scopes = spec.scopes.sorted()
                    found.system = spec.system
                }
            }
            val stale = em.createQuery("select r from Role r where r.tenantId is null and r.key not in :keys", Role::class.java).setParameter("keys", specs.keys).resultList
            for (role in stale) {
                val used = em.createQuery("select count(a) from RoleAssignment a where a.roleId = :r", Long::class.javaObjectType).setParameter("r", role.id).singleResult.toLong() > 0
                if (!used) em.remove(role)
            }
        }
    }
}
