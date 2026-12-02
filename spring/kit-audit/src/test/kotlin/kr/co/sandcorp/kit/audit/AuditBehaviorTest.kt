package kr.co.sandcorp.kit.audit

import jakarta.persistence.EntityManager
import kr.co.sandcorp.kit.core.errors.InsufficientScope
import kr.co.sandcorp.kit.core.errors.KitConfigError
import kr.co.sandcorp.kit.core.tenancy.Principal
import kr.co.sandcorp.kit.core.tenancy.PrincipalKind
import kr.co.sandcorp.kit.core.tenancy.TenantRef
import kr.co.sandcorp.kit.core.tenancy.TenantRuntime
import kr.co.sandcorp.kit.core.tenancy.Via
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertNotNull
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.BeforeEach
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.assertThrows
import org.springframework.beans.factory.annotation.Autowired
import org.springframework.boot.data.jpa.test.autoconfigure.DataJpaTest
import org.springframework.jdbc.core.JdbcTemplate
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.transaction.annotation.Propagation
import org.springframework.transaction.annotation.Transactional
import org.springframework.transaction.support.TransactionTemplate
import javax.sql.DataSource

/** 두 저장 경로·추적(diff)·해시 사슬·이력 — 감사의 동작 규약(spec/modules/audit.md). */
@DataJpaTest
@Transactional(propagation = Propagation.NOT_SUPPORTED)
@Suppress("UNCHECKED_CAST")
class AuditBehaviorTest {
    @Autowired lateinit var em: EntityManager

    @Autowired lateinit var transactions: PlatformTransactionManager

    @Autowired lateinit var dataSource: DataSource

    @Autowired lateinit var recorder: AuditRecorder

    @Autowired lateinit var tracking: AuditTracking

    @Autowired lateinit var history: AuditHistory

    @Autowired lateinit var verifier: AuditVerifier

    @Autowired lateinit var props: AuditProperties

    private val jdbc by lazy { JdbcTemplate(dataSource) }
    private val tenant = TenantRef("01JB0000000000000000000T01", "t1")
    private val teacher = Principal("kit:session", "7", PrincipalKind.USER, Via.WEB, userId = "7", tenantId = tenant.id, scopes = setOf("audit.read"), display = "teacher")

    private fun tx(block: () -> Unit) = TransactionTemplate(transactions).executeWithoutResult { block() }

    @BeforeEach
    fun setUp() {
        jdbc.update("delete from kit_audit_event")
        jdbc.update("delete from kit_audit_chain_head")
        jdbc.update("delete from kit_testapp_note")
        tracking.track(Note::class.java, listOf("title", "body", "token"), label = "note")
        props.hashChain = false
    }

    @AfterEach
    fun tearDown() {
        TenantRuntime.reset()
        props.hashChain = false
    }

    private fun rows(kind: String? = null) = jdbc.queryForList("select * from kit_audit_event where (? is null or kind = ?) order by at, id", kind, kind)

    private fun json(text: Any?): Map<String, Any?> = AuditRecorder.MAPPER.readValue(text.toString(), Map::class.java) as Map<String, Any?>

    private fun <T> asTeacher(block: () -> T): T = TenantRuntime.with(tenant) { AuditContexts.with(teacher, "req-1", "192.0.2.10", block = block) }

    @Test
    fun `저장하면 바뀐 필드만 업무 감사로 남고 비밀은 별표다`() {
        val id = asTeacher {
            var created = 0L
            tx { Note(null, tenant.id, "제목", "내용", "s3cret").also { em.persist(it); created = 0 } }
            jdbc.queryForObject("select id from kit_testapp_note", Long::class.java)!!.also { created = it }
        }
        asTeacher { tx { em.find(Note::class.java, id).body = "창가 자리" } }
        val change = rows("change")
        assertEquals(listOf("note.created", "note.updated"), change.map { it["action"] })
        assertEquals(mapOf("body" to listOf("내용", "창가 자리")), json(change[1]["changes"]))
        assertEquals(listOf("***", "***"), json(change[0]["changes"])["token"])
        assertEquals("teacher", change[1]["actor_display"])
        assertEquals("web", change[1]["via"])
        assertEquals("req-1", change[1]["request_id"])
        assertEquals(tenant.id, change[1]["tenant_id"])
        assertEquals(id.toString(), change[1]["target_id"])
    }

    @Test
    fun `바뀐 것이 없으면 행을 쓰지 않는다`() {
        val id = asTeacher { tx { em.persist(Note(null, tenant.id, "제목", "내용", "t")) }; jdbc.queryForObject("select id from kit_testapp_note", Long::class.java)!! }
        val before = rows("change").size
        asTeacher { tx { em.find(Note::class.java, id).title = "제목" } }
        assertEquals(before, rows("change").size)
    }

