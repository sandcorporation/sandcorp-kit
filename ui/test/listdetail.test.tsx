import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { z } from "zod";
import {
  BOOKING_COLUMNS,
  BOOKING_FIELDS,
  SAMPLE_PAGE,
  SAMPLE_TIMELINE,
} from "../src/data/fixtures.js";
import { actorLine } from "../src/detail/Timeline.js";
import {
  AppShell,
  chipFilter,
  createKitClient,
  DataTable,
  ExportButton,
  FilterBar,
  Form,
  formatAt,
  isIsoDate,
  KitApiError,
  type ListPage,
  StatusBadge,
  Timeline,
  type TimelineItem,
} from "../src/index.js";

afterEach(cleanup);

const XSS = '<img src=x onerror="window.__xss=1">';

describe("DataTable", () => {
  it("서버가 준 키의 열만 그린다 — 연락처가 없으면 열도 없다", () => {
    const page: ListPage = {
      ...SAMPLE_PAGE,
      items: SAMPLE_PAGE.items.map(({ student__phone: _p, ...rest }) => rest),
    };
    render(<DataTable caption="예약" columns={BOOKING_COLUMNS} page={page} />);
    const heads = screen.getAllByRole("columnheader").map((th) => th.textContent);
    expect(heads).not.toContain("연락처");
    expect(heads).toContain("학생");
    render(<DataTable caption="예약2" columns={BOOKING_COLUMNS} page={SAMPLE_PAGE} />);
    expect(screen.getAllByRole("columnheader", { name: "연락처" })).toHaveLength(1);
  });

  it("상태는 배지, 정렬은 aria-sort 와 다음 정렬 값", () => {
    const onSort = vi.fn();
    render(
      <DataTable
        caption="예약"
        columns={BOOKING_COLUMNS}
        page={SAMPLE_PAGE}
        sort="status"
        onSort={onSort}
      />,
    );
    expect(screen.getAllByText("신청")[0]?.closest("[data-tone]")?.getAttribute("data-tone")).toBe(
      "warn",
    );
    const th = screen.getByRole("columnheader", { name: /상태/ });
    expect(th.getAttribute("aria-sort")).toBe("ascending");
    fireEvent.click(within(th).getByRole("button"));
    expect(onSort).toHaveBeenCalledWith("-status");
    fireEvent.click(within(screen.getByRole("columnheader", { name: /학생/ })).getByRole("button"));
    expect(onSort).toHaveBeenLastCalledWith("student__name");
  });

  it("선택·모두 선택·쪽 넘김·열 숨김", () => {
    const onSel = vi.fn();
    const onPage = vi.fn();
    const onHidden = vi.fn();
    render(
      <DataTable
        caption="예약"
        columns={BOOKING_COLUMNS}
        page={{ ...SAMPLE_PAGE, total: 120, page_size: 50 }}
        selected={new Set([1])}
        onSelectedChange={onSel}
        onPage={onPage}
        hidden={new Set(["memo"])}
        onHiddenChange={onHidden}
      />,
    );
    fireEvent.click(screen.getByRole("checkbox", { name: "모두 선택" }));
    expect([...(onSel.mock.calls[0]?.[0] ?? [])]).toEqual([1, 2]);
    fireEvent.click(screen.getByRole("checkbox", { name: "1 선택" }));
    expect([...(onSel.mock.calls[1]?.[0] ?? [])]).toEqual([]);
    expect(screen.getByText("총 120건 · 1/3쪽")).toBeTruthy();
    expect(screen.getByRole("button", { name: "이전" })).toHaveProperty("disabled", true);
    fireEvent.click(screen.getByRole("button", { name: "다음" }));
    expect(onPage).toHaveBeenCalledWith(2);
    expect(screen.queryByRole("columnheader", { name: "메모" })).toBeNull();
    fireEvent.click(screen.getByRole("checkbox", { name: "메모" }));
    expect([...(onHidden.mock.calls[0]?.[0] ?? [])]).toEqual([]);
  });

  it("빈 목록은 빈 상태 한 줄", () => {
    render(
      <DataTable
        caption="예약"
        columns={BOOKING_COLUMNS}
        page={{ items: [], total: 0, page: 1, page_size: 50 }}
      />,
    );
    expect(screen.getByRole("status").textContent).toBe("결과가 없습니다");
    expect(screen.queryByRole("table")).toBeNull();
  });

  it("서버 값은 글자로만 그린다", () => {
    const page: ListPage = {
      items: [{ id: 9, memo: XSS, student__name: XSS }],
      total: 1,
      page: 1,
      page_size: 50,
    };
    const { container } = render(
      <DataTable caption="예약" columns={BOOKING_COLUMNS} page={page} />,
    );
    expect(container.querySelector("img")).toBeNull();
    expect(screen.getAllByText(XSS)).toHaveLength(2);
  });
});

