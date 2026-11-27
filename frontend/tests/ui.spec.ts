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
test('empty agenda respects demo date and excludes removed events',async({page})=>{
 await page.route('**/api/profiles',async route=>{const response=await route.fetch();await route.fulfill({response,json:(await response.json()).map((p:any)=>({...p,timezone:'Europe/Moscow'}))})});
 await page.route('**/api/p/*/state',async route=>{const response=await route.fetch();await route.fulfill({response,json:{...await response.json(),clock:{now:'2026-12-19T12:00:00+03:00',simulated:true},events:[{id:'removed',title:'Удалённая встреча',start:'2026-12-19T13:00:00+03:00',end:'2026-12-19T14:00:00+03:00',status:'removed'},{id:'next',title:'Следующая встреча',start:'2026-12-21T09:00:00+03:00',end:'2026-12-21T10:00:00+03:00',status:'local'}]}})});
 await login(page);await expect(page.locator('.agenda .today')).toContainText('19 декабря');await expect(page.getByText('На этот день встреч нет')).toBeVisible();await expect(page.locator('.next-event')).toContainText('Следующая встреча');await expect(page.locator('.agenda')).not.toContainText('Удалённая встреча');
 await page.getByRole('button',{name:'Открыть календарь',exact:true}).click();await expect(page.getByRole('heading',{level:1})).toHaveText('Календарь.');
});
test('search explains zero results and resets both query and status',async({page})=>{
 await login(page);await nav(page,'Задачи');await page.getByLabel('Фильтр',{exact:true}).selectOption('cancelled');await page.getByLabel('Поиск',{exact:true}).fill('неттакогопоручения123');await expect(page.getByText('Ничего не найдено.',{exact:false})).toBeVisible();await expect(page.locator('.results-summary')).toContainText('Показано: 0');
 await page.getByRole('button',{name:'Сбросить фильтры'}).click();await expect(page.getByLabel('Поиск',{exact:true})).toHaveValue('');await expect(page.getByLabel('Фильтр',{exact:true})).toHaveValue('all');await expect(page.locator('tbody tr').first()).toBeVisible();
 await nav(page,'Встречи');await page.getByLabel('Поиск встреч').fill('неттакойвстречи123');await expect(page.getByText('Ничего не найдено.',{exact:false})).toBeVisible();await page.getByRole('button',{name:'Очистить поиск'}).click();await expect(page.getByLabel('Поиск встреч')).toBeFocused();await expect(page.getByRole('button',{name:'Открыть протокол'}).first()).toBeVisible();
});
test('mobile navigation closes with Escape, restores focus and isolates the background',async({page})=>{
 await page.setViewportSize({width:390,height:844});await login(page);const menu=page.getByRole('button',{name:'Меню',exact:true});await menu.click();const navigation=page.getByRole('dialog',{name:'Навигация'});await expect(navigation).toBeVisible();await expect(page.locator('.main')).toHaveAttribute('inert','');await expect(page.getByRole('button',{name:'Закрыть меню',exact:true})).toBeFocused();
 await page.keyboard.press('Shift+Tab');await expect(navigation.locator('.user-button')).toBeFocused();await page.keyboard.press('Escape');await expect(navigation).toHaveCount(0);await expect(menu).toBeFocused();await expect(page.locator('.main')).not.toHaveAttribute('inert');
 await menu.click();await nav(page,'Календарь');await expect(menu).toHaveAttribute('aria-expanded','false');await menu.click();await expect(page.locator('nav').getByRole('button',{name:'Календарь',exact:true})).toHaveAttribute('aria-current','page');await page.getByRole('button',{name:'Закрыть меню',exact:true}).click();expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
});
test('public demo offers three read-only entry points on mobile',async({page})=>{
 await page.setViewportSize({width:390,height:844});await page.route('**/api/p/*/state',async route=>{const response=await route.fetch();await route.fulfill({response,json:{...await response.json(),public_demo:true,clock:{now:'2026-12-19T12:00:00+03:00',simulated:true}}})});await login(page);
 const writes:string[]=[];page.on('request',request=>{if(request.method()==='POST')writes.push(request.url())});
 for(const [button,heading] of [['Шаг 1: открыть почту','Почта.'],['Шаг 2: открыть протоколы','Встречи.'],['Шаг 3: открыть Штурман','Штурман.']]){
  await page.getByRole('button',{name:button,exact:true}).click();await expect(page.getByRole('heading',{level:1})).toHaveText(heading);await page.getByRole('button',{name:'Меню',exact:true}).click();await nav(page,'Обзор');
 }
 await expect(page.getByRole('region',{name:'Знакомство с Executive'})).toBeVisible();expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);expect(writes).toEqual([]);
});

