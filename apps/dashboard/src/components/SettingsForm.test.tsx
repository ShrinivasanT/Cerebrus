import { cleanup, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it } from "vitest";

import { mockFetch, renderAt } from "../test/render";
import { SettingsForm, secretStatus, type SettingView } from "./SettingsForm";

afterEach(cleanup);

const base: SettingView = {
  key: "x",
  group: "g",
  type: "str",
  label: "X",
  help: "",
  choices: [],
  min: null,
  max: null,
  secret: false,
  services: [],
  warning: "",
  source: "default",
  value: null,
  is_set: false,
  hint: null,
  updated_at: null,
  updated_by: null,
};
const items: SettingView[] = [
  { ...base, key: "t.mode", type: "enum", label: "Mode", choices: ["off", "fake"], value: "fake", source: "env" },
  { ...base, key: "t.on", type: "bool", label: "Enabled", value: false },
  { ...base, key: "t.ttl", type: "int", label: "TTL", value: 10, min: 1, max: 60, source: "db" },
  { ...base, key: "t.kits", type: "list", label: "Kits", choices: ["gmail", "github"], value: ["gmail"] },
  { ...base, key: "t.domains", type: "list", label: "Domains", value: [] },
  { ...base, key: "t.key", type: "str", label: "API key", secret: true, is_set: true, hint: "…abcd", source: "db" },
  { ...base, key: "t.new", type: "str", label: "Other key", secret: true },
  { ...base, key: "t.json", type: "json", label: "Creds", secret: true },
  { ...base, key: "t.model", type: "str", label: "Model", value: "openai/x", warning: "Needs re-index" },
];

describe("secretStatus", () => {
  it("formats", () => {
    expect(secretStatus({ is_set: false, hint: null })).toBe("not set");
    expect(secretStatus({ is_set: true, hint: "…abcd" })).toBe("set …abcd");
    expect(secretStatus({ is_set: true, hint: null })).toBe("set");
  });
});

describe("SettingsForm", () => {
  it("renders by type and never prefills secrets", async () => {
    mockFetch({ "GET /api/admin/settings": () => ({ json: { revision: 3, items } }) });
    renderAt(<SettingsForm group="g" />);
    await screen.findByText("Mode");
    expect(screen.getByLabelText("Mode")).toHaveValue("fake");
    expect(screen.getByRole("switch", { name: "Enabled" })).not.toBeChecked();
    expect(screen.getByLabelText("TTL")).toHaveValue(10);
    expect(screen.getByRole("group", { name: "Kits" })).toBeInTheDocument();
    expect(screen.getByLabelText("API key")).toHaveValue("");
    expect(screen.getByText("set …abcd")).toBeInTheDocument();
    expect(screen.getAllByText("not set").length).toBe(2);
    expect(screen.getByRole("note")).toHaveTextContent("Needs re-index");
    expect(screen.getAllByText("db").length).toBeGreaterThan(0);
  });

  it("saves values with PUT", async () => {
    const { calls } = mockFetch({
      "GET /api/admin/settings": () => ({ json: { revision: 1, items } }),
      "PUT /api/admin/settings/t.mode": () => ({ json: items[0] }),
      "PUT /api/admin/settings/t.key": () => ({ json: items[5] }),
      "PUT /api/admin/settings/t.kits": () => ({ json: items[3] }),
      "PUT /api/admin/settings/t.domains": () => ({ json: items[4] }),
    });
    const user = userEvent.setup();
    renderAt(<SettingsForm group="g" />);
    await screen.findByText("Mode");
    await user.selectOptions(screen.getByLabelText("Mode"), "off");
    await user.click(within(screen.getByTestId("setting-t.mode")).getByText("Save"));
    await user.type(screen.getByLabelText("API key"), "sk-new");
    await user.click(within(screen.getByTestId("setting-t.key")).getByText("Replace"));
    await user.click(within(screen.getByTestId("setting-t.kits")).getByLabelText("github"));
    await user.click(within(screen.getByTestId("setting-t.kits")).getByText("Save"));
    await user.type(screen.getByLabelText("Domains"), "a.com, b.com");
    await user.click(within(screen.getByTestId("setting-t.domains")).getByText("Save"));
    await waitFor(() => expect(calls.filter((c) => c.key.startsWith("PUT")).length).toBe(4));
    const put = (k: string) => calls.find((c) => c.key === `PUT /api/admin/settings/${k}`)?.body;
    expect(put("t.mode")).toEqual({ value: "off" });
    expect(put("t.key")).toEqual({ value: "sk-new" });
    expect(put("t.kits")).toEqual({ value: ["gmail", "github"] });
    expect(put("t.domains")).toEqual({ value: ["a.com", "b.com"] });
  });

  it("accepts pasted JSON and rejects invalid JSON", async () => {
    const { calls } = mockFetch({
      "GET /api/admin/settings": () => ({ json: { revision: 1, items } }),
      "PUT /api/admin/settings/t.json": () => ({ json: items[7] }),
    });
    const user = userEvent.setup();
    renderAt(<SettingsForm group="g" />);
    await screen.findByText("Creds");
    const row = within(screen.getByTestId("setting-t.json"));
    await user.click(row.getByText("Save"));
    expect(await row.findByRole("alert")).toHaveTextContent("valid JSON");
    await user.click(row.getByLabelText("Creds"));
    await user.paste('{"a":1}');
    await user.click(row.getByText("Save"));
    await waitFor(() => expect(calls.some((c) => c.key === "PUT /api/admin/settings/t.json")).toBe(true));
    expect(calls.find((c) => c.key === "PUT /api/admin/settings/t.json")?.body).toEqual({ value: { a: 1 } });
  });

  it("reads an uploaded JSON file", async () => {
    mockFetch({ "GET /api/admin/settings": () => ({ json: { revision: 1, items } }) });
    const user = userEvent.setup();
    renderAt(<SettingsForm group="g" />);
    await screen.findByText("Creds");
    const file = new File(['{"k":"v"}'], "c.json", { type: "application/json" });
    await user.upload(screen.getByLabelText("Creds file"), file);
    await waitFor(() => expect(screen.getByLabelText("Creds")).toHaveValue('{"k":"v"}'));
  });

  it("clears a secret with DELETE after confirmation", async () => {
    const { calls } = mockFetch({
      "GET /api/admin/settings": () => ({ json: { revision: 1, items } }),
      "DELETE /api/admin/settings/t.key": () => ({ status: 204 }),
    });
    const user = userEvent.setup();
    renderAt(<SettingsForm group="g" />);
    await screen.findByText("API key");
    const row = within(screen.getByTestId("setting-t.key"));
    await user.click(row.getByText("Clear"));
    expect(calls.some((c) => c.key.startsWith("DELETE"))).toBe(false);
    await user.click(row.getByText("Confirm clear"));
    await waitFor(() => expect(calls.some((c) => c.key === "DELETE /api/admin/settings/t.key")).toBe(true));
  });

  it("shows server validation errors", async () => {
    mockFetch({
      "GET /api/admin/settings": () => ({ json: { revision: 1, items } }),
      "PUT /api/admin/settings/t.model": () => ({ status: 422, json: { detail: "llm: must be a valid model" } }),
    });
    const user = userEvent.setup();
    renderAt(<SettingsForm group="g" />);
    await screen.findByText("Model");
    await user.click(within(screen.getByTestId("setting-t.model")).getByText("Save"));
    expect(await screen.findByText("llm: must be a valid model")).toBeInTheDocument();
  });
});
