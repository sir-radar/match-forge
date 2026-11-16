import { expect, type Page, type TestInfo } from "@playwright/test";

// Full-page P05 Admin screenshots at desktop, tablet and phone widths, written to
// the git-ignored .local/reports/p05 directory for review. Each width is also a
// horizontal-overflow check.
export async function screenshots(page: Page, info: TestInfo, name: string) {
  await page.evaluate(() => document.fonts.ready);
  const sizes = info.project.name === "mobile" ? [{ width: 390, height: 844 }] : [{ width: 1440, height: 1000 }, { width: 820, height: 1180 }];
  for (const size of sizes) {
    await page.setViewportSize(size);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(size.width);
    await page.screenshot({ path: `${process.cwd()}/../.local/reports/p05/after--${name}--${size.width}x${size.height}.png`, fullPage: true, animations: "disabled", caret: "hide" });
  }
}
