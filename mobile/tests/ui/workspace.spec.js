import { test, expect } from "@playwright/test";

async function signIn(page) {
  await page.goto("/");
  await expect(page.locator("#login-form")).toBeVisible();
  await page.locator("#username").fill("mobile-tester");
  await page.locator("#password").fill("Local-mobile-test-only-123!");
  await page.locator("#login-button").click();
  await expect(page).toHaveURL("http://127.0.0.1:5174/");
  await expect(page.locator(".stage-workspace")).toBeAttached();
  await expect(page.locator("body")).toHaveClass(/mobile-ready/);
}

test("preset help opens across bundled workspace screens", async ({ page }) => {
  await signIn(page);
  const launcher = page.getByRole("button", { name: "Help chatbot", exact: true });
  const dialog = page.getByRole("dialog", { name: "Help chatbot" });

  await launcher.click();
  await expect(dialog.getByRole("group").getByRole("button")).toHaveCount(6);
  await dialog.getByRole("button", { name: "Where can I find agents and guardrails?" }).click();
  await expect(dialog).toContainText("look under Agent behavior");
  await dialog.getByRole("button", { name: "Close help chatbot" }).click();
  await expect(dialog).toBeHidden();

  await page.goto("/settings");
  await expect(page.locator("body")).toHaveClass(/mobile-ready/);
  await launcher.click();
  await dialog.getByRole("button", { name: "Where do I find test results?" }).click();
  await dialog.getByRole("link", { name: "Find reports and track progress" }).click();
  await expect(page).toHaveURL(/\/user-guide#reports$/);
  await expect(
    page.getByRole("heading", { name: "Find reports and track progress" }),
  ).toBeVisible();
});

test("sign-in, mobile navigation, reload and sign-out use the bundled pages", async ({ page }) => {
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await signIn(page);
  await page.locator("#sidebar-toggle").click();
  const navigation = page.getByRole("navigation", { name: "Primary navigation" });
  await navigation.getByRole("button", { name: "Delivery & Operations" }).click();
  await navigation.getByRole("link", { name: "Execution reports" }).click();
  await expect(page.locator(".topbar h1")).toHaveText("Execution reports");
  await page.reload();
  await expect(page.locator(".topbar h1")).toHaveText("Execution reports");
  await page.locator("#sidebar-toggle").click();
  await navigation.getByRole("button", { name: "Administration" }).click();
  await navigation.getByRole("link", { name: "Documentation" }).click();
  await expect(page).toHaveURL(/\/documentation$/);
  await expect(page.locator("body")).toHaveClass(/mobile-ready/);
  await page.reload();
  await expect(page.locator("body")).toHaveClass(/mobile-ready/);
  await page.goto("/usage");
  await expect(page.locator(".topbar h1")).toHaveText("AI usage");
  await page.goto("/settings");
  await expect(page).toHaveURL(/\/settings$/);
  await expect(page.locator("body")).toHaveClass(/mobile-ready/);
  await page.goto("/");
  await expect(page.locator("body")).toHaveClass(/mobile-ready/);
  // The profile menu controls sign-out on a small screen.
  await page.locator("#profile-toggle").click();
  await page.locator("#logout").click();
  await expect(page.locator("#login-form")).toBeVisible();
  await page.goto("/");
  await expect(page.locator("#login-form")).toBeVisible();
  expect(errors).toEqual([]);
});

test("bundled mobile UI keeps file selection and browser export working", async ({ page }) => {
  await signIn(page);
  await page.locator("#requirement-file").setInputFiles({
    name: "mobile-requirements.pdf",
    mimeType: "application/pdf",
    buffer: Buffer.from(
      "%PDF-1.4\n% File-picker selection fixture; not submitted for ingestion.\n%%EOF",
    ),
  });
  await expect(page.locator("#file-name")).toHaveText("mobile-requirements.pdf");
  const download = page.waitForEvent("download");
  await page.evaluate(() => window.BrdPdf.download("Mobile preview export", "mobile-preview.pdf"));
  expect((await download).suggestedFilename()).toBe("mobile-preview.pdf");
  const horizontalOverflow = await page.evaluate(
    () => document.documentElement.scrollWidth > innerWidth + 1,
  );
  expect(horizontalOverflow).toBe(false);
});

test("connection loss is visible without clearing the requirements draft", async ({
  page,
  context,
}) => {
  await signIn(page);
  await page.locator("#description").fill("Review quotation test execution results.");
  await context.setOffline(true);
  await expect(page.locator(".native-notice")).toContainText("offline");
  await context.setOffline(false);
  await expect(page.locator(".native-notice")).toContainText("Connection restored");
  await expect(page.locator("#description")).toHaveValue(
    "Review quotation test execution results.",
  );
});
