package kr.co.sandcorp.kit.core.outbound

import java.io.ByteArrayOutputStream
import java.io.IOException
import java.io.InputStream
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.Socket
import java.net.SocketTimeoutException
import java.util.concurrent.ArrayBlockingQueue
import java.util.concurrent.ExecutionException
import java.util.concurrent.Future
import java.util.concurrent.RejectedExecutionException
import java.util.concurrent.ThreadPoolExecutor
import java.util.concurrent.TimeUnit
import java.util.concurrent.TimeoutException
import javax.net.ssl.SNIHostName
import javax.net.ssl.SSLContext
import javax.net.ssl.SSLSocket

// 전송 층 — 해석기·해석 풀·연결기·단조 마감·한도. 소켓을 쓰는 키트의 유일한 자리.
// 이음매 둘: [Resolver](이름 → 주소들)와 [Connector](검사한 IP 로 연결해 요청 하나). 시험은 `FakeNetwork` 가 둘을 함께 바꾼다.

/**
 * [connect] 연결 상한 초, [total] DNS 부터 본문 끝까지 단조 마감 초, [maxBytes] 본문, [redirects] `public` 의 GET·HEAD 만 따르는 수.
 */
data class Limits(val connect: Double, val total: Double, val maxBytes: Int, val redirects: Int = 0) {
    companion object {
        val METADATA = Limits(3.0, 5.0, 64 * 1024, 3)
        val API = Limits(3.0, 30.0, 1024 * 1024, 0)
        val LLM = Limits(5.0, 120.0, 8 * 1024 * 1024, 0)
        val HEALTH = Limits(3.0, 3.0, 64 * 1024, 0)
    }
}

/** (호스트, 포트) → IP 문자열들. 이름이 없으면 [IOException]. */
fun interface Resolver {
    fun resolve(host: String, port: Int): List<String>
}

val SYSTEM_RESOLVER = Resolver { host, _ -> InetAddress.getAllByName(host).map { it.hostAddress } }

/** 프로세스 공유 해석 풀 — 동시 실행 [threads], 대기 [queue]. 자리가 없으면 기다리지 않고 `OutboundFailed(resolve, none, saturated)`. */
class ResolverPool(val threads: Int = 8, val queue: Int = 32) {
    private val executor = ThreadPoolExecutor(
        threads, threads, 30, TimeUnit.SECONDS, ArrayBlockingQueue(queue),
        { task -> Thread(task, "kit-outbound-dns").apply { isDaemon = true } },
    ).apply { allowCoreThreadTimeOut(true) }

    val workers: Int get() = executor.poolSize
    val running: Int get() = executor.activeCount

    fun submit(resolver: Resolver, host: String, port: Int): Future<List<String>> = try {
        executor.submit<List<String>> { resolver.resolve(host, port) }
    } catch (_: RejectedExecutionException) {
        throw OutboundFailed(Stage.RESOLVE, Effect.NONE, "saturated")
    }

    companion object {
        @Volatile
        private var shared: ResolverPool? = null

        /** 처음 한 번 만든다(`sandcorp.kit.outbound.resolver-threads`·`resolver-queue` 는 [configureShared] 가 먼저 정한다). */
        fun shared(): ResolverPool = shared ?: synchronized(this) { shared ?: ResolverPool().also { shared = it } }

        fun configureShared(threads: Int, queue: Int) = synchronized(this) { shared = ResolverPool(threads, queue) }
    }
}

/** repr 용 — 머리는 이름만, 본문은 길이만(비밀 머리·폼 비밀 칸이 로그에 나가지 않게). */
fun maskedRequest(headers: List<Pair<String, String>>, body: ByteArray): String =
    "headers=(${headers.joinToString(", ") { "${it.first}=***" }}), body=<${body.size} bytes>"

/** 연결기에 넘기는 요청 하나 — [ip] 로 연결하고 SNI·`Host`·인증서는 [host]. */
class Request(
    val ip: String,
    val scheme: String,
    val host: String,
    val port: Int,
    val method: String,
    val target: String,
    val headers: List<Pair<String, String>>,
    val body: ByteArray,
    val connectTimeout: Double,
    /** 단조 시계(초). */
    val deadline: Double,
    val maxBytes: Int,
) {
    override fun toString(): String = "Request($method $scheme://$host:$port$target via $ip, ${maskedRequest(headers, body)})"
}

/** [headers] 이름은 소문자. */
class RawReply(val status: Int, val headers: Map<String, String>, val body: ByteArray)

/** 요청 하나를 보내고 응답을 받는다. 실패는 단계를 단 [OutboundFailed]. 리다이렉트는 안 따른다. */
fun interface Connector {
    fun send(request: Request): RawReply
}

