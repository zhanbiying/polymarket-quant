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
        "极速模拟",
      ]) {
        await p.locator("nav").getByText(name, { exact: true }).click();
        await p.locator("h1").getByText(name).waitFor({ timeout: 3000 });
        if (name === "极速模拟") {
          await p.locator(".rapid .buttons").waitFor({ timeout: 6000 });
          if (await p.locator(".rapid .summary").count()) {
            const panel = p.locator(".rapid");
            assert.match(await panel.innerText(), /独立本金 \$10,000\.00/);
            for (const m of [5, 15]) {
              await panel
                .getByRole("button", { name: m + " 分钟", exact: true })
                .click();
              const trials = panel.locator(".experiments");
              assert.equal(await trials.locator('table[aria-label="实验账户"] tbody tr').count(),3);
              assert.ok((await trials.innerText()).includes("即时实验 · " + m + " 分钟"));
              for(const key of ["盘口动量", "LightGBM", "CatBoost"]) assert.ok((await trials.innerText()).includes(key));
              const review = trials.locator("details.review");
              if (await review.count()) {
                await review.locator("summary").click();
                const select = review.getByLabel("选择复盘策略");
                await select.selectOption("trial_lgb_" + m);
                assert.equal(await select.locator("option").count(), 3);
                assert.equal(await review.locator("tbody tr").count(), 7);
                assert.match(await review.innerText(), /实际命中率/);
              }
              const links = panel.locator(".grid").first().locator("tbody a");
              assert.equal(await links.count(), 7);
              assert.ok(
                (await links.first().getAttribute("href")).includes(
                  "-" + m + "m-",
                ),
              );
            }
          } else {
            await p.locator(".rapid .empty").waitFor();
          }
        }
        assert(
          await p.evaluate(
            () => document.documentElement.scrollWidth <= innerWidth + 1,
          ),
          name + " overflow",
        );
        if (name === "模拟账本") {
          await p.locator(".study").getByText("策略竞争与每日复盘", {exact:true}).waitFor({ timeout: 3000 });
          const risk = p.locator("details.risk-review");
          if (await risk.count()) {
            await risk.locator("summary").click();
            await risk.getByLabel("选择风控策略").selectOption("trial_lgb_5");
            await risk.getByRole("button", {name: /近 30 天/}).click();
            await risk.getByRole("button", {name: "买跌"}).click();
            await risk.getByLabel("选择分组").selectOption("remaining");
            assert.match(await risk.innerText(), /近 30 天独立验证/);
            assert.match(await risk.innerText(), /买跌分组/);
            assert(await p.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
          }
          const chooser = p.locator(".study select");
          if (await chooser.count()) {
            assert.ok((await p.locator(".study").innerText()).includes("每项验证本金 $10,000.00"));
          }
          if((await chooser.locator("option").count())>1) {
            await chooser.selectOption({index:1});
            assert.ok(await chooser.inputValue());
          }
        }
        if (name === "套利扫描") {
          const text=await p.locator("body").innerText();
          for (const title of ["全市场组合逻辑","跨周期配对","Polymarket × Kalshi","自适应做市"])
            assert.ok(text.includes(title), title);
          await p.locator(".tabs").getByText("互斥事件").click();
        }
        if (name === "概率模型") {
          await p.getByText("公允价值与已实现波动率",{exact:true}).waitFor();
          await p.locator(".tabs").getByText("经济").click();
        }
        if (name === "钱包追踪" && (await p.locator("section:not(.study) tbody tr").count()) > 1) {
          const r = p.locator("section:not(.study) tbody tr").nth(1);
          await r.click();
          assert.match(await r.getAttribute("class"), /picked/);
        }
      }
      console.log(width, "6 pages OK");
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