test('Outlook connects through Microsoft without collecting an account password',async({page})=>{
 await page.route('**/api/p/*/integrations/outlook',route=>route.fulfill({json:{status:'not_checked'}}));
 await page.route('**/api/p/*/outlook/login',route=>route.fulfill({json:{user_code:'TEST-CODE',verification_uri:'https://microsoft.com/devicelogin',expires_in:900,interval:5}}));
 await page.route('**/api/p/*/outlook/poll',route=>route.fulfill({json:{status:'connected',email:'self@outlook.com'}}));
 let selected=false;await page.route('**/api/p/*/outlook/use',route=>{selected=true;return route.fulfill({json:{status:'connected'}})});
 await login(page);await nav(page,'Настройки');await page.locator('.integration-card').filter({hasText:'Outlook · Microsoft'}).getByRole('button',{name:'Настроить'}).click();
 await expect(page.locator('.modal input[type=password]')).toHaveCount(0);
 await page.getByLabel('Client ID приложения Executive в Microsoft').fill('2ff92d77-2dab-44f0-818d-c99469bd8080');await page.getByRole('button',{name:'Войти через Microsoft'}).click();
 await expect(page.getByText('TEST-CODE',{exact:true})).toBeVisible();await expect(page.getByRole('button',{name:'Использовать Outlook для почты и календаря'})).toBeDisabled();
 await page.getByRole('button',{name:'Проверить вход',exact:true}).click();await expect(page.getByRole('status')).toContainText('self@outlook.com');await page.getByRole('button',{name:'Использовать Outlook для почты и календаря'}).click();expect(selected).toBe(true);
});

test('Outlook stub needs no Microsoft login and exposes saved test letters',async({page})=>{
 let selected=false;let microsoft=false;
 await page.route('**/api/p/*/outlook/stub',route=>{selected=true;return route.fulfill({json:{status:'simulated'}})});
 page.on('request',r=>{if(r.url().includes('/outlook/login'))microsoft=true});
 await page.route('**/api/p/*/state',async route=>{const response=await route.fetch();const state=await response.json();await route.fulfill({response,json:{...state,actions:[...state.actions,{id:'stub-letter',reason:'Утверждённая тестовая рассылка',attempts:1,duration_ms:1,tool:'send_email',status:'simulated',payload:{mail_delivery:'outlook_stub',to:'self@example.invalid',subject:'Проверка протокола',body:'Полный тестовый протокол'},updated_at:'2026-11-28T12:00:00Z'}]}})});
 await login(page);await nav(page,'Настройки');await page.locator('.integration-card').filter({hasText:'Outlook · Microsoft'}).getByRole('button',{name:'Настроить'}).click();await page.getByRole('button',{name:'Использовать заглушку Outlook',exact:true}).click();expect(selected).toBe(true);expect(microsoft).toBe(false);
 await nav(page,'Почта');await page.getByRole('button',{name:'Открыть тестовое письмо'}).click();await expect(page.locator('.modal')).toContainText('Реальной отправки не будет');await expect(page.locator('.modal')).toContainText('Полный тестовый протокол');await expect(page.locator('.modal').getByRole('button',{name:'Подтвердить исполнение'})).toHaveCount(0);
});

test('built-in calendar configuration needs no external credentials',async({page})=>{
 let chosen:any;await page.route('**/api/p/*/integrations/calendar',r=>{chosen=r.request().postDataJSON();return r.fulfill({json:{status:'not_checked'}})});
 await login(page);await nav(page,'Настройки');await page.locator('.integration-card').filter({has:page.getByRole('heading',{name:'Календарь',exact:true})}).getByRole('button',{name:'Настроить'}).click();await page.getByRole('button',{name:'Использовать встроенный календарь'}).click();expect(chosen).toEqual({config:{provider:'local'},secrets:{}});
});
