package customer

import kr.co.sandcorp.kit.core.ops.OpsDeclarations
import kr.co.sandcorp.kit.core.phone.parsePhone
import kr.co.sandcorp.kit.spring.OutboundGate
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Test
import org.springframework.beans.factory.annotation.Autowired
import org.springframework.boot.test.context.SpringBootTest

/** 납품 묶음만으로(샌드코프 저장소 없이) 키트가 풀리고 스타터가 앱에 조립된다. */
@SpringBootTest
class StarterTest {
    @Autowired
    lateinit var declarations: OpsDeclarations

    @Autowired
    lateinit var gate: OutboundGate

    @Test
    fun `스타터가 키트 빈을 조립한다`() {
        assertEquals(emptyList<String>(), declarations.all().map { it.name })
        assertEquals("<Transmitter public>", gate.public().toString())
        assertEquals("+821012345678", parsePhone("010-1234-5678").canonical)
    }
}
