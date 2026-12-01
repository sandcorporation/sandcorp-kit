import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  SAMPLE_CONNECTIONS,
  SAMPLE_IMPORT,
  SAMPLE_PROPOSALS,
  SAMPLE_RULES,
  SAMPLE_TREND,
} from "../src/automation/fixtures.js";
import {
  type AiProposal,
  type AiRule,
  AiSummaryCard,
  ConnectionList,
  createKitClient,
  FilterBar,
  formatAt,
  ImportWizard,
  NextActionBox,
  periodFilter,
  RuleCard,
  RunLog,
  runTabOf,
  StatTile,
  TaskList,
  TrendChart,
} from "../src/index.js";

afterEach(cleanup);

const XSS = '<img src=x onerror="window.__xss=1">';

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("대시보드", () => {
  it("StatTile 은 숫자를 천 단위로, 단위를 붙인다", () => {
    render(<StatTile stat={{ key: "m", label: "11월 예약", value: 1284, unit: "건" }} />);
    expect(screen.getByRole("region", { name: "11월 예약" }).textContent).toContain("1,284건");
  });

  it("TrendChart 는 인라인 SVG 한 줄 — 합계를 이름에 담고, 빈 자료는 빈 상태", () => {
    render(<TrendChart title="추이" points={SAMPLE_TREND} />);
    const svg = screen.getByRole("img");
    const total = SAMPLE_TREND.reduce((s, p) => s + p.value, 0);
    expect(svg.getAttribute("aria-label")).toContain(`합계 ${total}`);
    expect(svg.querySelectorAll("polyline")).toHaveLength(1);
    cleanup();
    render(<TrendChart title="추이" points={[]} />);
    expect(screen.getByText("자료가 없습니다")).toBeTruthy();
  });

  it("TrendChart 는 상자 폭에 맞춰 다시 그린다 — 축 글자 12px, 끝 날짜는 그림 안(V4·V6d)", () => {
    const spy = vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(320);
    try {
      render(<TrendChart title="추이" points={SAMPLE_TREND} />);
      const svg = screen.getByRole("img");
      expect(svg.getAttribute("viewBox")).toBe("0 0 320 200");
      expect(svg.getAttribute("width")).toBe("320");
      const texts = [...svg.querySelectorAll("text")];
      for (const t of texts) expect(Number(t.getAttribute("font-size"))).toBeGreaterThanOrEqual(10);
      const last = texts[texts.length - 1] as SVGTextElement;
      expect(last.getAttribute("text-anchor")).toBe("end");
      expect(Number(last.getAttribute("x"))).toBeLessThanOrEqual(320);
    } finally {
      spy.mockRestore();
    }
  });

  it("TaskList·AiSummaryCard 는 서버 글을 글자로 그린다(XSS)", () => {
    render(
      <>
        <TaskList title="할 일" items={[{ key: "x", label: XSS }]} />
        <AiSummaryCard summary={{ text: XSS }} />
      </>,
    );
    expect(document.querySelector("img")).toBeNull();
    expect(screen.getAllByText(XSS)).toHaveLength(2);
    expect(screen.getByText("AI 초안")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "요약 만들기" })).toBeNull();
  });
});

