/** Test helper (frozen in wave 0): render a page inside the app's providers at a route. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, type RenderResult } from "@testing-library/react";
import type { ReactElement } from "react";
import { createMemoryRouter, RouterProvider } from "react-router";

export function renderAt(
  element: ReactElement,
  { path = "/", route = "/" }: { path?: string; route?: string } = {},
): RenderResult {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const router = createMemoryRouter([{ path, element }], { initialEntries: [route] });
  return render(
    <QueryClientProvider client={client}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
}

/** Replace global fetch with a handler keyed by "METHOD /api/path" (query string ignored). */
export function mockFetch(
  handlers: Record<string, (body: unknown) => { status?: number; json?: unknown }>,
): { calls: { key: string; body: unknown }[] } {
  const calls: { key: string; body: unknown }[] = [];
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), "http://test");
    const key = `${init?.method ?? "GET"} ${url.pathname}`;
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ key, body });
    const handler = handlers[key];
    if (!handler) return new Response(JSON.stringify({ detail: `no mock for ${key}` }), { status: 500 });
    const { status = 200, json } = handler(body);
    return new Response(status === 204 ? null : JSON.stringify(json ?? {}), {
      status,
      headers: { "Content-Type": "application/json" },
    });
  }) as typeof fetch;
  return { calls };
}
