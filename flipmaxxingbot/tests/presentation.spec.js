import {test,expect} from '@playwright/test';
test('real current, research history, provider SOLD and exact open-only URL',async({page,context})=>{
 const errors=[];page.on('pageerror',e=>errors.push(e.message));
 await page.goto('/');await expect(page.getByRole('heading',{name:'No current candidates'})).toBeVisible();
 await page.screenshot({path:'../.local-runtime/mini-app-current.png',fullPage:true});
 await page.getByRole('button',{name:'History',exact:true}).click();
 await expect(page.locator('.card')).toHaveCount(7);await expect(page.locator('.tag').first()).toHaveText('RESEARCH');
 await page.screenshot({path:'../.local-runtime/mini-app-history.png',fullPage:true});
 await page.getByRole('button',{name:'SOLD',exact:true}).click();await expect(page.locator('.card')).toHaveCount(2);
 const expected=await page.locator('.card .external').first().getAttribute('href');
 await page.getByRole('link',{name:'Open analysis'}).first().click();
 await expect(page.getByText('Research observation. Not a buy recommendation.')).toBeVisible();
 await expect(page.getByText('Sold at observed ask',{exact:true})).toBeVisible();
 await expect(page.locator('dd', {hasText:'UNKNOWN'}).first()).toBeVisible();
 await expect(page.locator('.external')).toHaveAttribute('href',expected);
 await page.screenshot({path:'../.local-runtime/mini-app-detail.png',fullPage:true});
 const popupPromise=context.waitForEvent('page');await page.locator('.external').click();const popup=await popupPromise;
 await expect(popup).toHaveURL(expected,{timeout:15000});await popup.close();
 expect(errors).toEqual([]);
 expect(await page.locator('body').evaluate(e=>e.scrollWidth<=innerWidth)).toBeTruthy();
 await page.reload();await expect(page.getByText('Sold at observed ask',{exact:true})).toBeVisible();
});
test('desktop, filters, bounded pagination and errors',async({page,request})=>{
 await page.setViewportSize({width:1280,height:900});await page.goto('/#history');await expect(page.locator('.card')).toHaveCount(7);
 await page.getByRole('button',{name:'WATCH',exact:true}).click();await expect(page.getByRole('heading',{name:'No matching observations'})).toBeVisible();
 await page.getByRole('button',{name:'ALL',exact:true}).click();await expect(page.locator('.card')).toHaveCount(7);
 const first=await (await request.get('/ui/history?limit=2')).json();expect(first.items).toHaveLength(2);expect(first.next_cursor).toBeTruthy();
 const second=await (await request.get('/ui/history?limit=2&cursor='+encodeURIComponent(first.next_cursor))).json();expect(second.items).toHaveLength(2);expect(first.items[0].id).not.toBe(second.items[0].id);
 expect((await request.post('/ui/history')).status()).toBe(405);
 expect((await request.get('/ui/history?limit=100000')).status()).toBe(422);
 expect((await request.get('/ui/history?cursor=bad')).status()).toBe(422);
 expect((await request.get('/ui/candidates/invalid')).status()).toBe(404);
 await page.route('**/ui/history**',r=>r.fulfill({status:503,body:'{}'}));await page.getByRole('button',{name:'Refresh'}).click();await expect(page.getByRole('heading',{name:'Data unavailable'})).toBeVisible();
});
test('Telegram start parameter opens detail once and Back remains usable',async({page,request})=>{
 const data=await (await request.get('/ui/history')).json();const id=data.items[0].id;
 await page.route('https://telegram.org/js/telegram-web-app.js',route=>route.fulfill({contentType:'application/javascript',body:'window.Telegram={WebApp:{initDataUnsafe:{start_param:'+JSON.stringify('candidate_'+id)+'},themeParams:{bg_color:"#101419"},ready(){},expand(){}}}'}));
 await page.goto('/#tgWebAppVersion=9.0&tgWebAppPlatform=web');await expect(page.locator('.detail')).toBeVisible();
 await page.getByRole('link',{name:'Back to history'}).click();await expect(page.getByRole('heading',{name:'Candidate history'})).toBeVisible();
 await page.getByRole('button',{name:'Current',exact:true}).click();await expect(page.getByRole('heading',{name:'No current candidates'})).toBeVisible();
});
test('explicit test fixture: missing URL is omitted and unknown price is not zero',async({page,request})=>{
 const data=await (await request.get('/ui/history')).json();const c={...data.items[0],getgems_url:null,ask_ton:null,reference_ton:null,discount_pct:null};
 await page.route('**/ui/candidates/'+c.id,route=>route.fulfill({json:c}));
 await page.goto('/#candidate/'+c.id);await expect(page.locator('.detail')).toBeVisible();
 await expect(page.getByText('Verified Getgems link unavailable')).toBeVisible();await expect(page.locator('.external')).toHaveCount(0);
 await expect(page.locator('dd').first()).toHaveText('UNKNOWN');
});