    @Test
    fun `업무가 롤백되면 업무 감사도 없고 그 안의 권한 거부는 보안 기록 한 건이 남는다`() {
        asTeacher {
            runCatching {
                tx {
                    em.persist(Note(null, tenant.id, "롤백", "내용", "t"))
                    em.flush()
                    throw recorder.deny("booking.confirm")
                }
            }
        }
        assertTrue(rows("change").isEmpty(), "롤백된 업무 감사는 없다")
        val security = rows("security")
        assertEquals(1, security.size)
        assertEquals("booking.confirm", security[0]["action"])
        assertEquals("denied", security[0]["result"])
        assertTrue(security[0]["meta"].toString().contains("scope"))
    }

    @Test
    fun `같은 요청의 같은 거부는 한 건이다`() {
        asTeacher {
            repeat(3) { recorder.deny("booking.confirm") }
            recorder.deny("booking.cancel")
        }
        assertEquals(2, rows("security").size)
        assertNull(AuditContexts.current())
    }

    @Test
    fun `서비스가 남긴 거부는 응답 때 다시 남지 않는다`() {
        asTeacher {
            val error = recorder.deny("booking.confirm")
            recorder.onErrorAnswered(error)
        }
        assertEquals(1, rows("security").size)
    }

    @Test
    fun `출처는 주체의 via 다`() {
        val mcp = teacher.copy(via = Via.MCP)
        TenantRuntime.with(tenant) { AuditContexts.with(mcp, "r2") { recorder.recordChange("note.touched", "note", "1") } }
        assertEquals("mcp", rows("change").single()["via"])
    }

    @Test
    fun `NUL 이 든 값도 감사 행은 빠지지 않는다`() {
        TenantRuntime.with(tenant) { recorder.recordChange("note.updated", "note", "1", mapOf("title" to ("a\u0000b" to "c")), mapOf("k\u0000" to "v\u0000")) }
        val row = rows("change").single()
        assertEquals(mapOf("title" to listOf("a\\u0000b", "c")), json(row["changes"]))
        assertEquals(mapOf("k\\u0000" to "v\\u0000"), json(row["meta"]))
    }

    @Test
    fun `해시 사슬을 켜면 행이 이어지고 끊기면 알아낸다`() {
        props.hashChain = true
        TenantRuntime.with(tenant) {
            AuditContexts.with(teacher, "r") {
                repeat(3) { tx { recorder.recordChange("note.touched", "note", "$it", mapOf("n" to (it to it + 1))) } }
                recorder.deny("note.read")
            }
        }
        val chains = verifier.verify().associateBy { it.name }
        assertEquals(setOf("change:${tenant.id}", "security:${tenant.id}"), chains.keys)
        assertEquals(3L, chains["change:${tenant.id}"]!!.count)
        assertNull(chains.values.firstNotNullOfOrNull { it.broken })
        jdbc.update("update kit_audit_event set action = 'x.y' where chain_seq = 2 and kind = 'change'")
        val tampered = verifier.verify("change:${tenant.id}").single().broken
        assertNotNull(tampered)
        assertTrue(tampered!!.reason.contains("바뀌었다"))
        jdbc.update("delete from kit_audit_event where chain_seq = 3 and kind = 'change'")
        assertNotNull(verifier.verify("change:${tenant.id}").single().broken)
    }

    @Test
    fun `이력은 문맥 테넌트의 변경 행만 오래된 것부터 낸다`() {
        val id = asTeacher { tx { em.persist(Note(null, tenant.id, "제목", "내용", "t")) }; jdbc.queryForObject("select id from kit_testapp_note", Long::class.java)!! }
        asTeacher { tx { em.find(Note::class.java, id).body = "창가 자리" } }
        val items = TenantRuntime.with(tenant) { history.history("note", id.toString(), setOf("audit.read")) }
        assertEquals(listOf("note.created", "note.updated"), items.map { it.action })
        assertEquals(listOf("내용", "창가 자리"), items[1].changes["body"])
        assertEquals("teacher", items[1].actor["display"])
        val other = TenantRuntime.with(TenantRef("01JB0000000000000000000T02", "t2")) { history.history("note", id.toString(), emptySet()) }
        assertTrue(other.isEmpty())
        assertThrows<kr.co.sandcorp.kit.core.errors.NotFound> { TenantRuntime.with(tenant) { history.history("nope", "1", emptySet()) } }
    }

    @Test
    fun `추적 선언은 기본 거부다`() {
        assertThrows<KitConfigError> { tracking.track(Note::class.java, emptyList()) }
        assertThrows<KitConfigError> { tracking.track(Note::class.java, listOf("title"), exclude = listOf("body")) }
        assertThrows<KitConfigError> { tracking.track(Note::class.java, listOf("title"), exclude = listOf("title")) }
        assertThrows<KitConfigError> { tracking.track(Note::class.java, listOf("nope")) }
        assertThrows<InsufficientScope> { throw recorder.deny("x.y") }
    }
}
