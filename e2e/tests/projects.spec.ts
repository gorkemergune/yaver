import { expect, test } from "@playwright/test";

import { seedProject, seedResearch, tag } from "../helpers/seed";

test.describe("projects (Projeler)", () => {
  test("a card shows owner, deliverable and open tasks; it opens the project's details", async ({ page }) => {
    const name = tag("E2E proje");
    const task = tag("E2E proje görevi");
    const id = seedProject(name, task, 3);

    await page.goto("/#/projects");
    await expect(page.getByRole("heading", { name: "Projeler", level: 1 })).toBeVisible();
    const card = page.getByTestId("project-card").filter({ hasText: name });
    await expect(card).toBeVisible();
    await expect(card).toContainText("Startup");
    await expect(card).toContainText("3 gün sonra");
    await expect(card).toContainText("Demo günü");
    await expect(card).toContainText("1 açık görev");

    await card.click();
    await expect(page).toHaveURL(`/#/projects?id=${String(id)}`);
    await expect(page.getByRole("heading", { name, level: 1 })).toBeVisible();
    await expect(page.getByText(task)).toBeVisible();
    await expect(page.getByRole("link", { name: "GitHub" })).toHaveAttribute("href", "https://github.com/acme/demo");

    await page.getByRole("button", { name: "‹ Projeler" }).click();
    await expect(page).toHaveURL(/#\/projects$/);
    await expect(card).toBeVisible();
  });
});

test.describe("research (Araştırma özeti)", () => {
  test("a project's research summary opens from its details", async ({ page }) => {
    const name = tag("E2E araştırma projesi");
    const title = tag("E2E araştırma özeti");
    const id = seedProject(name, tag("görev"), 5);
    seedResearch(title, id);

    await page.goto(`/#/projects?id=${String(id)}`);
    await page.getByRole("link", { name: title }).click();
    await expect(page.getByRole("heading", { name: title, level: 1 })).toBeVisible();
    await expect(page.getByRole("heading", { name: "Karşı görüşler" })).toBeVisible();
    await expect(page.getByRole("link", { name: "Kaynak" })).toHaveAttribute("href", "https://example.com/a");
    await page.getByRole("link", { name: `‹ ${name}` }).click();
    await expect(page.getByRole("heading", { name, level: 1 })).toBeVisible();
  });
});