fun monotonicSeconds(): Double = System.nanoTime() / 1_000_000_000.0

/** 해석기·연결기·단조 시계·해석 풀. 기본은 실네트워크. */
class Network(
    val resolver: Resolver = SYSTEM_RESOLVER,
    val connector: Connector = SocketConnector(),
    val monotonic: () -> Double = ::monotonicSeconds,
    private val pool: ResolverPool? = null,
) {
    /**
     * 마감 안에서 한 번 해석한다. 해석 실패(IOException) → `OutboundFailed(resolve, none, dns)` — 요청 바이트 0 의 실패라 다시 해도 된다.
     * 거부는 해석 결과가 금지 대역일 때만.
     */
    fun resolve(host: String, port: Int, deadline: Double): List<String> {
        val remaining = deadline - monotonic()
        if (remaining <= 0) throw OutboundFailed(Stage.RESOLVE, Effect.NONE, "timeout")
        val future = (pool ?: ResolverPool.shared()).submit(resolver, host, port)
        try {
            return future.get((remaining * 1000).toLong().coerceAtLeast(1), TimeUnit.MILLISECONDS)
        } catch (_: TimeoutException) {
            // 끊긴 해석은 끝날 때까지 자리를 차지한다(취소·인터럽트 하지 않는다) — 풀 상한이 곧 누수 상한이다.
            throw OutboundFailed(Stage.RESOLVE, Effect.NONE, "timeout")
        } catch (error: ExecutionException) {
            if (error.cause is IOException) throw OutboundFailed(Stage.RESOLVE, Effect.NONE, "dns")
            throw error.cause ?: error
        }
    }
}

/** 실소켓 연결기. 시험은 자체 서명 인증서를 믿는 [tlsContext] 를 넣는다. */
class SocketConnector(private val tlsContext: () -> SSLContext = { SSLContext.getDefault() }) : Connector {
    override fun send(request: Request): RawReply {
        var stage = Stage.CONNECT
        var socket: Socket? = null
        try {
            val raw = Socket()
            socket = raw
            raw.connect(InetSocketAddress(addressOf(request.ip), request.port), millis(remaining(request, request.connectTimeout)))
            val peer = (raw.remoteSocketAddress as InetSocketAddress).address
            if (!Ip.ofBytes(peer.address).equals(Ip.parse(request.ip))) throw OutboundFailed(Stage.CONNECT, Effect.NONE, "peer")
            var active: Socket = raw
            if (request.scheme == "https") {
                stage = Stage.TLS
                raw.soTimeout = millis(remaining(request, request.deadline - monotonicSeconds()))
                val tls = tlsContext().socketFactory.createSocket(raw, request.host, request.port, true) as SSLSocket
                socket = tls
                tls.sslParameters = tls.sslParameters.apply {
                    endpointIdentificationAlgorithm = "HTTPS" // 인증서 이름은 원래 이름으로 대조한다
                    if (Ip.parse(request.host) == null) serverNames = listOf(SNIHostName(request.host))
                }
                tls.soTimeout = millis(remaining(request, request.deadline - monotonicSeconds()))
                tls.startHandshake()
                active = tls
            }
            return exchange(request, active) { stage = it }
        } catch (error: OutboundFailed) {
            throw error
        } catch (error: IOException) {
            throw failure(request, stage, error)
        } catch (error: IllegalArgumentException) {
            throw failure(request, stage, error)
        } finally {
            try { socket?.close() } catch (_: IOException) { }
        }
    }

    private fun addressOf(ip: String): InetAddress = InetAddress.getByAddress(Ip.parse(ip)!!.bytes) // 이름 해석 없이 IP 로만

    private fun millis(seconds: Double): Int = (seconds * 1000).toInt().coerceAtLeast(1)

    private fun remaining(request: Request, cap: Double): Double {
        val left = request.deadline - monotonicSeconds()
        if (left <= 0) throw SocketTimeoutException("전체 시간 초과")
        return minOf(cap, left)
    }

    private fun failure(request: Request, stage: Stage, error: Exception): OutboundFailed {
        val reason = if (error is SocketTimeoutException || monotonicSeconds() >= request.deadline) "timeout" else error.javaClass.simpleName
        return OutboundFailed(stage, effectOf(stage), reason)
    }

    /** 받기마다 시간 한도를 남은 시간으로 줄인다(1바이트씩 흘려도 마감을 넘지 않는다). */
    private class DeadlineInput(private val socket: Socket, private val inner: InputStream, private val deadline: Double) : InputStream() {
        private fun shrink() {
            val left = deadline - monotonicSeconds()
            if (left <= 0) throw SocketTimeoutException("전체 시간 초과")
            socket.soTimeout = (left * 1000).toInt().coerceAtLeast(1)
        }

