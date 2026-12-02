package kr.co.sandcorp.kit.notify

import kr.co.sandcorp.kit.conformance.Vectors
import kr.co.sandcorp.kit.core.tenancy.TenantRuntime
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.DynamicTest
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.TestFactory
import org.springframework.beans.factory.annotation.Autowired
import org.springframework.boot.data.jpa.test.autoconfigure.DataJpaTest
import org.springframework.jdbc.core.JdbcTemplate
import java.time.Instant

/** `notify/solapi-webhook.json` — 서명·시각 창·테넌트 결속·중복. 위조 통보로 대체 SMS 0건(상태는 조회로만 정한다). */
@DataJpaTest
class SolapiWebhookVectorsTest : NotifyHarness() {
    @Autowired lateinit var jdbc: JdbcTemplate

    private val vector = Vectors.load("notify/solapi-webhook.json")
    private val fixtures = vector.fixtures

    private fun webhook(world: World) = SolapiWebhook(em, transactions, tenants, world.outbox, audit)

    private fun securityReasons(endpointId: String): List<String> =
        jdbc.queryForList("select meta from kit_audit_event where action = 'notify.webhook'").map { it["meta"].toString() }
            .filter { "\"$endpointId\"" in it }.map { Regex("\"reason\"\\s*:\\s*\"([a-z_]+)\"").find(it)!!.groupValues[1] }

    private fun endpoint(secret: String) = WebhookEndpoint(id = kr.co.sandcorp.kit.core.ids.Ulid.next(), provider = "solapi", adapter = "solapi", accountId = "solapi-test", secret = secret)

    @TestFactory
    fun `웹훅 서명과 테넌트와 중복`(): List<DynamicTest> = vector.tests(setOf("provider_result", "tamper", "now_offset", "message_tenant", "repeat")) { case ->
        world {
            val providerId = fixtures["message"]["provider_id"].asString()
            val owner = if (case["message_tenant"]?.asString() == "other") tenants.create("byeol-${System.nanoTime()}", "별").ref() else tenant
            val channel = fake().also { it.results[providerId] = Delivery.valueOf(case["provider_result"]!!.asString().uppercase()) }
            val message = TenantRuntime.with(owner) {
                val template = template("remind", ChannelKind.ALIMTALK, "x", fallback = fixtures["message"]["fallback_template"].asString())
                Message(
                    recipient = "01000000001", channel = ChannelKind.ALIMTALK, template = template, vars = mapOf("student" to "가상 학생"), body = "x",
                    status = MessageStatus.ACCEPTED, providerId = providerId, adapter = "solapi", accountId = "solapi-test",
                    idempotencyKey = "m1", dueAt = start, createdAt = start, acceptedAt = start,
                ).also { em.persist(it) }
            }
            val endpoint = endpoint(if (case["tamper"]?.asString() == "wrong_secret") "other-secret" else fixtures["secret"].asString())
            em.persist(endpoint)
            flush()
            var body = fixtures["body"].asString().toByteArray()
            val headers = mutableMapOf("x-solapi-signature" to fixtures["signature"].asString(), "x-solapi-event-name" to fixtures["event"].asString())
            when (case["tamper"]?.asString()) {
                "body_byte" -> body = String(body).replace("3107", "3108").toByteArray()
                "no_signature" -> headers.remove("x-solapi-signature")
                "legacy_secret_only" -> {
                    headers.remove("x-solapi-signature")
                    headers["x-solapi-secret"] = "0".repeat(40)
                }
            }
            clock.at = Instant.ofEpochSecond(fixtures["t"].asLong() + (case["now_offset"]?.asLong() ?: 0))
            use(channel, "alimtalk", "sms", "lms").use {
                var status = 0
                repeat(case["repeat"]?.asInt() ?: 1) { status = webhook(this).handle(endpoint.id, headers, body).status }
                worker.runOnce("w")
                worker.runOnce("w")
                val expect = case.expect
                assertEquals(expect["http"].asInt(), status, "http")
                assertEquals(expect["status_queries"].asInt(), channel.statusCalls.size, "status_queries")
                TenantRuntime.with(owner) {
                    assertEquals(expect["message"].asString(), message(message.id).status, "message")
                    assertEquals(expect["fallbacks"].asInt().toLong(), em.createQuery("select count(m) from Message m where m.fallbackOf.id = :id", Long::class.javaObjectType).setParameter("id", message.id).singleResult, "fallbacks")
                }
                assertEquals(listOfNotNull(expect["security"]?.takeUnless { it.isNull }?.asString()), securityReasons(endpoint.id), "security")
                assertEquals(if (expect["fallbacks"].asInt() > 0) listOf(ChannelKind.SMS) else emptyList<String>(), channel.sent.map { it.channel })
            }
        }
    }

