const assert = require("node:assert/strict");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");

async function main() {
  const live = process.argv.includes("--cloud-labels");
  const episode = process.argv.includes("--episode");
  const directory = process.argv.at(-1);
  const alias = live ? "fixture-cloud-only" : "podcast-summary";
  const url = new URL(process.argv[2]);
  assert.equal(url.hostname, "127.0.0.1");
  const root = new URL("../", url).href;
  const browser = await chromium.launch({ executablePath: process.env.CHROME_BINARY });
  try {
    const page = await browser.newPage({ viewport: { width: 360, height: 820 } });
    page.setDefaultTimeout(9000);
    const writes = [];
    const errors = [];
    page.on("pageerror", error => errors.push(error.name));
    await page.route("**/*", async route => {
      const req=route.request();
      if(!req.url().startsWith(root)) {
        errors.push("external destination");
        return route.abort();
      }
      if(req.method()==="POST") {
        const action=req.url().split("/").at(-1);
        writes.push(action);
        if(action==="prepare-summary")
          assert.deepEqual(req.postDataJSON(),{provider:"gateway",gateway_live:live,model:alias,...(episode?{whole_episode:true}:{})});
        if(action==="send-summary")
          assert.deepEqual(Object.keys(req.postDataJSON()).sort(),["approval","gateway_live","gateway_no_paid",...(episode?["whole_episode"]:[])]);
      }
      if(/\/(summary|prepare-summary)$/.test(req.url())) {
        const response=await route.fetch();
        assert.doesNotMatch(await response.text(),/private-fixture-credential/);
        return route.fulfill({response});
      }
      return route.continue();
    });
    await page.goto(url.href);
    const panel=page.getByRole("region",{name:"摘要與筆記"});
    const provider=panel.getByLabel("摘要服務");
    const model=panel.getByLabel(/Gateway 模型/);
    const consent=panel.getByRole("checkbox",{name:live ? /我已核對傳送範圍/ : /我確認本次模擬/});
    const send=panel.getByRole("button",{name:episode ? (live?"確認並執行整集":"確認並模擬整集") : live ? "確認並送出這一次" : "確認並模擬這一次"});
    const note=panel.getByRole("link",{name:"下載 Obsidian 筆記"});
    async function preview(expected) {
      await provider.selectOption("gateway");
      const estimate=panel.getByRole("region",{name:"整集預估"});
      assert.match(await estimate.innerText(),/Luna API 參考價約 US\$/);
      assert.match(await estimate.innerText(),/不代表訂閱扣額/);
      assert.equal(await panel.getByLabel("推理強度").count(),0);
      assert.equal(await model.locator("option").last().getAttribute("value"),alias);
      await model.selectOption(alias);
      if(episode) {
        const all=panel.getByRole("checkbox",{name:/一次授權本集/});
        assert.equal(await all.isChecked(),false);
        await all.press("Space");
      }
      await panel.getByRole("button",{name:"預覽要送出的內容"}).press("Enter");
      await consent.waitFor();
      assert.equal(await consent.evaluate(el=>document.activeElement===el),true);
      assert.equal(await send.isDisabled(),true);
      const text=await panel.locator(".summary-consent").innerText();
      assert.match(text,expected);
      if (live) {
        assert.ok(text.includes("http://127.0.0.1:8317/v1/chat/completions"));
        assert.match(text,/OpenAI Codex/);
        assert.doesNotMatch(text,/模擬|不會連線/);
      } else assert.match(text,/gateway.example\/v1\/chat\/completions/);
      assert.match(text,/json_schema/);
      await consent.press("Space");
    }
    if (episode) {
      const fs=require("node:fs");
      await page.getByRole("link",{name:/分段測試/}).click();
      await preview(/最多 3 筆請求/);
      for (const width of [320,360,768,1280,1440]) {
        await page.setViewportSize({width,height:820});
        assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
        if (process.env.GATEWAY_SHOTS && (width===360 || width===1280))
          await panel.screenshot({path:process.env.GATEWAY_SHOTS+"/batch-"+width+".png"});
      }
      await send.press("Enter");
      const stop=panel.getByRole("button",{name:"停止後續請求"});
      await stop.waitFor();
      for(let i=0;i<100&&!fs.existsSync(directory+"/started");i++) await page.waitForTimeout(30);
      assert.ok(fs.existsSync(directory+"/started"));
      await stop.press("Enter");
      await panel.getByText(/正在停止/).waitFor();
      fs.writeFileSync(directory+"/release","");
      await panel.getByText(/預計還需 2 次請求/).waitFor();
      await preview(/最多 2 筆請求/);
      await send.press("Enter");
      await note.waitFor();
      assert.deepEqual(writes,["prepare-summary","send-summary","stop-summary","prepare-summary","send-summary"]);
      await panel.getByText(/3 筆收據/).waitFor();
      assert.deepEqual(errors,[]);
      console.log("Episode consent, stop, fresh approval and resume passed.");
      return;
    }
    await page.getByRole("link",{name:/單集修正/}).click();
    await provider.waitFor();
    assert.deepEqual(writes,[]);
    await preview(/整集單一/);
    await provider.selectOption("codex");
    assert.equal(await send.count(),0);
    assert.deepEqual(writes,["prepare-summary"]);
    await preview(/整集單一/);
    await panel.locator("summary").click();
    for(const width of [320,360,768,1280,1440]) {
      await page.setViewportSize({width,height:820});
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
      assert.ok(await model.evaluate(el=>el.getBoundingClientRect().height>=44));
      if(process.env.GATEWAY_SHOTS && (width===360||width===1280))
        await panel.screenshot({path:process.env.GATEWAY_SHOTS+"/"+width+".png"});
    }
    await send.click();
    const recovery=panel.getByRole("region",{name:"離線復原摘要"});
    await recovery.getByText(/第 1 條引文/).first().waitFor();
    const download=page.waitForEvent("download");
    await recovery.getByRole("link",{name:"下載原始回覆"}).click();
    assert.equal((await download).suggestedFilename(),"Gateway-response.json");
    await recovery.getByRole("button",{name:"開啟修正副本"}).click();
    const draft=recovery.getByLabel("修正後的 JSON");
    const copy=JSON.parse(await draft.inputValue());
    copy.quotes[0].quote="Synthetic evidence";
    await draft.fill(JSON.stringify(copy));
    await recovery.getByRole("button",{name:"驗證並匯入"}).click();
    await note.waitFor();
    assert.equal(writes.filter(v=>v==="send-summary").length,1);
    await page.getByRole("link",{name:"回單集庫"}).click();
    await page.getByRole("link",{name:/分段測試/}).click();
    await preview(/c001/);
    await panel.getByRole("button",{name:"先不送出"}).press("Enter");
    assert.equal(await send.count(),0);
    assert.ok(await panel.getByRole("button",{name:"預覽要送出的內容"}).evaluate(el=>el===document.activeElement));
    assert.equal(writes.filter(v=>v==="send-summary").length,1);
    let completed=0;
    for(const step of [/c001/,/c002/,/已驗證的分段摘要/]) {
      if(completed<2) {
        await panel.getByText(new RegExp("預計還需 "+(3-completed)+" 次請求")).waitFor();
        assert.equal(await panel.getByRole("progressbar").getAttribute("value"),String(completed));
      }
      completed++;
      await preview(step);
      await send.click();
      await send.waitFor({state:"hidden"});
    }
    await note.waitFor();
    await panel.getByText(/9007199254740993.*輸出 0.*合計 未知/).waitFor();
    const totals = panel.getByRole("region",{name:"本集 Gateway 累計用量"});
    await totals.getByText(/27021597764222979.*輸出 0.*合計 未知/).waitFor();
    await totals.getByText(/3 筆收據/).waitFor();
    for (const width of [320,360,768,1280,1440]) {
      await page.setViewportSize({width,height:820});
      assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
      if (process.env.GATEWAY_SHOTS && (width===320 || width===1280))
        await totals.screenshot({path:process.env.GATEWAY_SHOTS+"/totals-"+width+".png"});
    }
    const translation = page.getByText("AI 翻譯 · 合成證據", {exact:true});
    await translation.waitFor();
    assert.match(await translation.locator("..").innerText(), /Synthetic evidence <script>/);
    await page.getByRole("switch", {name:"顯示摘要時間點"}).check();
    const jump = translation.locator("..").getByRole("button", {name:"跳到 0:00"});
    for(const width of [360,1280]) {
      await page.setViewportSize({width,height:820});
      await translation.scrollIntoViewIfNeeded();
      if (process.env.GATEWAY_SHOTS)
        await page.screenshot({path:process.env.GATEWAY_SHOTS+"/quote-"+width+".png"});
    }
    await jump.press("Enter");
    assert.equal(await page.locator("#raw-segment-1").getAttribute("aria-current"),"true");
    assert.equal(writes.filter(v=>v==="send-summary").length,4);
    assert.deepEqual(errors,[]);
    console.log("React Gateway consent, reflow, offline repair, maps, reduce and usage passed.");
  } finally {
    await browser.close();
  }
}
main().catch(error=>{console.error(error);process.exitCode=1});
