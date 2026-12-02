package kr.co.sandcorp.kit.notify

import kr.co.sandcorp.kit.core.clock.KitClock
import kr.co.sandcorp.kit.core.effects.guardEffect
import kr.co.sandcorp.kit.core.errors.KitConfigError
import kr.co.sandcorp.kit.core.errors.NeedsHuman
import kr.co.sandcorp.kit.core.errors.Rejected
import kr.co.sandcorp.kit.core.errors.Transient
import kr.co.sandcorp.kit.core.ext.AccountRef
import kr.co.sandcorp.kit.core.ext.AdapterSpec
import kr.co.sandcorp.kit.core.ext.Health
import kr.co.sandcorp.kit.core.ext.HealthStatus
import kr.co.sandcorp.kit.core.ext.statusHealth
import kr.co.sandcorp.kit.core.outbound.Effect
import kr.co.sandcorp.kit.core.outbound.Limits
import kr.co.sandcorp.kit.core.outbound.Network
import kr.co.sandcorp.kit.core.outbound.OutboundFailed
import kr.co.sandcorp.kit.core.outbound.OutboundRefused
import kr.co.sandcorp.kit.core.outbound.Payload
import kr.co.sandcorp.kit.core.outbound.Reply
import kr.co.sandcorp.kit.core.outbound.Signer
import kr.co.sandcorp.kit.core.outbound.Target
import kr.co.sandcorp.kit.core.outbound.Transmitter
import kr.co.sandcorp.kit.core.outbound.configuredTransmitter
import kr.co.sandcorp.kit.core.outbound.parseOutboundUrl
import java.net.URLEncoder
import java.security.SecureRandom
import java.time.ZoneOffset
import java.time.format.DateTimeFormatter
import javax.crypto.Mac
import javax.crypto.spec.SecretKeySpec

private const val DEFAULT_BASE = "https://api.solapi.com"
private const val SEND_PATH = "/messages/v4/send-many/detail"
private const val LIST_PATH = "/messages/v4/list"
private val DATE: DateTimeFormatter = DateTimeFormatter.ofPattern("yyyy-MM-dd'T'HH:mm:ss'Z'").withZone(ZoneOffset.UTC)
private val RANDOM = SecureRandom()

/** 상태 코드(solapi.com/developers/api/msgstatus): 2000 정상 접수, 3000 이통사 접수(리포트 대기), 4000 수신 완료, 그 밖은 실패. */
private val PENDING_CODES = setOf("2000", "3000")
private const val DELIVERED_CODE = "4000"

private fun hmacHex(key: ByteArray, data: ByteArray): String =
    Mac.getInstance("HmacSHA256").apply { init(SecretKeySpec(key, "HmacSHA256")) }.doFinal(data).joinToString("") { "%02x".format(it) }

/** `HMAC-SHA256 apiKey=…, date=…, salt=…, signature=hex(HMAC(secret, date+salt))`. */
fun solapiAuthHeader(apiKey: String, apiSecret: String, date: String, salt: String): String =
    "HMAC-SHA256 apiKey=$apiKey, date=$date, salt=$salt, signature=${hmacHex(apiSecret.toByteArray(), (date + salt).toByteArray())}"

/** `POST /messages/v4/send-many/detail` 의 메시지 하나 — `sender` 는 계정 `SENDER`. */
fun solapiMessageBody(message: Message, sender: String, pfId: String = ""): Map<String, Any?> {
    val item = linkedMapOf<String, Any?>("to" to address(message), "from" to sender, "text" to message.body)
    when (message.channel) {
        ChannelKind.ALIMTALK -> {
            item["type"] = "ATA"
            item["kakaoOptions"] = mapOf(
                "pfId" to pfId,
                "templateId" to message.template?.kakaoTemplateCode.orEmpty(),
                "variables" to message.vars.mapKeys { "#{${it.key}}" },
                "disableSms" to true,
            )
        }
        ChannelKind.LMS -> {
            item["type"] = "LMS"
            if (message.subject.isNotEmpty()) item["subject"] = message.subject
        }
        else -> item["type"] = "SMS"
    }
    return item
}

/**
 * 솔라피 어댑터 — SMS·LMS·알림톡. 계정 옵션 `API_KEY`·`API_SECRET`·`SENDER`(필수)·`PF_ID`·`BASE_URL`.
 * 호출은 관문 `configured` 전송기로만 — HMAC 서명은 [Signer] 가 발송·조회 요청에만 보낼 때마다 새로.
 * 알림톡은 `disableSms=true`(대행사 자체 대체를 끄고 키트가 대체한다), 예약 발송은 쓰지 않는다(Outbox `due_at`).
 * 사용자 정의 값으로 목록을 거를 수 없어 멱등 키 재조회가 안 된다(능력 `lookup` 없음).
 */
@AdapterSpec(fake = false, capabilities = [TRACKS_DELIVERY], requiredOptions = ["API_KEY", "API_SECRET", "SENDER"], name = "solapi")
class SolapiChannel(options: Map<String, Any?>, account: AccountRef) : ChannelAdapter(options, account) {
    /** 시험이 가짜 네트워크 전송기를 건다. 없으면 계정 옵션으로 만든다. */
    var transport: Transmitter? = null
    var healthTransport: Transmitter? = null

    private val base: String get() = option("BASE_URL").ifEmpty { DEFAULT_BASE }.trimEnd('/')