describe("자동화", () => {
  it("RuleCard 는 onToggle 이 있을 때만 스위치 — 없으면 상태 배지", () => {
    const onToggle = vi.fn();
    const [on, off] = SAMPLE_RULES;
    if (!on || !off) throw new Error("fixtures");
    render(<RuleCard rule={on} onToggle={onToggle} />);
    const sw = screen.getByRole("switch", { name: "신규 예약 분류 켜기" });
    expect(sw.getAttribute("aria-checked")).toBe("true");
    fireEvent.click(sw);
    expect(onToggle).toHaveBeenCalledWith(false);
    cleanup();
    render(<RuleCard rule={off} />);
    expect(screen.queryByRole("switch")).toBeNull();
    expect(screen.getByText("꺼짐")).toBeTruthy();
    expect(screen.getByText(/승인 대기 3/)).toBeTruthy();
  });

  it("ConnectionList 는 상태·범위를 글자로, 비밀 칸은 없다", () => {
    render(<ConnectionList title="연결" items={SAMPLE_CONNECTIONS} />);
    const items = screen.getAllByRole("listitem");
    expect(items).toHaveLength(3);
    expect(items[0]?.textContent).toContain("권한 범위 · 예약 보기");
    const notify = items[1]?.textContent ?? "";
    expect(notify).toContain("카카오 알림톡");
    expect(notify).toContain("연결됨");
    expect(notify).toContain("알림");
    expect(notify).not.toMatch(/alimtalk|notify|configured/);
    expect(screen.getByText("카카오 알림톡").getAttribute("title")).toBe("alimtalk");
    expect(items[2]?.textContent).toContain("시험 연결");
    expect(items[2]?.textContent).not.toMatch(/fake/);
  });

  it("ConnectionList·RuleCard·RunLog 는 서버 이름이 없으면 코드로 물러나되, 서버 값은 글자로", () => {
    render(
      <ConnectionList
        title="연결"
        items={[{ kind: "notify", name: XSS, status: "configured", scopes: [] }]}
      />,
    );
    expect(document.querySelector("img")).toBeNull();
    expect(screen.getByText(XSS)).toBeTruthy();
  });

  it("RuleCard 는 사람 읽는 단계(트리거 → AI 작성 → 동작), 코드는 툴팁", () => {
    render(<RuleCard rule={SAMPLE_RULES[1] as AiRule} />);
    const card = screen.getByRole("article", { name: "미납 독촉 초안" });
    expect(card.textContent).toContain("미납 하루가 지나면");
    expect(card.textContent).toContain("AI가 미납 안내 문안 작성");
    expect(card.textContent).toContain("보호자에게 미납 안내 발송");
    expect(card.textContent).not.toMatch(/booking\.|remind\./);
    expect(screen.getByText("미납 하루가 지나면").getAttribute("title")).toBe("booking.unpaid");
    // 단계 칩은 배지와 같은 회색 바탕(kit-chip) — 카드 바탕(kit-bg)과 겹치지 않게
    const chip = screen.getByText("미납 하루가 지나면");
    expect(chip.className).toContain("bg-kit-chip");
    expect(chip.className).not.toContain("bg-kit-bg");
  });

  it("RuleCard 는 서버 이름·단계 라벨을 글자로 그린다(XSS)", () => {
    const rule = {
      ...(SAMPLE_RULES[1] as AiRule),
      name: XSS,
      trigger_label: XSS,
      purpose_label: XSS,
      action_label: XSS,
    };
    render(<RuleCard rule={rule} />);
    expect(document.querySelector("img")).toBeNull();
    expect(screen.getAllByText(XSS, { exact: false }).length).toBeGreaterThanOrEqual(3);
  });

  it("RunLog 제목은 사유 → 동작 이름 → 코드", () => {
    const item = {
      ...(SAMPLE_PROPOSALS[0] as AiProposal),
      reason: "",
      action_label: "보호자에게 미납 안내 발송",
    };
    render(<RunLog title="실행 기록" items={[item]} tab="all" onTab={() => {}} />);
    expect(screen.getByText("보호자에게 미납 안내 발송").getAttribute("title")).toBe(
      "booking.remind_unpaid",
    );
  });

  it("RunLog 탭은 승인 대기·자동 처리·실패로 나누고, 처리기가 없으면 버튼이 없다", () => {
    expect(SAMPLE_PROPOSALS.map(runTabOf)).toEqual(["pending", "auto", "failed"]);
    const onTab = vi.fn();
    render(<RunLog title="실행 기록" items={SAMPLE_PROPOSALS} tab="pending" onTab={onTab} />);
    expect(screen.getByRole("tab", { name: "승인 대기 1" }).getAttribute("aria-selected")).toBe(
      "true",
    );
    expect(screen.getAllByRole("listitem")).toHaveLength(1);
    expect(screen.queryByRole("button", { name: "승인" })).toBeNull();
    fireEvent.click(screen.getByRole("tab", { name: "실패 1" }));
    expect(onTab).toHaveBeenCalledWith("failed");
  });

  it("RunLog 승인은 고친 초안을, 반려는 사유를 넘긴다", () => {
    const onApprove = vi.fn();
    const onReject = vi.fn();
    render(
      <RunLog
        title="실행 기록"
        items={SAMPLE_PROPOSALS}
        tab="all"
        onTab={() => {}}
        onApprove={onApprove}
        onReject={onReject}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: "초안 고치기" }));
    fireEvent.change(screen.getByRole("textbox", { name: "초안 고치기" }), {
      target: { value: "고친 문장" },
    });
    fireEvent.click(screen.getByRole("button", { name: "승인" }));
    expect(onApprove.mock.calls[0]?.[1]).toBe("고친 문장");
    fireEvent.click(screen.getByRole("button", { name: "반려" }));
    fireEvent.change(screen.getByRole("textbox", { name: "반려 사유" }), {
      target: { value: "직접 연락" },
    });
    fireEvent.click(screen.getByRole("button", { name: "반려 확정" }));
    expect(onReject.mock.calls[0]?.[1]).toBe("직접 연락");
  });

  it("RunLog 는 제안 글을 글자로(XSS), 시각은 서울 기준", () => {
    const [first] = SAMPLE_PROPOSALS;
    if (!first) throw new Error("fixtures");
    render(
      <RunLog
        title="r"
        items={[{ ...first, reason: XSS, draft_text: XSS }]}
        tab="all"
        onTab={() => {}}
      />,
    );
    expect(document.querySelector("img")).toBeNull();
    expect(formatAt("2026-11-28T07:02:00+00:00")).toBe("2026-11-28 16:02");
    // 입구: 실행 기록 줄의 시각은 formatAt
    expect(document.body.textContent).toContain(formatAt(first.created_at));
  });
});

