package kr.co.sandcorp.kit.notify

import kr.co.sandcorp.kit.core.errors.InvalidArgs
import kr.co.sandcorp.kit.core.phone.InvalidPhone
import kr.co.sandcorp.kit.core.errors.NeedsHuman
import kr.co.sandcorp.kit.core.errors.NotFound
import kr.co.sandcorp.kit.core.errors.Rejected
import kr.co.sandcorp.kit.core.errors.Transient
import kr.co.sandcorp.kit.core.outbox.OutboxStatus
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertSame
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.assertThrows
import org.springframework.boot.data.jpa.test.autoconfigure.DataJpaTest
import java.time.Duration
import java.time.Instant

/** 알림 쌓기·정책·발송·재조회·전달 확인·대체 발송(`spec/modules/notify.md`). */
@DataJpaTest
class NotifyServiceTest : NotifyHarness() {
    private fun statusRows(world: World): List<Pair<String, Instant>> =
        em.createQuery("select o from Outbox o where o.topic = :t order by o.dueAt", kr.co.sandcorp.kit.core.outbox.Outbox::class.java)
            .setParameter("t", STATUS_TOPIC).resultList.map { it.idempotencyKey to it.dueAt }

    @Test
    fun `쌓기는 Message 와 Outbox 행을 함께 쓰고 같은 키는 앞 행을 돌려준다`() = world {
        template("booking.confirmed", ChannelKind.EMAIL, "#{name} 님 예약 확정", subject = "확정")
        val first = service.send("booking.confirmed", "a@example.com", mapOf("name" to "민수"), related = Related("example.booking", "7"))
        val again = service.send("booking.confirmed", "a@example.com", mapOf("name" to "민수"), related = Related("example.booking", "7"))
        assertSame(first, again)
        assertEquals("민수 님 예약 확정", first.body)
        assertEquals(MessageStatus.QUEUED, first.status)
        assertEquals("booking.confirmed|a@example.com|example.booking:7", first.idempotencyKey)
        assertEquals(OutboxStatus.PENDING, row(first.id).status)
        val other = service.send("booking.confirmed", "a@example.com", mapOf("name" to "민수"), related = Related("example.booking", "8"))
        assertTrue(other.id != first.id)
    }

    @Test
    fun `전화 채널은 받는이를 canonical 로 저장하고 다른 모양으로 다시 불러도 같은 행`() = world {
        template("t.sms", ChannelKind.SMS, "안녕")
        val a = service.send("t.sms", "010-1234-5678")
        val b = service.send("t.sms", "+82 10 1234 5678")
        val c = service.send("t.sms", "01012345678")
        assertEquals("+821012345678", a.recipient)
        assertSame(a, b)
        assertSame(a, c)
    }

    @Test
    fun `못 읽는 번호와 정책 밖 번호는 행을 쓰지 않고 거부`() = world {
        template("t.sms", ChannelKind.SMS, "안녕")
        assertThrows<InvalidPhone> { service.send("t.sms", "12345") }
        val landline = assertThrows<InvalidPhone> { service.send("t.sms", "02-123-4567") }
        assertEquals("not_mobile", landline.extra["reason"])
        assertEquals(0L, em.createQuery("select count(m) from Message m", Long::class.javaObjectType).singleResult)
        assertEquals(0L, em.createQuery("select count(o) from Outbox o", Long::class.javaObjectType).singleResult)
    }

    @Test
    fun `빠진 변수와 없는 템플릿과 승인 안 된 알림톡`() = world {
        template("t.email", ChannelKind.EMAIL, "#{a} #{b}", subject = "s")
        template("t.ata", ChannelKind.ALIMTALK, "x", approved = false)
        val missing = assertThrows<InvalidArgs> { service.send("t.email", "a@example.com", mapOf("a" to "1")) }
        assertEquals(mapOf("vars.b" to listOf("required")), missing.fields)
        assertThrows<NotFound> { service.send("t.none", "a@example.com") }
        val ata = assertThrows<InvalidArgs> { service.send("t.ata", "010-1234-5678") }
        assertEquals(mapOf("template" to listOf("not_approved")), ata.fields)
        assertEquals(0L, em.createQuery("select count(m) from Message m", Long::class.javaObjectType).singleResult)
    }

