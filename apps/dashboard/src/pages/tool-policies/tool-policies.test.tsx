import { cleanup, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it } from "vitest";

import { mockFetch, renderAt } from "../../test/render";
import ToolPoliciesPage from "./index";

afterEach(cleanup);

const base = {
  "GET /api/admin/roles": () => ({ json: [{ id: "r1", name: "admin", description: null }] }),
  "GET /api/admin/departments": () => ({ json: [{ id: "d1", name: "eng" }] }),
};
const rule = { id: "t1", toolkit: "github", role_id: null, department_id: "d1", access: "read" };

describe("ToolPoliciesPage", () => {
  it("lists rules", async () => {
    mockFetch({ ...base, "GET /api/admin/tool-policies": () => ({ json: [rule] }) });
    renderAt(<ToolPoliciesPage />);
    expect(await screen.findByText("github")).toBeInTheDocument();
    expect(await screen.findByRole("cell", { name: "eng" })).toBeInTheDocument();
  });

  it("offers only the three toolkits and creates a rule", async () => {
    const m = mockFetch({
      ...base,
      "GET /api/admin/tool-policies": () => ({ json: [] }),
      "POST /api/admin/tool-policies": () => ({ status: 201, json: rule }),
    });
    renderAt(<ToolPoliciesPage />);
    const toolkit = await screen.findByLabelText("Toolkit");
    expect(Array.from((toolkit as HTMLSelectElement).options).map((o) => o.value)).toEqual([
      "gmail", "googlecalendar", "github",
    ]);
    await userEvent.selectOptions(toolkit, "github");
    await userEvent.selectOptions(await screen.findByLabelText("Role"), "admin");
    await userEvent.selectOptions(screen.getByLabelText("Access"), "write");
    await userEvent.click(screen.getByRole("button", { name: "Add tool policy" }));
    expect(m.calls.find((c) => c.key === "POST /api/admin/tool-policies")?.body).toEqual({
      toolkit: "github", role_id: "r1", department_id: null, access: "write",
    });
  });

  it("surfaces a duplicate (409) and deletes after confirmation", async () => {
    const m = mockFetch({
      ...base,
      "GET /api/admin/tool-policies": () => ({ json: [rule] }),
      "POST /api/admin/tool-policies": () => ({ status: 409, json: { detail: "duplicate" } }),
      "DELETE /api/admin/tool-policies/t1": () => ({ status: 204 }),
    });
    renderAt(<ToolPoliciesPage />);
    await userEvent.click(await screen.findByRole("button", { name: "Add tool policy" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("duplicate");
    await userEvent.click(screen.getByRole("button", { name: "Delete" }));
    await userEvent.click(screen.getByRole("button", { name: "Yes, delete" }));
    expect(m.calls.some((c) => c.key === "DELETE /api/admin/tool-policies/t1")).toBe(true);
  });
});
