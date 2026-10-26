import { cleanup, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import * as auth from "../../auth";
import { renderAt } from "../../test/render";
import LoginPage from "./index";

afterEach(cleanup);

function mockAuth(over: Partial<auth.AuthState> = {}) {
  const state: auth.AuthState = {
    user: null,
    status: "anonymous",
    isAdmin: false,
    reloadUser: vi.fn(async () => undefined),
    login: vi.fn(async () => undefined),
    loginWithGoogle: vi.fn(),
    logout: vi.fn(async () => undefined),
    ...over,
  };
  vi.spyOn(auth, "useAuth").mockReturnValue(state);
  return state;
}

describe("LoginPage", () => {
  it("submits email and password", async () => {
    const state = mockAuth();
    renderAt(<LoginPage />, { path: "/login", route: "/login" });
    await userEvent.type(screen.getByLabelText("Email"), "a@x.io");
    await userEvent.type(screen.getByLabelText("Password"), "secret");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(state.login).toHaveBeenCalledWith("a@x.io", "secret");
  });

  it("shows the API error on a failed login", async () => {
    mockAuth({ login: vi.fn(async () => Promise.reject(new Error("Invalid credentials"))) });
    renderAt(<LoginPage />, { path: "/login", route: "/login" });
    await userEvent.type(screen.getByLabelText("Email"), "a@x.io");
    await userEvent.type(screen.getByLabelText("Password"), "x");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Invalid credentials");
  });

  it("starts Google sign-in", async () => {
    const state = mockAuth();
    renderAt(<LoginPage />, { path: "/login", route: "/login" });
    await userEvent.click(screen.getByRole("button", { name: "Sign in with Google" }));
    expect(state.loginWithGoogle).toHaveBeenCalled();
  });

  it("explains ?error= codes", () => {
    mockAuth();
    renderAt(<LoginPage />, { path: "/login", route: "/login?error=domain" });
    expect(screen.getByRole("alert")).toHaveTextContent("domain is not allowed");
  });
});
