package kr.co.sandcorp.kit.notify

import kr.co.sandcorp.kit.core.ext.AccountRef
import kr.co.sandcorp.kit.core.ext.AdapterSpec
import kr.co.sandcorp.kit.core.ext.Cardinality
import kr.co.sandcorp.kit.core.ext.KitAdapter
import kr.co.sandcorp.kit.core.ext.KitSlot
import kr.co.sandcorp.kit.core.outbound.Network
import kr.co.sandcorp.kit.core.phone.parsePhone

/** 어댑터 능력 — `lookup`(멱등 키로 다시 조회)·`tracks_delivery`(접수 뒤 전달 확인). */
const val LOOKUP = "lookup"
const val TRACKS_DELIVERY = "tracks_delivery"

/** `status(providerId)` 결과. */
enum class Delivery { PENDING, DELIVERED, FAILED }

data class SendResult(val providerId: String, val accepted: Boolean = true)

/**
 * 채널(Slot `notify.channel` 의 인터페이스). 오류는 코어 갈래로 올린다 — `Transient`(재시도)·`Rejected`(실패)·`NeedsHuman`
 * (보냈는지 모름 → `unknown`).
 */
interface Channel {
    fun send(message: Message): SendResult

    /** 멱등 키로 다시 조회한다(능력 `lookup` 이 있는 채널만). */
    fun lookup(idempotencyKey: String): SendResult? = throw UnsupportedOperationException("이 채널은 멱등 키로 조회할 수 없다")

    fun status(providerId: String): Delivery = throw UnsupportedOperationException("이 채널은 전달 결과를 알 수 없다")
}

/** 어댑터 기반 클래스 — 생성자는 경계가 정한 `(options, account)`. */
abstract class ChannelAdapter(options: Map<String, Any?>, account: AccountRef) : KitAdapter(options, account), Channel

/** 대행사에 넘기는 받는이 — 전화 채널은 `national()`, 그 밖은 저장 값 그대로. */
fun address(message: Message): String =
    if (message.channel in ChannelKind.PHONE) parsePhone(message.recipient).national() else message.recipient

/** `notify.channel` — 종류마다 어댑터(테넌트마다 계정). 알림톡이 최종 실패하면 문자(`sms`)로 대체한다. */
object NotifySlots {
    const val NAME = "notify.channel"

    val CHANNEL: KitSlot<Channel> by lazy {
        KitSlot(
            NAME,
            Channel::class.java,
            fake = "fake",
            adapters = mapOf(
                "smtp" to SmtpChannel::class.java.name,
                "solapi" to SolapiChannel::class.java.name,
                "fake" to FakeChannel::class.java.name,
            ),
            cardinality = Cardinality.KEYED,
            keys = ChannelKind.ALL,
            defaultByKey = mapOf("email" to "smtp", "sms" to "solapi", "lms" to "solapi", "alimtalk" to "solapi"),
            capabilities = setOf(LOOKUP, TRACKS_DELIVERY),
            fallback = mapOf("alimtalk" to "sms"),
            perTenant = true,
        )
    }
}

/**
 * 어댑터가 쓰는 바깥 자원 — 어댑터 생성자는 `(options, account)` 로 고정이라 전송 자원은 여기서 얻는다.
 * 자동 설정이 채우고, 시험은 [kr.co.sandcorp.kit.core.outbound.testing.FakeNetwork] 를 건다.
 */
object NotifyRuntime {
    @Volatile
    var network: Network = Network()

    /** `OUTBOUND.ALLOW` — 배포가 허용한 정확한 출처들. */
    @Volatile
    var allow: () -> Set<String> = { emptySet() }

    /** 웹훅 서명 비밀의 봉인 — 스타터가 `key-encryption-key` 로 건다. 없으면 웹훅 엔드포인트를 만들거나 읽는 순간 설정 오류. */
    @Volatile
    var seal: kr.co.sandcorp.kit.core.crypto.FernetSeal? = null

    /** 메일 전송기(없으면 SMTP 채널은 설정 오류). */
    @Volatile
    var mail: MailTransport? = null
}

