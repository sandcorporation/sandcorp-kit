package kr.co.sandcorp.kit.ai

import jakarta.persistence.EntityManager
import kr.co.sandcorp.kit.core.clock.KitClock
import org.springframework.dao.DataIntegrityViolationException
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.transaction.TransactionDefinition
import org.springframework.transaction.support.TransactionTemplate

/** 코드가 등록하는 기본 판. */
data class DefaultPrompt(
    val key: String,
    val template: String,
    val system: String = "",
    val params: Map<String, Any?> = emptyMap(),
    val outputSchema: Map<String, Any?>? = null,
)

private val VARIABLE = Regex("""\{\{\s*([A-Za-z_][A-Za-z0-9_.]*)\s*\}\}""")

/** `{{ 이름 }}` 을 값으로 바꾼다. 값 속의 `{{ }}` 는 다시 해석하지 않는다. 빠진 변수는 400 `prompt_variable_missing`. */
fun renderPrompt(template: String, variables: Map<String, Any?>): String {
    val missing = VARIABLE.findAll(template).map { it.groupValues[1] }.filter { it !in variables }.distinct().toList()
    if (missing.isNotEmpty()) throw PromptVariableMissing("프롬프트 변수가 없다", missing.associateWith { listOf("required") })
    return VARIABLE.replace(template) { variables[it.groupValues[1]].toString().let(Regex::escapeReplacement) }
}

/**
 * 프롬프트 판(spec/modules/ai.md 「PromptVersion」). 키의 판이 DB 에 하나도 없으면 첫 실행 때 기본으로 1판을 만든다.
 * 고칠 때는 [publish] 가 새 판을 더하고 그 판만 활성으로 한다.
 */
class Prompts(
    private val em: EntityManager,
    private val transactions: PlatformTransactionManager,
) {
    private val defaults = java.util.concurrent.ConcurrentHashMap<String, DefaultPrompt>()

    fun default(prompt: DefaultPrompt): DefaultPrompt = prompt.also { defaults[it.key] = it }

    private fun activeOrNull(key: String): PromptVersion? =
        em.createQuery("select p from PromptVersion p where p.key = :k and p.active = true order by p.version desc", PromptVersion::class.java)
            .setParameter("k", key).setMaxResults(1).resultList.firstOrNull()

    fun active(key: String): PromptVersion {
        activeOrNull(key)?.let { return it }
        val base = defaults[key]
        val any = em.createQuery("select count(p) from PromptVersion p where p.key = :k", Long::class.javaObjectType).setParameter("k", key).singleResult > 0
        if (base != null && !any) {
            try {
                // 다른 실행이 동시에 1판을 만들 수 있다 — 별도 트랜잭션에서 만들고 부딪히면 아래에서 다시 찾는다.
                TransactionTemplate(transactions).apply { propagationBehavior = TransactionDefinition.PROPAGATION_REQUIRES_NEW }.execute {
                    em.persist(PromptVersion(key = key, version = 1, system = base.system, template = base.template, params = base.params, outputSchema = base.outputSchema, active = true, createdBy = "default", createdAt = KitClock.now()))
                    em.flush()
                }
            } catch (e: DataIntegrityViolationException) {
                // 동시에 다른 실행이 1판을 만들었다
            }
        }
        return activeOrNull(key) ?: throw PromptMissing("활성 판이 없다: $key")
    }

    /** 새 판을 더하고 그 판만 활성으로. 앞 판은 그대로 남는다(앞 실행이 가리킨다). */
    fun publish(key: String, template: String, system: String = "", params: Map<String, Any?> = emptyMap(), outputSchema: Map<String, Any?>? = null, createdBy: String = ""): PromptVersion = TransactionTemplate(transactions).execute {
        val rows = em.createQuery("select p from PromptVersion p where p.key = :k", PromptVersion::class.java)
            .setParameter("k", key).setLockMode(jakarta.persistence.LockModeType.PESSIMISTIC_WRITE).resultList
        val last = rows.maxOfOrNull { it.version } ?: 0
        rows.filter { it.active }.forEach { it.active = false }
        em.flush()
        val created = PromptVersion(key = key, version = last + 1, system = system, template = template, params = params, outputSchema = outputSchema, active = true, createdBy = createdBy, createdAt = KitClock.now())
        em.persist(created)
        em.flush()
        created
    }
}