    override fun health(): Health {
        val url = "$base$LIST_PATH?limit=1"
        return try {
            statusHealth((healthTransport ?: healthTransmitter(options, NotifyRuntime.network)).fetch(url).status)
        } catch (error: OutboundRefused) {
            Health(HealthStatus.DOWN, "관문 거부: ${error.reason.wire}")
        } catch (error: OutboundFailed) {
            Health(HealthStatus.DOWN, "${error.stage.wire}/${error.reason}")
        }
    }

    private fun call(method: String, path: String, body: Map<String, Any?>? = null): Reply = try {
        val sender = transport ?: transmitter(options, NotifyRuntime.network).also { transport = it }
        if (body == null) sender.fetch("$base$path", method) else sender.fetch("$base$path", method, mapOf("Content-Type" to "application/json"), Payload.Json(body))
    } catch (error: OutboundRefused) { // 사설 주소·http·설정 밖 출처는 OUTBOUND.ALLOW·BASE_URL 로 고친다
        throw KitConfigError("솔라피 호출을 관문이 거부했다: ${error.reason.wire}", error)
    }

    override fun send(message: Message): SendResult {
        guardEffect("채널 send")
        val payload = mapOf("messages" to listOf(solapiMessageBody(message, option("SENDER"), option("PF_ID"))))
        val response = try {
            call("POST", SEND_PATH, payload)
        } catch (error: OutboundFailed) {
            if (error.effect == Effect.NONE) throw Transient("연결 실패: ${error.stage.wire}/${error.reason}") // 요청 바이트를 쓰기 전 — 다시 보내도 된다
            throw NeedsHuman("응답 없음: ${error.stage.wire}/${error.reason}")
        }
        if (response.status >= 500 || response.status == 429) throw Transient("HTTP ${response.status}")
        if (response.status >= 400) throw Rejected("HTTP ${response.status}: ${response.text().take(200)}")
        val data = response.json()
        val failed = data["failedMessageList"]
        if (failed != null && failed.isArray && failed.size() > 0) {
            val first = failed[0]
            throw Rejected("${first["statusCode"]?.asString()}: ${first["statusMessage"]?.asString()}")
        }
        val accepted = data["messageList"]
        if (accepted == null || !accepted.isArray || accepted.size() == 0) throw NeedsHuman("접수 목록이 비었다")
        return SendResult(accepted[0]["messageId"].asString())
    }

    override fun lookup(idempotencyKey: String): SendResult? = throw UnsupportedOperationException("솔라피는 멱등 키로 조회할 수 없다")

    override fun status(providerId: String): Delivery {
        guardEffect("채널 status")
        val response = try {
            call("GET", "$LIST_PATH?messageId=${URLEncoder.encode(providerId, Charsets.UTF_8)}")
        } catch (error: OutboundFailed) { // 읽기 — 그 조회만 실패, 메시지 상태는 그대로
            throw Transient("${error.stage.wire}/${error.reason}")
        }
        if (response.status != 200) throw Transient("HTTP ${response.status}")
        // messageList 는 배열이 아니라 messageId 를 키로 하는 객체다.
        val found = response.json()["messageList"]?.get(providerId) ?: return Delivery.PENDING
        val code = found["statusCode"]?.asString().orEmpty()
        return when {
            code == DELIVERED_CODE -> Delivery.DELIVERED
            code in PENDING_CODES -> Delivery.PENDING
            else -> Delivery.FAILED
        }
    }

    companion object {
        private fun signer(options: Map<String, Any?>, targets: Set<Target>): Signer {
            val key = options["API_KEY"]?.toString().orEmpty()
            val secret = options["API_SECRET"]?.toString().orEmpty()
            return Signer(
                { _, _, _ ->
                    val salt = ByteArray(16).also(RANDOM::nextBytes).joinToString("") { "%02x".format(it) }
                    mapOf("Authorization" to solapiAuthHeader(key, secret, DATE.format(KitClock.now()), salt))
                },
                targets,
            )
        }

        private fun baseOf(options: Map<String, Any?>): String = (options["BASE_URL"]?.toString()?.ifEmpty { null } ?: DEFAULT_BASE).trimEnd('/')

        /** 계정 옵션으로 만든 전송기 — `API` 한도, 서명은 발송(POST)·조회(GET) 요청에만. */
        fun transmitter(options: Map<String, Any?>, network: Network = NotifyRuntime.network): Transmitter {
            val send = parseOutboundUrl(baseOf(options) + SEND_PATH)
            val list = parseOutboundUrl(baseOf(options) + LIST_PATH)
            val targets = setOf(Target(send.origin, "POST", send.path), Target(list.origin, "GET", list.path))
            return configuredTransmitter("notify.solapi", listOf(send.origin), Limits.API, listOf(signer(options, targets)), emptyList(), network, NotifyRuntime.allow)
        }

        /** health 전용 — `HEALTH` 한도(3초), 서명은 메시지 목록 GET 에만. */
        fun healthTransmitter(options: Map<String, Any?>, network: Network = NotifyRuntime.network): Transmitter {
            val list = parseOutboundUrl(baseOf(options) + LIST_PATH)
            return configuredTransmitter("notify.solapi/health", listOf(list.origin), Limits.HEALTH, listOf(signer(options, setOf(Target(list.origin, "GET", list.path)))), emptyList(), network, NotifyRuntime.allow)
        }
    }
}