    @Test
    fun `광고는 동의와 밤 시간과 수신 거부를 거르고 안내 문구를 붙인다`() = world {
        template("t.ad", ChannelKind.EMAIL, "할인", subject = "광고", purpose = Purpose.AD)
        val noon = Instant.parse("2026-03-02T03:00:00Z") // 서울 12:00
        val night = Instant.parse("2026-03-02T13:00:00Z") // 서울 22:00
        assertEquals(mapOf("consent" to listOf("required")), assertThrows<InvalidArgs> { service.send("t.ad", "a@example.com", dueAt = noon) }.fields)
        assertEquals(mapOf("due_at" to listOf("ad_night")), assertThrows<InvalidArgs> { service.send("t.ad", "a@example.com", dueAt = night, consent = true) }.fields)
        service.optOut("b@example.com")
        assertEquals(mapOf("to" to listOf("opted_out")), assertThrows<InvalidArgs> { service.send("t.ad", "b@example.com", dueAt = noon, consent = true) }.fields)
        val sent = service.send("t.ad", "a@example.com", dueAt = noon, consent = true)
        assertEquals("(광고)할인\n무료수신거부 0800000000", sent.body)
    }

    @Test
    fun `수신 거부는 번호의 다른 모양을 한 행으로 합치고 못 읽는 번호는 거부`() = world {
        val a = service.optOut("010-1234-5678")
        val b = service.optOut("+821012345678")
        assertSame(a, b)
        assertEquals("+821012345678", a.recipient)
        assertTrue(service.optedOut("01012345678"))
        assertThrows<InvalidPhone> { service.optOut("abc") }
    }

    @Test
    fun `워커가 보내면 accepted 이고 계정이 고정되며 사건이 나간다`() = world {
        template("t.mail", ChannelKind.EMAIL, "본문", subject = "제목")
        val channel = fake()
        use(channel).use {
            val message = service.send("t.mail", "a@example.com")
            flush()
            val tally = worker.runOnce("w1")
            assertEquals(1, tally.done)
            val now = message(message.id)
            assertEquals(MessageStatus.ACCEPTED, now.status)
            assertEquals("fake-1", now.providerId)
            assertEquals("fake", now.adapter)
            assertEquals("default", now.accountId)
            assertEquals(1, now.attempts)
            assertEquals(listOf("notify.message.sent:${message.id}"), events)
            assertEquals(listOf("제목"), channel.sent.map { it.subject })
        }
    }

    @Test
    fun `일시 오류는 queued 로 돌아가 다시 보내고 영구 오류는 failed`() = world {
        template("t.mail", ChannelKind.EMAIL, "본문", subject = "s")
        val channel = fake().also { it.fail += Transient("잠시 바쁨") }
        use(channel).use {
            val message = service.send("t.mail", "a@example.com")
            flush()
            assertEquals(1, worker.runOnce("w1").retried)
            assertEquals(MessageStatus.QUEUED, message(message.id).status)
            assertEquals("잠시 바쁨", message(message.id).error)
            advanceMs(60_000)
            assertEquals(1, worker.runOnce("w1").done)
            assertEquals(MessageStatus.ACCEPTED, message(message.id).status)
            assertEquals(2, message(message.id).attempts)

            channel.fail += Rejected("없는 주소")
            val second = service.send("t.mail", "b@example.com")
            flush()
            assertEquals(1, worker.runOnce("w1").dead)
            assertEquals(MessageStatus.FAILED, message(second.id).status)
            assertEquals("없는 주소", message(second.id).error)
            assertTrue("notify.message.failed:${second.id}" in events)
        }
    }

    @Test
    fun `보냈는지 모르면 unknown 이고 대체 발송이 없다`() = world {
        template("t.ata", ChannelKind.ALIMTALK, "x", fallback = "대체 문구")
        val channel = fake().also { it.fail += NeedsHuman("응답 없음") }
        use(channel).use {
            val message = service.send("t.ata", "010-1234-5678")
            flush()
            assertEquals(1, worker.runOnce("w1").unknown)
            assertEquals(MessageStatus.UNKNOWN, message(message.id).status)
            assertEquals(OutboxStatus.UNKNOWN, row(message.id).status)
            assertEquals(1L, em.createQuery("select count(m) from Message m", Long::class.javaObjectType).singleResult)
        }
    }