    @Test
    fun `서명 머리 모양이 틀리면 400 이고 보안 기록`() = world {
        val endpoint = endpoint("s").also { em.persist(it) }
        flush()
        val hook = webhook(this)
        for (header in listOf("t=²,v1=abc", "t=1772409600,v1=가나다", "t=99999999999999999999999,v1=abc")) { // 자릿수 초과도 400 (숫자 변환 오류로 500 이 되지 않는다)
            val answer = hook.handle(endpoint.id, mapOf("x-solapi-signature" to header), "[]".toByteArray())
            assertEquals(400, answer.status, header)
        }
        assertEquals(List(3) { "signature_malformed" }, securityReasons(endpoint.id))
        assertEquals(404, hook.handle("없는-주소", emptyMap(), "[]".toByteArray()).status)
    }

    @Test
    fun `서명 비밀은 봉인해 저장하고 native 로 읽어도 평문이 아니다`() = world {
        run {
            val plain = fixtures["secret"].asString()
            val endpoint = endpoint(plain).also { em.persist(it) }
            flush()
            em.clear()
            val stored = jdbc.queryForObject("select secret from kit_notify_webhookendpoint where id = ?", String::class.java, endpoint.id)!!
            assertTrue(plain !in stored && stored != plain, "열 값이 평문이 아니다")
            assertEquals(plain, em.find(WebhookEndpoint::class.java, endpoint.id).secret, "엔티티로 읽으면 풀린다")
            val providerId = fixtures["message"]["provider_id"].asString()
            val template = template("remind", ChannelKind.ALIMTALK, "x")
            Message(
                recipient = "01000000001", channel = ChannelKind.ALIMTALK, template = template, body = "x", status = MessageStatus.ACCEPTED, providerId = providerId,
                adapter = "solapi", accountId = "solapi-test", idempotencyKey = "m1", dueAt = start, createdAt = start, acceptedAt = start,
            ).also { em.persist(it) }
            flush()
            clock.at = Instant.ofEpochSecond(fixtures["t"].asLong())
            val answer = webhook(this).handle(endpoint.id, mapOf("x-solapi-signature" to fixtures["signature"].asString()), fixtures["body"].asString().toByteArray())
            assertEquals(200, answer.status, "봉인된 비밀로도 서명 검증이 맞는다")
        }
    }

    @Test
    fun `서명 밖 머리 Event-Name 으로는 중복을 못 뚫는다`() = world {
        val endpoint = endpoint(fixtures["secret"].asString()).also { em.persist(it) }
        val providerId = fixtures["message"]["provider_id"].asString()
        val template = template("remind", ChannelKind.ALIMTALK, "x")
        Message(
            recipient = "01000000001", channel = ChannelKind.ALIMTALK, template = template, body = "x", status = MessageStatus.ACCEPTED, providerId = providerId,
            adapter = "solapi", accountId = "solapi-test", idempotencyKey = "m1", dueAt = start, createdAt = start, acceptedAt = start,
        ).also { em.persist(it) }
        flush()
        clock.at = Instant.ofEpochSecond(fixtures["t"].asLong())
        val body = fixtures["body"].asString().toByteArray()
        val hook = webhook(this)
        for (event in listOf("SINGLE-REPORT", "OTHER-EVENT")) {
            hook.handle(endpoint.id, mapOf("x-solapi-signature" to fixtures["signature"].asString(), "x-solapi-event-name" to event), body)
        }
        flush()
        assertEquals(1L, em.createQuery("select count(o) from Outbox o where o.topic = :t", Long::class.javaObjectType).setParameter("t", STATUS_TOPIC).singleResult)
    }
}
