import { describe, expect, it } from "vitest";

import { ApiError, api, buildUrl, configureAuth, errorMessage } from "../api/client";
import { mockFetch } from "./render";

describe("api client", () => {
  it("prefixes /api and drops empty query values", () => {
    expect(buildUrl("/admin/users", { status: "pending", offset: 0, q: "" })).toBe(
      "/api/admin/users?status=pending&offset=0",
    );
  });

  it("refreshes once on 401 and retries", async () => {
    let calls = 0;
    mockFetch({
      "GET /api/me": () => (calls++ === 0 ? { status: 401, json: { detail: "expired" } } : { json: { ok: 1 } }),
    });
    configureAuth({ getToken: () => "old", refresh: async () => "new", onUnauthorized: () => undefined });
    await expect(api("/me")).resolves.toEqual({ ok: 1 });
  });

  it("raises ApiError with the detail", async () => {
    mockFetch({ "POST /api/x": () => ({ status: 409, json: { detail: "exists" } }) });
    const err = await api("/x", { method: "POST", body: {} }).catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect(errorMessage(err)).toBe("exists");
  });
});
