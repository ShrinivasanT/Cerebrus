import { cleanup, screen } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";

import { mockFetch, renderAt } from "../../test/render";
import ChannelsPage from ".";

afterEach(cleanup);

it("loads the telegram group", async () => {
  const { calls } = mockFetch({
    "GET /api/admin/settings": () => ({
      json: {
        revision: 2,
        items: [
          { key: "telegram.mode", group: "telegram", type: "enum", label: "Telegram", help: "", choices: ["off", "fake"],
            min: null, max: null, secret: false, services: [], warning: "", source: "env", value: "fake",
            is_set: true, hint: null, updated_at: null, updated_by: null },
          { key: "telegram.bot_token", group: "telegram", type: "str", label: "Bot token", help: "", choices: [],
            min: null, max: null, secret: true, services: [], warning: "", source: "db", value: null,
            is_set: true, hint: "…9xyz", updated_at: null, updated_by: null },
        ],
      },
    }),
  });
  renderAt(<ChannelsPage />);
  expect(await screen.findByRole("combobox", { name: "Telegram" })).toHaveValue("fake");
  expect(screen.getByText("set …9xyz")).toBeInTheDocument();
  expect(calls[0]?.key).toBe("GET /api/admin/settings");
});
