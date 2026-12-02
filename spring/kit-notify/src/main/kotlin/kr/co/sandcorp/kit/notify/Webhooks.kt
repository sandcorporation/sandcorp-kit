package kr.co.sandcorp.kit.notify

import jakarta.persistence.EntityManager
import kr.co.sandcorp.kit.audit.AuditRecorder
import kr.co.sandcorp.kit.core.clock.KitClock
import kr.co.sandcorp.kit.core.errors.Rejected
import kr.co.sandcorp.kit.core.ext.BindingNotAllowed
import kr.co.sandcorp.kit.core.ext.KitProperties
import kr.co.sandcorp.kit.core.ext.KitSlotResolver
import kr.co.sandcorp.kit.core.ids.Ulid
import kr.co.sandcorp.kit.core.outbox.OutboxService
import kr.co.sandcorp.kit.core.tenancy.TenantRuntime
import kr.co.sandcorp.kit.core.tenancy.TenantService
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.transaction.support.TransactionTemplate
import tools.jackson.databind.JsonNode
import tools.jackson.databind.json.JsonMapper
import java.security.MessageDigest
import java.security.SecureRandom
import java.util.Base64
import javax.crypto.Mac
import javax.crypto.spec.SecretKeySpec

/** 웹훅 응답 — 상태 코드와 JSON 본문. */
data class WebhookAnswer(val status: Int, val body: Map<String, Any>)

private const val SIGNATURE_WINDOW = 300L
private const val ACTION = "notify.webhook"
private val MAPPER: JsonMapper = JsonMapper.builder().build()

/** `v1` = HMAC-SHA256(key=hex(SHA1(secret)), msg="<t>.<원본 본문 바이트>"). */
fun webhookSignature(secret: String, t: String, body: ByteArray): String {
    val key = MessageDigest.getInstance("SHA-1").digest(secret.toByteArray()).joinToString("") { "%02x".format(it) }.toByteArray()
    val mac = Mac.getInstance("HmacSHA256").apply { init(SecretKeySpec(key, "HmacSHA256")) }
    return mac.doFinal(t.toByteArray() + '.'.code.toByte().let { byteArrayOf(it) } + body).joinToString("") { "%02x".format(it) }
}

fun parseSignature(header: String): Pair<String, String>? {
    val parts = header.split(",").filter { "=" in it }.associate { it.trim().substringBefore("=") to it.trim().substringAfter("=") }
    val t = parts["t"].orEmpty()
    val v1 = parts["v1"].orEmpty()
    return if (t.isNotEmpty() && v1.isNotEmpty()) t to v1 else null
}

/** `t` 는 ASCII 숫자만, `v1` 은 ASCII 만. */
fun wellFormed(t: String, v1: String): Boolean = t.isNotEmpty() && t.length <= MAX_TIMESTAMP_DIGITS && t.all { it in '0'..'9' } && v1.all { it.code < 128 } // 서명 검증 전에 자릿수·범위를 거른다(숫자 변환 오류가 500 이 되지 않게)

/** 유닉스 초(10자리)·밀리초(13자리)를 넉넉히 받는 상한 — `Long` 변환이 넘치지 않는다. */
private const val MAX_TIMESTAMP_DIGITS = 15

private fun canonical(node: JsonNode): String = when {
    node.isObject -> node.propertyNames().sorted().joinToString(",", "{", "}") { MAPPER.writeValueAsString(it) + ":" + canonical(node.get(it)!!) }
    node.isArray -> (node as Iterable<JsonNode>).joinToString(",", "[", "]") { canonical(it) }
    else -> MAPPER.writeValueAsString(node)
}

private fun digest(item: JsonNode): String =
    MessageDigest.getInstance("SHA-256").digest(canonical(item).toByteArray()).joinToString("") { "%02x".format(it) }.take(32)

/**
 * 솔라피 결과 웹훅(`POST /kit/notify/webhooks/solapi/<엔드포인트 id>/`). 서명(`X-Solapi-Signature: t=…,v1=…`)·시각 창(300초)을 검사하고,
 * 본문의 상태는 **믿지 않는다** — `messageId` 마다 엔드포인트의 (테넌트, 어댑터, 계정) 안에서 메시지를 찾아 `notify.status` 조회 행만 쌓는다.
 */
