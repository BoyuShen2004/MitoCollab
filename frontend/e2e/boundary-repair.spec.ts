import { expect, test } from "@playwright/test";
import { installScientificFixture } from "./fixtures/scientific-workbench";

test("a boxed repair can be discarded, applied, undone and saved", async ({ page }) => {
  await installScientificFixture(page);
  await page.addInitScript(() => localStorage.setItem("mito_token","isolated-visual-fixture"));
  const w = 256;
  const tip = 128*w+128;
  const base = new Array<number>(w*w).fill(0).map((_,i) => i%w<=128 ? 1 : 2);
  const before = base.slice(); before[tip]=2;
  const runs = (ids: number[]) => {
    const result: number[][] = [];
    for (const id of ids) {
      const prev=result[result.length-1]; if (prev?.[0]===id) prev[1]++; else result.push([id,1]);
    }
    return result;
  };
  await page.route(/\/api\/volumes\/\d+\/slice\//, r => r.fulfill({contentType:"image/svg+xml",
    body:'<svg xmlns="http://www.w3.org/2000/svg" width="256" height="256"><rect width="256" height="256" fill="#888"/></svg>'}));
  await page.route(/\/api\/tasks\/42\/label-ids\//, r => r.request().method()==="GET"
    ? r.fulfill({json:{shape:[w,w],runs:runs(new URL(r.request().url()).searchParams.get("index")==="1" ? before : base),revision:"1"}})
    : r.fallback());
  await page.goto("/editor/tasks/42?axis=z&z=1");
  const tool=page.getByRole("button",{name:"Repair boundary",exact:true});
  await tool.click();
  const preview=async()=>{
    const stage=await page.locator(".canvas-stage").boundingBox();
    if(!stage) throw Error("missing stage");
    const point=(v:number)=>({x:stage.x+stage.width*v/w,y:stage.y+stage.height*v/w});
    const start=point(114),end=point(142);
    await page.mouse.move(start.x,start.y); await page.mouse.down();
    await page.mouse.move(end.x,end.y,{steps:5}); await page.mouse.up();
    await expect(page.getByRole("dialog",{name:"Repair boundary"})).toBeVisible();
    await expect(page.getByRole("status").filter({hasText:"1 pixel · #2 → #1"})).toBeVisible();
  };
  await preview();
  await page.getByRole("button",{name:"Cancel",exact:true}).click();
  await preview();
  await page.getByRole("button",{name:"Apply to draft",exact:true}).click();
  await page.getByRole("button",{name:"Undo",exact:true}).first().click();
  await preview();
  await page.getByRole("button",{name:"Apply to draft",exact:true}).click();
  const write=page.waitForRequest(r=>r.method()==="PUT"&&r.url().includes("/label-ids/"));
  await page.getByRole("button",{name:"Save",exact:true}).first().click();
  const payload=(await write).postDataJSON();
  const saved=payload.slices ? payload.slices[0] : payload;
  expect(saved.index).toBe(1);
  // Single-plane saves can be sent as a sparse patch or a full set of runs.
  if(saved.runs) expect(saved.runs).toEqual(runs(base));
  else expect(JSON.stringify(saved)).toContain(String(tip));
});
