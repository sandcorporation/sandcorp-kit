package kr.co.sandcorp.kit.example.booking

import jakarta.persistence.EntityManager
import kr.co.sandcorp.kit.core.listing.CursorSigner
import kr.co.sandcorp.kit.core.listing.ListSpec
import kr.co.sandcorp.kit.mcp.McpTools
import kr.co.sandcorp.kit.mcp.ModelToolset
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty
import org.springframework.stereotype.Component
import org.springframework.transaction.PlatformTransactionManager

/** 데모 목록 정의 — HTTP·MCP(`list_bookings`)·엑셀이 같은 정의를 쓴다(필드 공개·검색 규칙이 같다). */
fun bookingList(em: EntityManager): ListSpec<Booking> = ListSpec(
    em,
    Booking::class.java,
    fields = listOf("status", "memo", "starts_at", "course", "course__name", "student", "student__name", "student__phone"),
    search = listOf("student__name", "student__phone", "course__name", "memo"),
    filters = mapOf(
        "status" to listOf("exact", "in"), "course" to listOf("exact", "in"), "student" to listOf("exact"), "student__name" to listOf("exact"),
        "student__phone" to listOf("exact"), "starts_at" to listOf("gte", "lte"),
    ),
    sorts = listOf("status", "starts_at", "course__name", "student__name", "student__phone"),
    groupBy = listOf("status", "course"),
)

/**
 * 데모 MCP 도구 — 예약 모델 도구 묶음(spec/modules/mcp.md 「데모」): `list_bookings`·`get_booking`(스코프 `booking.read`),
 * `update_booking`(스코프 `booking.update`, 쓰기 필드 `memo`·`starts_at`, 재확인). 상태·수업·금액은 MCP 로 바꾸지 않는다 — `invalid_args`.
 */
@Component
@ConditionalOnProperty(prefix = "sandcorp.kit.mcp", name = ["resource"])
class BookingMcpTools(em: EntityManager, service: BookingService, signer: CursorSigner, transactions: PlatformTransactionManager) : McpTools {
    private val toolset = ModelToolset(
        em, Booking::class.java, bookingList(em), mapOf("read" to READ_BOOKING, "write" to UPDATE_BOOKING), signer, transactions,
        writeFields = listOf("memo", "starts_at"), update = service::updateFields, confirm = setOf("update"), singular = "booking", label = "예약",
    )

    override fun tools() = toolset.tools()
}
