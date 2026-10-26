import { cleanup, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it } from "vitest";

import { mockFetch, renderAt } from "../../test/render";
import SignupPage from "./index";

afterEach(cleanup);

async function fill() {
  await userEvent.type(screen.getByLabelText("Email"), "new@x.io");
  await userEvent.type(screen.getByLabelText(/^Password/), "a-long-password-1");
  await userEvent.click(screen.getByRole("button", { name: "Request access" }));
}

describe("SignupPage", () => {
  it("shows the review message on 202", async () => {
    const m = mockFetch({ "POST /api/auth/signup": () => ({ status: 202, json: { status: "received" } }) });
    renderAt(<SignupPage />, { path: "/signup", route: "/signup" });
    await fill();
    expect(await screen.findByText(/An admin will review/)).toBeInTheDocument();
    expect(m.calls[0]?.body).toEqual({ email: "new@x.io", password: "a-long-password-1" });
  });

  it("explains a disabled sign-up (403)", async () => {
    mockFetch({ "POST /api/auth/signup": () => ({ status: 403, json: { detail: "signup is disabled" } }) });
    renderAt(<SignupPage />, { path: "/signup", route: "/signup" });
    await fill();
    expect(await screen.findByRole("alert")).toHaveTextContent("Sign-up is disabled");
  });

  it("shows the domain error (422)", async () => {
    mockFetch({
      "POST /api/auth/signup": () => ({ status: 422, json: { detail: "email domain not allowed" } }),
    });
    renderAt(<SignupPage />, { path: "/signup", route: "/signup" });
    await fill();
    expect(await screen.findByRole("alert")).toHaveTextContent("email domain not allowed");
  });
});
