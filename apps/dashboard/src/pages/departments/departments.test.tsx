import { cleanup, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it } from "vitest";

import { mockFetch, renderAt } from "../../test/render";
import DepartmentsPage from "./index";

afterEach(cleanup);

const list = [{ id: "d1", name: "eng" }];

describe("DepartmentsPage", () => {
  it("lists and creates departments", async () => {
    const m = mockFetch({
      "GET /api/admin/departments": () => ({ json: list }),
      "POST /api/admin/departments": () => ({ status: 201, json: list[0] }),
    });
    renderAt(<DepartmentsPage />);
    expect(await screen.findByText("eng")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Name"), "ops");
    await userEvent.click(screen.getByRole("button", { name: "Add department" }));
    expect(m.calls.find((c) => c.key === "POST /api/admin/departments")?.body).toEqual({ name: "ops" });
  });

  it("renames a department", async () => {
    const m = mockFetch({
      "GET /api/admin/departments": () => ({ json: list }),
      "PUT /api/admin/departments/d1": () => ({ json: list[0] }),
    });
    renderAt(<DepartmentsPage />);
    await userEvent.click(await screen.findByRole("button", { name: "Edit" }));
    const input = screen.getByLabelText("Name of eng");
    await userEvent.clear(input);
    await userEvent.type(input, "platform");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(m.calls.find((c) => c.key === "PUT /api/admin/departments/d1")?.body).toEqual({ name: "platform" });
  });

  it("confirms before deleting", async () => {
    const m = mockFetch({
      "GET /api/admin/departments": () => ({ json: list }),
      "DELETE /api/admin/departments/d1": () => ({ status: 204 }),
    });
    renderAt(<DepartmentsPage />);
    await userEvent.click(await screen.findByRole("button", { name: "Delete" }));
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(m.calls.some((c) => c.key.startsWith("DELETE"))).toBe(false);
    await userEvent.click(screen.getByRole("button", { name: "Delete" }));
    await userEvent.click(screen.getByRole("button", { name: "Yes, delete" }));
    expect(m.calls.some((c) => c.key === "DELETE /api/admin/departments/d1")).toBe(true);
  });
});