describe("NextActionBox", () => {
  it("후보가 없으면 그리지 않고, 고르면 onPropose", () => {
    const { container } = render(<NextActionBox actions={[]} onPropose={() => {}} />);
    expect(container.innerHTML).toBe("");
    const onPropose = vi.fn();
    render(<NextActionBox actions={[{ key: "a", label: XSS }]} onPropose={onPropose} />);
    expect(document.querySelector("img")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "초안 만들기" }));
    expect(onPropose).toHaveBeenCalledWith({ key: "a", label: XSS });
  });
});

describe("FilterBar 기간·AI 검색", () => {
  it("기간은 __gte·__lte(끝 날 포함), AI 칸은 onAiSearch 를 줄 때만", () => {
    expect(periodFilter({ from: "2026-11-01", to: "2026-11-07" }, "starts_at")).toEqual({
      starts_at__gte: "2026-11-01",
      starts_at__lte: "2026-11-07T23:59:59",
    });
    const onChange = vi.fn();
    render(<FilterBar value={{}} onChange={onChange} period />);
    expect(screen.queryByRole("textbox", { name: "AI 검색" })).toBeNull();
    fireEvent.change(screen.getByLabelText("시작일"), { target: { value: "2026-11-01" } });
    expect(onChange).toHaveBeenCalledWith({ from: "2026-11-01" });
    cleanup();
    const onAi = vi.fn();
    render(<FilterBar value={{}} onChange={() => {}} onAiSearch={onAi} />);
    fireEvent.change(screen.getByRole("textbox", { name: "AI 검색" }), {
      target: { value: "확정 안 된 예약" },
    });
    fireEvent.click(screen.getByRole("button", { name: "AI 검색" }));
    expect(onAi).toHaveBeenCalledWith("확정 안 된 예약");
  });
});

describe("ImportWizard", () => {
  it("올리기(multipart·CSRF) → 미리보기 오류 → 오류 파일 403 은 서버 글 → 확정 → 결과", async () => {
    document.cookie = "csrftoken=tok";
    const calls: { url: string; init: RequestInit | undefined }[] = [];
    const fetcher = vi.fn(async (url: string | URL | Request, init?: RequestInit) => {
      const path = String(url);
      calls.push({ url: path, init });
      if (path.endsWith("/imports")) return json(SAMPLE_IMPORT, 201);
      if (path.includes("errors.xlsx"))
        return json({ error: "insufficient_scope", message: "권한이 없다", fields: {} }, 403);
      return json({ ...SAMPLE_IMPORT, status: "committed", commit_mode: "valid_only" });
    });
    const onCommitted = vi.fn();
    const client = createKitClient("", { kind: "session", tenant: "hanbit" }, fetcher);
    render(
      <ImportWizard client={client} spec="students" title="수강생" onCommitted={onCommitted} />,
    );
    const file = new File(["x"], "students.xlsx");
    fireEvent.change(screen.getByLabelText("파일"), { target: { files: [file] } });
    fireEvent.click(screen.getByRole("button", { name: "올리기" }));
    await screen.findByText("전체 3 · 정상 2 · 오류 1");
    const upload = calls[0];
    expect(upload?.url).toBe("/kit/sheets/specs/students/imports");
    expect(upload?.init?.body).toBeInstanceOf(FormData);
    const headers = upload?.init?.headers as Record<string, string>;
    expect(headers["Content-Type"]).toBeUndefined();
    expect(headers["X-CSRFToken"]).toBe("tok");
    expect(within(screen.getByRole("table")).getByText("형식이 틀렸다")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "오류 파일 내려받기" }));
    expect((await screen.findByRole("alert")).textContent).toBe("권한이 없다");

    fireEvent.click(screen.getByLabelText("정상 줄만"));
    fireEvent.click(screen.getByRole("button", { name: "확정" }));
    await screen.findByText("students.xlsx 확정 · 정상 2줄 저장");
    expect(JSON.parse(String(calls.at(-1)?.init?.body))).toEqual({ mode: "valid_only" });
    await waitFor(() => expect(onCommitted).toHaveBeenCalledOnce());
  });
});
