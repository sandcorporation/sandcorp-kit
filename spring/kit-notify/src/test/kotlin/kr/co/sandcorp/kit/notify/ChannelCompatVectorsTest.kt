package kr.co.sandcorp.kit.notify

import kr.co.sandcorp.kit.conformance.Vectors
import kr.co.sandcorp.kit.core.errors.KitConfigError
import kr.co.sandcorp.kit.core.errors.Transient
import kr.co.sandcorp.kit.core.ext.AccountConfig
import kr.co.sandcorp.kit.core.outbound.Network
import kr.co.sandcorp.kit.core.outbound.Stage
import kr.co.sandcorp.kit.core.outbound.testing.FakeNetwork
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.DynamicTest
import org.junit.jupiter.api.TestFactory
import org.springframework.boot.data.jpa.test.autoconfigure.DataJpaTest
import tools.jackson.databind.JsonNode

/**
 * `core/compat/outbound/solapi.json`·`smtp-channel.json` — 관문 위의 솔라피 어댑터와 SMTP 채널의 실패 분류. 실제 어댑터를 슬롯의 계정 설정으로 만들고
 * 솔라피는 `FakeNetwork`(문서 예시 고정본), 메일은 대본대로 실패하는 전송기로 돌린다.
 */
@DataJpaTest
class ChannelCompatVectorsTest : NotifyHarness() {
    private val recorded = Vectors.path("notify/recorded/solapi")

    @AfterEach
    fun reset() {
        props.adapters = emptyMap()
        NotifyRuntime.network = Network()
        NotifyRuntime.mail = null
    }

    private fun solapiAccounts() {
        props.adapters = mapOf(
            NotifySlots.NAME to mapOf(
                "solapi" to mapOf(
                    "default" to AccountConfig(id = "solapi-test", options = mapOf("API_KEY" to "key", "API_SECRET" to "secret", "PF_ID" to "pf", "SENDER" to "0200000000"), tenants = "*"),
                ),
            ),
        )
    }

    private fun tally(t: kr.co.sandcorp.kit.core.outbox.Tally) = listOf("done" to t.done, "retried" to t.retried, "dead" to t.dead, "unknown" to t.unknown).single { it.second == 1 }.first

    private fun network(case: kr.co.sandcorp.kit.conformance.VectorCase): FakeNetwork {
        val dns = mutableMapOf<String, List<String>?>("api.solapi.com" to listOf("93.184.216.34"))
        case["dns"]?.properties()?.forEach { (host, ips) -> dns[host] = if (ips.isNull) null else ips.toList().map { it.asString() } }
        val net = FakeNetwork(dns)
        fun file(name: String) = java.nio.file.Files.readAllBytes(recorded.resolve(name))
        net.reply("https://api.solapi.com/messages/v4/send-many/detail", body = file("send-many-detail.json"))
        net.reply("https://api.solapi.com/messages/v4/list", body = file("list.json"))
        case["replies"]?.properties()?.forEach { (path, spec) ->
            val body = spec["recorded"]?.let { file(it.asString()) } ?: spec["text"]?.asString()?.toByteArray() ?: ByteArray(0)
            val headers = spec["headers"]?.properties()?.associate { it.key to it.value.asString() } ?: emptyMap()
            val fail = when (spec["fail"]?.asString()) {
                "connect" -> Stage.CONNECT
                "body" -> Stage.BODY
                null -> null
                else -> error("모르는 fail")
            }
            net.reply("https://api.solapi.com$path", status = spec["status"]?.asInt() ?: 200, headers = headers, body = body, fail = fail)
        }
        return net
    }

    @TestFactory
    fun `솔라피 어댑터 — 발송과 상태 조회`(): List<DynamicTest> = Vectors.load("core/compat/outbound/solapi.json").tests(setOf("op", "replies", "dns", "was")) { case ->
        world {
            solapiAccounts()
            val net = network(case)
            NotifyRuntime.network = net.network
            template("t.sms", ChannelKind.SMS, "안녕하세요")
            val expect = case.expect
            if (case["op"]!!.asString() == "send") {
                val message = service.send("t.sms", "010-0000-0001")
                flush()
                val result = worker.runOnce("w")
                assertEquals(expect["tally"].asString(), tally(result), "tally")
                assertEquals(expect["message"].asString(), message(message.id).status, "message")
            } else {
                val channel = resolver.resolve(slot, "sms")
                val got = try {
                    channel.status("M4V20260302090000ABCDEFGHIJKLMNO").name.lowercase()
                } catch (_: Transient) {
                    "transient"
                } catch (_: KitConfigError) {
                    "config"
                }
                assertEquals(expect["result"].asString(), got, "result")
            }
            assertEquals(expect["calls"].asInt(), net.calls.size, "calls")
        }
    }

    private fun mail(fail: JsonNode?, delivered: MutableList<Mail>) = MailTransport { mail ->
        val at = fail?.get("at")?.asString()
        val error = fail?.get("error")?.asString().orEmpty()
        if (at != null && at != "quit") {
            val after = at == "data"
            val word = error.substringBefore(' ')
            val code = error.substringAfter(' ', "0").toInt()
            throw when (word) {
                "refused" -> MailFailure(MailFailure.Kind.REFUSED, after)
                "timeout" -> MailFailure(MailFailure.Kind.TIMEOUT, after)
                "disconnected" -> MailFailure(MailFailure.Kind.DISCONNECTED, after)
                "reply" -> MailFailure(MailFailure.Kind.REPLY, after, code)
                "recipients" -> MailFailure(MailFailure.Kind.RECIPIENTS, after, codes = listOf(code))
                else -> error("모르는 error $error")
            }
        }
        delivered += mail // 접수(250) — QUIT 실패는 전송기가 삼킨다
    }

    @TestFactory
    fun `SMTP 채널 — 실패 분류`(): List<DynamicTest> = Vectors.load("core/compat/outbound/smtp-channel.json").tests(setOf("fail", "was")) { case ->
        world {
            props.adapters = mapOf(NotifySlots.NAME to mapOf("smtp" to mapOf("default" to AccountConfig(id = "smtp-test", options = mapOf("FROM" to "no-reply@example.com"), tenants = "*"))))
            val delivered = mutableListOf<Mail>()
            NotifyRuntime.mail = mail(case["fail"], delivered)
            template("t.mail", ChannelKind.EMAIL, "본문", subject = "제목")
            val message = service.send("t.mail", "a@example.com")
            flush()
            val result = worker.runOnce("w")
            val expect = case.expect
            assertEquals(expect["tally"].asString(), tally(result), "tally")
            assertEquals(expect["message"].asString(), message(message.id).status, "message")
            assertEquals(expect["mails"].asInt(), delivered.size, "mails")
            if (delivered.isNotEmpty()) assertEquals(messageId("t.mail|a@example.com|", "no-reply@example.com"), delivered[0].messageId)
        }
    }
}