describe("FilterBar 칸(V3)", () => {
  it("날짜 칸은 로캘과 무관하게 YYYY-MM-DD 글자 칸, 꼴이 맞을 때만 알린다", () => {
    const onChange = vi.fn();
    render(<FilterBar value={{ from: "2026-11-01" }} period onChange={onChange} />);
    const from = screen.getByLabelText("시작일") as HTMLInputElement;
    expect(from.type).toBe("text");
    expect(from.value).toBe("2026-11-01");
    expect(from.placeholder).toBe("YYYY-MM-DD");
    fireEvent.change(from, { target: { value: "2026-11" } });
    expect(onChange).not.toHaveBeenCalled();
    expect(from.getAttribute("aria-invalid")).toBe("true");
    fireEvent.change(from, { target: { value: "2026-13-45" } });
    expect(onChange).not.toHaveBeenCalled();
    expect(from.getAttribute("aria-invalid")).toBe("true");
    fireEvent.change(from, { target: { value: "2026-11-15" } });
    expect(onChange).toHaveBeenLastCalledWith({ from: "2026-11-15" });
  });

  it("isIsoDate 는 달력에 있는 날만", () => {
    expect(isIsoDate("2026-11-28")).toBe(true);
    expect(isIsoDate("2028-02-29")).toBe(true);
    expect(isIsoDate("2026-02-29")).toBe(false);
    expect(isIsoDate("2026-13-45")).toBe(false);
    expect(isIsoDate("2026-11-1")).toBe(false);
  });

  it("검색 칸 자리표시, AI 칸은 흰 바탕 + AI 머리표", () => {
    render(<FilterBar value={{}} onChange={() => {}} onAiSearch={() => {}} />);
    expect((screen.getByLabelText("검색") as HTMLInputElement).placeholder).not.toBe("");
    const ai = screen.getByLabelText("AI 검색", { selector: "input" }) as HTMLInputElement;
    expect(ai.placeholder).not.toBe("");
    const box = ai.parentElement as HTMLElement;
    expect(box.className).toContain("bg-kit-surface");
    expect(box.className).not.toContain("bg-kit-accent-soft");
    expect(box.textContent).toContain("AI");
  });

  it("상태 배지는 모든 타입에서 회색 바탕(kit-chip) + 점", () => {
    render(<StatusBadge label="확정" tone="ok" />);
    expect(screen.getByText("확정").className).toContain("bg-kit-chip");
  });
});

describe("FilterBar", () => {
  it("검색은 제출 때, 칩은 누를 때 바꾼다", () => {
    const onChange = vi.fn();
    render(
      <FilterBar
        value={{ q: "", chips: { status: ["requested"] } }}
        chips={[
          {
            key: "status",
            label: "상태",
            options: [
              { value: "requested", label: "신청" },
              { value: "confirmed", label: "확정" },
            ],
          },
        ]}
        onChange={onChange}
      />,
    );
    expect(screen.getByRole("button", { name: "신청" }).getAttribute("aria-pressed")).toBe("true");
    fireEvent.change(screen.getByRole("searchbox", { name: "검색" }), {
      target: { value: " 김 " },
    });
    expect(onChange).not.toHaveBeenCalled();
    fireEvent.submit(screen.getByRole("search"));
    expect(onChange).toHaveBeenLastCalledWith({ q: "김", chips: { status: ["requested"] } });
    fireEvent.click(screen.getByRole("button", { name: "확정" }));
    expect(onChange).toHaveBeenLastCalledWith({
      q: "",
      chips: { status: ["requested", "confirmed"] },
    });
  });

  it("칩 → filter: 하나는 경로, 여럿은 __in", () => {
    expect(chipFilter({ status: ["a"], course: ["1", "2"], tag: [] })).toEqual({
      status: "a",
      course__in: ["1", "2"],
    });
  });
});

