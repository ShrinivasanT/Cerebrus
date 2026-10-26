import { cleanup, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it } from "vitest";

import { mockFetch, renderAt } from "../../test/render";
import RolesPage from "./index";

afterEach(cleanup);

const list = [{ id: "r1", name: "member", description: "Everyone" }];

describe("RolesPage", () => {
  it("lists and creates roles", async () => {
    const m = mockFetch({
      "GET /api/admin/roles": () => ({ json: list }),
      "POST /api/admin/roles": () => ({ status: 201, json: list[0] }),
    });
    renderAt(<RolesPage />);
    expect(await screen.findByText("Everyone")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Name"), "finance");
    await userEvent.click(screen.getByRole("button", { name: "Add role" }));
    expect(m.calls.find((c) => c.key === "POST /api/admin/roles")?.body).toEqual({ name: "finance", description: null });
  });

  it("renames a role", async () => {
    const m = mockFetch({
      "GET /api/admin/roles": () => ({ json: list }),
      "PUT /api/admin/roles/r1": () => ({ json: list[0] }),
    });
    renderAt(<RolesPage />);
    await userEvent.click(await screen.findByRole("button", { name: "Edit" }));
    const input = screen.getByLabelText("Name of member");
    await userEvent.clear(input);
    await userEvent.type(input, "staff");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(m.calls.find((c) => c.key === "PUT /api/admin/roles/r1")?.body).toEqual({ name: "staff", description: "Everyone" });
  });

  it("confirms before deleting and shows a conflict", async () => {
    const m = mockFetch({
      "GET /api/admin/roles": () => ({ json: list }),
      "DELETE /api/admin/roles/r1": () => ({ status: 409, json: { detail: "in use" } }),
    });
    renderAt(<RolesPage />);
    await userEvent.click(await screen.findByRole("button", { name: "Delete" }));
    expect(m.calls.some((c) => c.key.startsWith("DELETE"))).toBe(false);
    await userEvent.click(screen.getByRole("button", { name: "Yes, delete" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("in use");
  });
});
