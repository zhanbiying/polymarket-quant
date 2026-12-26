// Run against a disposable local instance. Pass Chrome's path via CHROME_PATH.
const { chromium } = require("playwright-core");
const assert = require("node:assert/strict");
async function main() {
  const browser = await chromium.launch({
    executablePath: process.env.CHROME_PATH,
    headless: true,
  });
  const errors = [];
  try {
    for (const width of [1350, 390]) {
      const p = await browser.newPage({ viewport: { width, height: 880 } });
      p.on("pageerror", (e) => errors.push(e.message));
      await p.goto(process.env.BASE_URL || "http://127.0.0.1:8765/", {
        waitUntil: "domcontentloaded",
      });
      await p.locator(".balance").waitFor({ timeout: 9000 });
      assert.equal(await p.locator(".mode").innerText(), "仅模拟");
      assert.match(await p.locator(".limits").innerText(), /V3 模拟风控/);
      assert.match(await p.locator(".limits").innerText(), /\$300\.00/);
      assert.match(await p.locator(".limits").innerText(), /\$10\.00/);
      for (const name of [
        "运行总览",
        "套利扫描",
        "概率模型",
        "钱包追踪",
        "模拟账本",
      ]) {
        await p.locator("nav").getByText(name, { exact: true }).click();
        await p.locator("h1").getByText(name).waitFor({ timeout: 3000 });
        assert(
          await p.evaluate(
            () => document.documentElement.scrollWidth <= innerWidth + 1,
          ),
          name + " overflow",
        );
        if (name === "套利扫描")
          await p.locator(".tabs").getByText("互斥事件").click();
        if (name === "概率模型")
          await p.locator(".tabs").getByText("经济").click();
        if (name === "钱包追踪" && (await p.locator("tbody tr").count()) > 1) {
          const r = p.locator("tbody tr").nth(1);
          await r.click();
          assert.match(await r.getAttribute("class"), /picked/);
        }
      }
      console.log(width, "5 pages OK");
      await p.close();
    }
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}
main().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