class SolapiWebhook(
    private val em: EntityManager,
    private val transactions: PlatformTransactionManager,
    private val tenants: TenantService,
    private val outbox: OutboxService,
    private val audit: AuditRecorder? = null,
) {
    private val tx = TransactionTemplate(transactions)

    private class Endpoint(val id: String, val tenantId: String, val adapter: String, val accountId: String, val secret: String)

    private fun endpoint(id: String): Endpoint? {
        // 테넌트 문맥 없이 읽는다 — 엔드포인트가 테넌트를 정한다(필터가 걸리는 JPQL 이 아니라 직접 조회).
        val row = em.createNativeQuery("select tenant_id, adapter, account_id, secret from kit_notify_webhookendpoint where id = :id and provider = 'solapi'")
            .setParameter("id", id).resultList.firstOrNull() as? Array<*> ?: return null
        return Endpoint(id, row[0].toString(), row[1].toString(), row[2].toString(), unsealSecret(row[3].toString())) // 열에는 봉인한 값이 있다
    }

    private fun security(reason: String, endpoint: Endpoint, vararg meta: Pair<String, String>) {
        audit?.recordSecurity(ACTION, reason, meta = mapOf("endpoint" to endpoint.id) + meta, tenantId = endpoint.tenantId)
    }

    private fun error(status: Int, code: String, message: String) = WebhookAnswer(status, mapOf("error" to code, "message" to message, "fields" to emptyMap<String, List<String>>()))

    private fun reject(reason: String, endpoint: Endpoint): WebhookAnswer {
        security(reason, endpoint)
        return error(401, "invalid_signature", "웹훅 서명을 받지 않았다")
    }

    /** [headers] 이름은 소문자로 준다. */
    fun handle(endpointId: String, headers: Map<String, String>, body: ByteArray): WebhookAnswer {
        val endpoint = endpoint(endpointId) ?: return error(404, "not_found", "없는 웹훅 주소")
        val parsed = parseSignature(headers["x-solapi-signature"].orEmpty())
            ?: return reject("signature_missing", endpoint) // 서명이 없거나, 옛 `X-Solapi-Secret` 만 왔다
        val (t, v1) = parsed
        if (!wellFormed(t, v1)) {
            security("signature_malformed", endpoint)
            return error(400, "invalid_args", "서명 머리 모양이 틀렸다")
        }
        if (kotlin.math.abs(KitClock.now().toEpochMilli() / 1000.0 - t.toLong()) > SIGNATURE_WINDOW) return reject("signature_expired", endpoint)
        if (!MessageDigest.isEqual(webhookSignature(endpoint.secret, t, body).toByteArray(), v1.toByteArray())) return reject("signature_invalid", endpoint)
        val events = try {
            MAPPER.readTree(body)?.takeIf { it.isArray }
        } catch (_: RuntimeException) {
            null
        } ?: return error(400, "invalid_args", "본문은 이벤트 배열이다")
        val ref = tenants.byId(endpoint.tenantId)?.ref() ?: return error(404, "not_found", "없는 웹훅 주소")
        TenantRuntime.with(ref) {
            tx.executeWithoutResult {
                for (item in events as Iterable<JsonNode>) {
                    val messageId = if (item.isObject) item.get("messageId")?.asString().orEmpty() else ""
                    // 범위는 (테넌트, 어댑터, 계정 ID, provider_id) — 다른 계정 기록에 붙지 않는다
                    val message = if (messageId.isNotEmpty() && endpoint.accountId.isNotEmpty()) {
                        em.createQuery("select m from Message m where m.providerId = :p and m.adapter = :a and m.accountId = :c", Message::class.java)
                            .setParameter("p", messageId).setParameter("a", endpoint.adapter).setParameter("c", endpoint.accountId).resultList.firstOrNull()
                    } else {
                        null
                    }
                    if (message == null) {
                        security("unknown_message", endpoint, "message_id" to messageId.take(100))
                        continue
                    }
                    // 서명된 본문 항목만으로 — 서명 밖 머리(Event-Name)로 중복을 못 뚫게
                    outbox.enqueue(STATUS_TOPIC, mapOf("message_id" to message.id, "step" to WEBHOOK_STEP), "webhook:${endpoint.id}:$messageId:${digest(item)}")
                }
            }
        }
        return WebhookAnswer(200, mapOf("status" to "ok"))
    }
}

/** 웹훅 엔드포인트 만들기 — (테넌트, 어댑터, 계정 ID)에 묶인다. 비밀은 키트가 무작위로 만든다(대행사 등록 때 넣는다). */
class WebhookEndpoints(
    private val em: EntityManager,
    private val resolver: KitSlotResolver,
    private val props: KitProperties,
) {
    /**
     * 지금 테넌트의 웹훅 주소 하나. 계정을 주지 않으면 지금 바인딩에서 그 어댑터를 쓰는 첫 키의 계정, 없으면 그 어댑터 설정 계정이
     * 하나일 때만(아니면 400 `invalid_binding`). 그 계정의 `tenants` 밖 테넌트에도 내주지 않는다.
     */
    fun register(provider: String = "solapi", adapter: String? = null, accountId: String? = null): WebhookEndpoint {
        val wanted = adapter ?: provider
        var resolvedAccount = accountId
        if (resolvedAccount == null) {
            val slot = NotifySlots.CHANNEL
            val aliases = (slot.keys ?: emptySet()).sorted().map { resolver.describe(slot, it) }.filter { it.adapter == wanted }.map { it.account }
                .ifEmpty { props.adapters[slot.name]?.get(wanted)?.keys?.toList()?.takeIf { it.size == 1 } ?: emptyList() }
            val alias = aliases.firstOrNull() ?: throw Rejected.at("adapter", "invalid_binding", "지금 바인딩·설정에 어댑터 '$wanted' 계정이 없다")
            val account = props.adapters[slot.name]?.get(wanted)?.get(alias) ?: throw Rejected.at("adapter", "invalid_binding", "어댑터 '$wanted' 계정 '$alias' 설정이 없다")
            val ref = kr.co.sandcorp.kit.core.ext.AccountRef(slot.name, wanted, alias, account.id.orEmpty())
            try {
                resolver.admitTenant(slot, ref, TenantRuntime.current().id, "webhook")
            } catch (error: BindingNotAllowed) {
                throw Rejected.at("adapter", "invalid_binding", error.message.orEmpty())
            }
            resolvedAccount = account.id.orEmpty()
        }
        val secret = ByteArray(32).also(SecureRandom()::nextBytes).let { Base64.getUrlEncoder().withoutPadding().encodeToString(it) }
        return WebhookEndpoint(id = Ulid.next(), provider = provider, adapter = wanted, accountId = checkNotNull(resolvedAccount), secret = secret).also { em.persist(it) }
    }
}
