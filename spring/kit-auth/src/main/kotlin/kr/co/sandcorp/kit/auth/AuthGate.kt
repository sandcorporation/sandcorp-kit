package kr.co.sandcorp.kit.auth

import kr.co.sandcorp.kit.core.outbound.Credential
import kr.co.sandcorp.kit.core.outbound.Limits
import kr.co.sandcorp.kit.core.outbound.Network
import kr.co.sandcorp.kit.core.outbound.OutboundRefused
import kr.co.sandcorp.kit.core.outbound.Reply
import kr.co.sandcorp.kit.core.outbound.Target
import kr.co.sandcorp.kit.core.outbound.Transmitter
import kr.co.sandcorp.kit.core.outbound.configuredTransmitter
import kr.co.sandcorp.kit.core.outbound.parseOutboundUrl
import kr.co.sandcorp.kit.core.outbound.publicTransmitter

/** auth 의 바깥 호출(소셜·JWKS·CIMD)이 쓰는 전송기 발급소 — 모두 core 관문을 거친다. 스타터는 `OutboundGate` 로 구현한다. */
interface AuthGate {
    fun public(limits: Limits = Limits.METADATA): Transmitter

    fun configured(
        name: String,
        origins: Collection<String>,
        limits: Limits,
        credentials: List<Credential> = emptyList(),
        bearerTo: Collection<Target> = emptyList(),
    ): Transmitter

    /** JWKS 받기 — [url] 이 issuer 와 같은 출처면 그 출처 `configured`(자격증명 없음), 다르면 `public`. 한도는 둘 다 `METADATA`. */
    fun jwks(url: String, issuer: String): Transmitter {
        val origin = originOf(url)
        return if (origin != null && origin == originOf(issuer)) configured("auth.jwks/$origin", listOf(origin), Limits.METADATA) else public(Limits.METADATA)
    }

    private fun originOf(url: String): String? = try {
        parseOutboundUrl(url).origin
    } catch (_: OutboundRefused) {
        null
    }
}

/** [Network] 위의 [AuthGate] — 시험(`FakeNetwork.network`)과 관문 기본. */
class NetworkGate(private val network: Network = Network(), private val allow: () -> Set<String> = { emptySet() }) : AuthGate {
    override fun public(limits: Limits): Transmitter = publicTransmitter(limits, network)

    override fun configured(name: String, origins: Collection<String>, limits: Limits, credentials: List<Credential>, bearerTo: Collection<Target>): Transmitter =
        configuredTransmitter(name, origins, limits, credentials, bearerTo, network, allow)
}

/** 200 과 JSON 객체만 받는다. 상태·모양이 틀리면 [IllegalStateException]. */
@Suppress("UNCHECKED_CAST")
fun readJsonObject(reply: Reply): Map<String, Any?> {
    check(reply.status == 200) { "상태 ${reply.status}" }
    val payload = Jwt.MAPPER.readValue(reply.body, Any::class.java)
    check(payload is Map<*, *>) { "응답이 객체가 아니다" }
    return payload as Map<String, Any?>
}
