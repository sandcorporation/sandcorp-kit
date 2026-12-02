package kr.co.sandcorp.kit.auth

import kr.co.sandcorp.kit.core.outbound.Limits
import kr.co.sandcorp.kit.core.outbound.OutboundFailed
import kr.co.sandcorp.kit.core.outbound.OutboundRefused
import kr.co.sandcorp.kit.core.outbound.Reply
import kr.co.sandcorp.kit.core.outbound.Transmitter
import kr.co.sandcorp.kit.core.outbound.publicTransmitter
import java.net.URI
import tools.jackson.databind.JsonNode
import tools.jackson.databind.json.JsonMapper

/**
 * CIMD(OAuth Client ID Metadata Document) — `spec/modules/auth.md` 「CIMD」.
 * `client_id` 가 https 주소인 공개 클라이언트는 그 주소의 문서로 정해진다. 문서는 관문 `public` 전송기
 * (`Limits.METADATA`)로만 받는다 — 주소·리다이렉트·크기·시간 검사는 관문이 한다.
 */
class CimdRejected(val reason: String) : RuntimeException(reason)

class Fetched(val document: JsonNode, val maxAge: Int)

class CimdMetadata(val name: String, val redirectUris: List<String>, val maxAge: Int)

class CimdFetcher(private val transmitter: Transmitter = publicTransmitter(Limits.METADATA)) {
    fun fetch(url: String): Fetched {
        val reply = try {
            transmitter.fetch(url, headers = mapOf("Accept" to "application/json"))
        } catch (error: OutboundRefused) {
            throw CimdRejected(reason(error.reason.wire))
        } catch (error: OutboundFailed) {
            throw CimdRejected(reason(error.reason))
        }
        return document(reply)
    }

    private fun document(reply: Reply): Fetched {
        if (reply.status in REDIRECTS && "location" in reply.headers) throw CimdRejected("redirects") // 3번을 넘었다
        if (reply.status != 200) throw CimdRejected("status")
        val type = (reply.headers["content-type"] ?: "").substringBefore(';').trim().lowercase()
        if (type != "application/json") throw CimdRejected("content_type")
        if (reply.body.size > Limits.METADATA.maxBytes) throw CimdRejected("too_large")
        val node = try {
            MAPPER.readTree(reply.body)
        } catch (_: Exception) {
            throw CimdRejected("json")
        }
        if (node == null || !node.isObject) throw CimdRejected("json")
        val cache = (reply.headers["cache-control"] ?: "").lowercase()
        val found = MAX_AGE.find(cache)
        val maxAge = if ("no-store" in cache || found == null) 0 else found.groupValues[1].toLongOrNull() ?: 0L
        return Fetched(node, minOf(maxAge, MAX_CACHE_SECONDS).toInt())
    }

    /** 주소의 문서를 받아 검사한다. 거부는 [CimdRejected]. */
    fun metadata(url: String): CimdMetadata {
        val fetched = fetch(url)
        val document = fetched.document
        if (document.get("client_id")?.takeIf { it.isString }?.asString() != url) throw CimdRejected("client_id")
        val uris = document.get("redirect_uris")?.takeIf { it.isArray }?.toList()?.map { if (it.isString) it.asString() else null }
        if (uris.isNullOrEmpty() || uris.any { it == null || URI.create(it).scheme != "https" }) throw CimdRejected("redirect_uris")
        val method = document.get("token_endpoint_auth_method")
        if (method != null && !(method.isString && method.asString() == "none")) throw CimdRejected("auth_method")
        val name = document.get("client_name")?.takeIf { it.isString }?.asString() ?: url
        return CimdMetadata(name.take(255), uris.filterNotNull(), fetched.maxAge)
    }

    companion object {
        const val MAX_CACHE_SECONDS = 24 * 3600L
        private val REDIRECTS = setOf(301, 302, 303, 307, 308)
        private val MAX_AGE = Regex("max-age\\s*=\\s*(\\d+)")
        private val MAPPER = JsonMapper.builder().build()

        /** 관문 거부·실패 사유 → 보안 기록 사유(호환 벡터 auth/cimd-fetch.json). */
        private val REASONS = mapOf(
            "scheme" to "url", "host" to "url", "userinfo" to "url", "port" to "url",
            "dns" to "dns", "private_address" to "address", "timeout" to "timeout", "saturated" to "timeout",
            "too_large" to "too_large", "encoding" to "encoding",
        )

        fun reason(gate: String): String = REASONS[gate] ?: "connect"
    }
}