        override fun read(): Int { shrink(); return inner.read() }

        override fun read(b: ByteArray, off: Int, len: Int): Int { shrink(); return inner.read(b, off, len) }
    }

    private fun exchange(request: Request, socket: Socket, stage: (Stage) -> Unit): RawReply {
        try {
            stage(Stage.SEND)
            val head = StringBuilder("${request.method} ${request.target} HTTP/1.1\r\n")
            val defaultPort = if (request.scheme == "https") 443 else 80
            head.append("Host: ").append(if (':' in request.host) "[${request.host}]" else request.host)
            if (request.port != defaultPort) head.append(':').append(request.port)
            head.append("\r\n")
            for ((name, value) in request.headers) {
                require(!name.any { it == '\r' || it == '\n' || it == ':' } && !value.any { it == '\r' || it == '\n' }) { "머리에 쓸 수 없는 글자" }
                head.append(name).append(": ").append(value).append("\r\n")
            }
            head.append("Connection: close\r\n\r\n")
            socket.getOutputStream().apply {
                write(head.toString().toByteArray(Charsets.ISO_8859_1))
                write(request.body)
                flush()
            }
            stage(Stage.HEADERS)
            val input = DeadlineInput(socket, socket.getInputStream(), request.deadline)
            val statusLine = readLine(input) ?: throw IOException("응답이 없다")
            val parts = statusLine.split(' ', limit = 3)
            if (parts.size < 2 || !parts[0].startsWith("HTTP/")) throw IOException("상태 줄이 틀리다")
            val status = parts[1].toIntOrNull() ?: throw IOException("상태 코드가 틀리다")
            val headers = LinkedHashMap<String, String>()
            var headerBytes = 0
            while (true) {
                val line = readLine(input) ?: throw IOException("머리가 끊겼다")
                if (line.isEmpty()) break
                headerBytes += line.length
                if (headerBytes > 64 * 1024) throw IOException("머리가 너무 크다")
                val colon = line.indexOf(':')
                if (colon <= 0) throw IOException("머리 줄이 틀리다")
                val name = line.substring(0, colon).trim().lowercase()
                val value = line.substring(colon + 1).trim()
                headers[name] = headers[name]?.let { "$it, $value" } ?: value
            }
            stage(Stage.BODY)
            val noBody = request.method == "HEAD" || status in 100..199 || status == 204 || status == 304
            val body = if (noBody) ByteArray(0) else readBody(input, headers, request.maxBytes)
            return RawReply(status, headers, body)
        } catch (error: BodyTooLarge) {
            throw OutboundFailed(Stage.BODY, Effect.POSSIBLE, "too_large")
        }
    }

    private class BodyTooLarge : RuntimeException()

    private fun readLine(input: InputStream): String? {
        val out = ByteArrayOutputStream()
        while (true) {
            val b = input.read()
            if (b < 0) return if (out.size() == 0) null else throw IOException("줄이 끊겼다")
            if (b == '\n'.code) break
            if (b != '\r'.code) out.write(b)
            if (out.size() > 64 * 1024) throw IOException("줄이 너무 길다")
        }
        return out.toString(Charsets.ISO_8859_1)
    }

    private fun readBody(input: InputStream, headers: Map<String, String>, max: Int): ByteArray {
        val out = ByteArrayOutputStream()
        fun take(count: Long) {
            val buffer = ByteArray(8192)
            var left = count
            while (left > 0) {
                val n = input.read(buffer, 0, minOf(buffer.size.toLong(), left).toInt())
                if (n < 0) throw IOException("본문이 끊겼다")
                out.write(buffer, 0, n)
                left -= n
                if (out.size() > max) throw BodyTooLarge()
            }
        }
        if (headers["transfer-encoding"]?.lowercase()?.contains("chunked") == true) {
            while (true) {
                val size = (readLine(input) ?: throw IOException("청크가 끊겼다")).substringBefore(';').trim().toLongOrNull(16)
                    ?: throw IOException("청크 크기가 틀리다")
                if (size == 0L) {
                    while ((readLine(input) ?: "").isNotEmpty()) { /* 꼬리 머리 버림 */ }
                    break
                }
                take(size)
                readLine(input)
            }
        } else {
            val length = headers["content-length"]?.trim()?.toLongOrNull()
            if (length != null) {
                if (length > max) throw BodyTooLarge()
                take(length)
            } else {
                val buffer = ByteArray(8192)
                while (true) {
                    val n = input.read(buffer)
                    if (n < 0) break
                    out.write(buffer, 0, n)
                    if (out.size() > max) throw BodyTooLarge()
                }
            }
        }
        return out.toByteArray()
    }
}
