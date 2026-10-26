/**
 * Fetch wrapper for the control-plane API (frozen in wave 0).
 *
 * Every path is relative to the control plane (e.g. "/admin/users"); the client prefixes "/api",
 * which nginx (and the Vite dev proxy) strips. JSON in and out. The access token comes from the
 * auth module via configureAuth(); on a 401 the client asks it to refresh once and retries.
 * Never log request bodies or responses: they can hold secrets and user data.
 */

export const API_PREFIX = "/api";

export class ApiError extends Error {
  readonly status: number;
  /** FastAPI's `detail` (string or validation list) when present. */
  readonly detail: unknown;

  constructor(status: number, detail: unknown) {
    super(typeof detail === "string" ? detail : `Request failed (${status})`);
    this.status = status;
    this.detail = detail;
  }
}

interface AuthHooks {
  getToken: () => string | null;
  /** Returns a fresh access token, or null when the session is gone. */
  refresh: () => Promise<string | null>;
  onUnauthorized: () => void;
}

let hooks: AuthHooks = {
  getToken: () => null,
  refresh: async () => null,
  onUnauthorized: () => undefined,
};

export function configureAuth(next: AuthHooks): void {
  hooks = next;
}

export interface RequestOptions {
  method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  body?: unknown;
  query?: Record<string, string | number | boolean | undefined | null>;
  /** Extra headers (the session endpoints need X-CB-Client). */
  headers?: Record<string, string>;
  /** Skip the Authorization header and the refresh-on-401 retry (login, signup, refresh). */
  anonymous?: boolean;
}

export function buildUrl(path: string, query?: RequestOptions["query"]): string {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query ?? {})) {
    if (value !== undefined && value !== null && value !== "") params.set(key, String(value));
  }
  const qs = params.toString();
  return `${API_PREFIX}${path}${qs ? `?${qs}` : ""}`;
}

async function send(path: string, opts: RequestOptions, token: string | null): Promise<Response> {
  const headers: Record<string, string> = { Accept: "application/json", ...opts.headers };
  if (opts.body !== undefined) headers["Content-Type"] = "application/json";
  if (token && !opts.anonymous) headers.Authorization = `Bearer ${token}`;
  return fetch(buildUrl(path, opts.query), {
    method: opts.method ?? "GET",
    headers,
    body: opts.body === undefined ? undefined : JSON.stringify(opts.body),
    credentials: "same-origin",
  });
}

async function parse<T>(resp: Response): Promise<T> {
  if (resp.status === 204) return undefined as T;
  const text = await resp.text();
  const data: unknown = text ? JSON.parse(text) : undefined;
  if (!resp.ok) {
    const detail =
      data && typeof data === "object" && "detail" in data
        ? (data as { detail: unknown }).detail
        : data;
    throw new ApiError(resp.status, detail);
  }
  return data as T;
}

export async function api<T>(path: string, opts: RequestOptions = {}): Promise<T> {
  let resp = await send(path, opts, hooks.getToken());
  if (resp.status === 401 && !opts.anonymous) {
    const fresh = await hooks.refresh();
    if (!fresh) {
      hooks.onUnauthorized();
      return parse<T>(resp);
    }
    resp = await send(path, opts, fresh);
  }
  return parse<T>(resp);
}

/** Human-readable message for an error from api(). */
export function errorMessage(err: unknown): string {
  if (err instanceof ApiError) {
    if (typeof err.detail === "string") return err.detail;
    if (Array.isArray(err.detail)) {
      return err.detail
        .map((d) => (d && typeof d === "object" && "msg" in d ? String(d.msg) : String(d)))
        .join("; ");
    }
    return err.message;
  }
  return err instanceof Error ? err.message : "Something went wrong";
}
