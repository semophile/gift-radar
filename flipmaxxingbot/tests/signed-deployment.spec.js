import {test,expect} from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';
// Explicit isolated cloud-UI regression; never claims real Telegram authentication.
test('deployed launch fragment and query fallback preserve exact candidate route',async({page})=>{
 const c=JSON.parse(fs.readFileSync(path.resolve('../.local-runtime/mini-app-link-fixture.json'),'utf8'));
 let start='candidate_'+c.id;
 await page.route('https://telegram.org/js/telegram-web-app.js',route=>route.fulfill({contentType:'application/javascript',body:`window.Telegram={WebApp:{initData:'synthetic-test-only',initDataUnsafe:{start_param:${JSON.stringify(start)}},ready(){},expand(){}}}`}));
 await page.route('https://lullaby-unplowed-hurled.ngrok-free.dev/ui/**',route=>{
  const u=new URL(route.request().url());
  return route.fulfill({json:u.pathname.endsWith(c.id)?c:{items:[],next_cursor:null,as_of:c.evidence_as_of}});
 });
 await page.goto('https://app8743278001.tgcloud.ai/#tgWebAppVersion=9.0&tgWebAppPlatform=web');
 await expect(page.locator('.detail')).toBeVisible();
 await expect(page).toHaveURL(new RegExp('#candidate/'+c.id+'$'));
 await expect(page.locator('.detail .external')).toHaveAttribute('href',c.getgems_url);
 await page.getByRole('link',{name:'Back to history'}).click();
 await expect(page.getByRole('heading',{name:'Candidate history'})).toBeVisible();
 await page.unroute('https://telegram.org/js/telegram-web-app.js');
 await page.route('https://telegram.org/js/telegram-web-app.js',route=>route.fulfill({contentType:'application/javascript',body:`window.Telegram={WebApp:{initData:'synthetic-test-only',ready(){},expand(){}}}`}));
 await page.goto('https://app8743278001.tgcloud.ai/?tgWebAppStartParam='+start+'#tgWebAppVersion=9.0');
 await expect(page.locator('.detail')).toBeVisible();
 await page.route('https://lullaby-unplowed-hurled.ngrok-free.dev/ui/**',route=>route.fulfill({status:503,body:'{}'}));
 await page.getByRole('link',{name:'Back to history'}).click();
 await expect(page.getByText('RADAR BACKEND TEMPORARILY UNAVAILABLE',{exact:true})).toBeVisible();
});