describe("ExportButton", () => {
  it("같은 쿼리로 내려받고, 오류는 서버 message 를 보인다", async () => {
    const urls: string[] = [];
    const fetcher = (async (url: string) => {
      urls.push(url);
      return new Response(
        JSON.stringify({ error: "too_many_rows", message: "10만 줄을 넘는다", fields: {} }),
        { status: 501 },
      );
    }) as unknown as typeof fetch;
    const client = createKitClient("", { kind: "session" }, fetcher);
    render(
      <ExportButton client={client} path="/api/bookings/export" query={{ q: "김", page: 2 }} />,
    );
    fireEvent.click(screen.getByRole("button", { name: "엑셀 내보내기" }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toBe("10만 줄을 넘는다"));
    expect(urls).toEqual(["/api/bookings/export?q=%EA%B9%80&format=xlsx"]);
  });

  it("서버가 사유를 요구하면 사유 칸을 열고, 입력한 사유로 다시 요청한다", async () => {
    const urls: string[] = [];
    const fetcher = (async (url: string) => {
      urls.push(url);
      if (!url.includes("reason=")) {
        return new Response(
          JSON.stringify({
            error: "invalid_args",
            message: "사유가 필요하다",
            fields: { reason: ["required"] },
          }),
          { status: 400 },
        );
      }
      return new Response(new Blob(["x"]), { status: 200 });
    }) as unknown as typeof fetch;
    const created = vi.fn(() => "blob:x");
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    vi.stubGlobal(
      "URL",
      Object.assign(URL, { createObjectURL: created, revokeObjectURL: vi.fn() }),
    );
    const client = createKitClient("", { kind: "session" }, fetcher);
    render(<ExportButton client={client} path="/api/bookings/export" query={{}} />);
    fireEvent.click(screen.getByRole("button", { name: "엑셀 내보내기" }));
    const box = await screen.findByRole("textbox", { name: "내보내기 사유" });
    expect(screen.queryByRole("alert")).toBeNull();
    fireEvent.change(box, { target: { value: "월말 정산" } });
    fireEvent.click(screen.getByRole("button", { name: "내려받기" }));
    await waitFor(() => expect(created).toHaveBeenCalled());
    expect(urls.at(-1)).toContain("reason=%EC%9B%94%EB%A7%90+%EC%A0%95%EC%82%B0");
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });
});

describe("Form", () => {
  it("날짜 칸은 DateField(글자 칸), 실제 날짜가 아니면 보내지 않는다", async () => {
    const onSubmit = vi.fn(async () => {});
    const fields = [{ name: "day", label: "날짜", kind: "date" as const }];
    render(
      <Form
        fields={fields}
        initial={{ day: "2026-11-01" }}
        schema={z.object({})}
        onSubmit={onSubmit}
      />,
    );
    const day = screen.getByLabelText("날짜") as HTMLInputElement;
    expect(day.type).toBe("text");
    expect(day.placeholder).toBe("YYYY-MM-DD");
    fireEvent.change(day, { target: { value: "2026-13-45" } });
    expect(day.getAttribute("aria-invalid")).toBe("true");
    fireEvent.click(screen.getByRole("button", { name: "저장" }));
    await waitFor(() => expect(screen.getByText("값이 올바르지 않습니다")).toBeTruthy());
    expect(onSubmit).not.toHaveBeenCalled();
    fireEvent.change(day, { target: { value: "2026-11-28" } });
    fireEvent.click(screen.getByRole("button", { name: "저장" }));
    await waitFor(() => expect(onSubmit).toHaveBeenCalledWith({ day: "2026-11-28" }));
  });

  const schema = z.object({
    memo: z.string().max(200, "200자 이하").optional(),
    status: z.string().optional(),
  });

  it("서버가 준 키의 칸만, 필수 표시, 바뀐 칸만 보낸다", async () => {
    const onSubmit = vi.fn(async () => {});
    render(
      <Form
        fields={BOOKING_FIELDS}
        initial={{ id: 1, memo: "a", status: "requested" }}
        schema={schema}
        onSubmit={onSubmit}
      />,
    );
    expect(screen.queryByLabelText(/연락처/)).toBeNull();
    expect(screen.getByLabelText(/상태/).getAttribute("aria-required")).toBe("true");
    fireEvent.change(screen.getByLabelText(/메모/), { target: { value: "창가" } });
    fireEvent.click(screen.getByRole("button", { name: "저장" }));
    await waitFor(() => expect(screen.getByRole("status").textContent).toBe("저장했습니다"));
    expect(onSubmit).toHaveBeenCalledWith({ memo: "창가" });
  });

  it("zod 오류는 칸 아래, 보내지 않는다", async () => {
    const onSubmit = vi.fn(async () => {});
    render(
      <Form
        fields={BOOKING_FIELDS}
        initial={{ id: 1, memo: "", status: "requested" }}
        schema={schema}
        onSubmit={onSubmit}
      />,
    );
    fireEvent.change(screen.getByLabelText(/메모/), { target: { value: "x".repeat(201) } });
    fireEvent.click(screen.getByRole("button", { name: "저장" }));
    await waitFor(() => expect(screen.getByText("200자 이하")).toBeTruthy());
    expect(screen.getByLabelText(/메모/).getAttribute("aria-invalid")).toBe("true");
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it("서버 fields 오류는 그 칸에, 칸 없는 오류는 폼 위에", async () => {
    const onSubmit = vi
      .fn()
      .mockRejectedValueOnce(
        new KitApiError(400, {
          error: "invalid_args",
          message: "고칠 수 없는 값이다",
          fields: { status: ["invalid_choice"] },
        }),
      )
      .mockRejectedValueOnce(
        new KitApiError(403, {
          error: "insufficient_scope",
          message: "booking.confirm 스코프가 없다",
          fields: {},
        }),
      );
    render(
      <Form
        fields={BOOKING_FIELDS}
        initial={{ id: 1, memo: "", status: "requested" }}
        schema={schema}
        onSubmit={onSubmit}
      />,
    );
    fireEvent.change(screen.getByLabelText(/상태/), { target: { value: "confirmed" } });
    fireEvent.click(screen.getByRole("button", { name: "저장" }));
    await waitFor(() => expect(screen.getByText("고를 수 없는 값입니다")).toBeTruthy());
    expect(screen.getByLabelText(/상태/).getAttribute("aria-invalid")).toBe("true");
    fireEvent.click(screen.getByRole("button", { name: "저장" }));
    await waitFor(() =>
      expect(screen.getByRole("alert").textContent).toBe("booking.confirm 스코프가 없다"),
    );
  });

  it("읽기 전용이면 저장 단추가 없다", () => {
    render(
      <Form
        fields={BOOKING_FIELDS}
        initial={{ id: 1, memo: "", status: "requested" }}
        schema={schema}
        onSubmit={vi.fn()}
        readOnly
      />,
    );
    expect(screen.queryByRole("button", { name: "저장" })).toBeNull();
    expect(screen.getByLabelText(/메모/)).toHaveProperty("disabled", true);
  });
});

describe("Timeline", () => {
  it("최신이 위, 동작·필드 이름, AI 초안 배지, KST", () => {
    render(
      <Timeline
        items={SAMPLE_TIMELINE}
        strings={{ actions: { "booking.updated": "예약 고침" }, fields: { memo: "메모" } }}
      />,
    );
    const items = within(screen.getByRole("list", { name: "처리 이력" })).getAllByRole("listitem");
    expect(items[0]?.textContent).toContain("예약 고침");
    expect(items[0]?.textContent).toContain("메모: — → 창가 자리");
    expect(items[0]?.textContent).toContain("2026-12-01 09:05");
    expect(screen.getAllByText("AI 초안")).toHaveLength(1);
  });

  it("행위자 줄 — 빈 이름·같은 글자 반복 없음", () => {
    expect(actorLine("AI", "AI")).toBe("AI");
    expect(actorLine("", "자동 작업")).toBe("자동 작업");
    expect(actorLine("teacher", "웹")).toBe("teacher · 웹");
  });

  it("서버 표시값 — 동작·필드 이름, 선택지 라벨·연결 이름, 지역 시각, 빈→빈 줄 없음, 제안 번호는 툴팁", () => {
    render(<Timeline items={SAMPLE_TIMELINE} />);
    // 입구: 이력 머리 시각은 formatAt
    const head = SAMPLE_TIMELINE[0] as TimelineItem;
    expect(document.body.textContent).toContain(formatAt(head.at));
    const items = [...screen.getByRole("list", { name: "처리 이력" }).children];
    const updated = items[0]?.textContent ?? "";
    const created = items[1]?.textContent ?? "";
    expect(updated).toContain("예약 수정");
    expect(updated).toContain("시작: — → 2026-11-03 16:00");
    expect(updated).not.toMatch(/proposal:|T16:00|starts_at|booking\.updated/);
    expect(screen.getByText("AI").getAttribute("title")).toBe(
      "proposal:01J0000000000000000000000A",
    );
    expect(created).toContain("예약 등록");
    expect(created).toContain("상태: — → 신청");
    expect(created).toContain("수업: — → 수학 1반");
    expect(created).not.toContain("메모");
    expect(created).not.toMatch(/requested|course|: — → 3/);
  });

  it("표시값이 빠진 필드도 ISO 시각은 지역 시각, 빈→빈 줄은 뺀다", () => {
    const old: TimelineItem = {
      at: "2026-12-01T00:00:00.000000Z",
      actor: { sub: "7", kind: "user", display: "teacher" },
      via: "web",
      action: "booking.updated",
      action_label: "booking.updated",
      changes: { memo: [null, ""], absent_at: [null, "2026-11-03T07:00:00Z"] },
      labels: {},
      shown: {},
      ai_draft: null,
    };
    render(<Timeline items={[old]} />);
    const text = screen.getByRole("list", { name: "처리 이력" }).textContent ?? "";
    expect(text).toContain("absent_at: — → 2026-11-03 16:00");
    expect(text).not.toContain("memo");
  });

  it("빈 이력·글자 렌더", () => {
    const evil: TimelineItem = {
      ...(SAMPLE_TIMELINE[0] as TimelineItem),
      action: XSS,
      action_label: XSS,
      changes: { memo: [XSS, null] },
      labels: { memo: XSS },
      shown: { memo: [XSS, null] },
    };
    const { container } = render(<Timeline items={[evil]} />);
    expect(container.querySelector("img")).toBeNull();
    cleanup();
    render(<Timeline items={[]} />);
    expect(screen.getByRole("status").textContent).toBe("이력이 없습니다");
  });
});

describe("Form — 다시 읽기", () => {
  it("새 initial 을 받으면 칸을 맞추고 저장 표시는 남긴다", async () => {
    const schema = z.object({});
    const { rerender } = render(
      <Form
        fields={BOOKING_FIELDS}
        initial={{ id: 1, memo: "a", status: "requested" }}
        schema={schema}
        onSubmit={async () => {}}
      />,
    );
    fireEvent.change(screen.getByLabelText(/메모/), { target: { value: "b" } });
    fireEvent.click(screen.getByRole("button", { name: "저장" }));
    await waitFor(() => expect(screen.getByRole("status").textContent).toBe("저장했습니다"));
    rerender(
      <Form
        fields={BOOKING_FIELDS}
        initial={{ id: 1, memo: "b!", status: "requested" }}
        schema={schema}
        onSubmit={async () => {}}
      />,
    );
    expect(screen.getByLabelText(/메모/)).toHaveProperty("value", "b!");
    expect(screen.getByRole("status").textContent).toBe("저장했습니다");
  });
});

describe("Form — 같은 값 다시 읽기", () => {
  it("값이 같은 새 객체는 입력 중인 칸을 덮지 않는다", () => {
    const schema = z.object({});
    const { rerender } = render(
      <Form
        fields={BOOKING_FIELDS}
        initial={{ id: 1, memo: "a", status: "requested" }}
        schema={schema}
        onSubmit={async () => {}}
      />,
    );
    fireEvent.change(screen.getByLabelText(/메모/), { target: { value: "입력 중" } });
    rerender(
      <Form
        fields={BOOKING_FIELDS}
        initial={{ id: 1, memo: "a", status: "requested" }}
        schema={schema}
        onSubmit={async () => {}}
      />,
    );
    expect(screen.getByLabelText(/메모/)).toHaveProperty("value", "입력 중");
  });
});

describe("DataTable 모바일 카드(V6a)", () => {
  const cards = (extra: Partial<Parameters<typeof DataTable>[0]> = {}) =>
    render(
      <AppShell theme="t5-mobile" brand="b" menu={[]} scopes={[]} currentPath="/">
        <DataTable
          caption="예약 목록"
          columns={BOOKING_COLUMNS}
          page={SAMPLE_PAGE}
          sort="-student__name"
          onSort={() => {}}
          selected={new Set()}
          onSelectedChange={() => {}}
          {...extra}
        />
      </AppShell>,
    );

  it("아래 탭 뼈대 안에서는 카드 — 가로 스크롤 상자 없이 표 의미(행·칸)를 지킨다", () => {
    const { container } = cards();
    const table = screen.getByRole("table", { name: "예약 목록" });
    expect(table.className).toContain("block");
    expect(container.querySelector(".overflow-x-auto")).toBeNull();
    const rows = within(table).getAllByRole("row");
    expect(rows).toHaveLength(1 + SAMPLE_PAGE.items.length);
    // 머리줄 차례 = 칸 차례: 선택 → 학생 → 상태(배지) → 나머지
    const heads = within(table)
      .getAllByRole("columnheader")
      .map((h) => h.textContent);
    expect(heads).toEqual(["모두 선택", "학생", "상태", "연락처", "수업", "메모"]);
    const cells = within(rows[1] as HTMLElement).getAllByRole("cell");
    expect(cells).toHaveLength(heads.length);
    expect(cells[2]?.querySelector("[data-tone]")).not.toBeNull();
  });

  it("정렬은 고르기 칸, 모두 선택은 보이는 칸", () => {
    const onSort = vi.fn();
    cards({ onSort });
    const select = screen.getByRole("combobox", { name: "정렬" }) as HTMLSelectElement;
    expect(select.value).toBe("-student__name");
    fireEvent.change(select, { target: { value: "course__name" } });
    expect(onSort).toHaveBeenCalledWith("course__name");
    expect(screen.getByRole("checkbox", { name: "모두 선택" })).toBeTruthy();
  });

  it("layout 을 주면 뼈대보다 앞선다, 뼈대 밖은 표", () => {
    const { container } = cards({ layout: "table" });
    expect(container.querySelector(".overflow-x-auto")).not.toBeNull();
    cleanup();
    const plain = render(<DataTable caption="예약" columns={BOOKING_COLUMNS} page={SAMPLE_PAGE} />);
    expect(plain.container.querySelector(".overflow-x-auto")).not.toBeNull();
  });

  it("카드도 서버 값은 글자로 그린다(XSS)", () => {
    const page = {
      ...SAMPLE_PAGE,
      items: [{ ...SAMPLE_PAGE.items[0], id: 1, memo: XSS }],
    } as ListPage;
    const { container } = cards({ page });
    expect(container.querySelector("img")).toBeNull();
    expect(screen.getByText(XSS)).toBeTruthy();
  });
});