    @Test
    fun `알림톡이 영구 실패하면 대체 문자를 한 번만 쌓고 90바이트 넘으면 LMS`() = world {
        template("t.ata", ChannelKind.ALIMTALK, "x", fallback = "#{name} 님 내일 수업")
        val channel = fake().also { it.fail += Rejected("카카오 미사용자") }
        use(channel).use {
            val message = service.send("t.ata", "010-1234-5678", mapOf("name" to "민수"))
            flush()
            worker.runOnce("w1")
            val fallbacks = em.createQuery("select m from Message m where m.fallbackOf is not null", Message::class.java).resultList
            assertEquals(1, fallbacks.size)
            assertEquals(ChannelKind.SMS, fallbacks[0].channel)
            assertEquals("민수 님 내일 수업", fallbacks[0].body)
            assertEquals("fallback:${message.id}", fallbacks[0].idempotencyKey)
            assertEquals(MessageStatus.FAILED, message(message.id).status)
            assertEquals(delivery.fallBack(message(message.id))?.id, null) // 이미 대체했다
        }
    }

    @Test
    fun `보낸 뒤 완료 기록 전에 죽으면 다음 워커가 재조회로 한 통만`() = world {
        template("t.mail", ChannelKind.EMAIL, "본문", subject = "s")
        val channel = fake().also { it.crashAfterSend = 1 }
        use(channel).use {
            val message = service.send("t.mail", "a@example.com")
            flush()
            assertThrows<SimulatedCrash> { worker.runOnce("w1") }
            assertEquals(MessageStatus.SENDING, message(message.id).status)
            advanceMs(5 * 60_000 + 1)
            val tally = worker.runOnce("w2")
            assertEquals(1, tally.done)
            assertEquals(1, channel.sent.size)
            assertEquals(MessageStatus.ACCEPTED, message(message.id).status)
            assertEquals("fake-1", message(message.id).providerId)
        }
    }

    @Test
    fun `접수 뒤 10분에 상태를 조회하고 delivered 로 끝낸다`() = world {
        template("t.mail", ChannelKind.EMAIL, "본문", subject = "s")
        val channel = fake()
        use(channel).use {
            val message = service.send("t.mail", "a@example.com")
            flush()
            worker.runOnce("w1")
            assertEquals(listOf("status:${message.id}:0"), statusRows(this).map { it.first })
            assertEquals(start.plus(Duration.ofMinutes(10)), statusRows(this)[0].second)
            channel.results["fake-1"] = Delivery.PENDING
            advanceMs(10 * 60_000)
            worker.runOnce("w1")
            assertEquals(MessageStatus.ACCEPTED, message(message.id).status)
            assertEquals(listOf(10L, 30L), statusRows(this).map { Duration.between(start, it.second).toMinutes() })
            channel.results["fake-1"] = Delivery.DELIVERED
            advanceMs(20 * 60_000)
            worker.runOnce("w1")
            assertEquals(MessageStatus.DELIVERED, message(message.id).status)
            assertTrue(message(message.id).deliveredAt != null)
            assertTrue("notify.message.delivered:${message.id}" in events)
        }
    }

    @Test
    fun `1440분째에도 pending 이면 unknown`() = world {
        template("t.mail", ChannelKind.EMAIL, "본문", subject = "s")
        use(fake()).use {
            val message = service.send("t.mail", "a@example.com")
            flush()
            worker.runOnce("w1")
            for (minutes in STATUS_AFTER_MINUTES) {
                advanceMs(minutes * 60_000 + 1)
                worker.runOnce("w1")
            }
            assertEquals(MessageStatus.UNKNOWN, message(message.id).status)
        }
    }

    @Test
    fun `예약 취소와 변경은 queued 이고 워커가 집기 전일 때만`() = world {
        template("t.mail", ChannelKind.EMAIL, "본문", subject = "s")
        use(fake()).use {
            val later = start.plus(Duration.ofHours(24))
            val a = service.send("t.mail", "a@example.com", dueAt = later)
            val b = service.send("t.mail", "b@example.com", dueAt = later)
            flush()
            val moved = service.reschedule(message(a.id), later.plus(Duration.ofHours(1)))
            assertEquals(later.plus(Duration.ofHours(1)), moved.dueAt)
            flush()
            assertEquals(later.plus(Duration.ofHours(1)), row(a.id).dueAt)
            service.cancel(message(b.id))
            flush()
            assertEquals(MessageStatus.CANCELLED, message(b.id).status)
            assertEquals(OutboxStatus.DONE, row(b.id).status)
            assertThrows<MessageNotQueued> { service.cancel(message(b.id)) }
            advanceMs(48 * 3600_000L)
            worker.runOnce("w1")
            assertEquals(MessageStatus.ACCEPTED, message(a.id).status)
            assertNull(message(b.id).acceptedAt)
            assertEquals("message_not_queued", assertThrows<MessageNotQueued> { service.reschedule(message(a.id), later) }.code)
        }
    }
}
