import { expect, type Locator, type Page } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";

// Real-backend journeys: the Next server reads the disposable API given by
// MATCHFORGE_REMEDIATION_BACKEND (see playwright.config.ts).
export const backendRequired = () => !process.env.MATCHFORGE_RESOLUTION_BACKEND;

export async function approveResolutionDecision(page: Page, review: Locator, token: string, reason: string) {
  await review.getByRole("textbox", { name: "Why" }).fill(reason);
  await review.getByRole("button", { name: "Preview the change" }).click();
  await expect(review.getByRole("heading", { name: /^Ready to apply/ })).toBeVisible({ timeout: 30_000 });
  const apply = review.getByRole("button", { name: /^Apply: / });
  await expect(apply).toBeDisabled();
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  await review.getByLabel("Owner credential").fill(token);
  await review.getByRole("checkbox", { name: "I approve this exact change." }).check();
  await apply.click();
  await expect(review.getByRole("status").filter({ hasText: "Decision recorded" })).toBeVisible({ timeout: 30_000 });
}

// Reload until the server-rendered case shows the expected worker outcome.
export async function untilCase(page: Page, check: (review: Locator) => Promise<void>) {
  await expect(async () => {
    await page.reload();
    await check(page.getByRole("article"));
  }).toPass({ timeout: 45_000 });
}
