import { cleanup, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import * as auth from "../../auth";
import { renderAt } from "../../test/render";
import PendingPage from "./index";

afterEach(cleanup);

describe("PendingPage", () => {
  it("tells the user to wait and can sign out", async () => {
    const logout = vi.fn(async () => undefined);
    vi.spyOn(auth, "useAuth").mockReturnValue({
      user: {
        id: "1", email: "p@x.io", name: null, status: "pending", auth_provider: "password",
        roles: [], departments: [], created_at: "", approved_by: null, approved_at: null,
      },
      status: "authenticated",
      isAdmin: false,
      login: vi.fn(),
      loginWithGoogle: vi.fn(),
      logout,
      reloadUser: vi.fn(async () => undefined),
    });
    renderAt(<PendingPage />, { path: "/pending", route: "/pending" });
    expect(screen.getByText("Waiting for approval")).toBeInTheDocument();
    expect(screen.getByText(/p@x.io/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Sign out" }));
    expect(logout).toHaveBeenCalled();
  });
});
