/**
 * 키트 HTTP 클라이언트. 화면은 이것만 쓴다(spec/modules/ui.md 「API 묶음」).
 * 모양은 spec/openapi — core.yaml(목록·오류), audit.yaml(이력), perm.yaml(`/kit/perm/me/`).
 */

/** core.yaml `Error`. */
export interface KitErrorBody {
  readonly error: string;
  readonly message: string;
  readonly fields: Readonly<Record<string, readonly string[]>>;
  readonly module?: string;
}

/** 목록의 한 줄. 서버가 읽을 수 있는 필드만 준다 — 없는 키는 그리지 않는다. */
export type Row = { readonly id: number | string } & Readonly<Record<string, unknown>>;

/** core.yaml `ListPage`. */
export interface ListPage<R extends Row = Row> {
  readonly items: readonly R[];
  readonly total: number;
  readonly page: number;
  readonly page_size: number;
}

/** core.yaml 목록 쿼리. `filter` 키는 `<경로>` 또는 `<경로>__in`(값 배열은 쉼표로 잇는다). */
export interface ListQuery {
  readonly q?: string;
  readonly filter?: Readonly<Record<string, string | readonly string[]>>;
  readonly sort?: string;
  readonly page?: number;
  readonly page_size?: number;
}

/** audit.yaml `TimelineItem`. */
export interface TimelineItem {
  readonly at: string;
  readonly actor: { readonly sub: string; readonly kind: string; readonly display: string };
  readonly via: "web" | "api" | "mcp" | "ai" | "job" | "import";
  readonly action: string;
  /** 사람 읽는 동작 이름(`예약 수정`). */
  readonly action_label: string;
  readonly changes: Readonly<Record<string, readonly [unknown, unknown]>>;
  /** 필드 → verbose_name. */
  readonly labels: Readonly<Record<string, string>>;
  /** 필드 → 표시값 `[이전, 이후]`(선택지 라벨·연결 객체 이름, 빈 값은 null). */
  readonly shown: Readonly<Record<string, readonly [string | null, string | null]>>;
  readonly ai_draft: unknown;
}

/** perm.yaml `/kit/perm/me/`. */
export interface Me {
  readonly tenant: string | null;
  readonly scopes: readonly string[];
}

export type KitAuth =
  /** 같은 출처 세션 쿠키. 쓰기 요청에 `csrftoken` 쿠키를 `X-CSRFToken` 으로 싣는다. */
  | { readonly kind: "session"; readonly tenant?: string }
  /** OAuth 접근 토큰. 쿠키를 보내지 않는다. */
  | { readonly kind: "bearer"; readonly token: string; readonly tenant?: string };

export class KitApiError extends Error {
  readonly status: number;
  readonly error: string;
  readonly fields: Readonly<Record<string, readonly string[]>>;

  constructor(status: number, body: KitErrorBody) {
    super(body.message || body.error);
    this.name = "KitApiError";
    this.status = status;
    this.error = body.error;
    this.fields = body.fields;
  }
}

export interface Download {
  readonly blob: Blob;
  readonly filename: string;
}

export interface KitClient {
  readonly me: () => Promise<Me>;
  readonly list: <R extends Row = Row>(path: string, query?: ListQuery) => Promise<ListPage<R>>;
  readonly get: <T>(path: string) => Promise<T>;
  readonly patch: <T>(path: string, body: unknown) => Promise<T>;
  readonly post: <T>(path: string, body?: unknown) => Promise<T>;
  /** 파일 하나를 `multipart/form-data` 의 `field`(기본 `file`)로 올린다. */
  readonly upload: <T>(path: string, file: Blob, filename?: string, field?: string) => Promise<T>;
  readonly timeline: (type: string, id: string | number) => Promise<readonly TimelineItem[]>;
  /** 목록과 같은 쿼리로 내려받기(쪽 인자는 뺀다). */
  readonly download: (
    path: string,
    query?: ListQuery,
    extra?: Readonly<Record<string, string>>,
  ) => Promise<Download>;
  readonly login: (
    username: string,
    password: string,
  ) => Promise<{ status: "ok" | "totp_required" }>;
  /** 제공자 로그아웃 주소(앱이 사용자를 그리로 보낸다) 또는 `null`(앱 세션만 끝남). */
  readonly logout: () => Promise<string | null>;
}

const SAFE = new Set(["GET", "HEAD", "OPTIONS"]);

