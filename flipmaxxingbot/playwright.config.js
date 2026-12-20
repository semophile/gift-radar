import {defineConfig} from '@playwright/test';
export default defineConfig({testDir:'./tests',workers:1,use:{baseURL:process.env.RADAR_UI_TEST_BASE_URL||'http://127.0.0.1:8010',channel:'chrome',headless:true,viewport:{width:390,height:844}},reporter:'list'});
