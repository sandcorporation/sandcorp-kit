package kr.co.sandcorp.kit.notify

import kr.co.sandcorp.kit.conformance.Vectors
import kr.co.sandcorp.kit.core.errors.NeedsHuman
import kr.co.sandcorp.kit.core.errors.Rejected
import kr.co.sandcorp.kit.core.errors.Transient
import kr.co.sandcorp.kit.core.ext.AccountRef
import kr.co.sandcorp.kit.core.ext.AdapterSpec
import kr.co.sandcorp.kit.core.outbox.OutboxStatus
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.DynamicTest
import org.junit.jupiter.api.TestFactory
import org.springframework.boot.data.jpa.test.autoconfigure.DataJpaTest
import java.time.Duration

/** 재조회 능력이 없는 채널(`no_lookup`). */
@AdapterSpec(fake = true, capabilities = [TRACKS_DELIVERY], name = "no_lookup")
class NoLookupChannel(options: Map<String, Any?>, account: AccountRef) : FakeChannel(options, account)

/** `core/compat/notify-message/message.json` — `notify.send` 처리기의 send·lookup·failed 가 Message·Outbox 에 남기는 결과(전이표 밖). */
@DataJpaTest
class NotifyMessageContractTest : NotifyHarness() {
    @TestFactory
    fun `Message 보존 계약`(): List<DynamicTest> = Vectors.load("core/compat/notify-message/message.json").tests(setOf("start", "message", "channel", "raise", "sent_before", "pinned", "was", "after")) { case ->
        world {
            val account = AccountRef(slot.name, "fake", "default", "default")
            val channel = (if (case["channel"]?.asString() == "no_lookup") NoLookupChannel(emptyMap(), account) else FakeChannel(emptyMap(), account)).also { it.numbered = true }
            use(channel, "alimtalk", "sms", "lms").use {
                template("remind", ChannelKind.ALIMTALK, "#{student} 님, 내일 수업이 있습니다", fallback = "#{student} 님, 내일 수업")
                val sent = service.send("remind", "01000000001", mapOf("student" to "가상"))
                flush()
                val id = checkNotNull(sent.id)
                val row = row(id)
                when (case["raise"]?.asString()) {
                    "temporary" -> channel.fail += Transient("잠시 바쁨")
                    "permanent" -> channel.fail += Rejected("없는 번호")
                    "uncertain" -> channel.fail += NeedsHuman("응답 없음")
                    null -> Unit
                    else -> error("모르는 raise")
                }
                if (case["sent_before"]?.asBoolean() == true) {
                    channel.sent += Sent("alimtalk", sent.recipient, "", sent.body, sent.idempotencyKey, "p-1")
                }
                when (case["start"]!!.asString()) {
                    "last_attempt" -> em.createQuery("update Outbox o set o.attempts = o.maxAttempts - 1 where o.id = :i").setParameter("i", row.id).executeUpdate()
                    "reclaimed" -> {
                        em.createQuery("update Outbox o set o.status = :s, o.attempts = 1, o.lockedUntil = :l where o.id = :i")
                            .setParameter("s", OutboxStatus.SENDING).setParameter("l", start.minus(Duration.ofDays(1))).setParameter("i", row.id).executeUpdate()
                        em.createQuery("update Message m set m.attempts = 1 where m.id = :i").setParameter("i", id).executeUpdate()
                    }
                    "queued" -> Unit
                    else -> error("모르는 start")
                }
                if (case["pinned"]?.asBoolean() == true) {
                    em.createQuery("update Message m set m.adapter = :a, m.accountId = :c where m.id = :i").setParameter("a", account.adapter).setParameter("c", account.id).setParameter("i", id).executeUpdate()
                }
                case["message"]?.let { em.createQuery("update Message m set m.status = :s where m.id = :i").setParameter("s", it.asString()).setParameter("i", id).executeUpdate() }
                em.clear()
                worker.runOnce("w1")
                flush()
                val message = message(id)
                val expect = case.expect
                assertEquals(expect["message"].asString(), message.status, "message")
                assertEquals(expect["message_attempts"].asInt(), message.attempts, "message_attempts")
                assertEquals(expect["message_error"].asString(), message.error, "message_error")
                assertEquals(expect["outbox"].asString(), row(id).status.name.lowercase(), "outbox")
                assertEquals(expect["sends"].asInt(), channel.sent.size, "sends")
                assertEquals(expect["fallbacks"].asInt().toLong(), em.createQuery("select count(m) from Message m where m.fallbackOf.id = :id", Long::class.javaObjectType).setParameter("id", id).singleResult, "fallbacks")
                assertEquals(expect["failed_signals"].asInt(), events.count { it.startsWith("notify.message.failed:") }, "failed_signals")
            }
        }
    }
}
