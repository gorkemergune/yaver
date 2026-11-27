import { expect, test } from "@playwright/test";

import { sql } from "../helpers/db";

test.describe("health watch (Raporlar → Sağlık)", () => {
  test("a failed nightly check is red on the reports tab", async ({ page }) => {
    sql(`
      INSERT INTO health_checks (run_at, "check", ok, detail) VALUES
        (now(), 'backup_age', false, 'Son yedek 30 saat önce (e2e)'),
        (now(), 'disk', true, 'Boş alan 900 GB / 1000 GB');
    `);

    await page.goto("/#/reports");
    const card = page.getByRole("region", { name: "Sağlık" });
    await expect(card).toContainText("🔴 Sağlık: 1 sorun");
    await expect(card).toContainText("✗ Son yedek: Son yedek 30 saat önce (e2e)");
    await expect(card).toContainText("✓ Disk: Boş alan 900 GB / 1000 GB");
  });
});
