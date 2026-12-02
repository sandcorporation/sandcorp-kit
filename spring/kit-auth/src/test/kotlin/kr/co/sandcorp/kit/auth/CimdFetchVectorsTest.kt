package kr.co.sandcorp.kit.auth

import kr.co.sandcorp.kit.conformance.Vectors
import kr.co.sandcorp.kit.core.outbound.Stage
import kr.co.sandcorp.kit.core.outbound.testing.FakeNetwork
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.TestFactory
import tools.jackson.databind.JsonNode
import java.net.InetAddress
import java.net.URI

class CimdFetchVectorsTest {
    private val vector = Vectors.load("auth/cimd-fetch.json")
    private val fixtures = vector.fixtures

    private fun merged(base: JsonNode?, over: JsonNode?): Map<String, Any?> =
        (Vectors.plain(base) as Map<*, *>).entries.associate { it.key as String to it.value } +
            ((over?.let { Vectors.plain(it) } as Map<*, *>?)?.entries?.associate { it.key as String to it.value } ?: emptyMap())

    @TestFactory
    fun cases() = vector.tests(setOf("url", "dns", "replies", "document", "was")) { c ->
        val url = c["url"]?.asString() ?: fixtures.get("url").asString()
        @Suppress("UNCHECKED_CAST")
        val dns = merged(fixtures.get("dns"), c["dns"]) as Map<String, List<String>?>
        val dnsAnswers: Map<String, List<String>?> = dns
        val document = merged(fixtures.get("document"), c["document"])
        val net = FakeNetwork(dns)
        val replies = mutableMapOf<String, JsonNode?>(url to Vectors.MAPPER.readTree("""{"status":200}"""))
        c["replies"]?.properties()?.forEach { replies[it.key] = it.value }
        for ((at, reply) in replies) {
            val answer = dns[URI.create(at).host ?: ""]
            if (answer.isNullOrEmpty()) continue
            val headers = (Vectors.plain(fixtures.get("headers")) as Map<*, *>).entries.associate { it.key as String to it.value as String } +
                ((Vectors.plain(reply!!.get("headers")) as Map<*, *>?)?.entries?.associate { it.key as String to it.value as String } ?: emptyMap())
            net.reply(
                at.replace(Regex("//[^/@]*@"), "//"), ip = answer[0], status = reply.get("status").asInt(), headers = headers,
                body = Vectors.MAPPER.writeValueAsBytes(document) + ByteArray(reply.get("pad_bytes")?.asInt() ?: 0) { ' '.code.toByte() },
                seconds = reply.get("seconds")?.asDouble() ?: 0.1,
                fail = if (reply.get("timeout")?.asBoolean() == true) Stage.CONNECT else null,
                reason = "timeout",
            )
        }
        val expect = c.expect
        val fetcher = CimdFetcher(net.public())
        try {
            val meta = fetcher.metadata(url)
            assertTrue(expect.get("accepted").asBoolean(), "받으면 안 된다")
            assertEquals((document["redirect_uris"] as List<*>), meta.redirectUris)
        } catch (error: CimdRejected) {
            assertFalse(expect.get("accepted").asBoolean(), "받아야 한다: ${error.reason}")
            assertEquals(expect.get("reason").asString(), error.reason)
        }
        val good = mutableSetOf("93.184.215.14", "93.184.215.15")
        if (expect.get("accepted").asBoolean()) dnsAnswers.values.forEach { good += it.orEmpty() }
        val allowed = good.map { InetAddress.getByName(it) }.toSet()
        for (ip in net.connections) { // 막힌 주소로는 연결 자체를 하지 않는다
            check(InetAddress.getByName(ip) in allowed) { "막힌 주소로 연결했다: $ip" }
        }
    }
}
