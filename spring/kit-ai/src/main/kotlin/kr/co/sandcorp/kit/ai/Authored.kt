package kr.co.sandcorp.kit.ai

import jakarta.persistence.EntityManager
import kr.co.sandcorp.kit.core.clock.KitClock

/** 「AI 초안」 표시 한 칸의 배지. */
data class Badge(val aiRun: String?, val proposal: String?, val edited: Boolean)

/**
 * 「AI 초안」 표시(spec/modules/ai.md 「AI 초안 표시」). AI 가 쓴 글을 필드에 저장하는 동작은 같은 트랜잭션에서 [mark] 를,
 * 사람이 나중에 그 필드를 고치는 서비스는 [touched] 를 부른다. UI 는 [badges] 로 필드마다 배지를 그린다.
 */
class Authored(private val em: EntityManager, private val targets: TargetStore) {
    private fun find(type: String, id: String, field: String): AiAuthored? =
        em.createQuery("select a from AiAuthored a where a.targetType = :t and a.targetId = :i and a.field = :f", AiAuthored::class.java)
            .setParameter("t", type).setParameter("i", id).setParameter("f", field).resultList.firstOrNull()

    /** `row.field` 를 AI 가 썼다고 적는다(같은 필드는 한 줄 — 마지막 것으로 덮는다). */
    fun mark(row: Any, field: String, aiRun: AiRun?, proposal: Proposal? = null, edited: Boolean = false): AiAuthored {
        val type = targets.typeOf(row)
        require(em.metamodel.entity(org.hibernate.Hibernate.getClass(row)).attributes.any { it.name == field }) { "AiAuthored: $type 에 필드 $field 가 없다" }
        val id = targets.idOf(row)
        val found = find(type, id, field) ?: AiAuthored(targetType = type, targetId = id, field = field).also { em.persist(it) }
        found.aiRun = aiRun?.let { em.find(AiRun::class.java, it.id) } // 실행 동작은 트랜잭션 밖에서 읽은 제안(지연 참조)을 받는다 — 지금 세션의 행으로 바꿔 건다
        found.proposal = proposal?.let { em.find(Proposal::class.java, it.id) }
        found.edited = edited
        found.updatedAt = KitClock.now()
        em.flush()
        return found
    }

    /** 사람이 그 필드를 고쳤다 — 배지는 남기되 `edited=true`. */
    fun touched(row: Any, field: String) {
        val found = find(targets.typeOf(row), targets.idOf(row), field) ?: return
        if (!found.edited) {
            found.edited = true
            found.updatedAt = KitClock.now()
            em.flush()
        }
    }

    fun badges(row: Any): Map<String, Badge> {
        val type = targets.typeOf(row)
        val id = targets.idOf(row)
        return em.createQuery("select a from AiAuthored a where a.targetType = :t and a.targetId = :i", AiAuthored::class.java)
            .setParameter("t", type).setParameter("i", id).resultList.associate { it.field to Badge(it.aiRun?.id, it.proposal?.id, it.edited) }
    }
}