/** 쿼리 문자열. 빈 값은 싣지 않는다. */
export function listSearch(
  query: ListQuery = {},
  extra: Readonly<Record<string, string>> = {},
): string {
  const params = new URLSearchParams();
  if (query.q) params.set("q", query.q);
  for (const [key, value] of Object.entries(query.filter ?? {})) {
    const text = typeof value === "string" ? value : value.join(",");
    if (text !== "") params.set(`filter[${key}]`, text);
  }
  if (query.sort) params.set("sort", query.sort);
  if (query.page !== undefined) params.set("page", String(query.page));
  if (query.page_size !== undefined) params.set("page_size", String(query.page_size));
  for (const [key, value] of Object.entries(extra)) params.set(key, value);
  const text = params.toString();
  return text ? `?${text}` : "";
}

function cookie(name: string): string {
  if (typeof document === "undefined") return "";
  for (const part of document.cookie.split(";")) {
    const [key, ...rest] = part.trim().split("=");
    if (key === name) return decodeURIComponent(rest.join("="));
  }
  return "";
}

function isErrorBody(value: unknown): value is KitErrorBody {
  if (typeof value !== "object" || value === null) return false;
  const v = value as Record<string, unknown>;
  return (
    typeof v.error === "string" &&
    typeof v.message === "string" &&
    typeof v.fields === "object" &&
    v.fields !== null
  );
}

function filenameOf(response: Response, fallback: string): string {
  const header = response.headers.get("Content-Disposition") ?? "";
  const star = header.match(/filename\*=UTF-8''([^;]+)/i);
  if (star?.[1]) return decodeURIComponent(star[1]);
  const plain = header.match(/filename="?([^";]+)"?/i);
  return plain?.[1] ?? fallback;
}

export function createKitClient(
  baseUrl: string,
  auth: KitAuth,
  fetcher: typeof fetch = fetch,
): KitClient {
  const base = baseUrl.replace(/\/$/, "");

  async function send(
    method: string,
    path: string,
    body?: unknown,
    accept = "application/json",
  ): Promise<Response> {
    const headers: Record<string, string> = { Accept: accept };
    if (auth.tenant) headers["X-Tenant"] = auth.tenant;
    if (auth.kind === "bearer") headers.Authorization = `Bearer ${auth.token}`;
    if (auth.kind === "session" && !SAFE.has(method)) {
      if (!cookie("csrftoken"))
        await fetcher(`${base}/kit/auth/csrf/`, { credentials: "same-origin" });
      headers["X-CSRFToken"] = cookie("csrftoken");
    }
    const form = body instanceof FormData;
    if (body !== undefined && !form) headers["Content-Type"] = "application/json";
    const response = await fetcher(`${base}${path}`, {
      method,
      headers,
      credentials: auth.kind === "session" ? "same-origin" : "omit",
      ...(body === undefined ? {} : { body: form ? body : JSON.stringify(body) }),
    });
    if (!response.ok) {
      const data: unknown = await response.json().catch(() => null);
      throw new KitApiError(
        response.status,
        isErrorBody(data)
          ? data
          : { error: "http_error", message: `HTTP ${response.status}`, fields: {} },
      );
    }
    return response;
  }

  async function json<T>(method: string, path: string, body?: unknown): Promise<T> {
    const response = await send(method, path, body);
    if (response.status === 204) return undefined as T;
    return (await response.json()) as T;
  }

  return {
    me: () => json<Me>("GET", "/kit/perm/me/"),
    list: <R extends Row = Row>(path: string, query?: ListQuery) =>
      json<ListPage<R>>("GET", `${path}${listSearch(query)}`),
    get: <T>(path: string) => json<T>("GET", path),
    patch: <T>(path: string, body: unknown) => json<T>("PATCH", path, body),
    post: <T>(path: string, body?: unknown) => json<T>("POST", path, body),
    upload: <T>(path: string, file: Blob, filename = "upload", field = "file") => {
      const form = new FormData();
      form.append(field, file, filename);
      return json<T>("POST", path, form);
    },
    timeline: async (type, id) =>
      (
        await json<{ items: TimelineItem[] }>(
          "GET",
          `/kit/audit/${encodeURIComponent(type)}/${encodeURIComponent(String(id))}/`,
        )
      ).items,
    download: async (path, query = {}, extra = {}) => {
      const { page: _page, page_size: _size, ...rest } = query;
      const response = await send("GET", `${path}${listSearch(rest, extra)}`, undefined, "*/*");
      return { blob: await response.blob(), filename: filenameOf(response, "export") };
    },
    login: (username, password) =>
      json<{ status: "ok" | "totp_required" }>("POST", "/kit/auth/login/", { username, password }),
    logout: async () =>
      (await json<{ end_session_url: string } | undefined>("POST", "/kit/auth/logout/"))
        ?.end_session_url ?? null,
  };
}
