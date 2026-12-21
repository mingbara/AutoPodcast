const assert = require("node:assert/strict");
const fs = require("node:fs");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");
const token = fs.readFileSync(0, "utf8");
const url = process.argv[2];

async function main() {
  const browser = await chromium.launch({
    executablePath: process.env.CHROME_BINARY,
  });
  try {
    const page = await browser.newPage({
      viewport: { width: 360, height: 800 },
    });
    page.setDefaultTimeout(6000);
    const errors = [];
    page.on("pageerror", (e) => errors.push(e.name));
    page.on("request", (r) => {
      if (
        r.method() !== "GET" ||
        !r.url().startsWith(url) ||
        r.url().includes(token)
      )
        errors.push("unexpected request");
    });
    await page.goto(url);
    await page.getByLabel("閱讀憑證").fill(token);
    await page.getByRole("button", { name: "開啟單集庫" }).click();
    await page.getByRole("button", { name: /另一集/ }).waitFor();
    await page.getByRole("searchbox").fill("咖啡");
    await page.keyboard.press("Enter");
    await page
      .getByRole("button", { name: /另一集/ })
      .waitFor({ state: "detached" });
    await page.getByRole("button", { name: /咖啡與風味/ }).click();
    await page.getByLabel("發布版本").waitFor();
    assert(
      await page
        .getByRole("button", { name: /返回單集庫/ })
        .evaluate((el) => el === document.activeElement),
    );
    const jump = page.getByRole("button", { name: /跳至原文/ }).first();
    await jump.focus();
    await page.keyboard.press("Enter");
    assert.equal(
      await page.evaluate(() => document.activeElement.id),
      "line-1",
    );
    for (const width of [320, 360, 768, 1280, 1440]) {
      await page.setViewportSize({ width, height: 850 });
      assert(
        await page.evaluate(
          () => document.documentElement.scrollWidth <= innerWidth,
        ),
      );
      if (process.env.READER_SHOTS && [360, 1280].includes(width))
        await page.screenshot({
          path: process.env.READER_SHOTS + "/" + width + ".png",
          fullPage: true,
        });
    }
    await page.getByLabel("發布版本").selectOption({ index: 1 });
    await page.getByText(/僅有摘要/).waitFor();
    assert.equal(
      await page.getByRole("button", { name: /跳至原文/ }).count(),
      0,
    );
    assert.equal(await page.locator("audio").count(), 0);
    await page.getByRole("button", { name: /返回單集庫/ }).click();
    await page.getByRole("button", { name: /咖啡與風味/ }).waitFor();
    assert(
      await page
        .getByRole("button", { name: /咖啡與風味/ })
        .evaluate((el) => el === document.activeElement),
    );
    await page.getByRole("searchbox").fill("");
    await page.keyboard.press("Enter");
    await page.getByRole("button", { name: /另一集/ }).click();
    await page.getByText(/僅有逐字稿/).waitFor();
    await page.getByRole("button", { name: "登出" }).click();
    await page.getByLabel("閱讀憑證").waitFor();
    assert(
      await page.evaluate(() => !localStorage.length && !sessionStorage.length),
    );
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}
main().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
