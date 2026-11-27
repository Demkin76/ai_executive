import {test,expect,Page} from '@playwright/test';
import fs from 'node:fs';
const password=fs.readFileSync('../.env','utf8').match(/^ADMIN_PASSWORD=(.+)$/m)![1].trim();
async function login(page:Page){await page.goto('/');await page.getByLabel('Пароль',{exact:true}).fill(password);await page.getByRole('button',{name:'Войти в пространство'}).click();await expect(page.getByRole('heading',{name:/Добрый день/})).toBeVisible()}
async function nav(page:Page,name:string){await page.locator('nav').getByRole('button',{name,exact:true}).click()}
test('public demo explains unavailable actions before a request',async({page})=>{
 await page.route('**/api/p/*/state',async route=>{const response=await route.fetch();await route.fulfill({response,json:{...await response.json(),public_demo:true}})});
 await login(page);await expect(page.getByText('Сохранённые результаты модели',{exact:false})).toBeVisible();await expect(page.getByRole('region',{name:'Режим стенда'})).toContainText('без отправок');await expect(page.getByRole('button',{name:'Спросить Executive'})).toBeDisabled();
 await nav(page,'Почта');await expect(page.getByRole('button',{name:'Импорт',exact:true})).toBeDisabled();await expect(page.getByRole('button',{name:'Проверить почту'})).toBeDisabled();
 await nav(page,'Встречи');await expect(page.getByRole('button',{name:'Добавить транскрипцию'})).toBeDisabled();await expect(page.getByRole('button',{name:'Открыть протокол'}).first()).toBeEnabled();
 await nav(page,'Настройки');for(const name of ['Новый профиль','Настроить','Проверить синтез речи','Создать приглашение'])await expect(page.getByRole('button',{name,exact:true}).first()).toBeDisabled();
 await nav(page,'Задачи');await expect(page.getByRole('button',{name:'Новое поручение'})).toBeEnabled();
});
test('calendar day and month use the profile timezone across midnight',async({browser})=>{
 const context=await browser.newContext({timezoneId:'America/Los_Angeles'});const page=await context.newPage();
 await page.route('**/api/profiles',async route=>{const response=await route.fetch();await route.fulfill({response,json:(await response.json()).map((p:any)=>({...p,timezone:'Europe/Moscow'}))})});
 await page.route('**/api/p/*/state',async route=>{const response=await route.fetch();await route.fulfill({response,json:{...await response.json(),events:[{id:'boundary',title:'Переход месяца',start:'2026-12-31T22:30:00Z',end:'2026-12-31T23:00:00Z',status:'local'}]}})});
 await login(page);await nav(page,'Календарь');await expect(page.locator('.date-tile b')).toHaveText('1');await expect(page.locator('.date-tile span')).toContainText('янв');await expect(page.locator('.calendar-row')).toContainText('01:30');await context.close();
});
