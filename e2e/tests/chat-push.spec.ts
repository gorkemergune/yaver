import { expect, test } from "@playwright/test";

import { sql } from "../helpers/db";
import { tag } from "../helpers/seed";

test.describe("chat (messages nobody asked for)", () => {
  test("a job's message shows up at once, not at the next minute poll", async ({ page, request }) => {
    const title = tag("E2E takip");
    sql(`INSERT INTO followups (title, status, check_rule) VALUES ('${title}', 'waiting', 'daily');`);
    await page.goto("/#/chat");
    await expect(page.getByRole("textbox")).toBeVisible();
    await page.waitForTimeout(1500); // the office stream is open

    const run = await request.post("/api/jobs/followups/run?force=true");
    expect(run.ok()).toBe(true);

    // well under the 60 s poll: the "message" event of the office stream reloaded it
    await expect(page.getByText(title)).toBeVisible({ timeout: 8_000 });
  });
});
