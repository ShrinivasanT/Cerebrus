import { cleanup, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it } from "vitest";

import { mockFetch, renderAt } from "../../test/render";
import LevelsPage from "./index";

afterEach(cleanup);

const list = [{ name: "public", rank: 0 }, { name: "secret", rank: 3 }];

describe("LevelsPage", () => {
  it("lists levels and creates one", async () => {
    const m = mockFetch({
      "GET /api/admin/levels": () => ({ json: list }),
      "POST /api/admin/levels": () => ({ status: 201, json: { name: "team", rank: 2 } }),
    });
    renderAt(<LevelsPage />);
    expect(await screen.findByText("secret")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Name"), "team");
    await userEvent.type(screen.getByLabelText("Rank"), "2");
    await userEvent.click(screen.getByRole("button", { name: "Add level" }));
    expect(m.calls.find((c) => c.key === "POST /api/admin/levels")?.body).toEqual({ name: "team", rank: 2 });
  });

  it("deletes after confirmation and shows built-in errors", async () => {
    const m = mockFetch({
      "GET /api/admin/levels": () => ({ json: list }),
      "DELETE /api/admin/levels/public": () => ({ status: 409, json: { detail: "built-in" } }),
    });
    renderAt(<LevelsPage />);
    await userEvent.click((await screen.findAllByRole("button", { name: "Delete" }))[0]!);
    expect(m.calls.some((c) => c.key.startsWith("DELETE"))).toBe(false);
    await userEvent.click(screen.getByRole("button", { name: "Yes, delete" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("built-in");
  });
});
