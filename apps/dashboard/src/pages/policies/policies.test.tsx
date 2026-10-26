import { cleanup, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it } from "vitest";

import { mockFetch, renderAt } from "../../test/render";
import PoliciesPage from "./index";

afterEach(cleanup);

const base = {
  "GET /api/admin/roles": () => ({ json: [{ id: "r1", name: "member", description: null }] }),
  "GET /api/admin/departments": () => ({ json: [{ id: "d1", name: "eng" }] }),
  "GET /api/admin/levels": () => ({ json: [{ name: "public", rank: 0 }, { name: "internal", rank: 1 }] }),
};
const policy = { id: "p1", source_type: "google_drive", role_id: "r1", department_id: null, max_level: "internal", effect: "allow" };

describe("PoliciesPage", () => {
  it("lists policies with role names", async () => {
    mockFetch({ ...base, "GET /api/admin/policies": () => ({ json: [policy] }) });
    renderAt(<PoliciesPage />);
    expect(await screen.findByText("google_drive")).toBeInTheDocument();
    expect(await screen.findByRole("cell", { name: "member" })).toBeInTheDocument();
  });

  it("creates a policy", async () => {
    const m = mockFetch({
      ...base,
      "GET /api/admin/policies": () => ({ json: [] }),
      "POST /api/admin/policies": () => ({ status: 201, json: policy }),
    });
    renderAt(<PoliciesPage />);
    await userEvent.type(await screen.findByLabelText("Source type"), "google_drive");
    await userEvent.selectOptions(await screen.findByLabelText("Role"), "member");
    await userEvent.selectOptions(screen.getByLabelText("Max level"), "internal");
    await userEvent.click(screen.getByRole("button", { name: "Add policy" }));
    expect(m.calls.find((c) => c.key === "POST /api/admin/policies")?.body).toEqual({
      source_type: "google_drive", role_id: "r1", department_id: null, max_level: "internal",
    });
  });

  it("deletes after confirmation", async () => {
    const m = mockFetch({
      ...base,
      "GET /api/admin/policies": () => ({ json: [policy] }),
      "DELETE /api/admin/policies/p1": () => ({ status: 204 }),
    });
    renderAt(<PoliciesPage />);
    await userEvent.click(await screen.findByRole("button", { name: "Delete" }));
    await userEvent.click(screen.getByRole("button", { name: "Yes, delete" }));
    expect(m.calls.some((c) => c.key === "DELETE /api/admin/policies/p1")).toBe(true);
  });

  it("shows validation errors", async () => {
    mockFetch({
      ...base,
      "GET /api/admin/policies": () => ({ json: [] }),
      "POST /api/admin/policies": () => ({ status: 422, json: { detail: "role_id does not exist" } }),
    });
    renderAt(<PoliciesPage />);
    await userEvent.type(await screen.findByLabelText("Source type"), "x");
    await userEvent.click(screen.getByRole("button", { name: "Add policy" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("role_id does not exist");
  });
});
