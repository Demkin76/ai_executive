// Run after npm ci/build here and npm ci in frontend. Never contacts LiveAvatar.
import {chromium} from '../../frontend/node_modules/@playwright/test/index.mjs';
import {createServer} from 'node:http';
import {readFile} from 'node:fs/promises';
import {fileURLToPath} from 'node:url';
import assert from 'node:assert/strict';
const root=new URL('./dist/',import.meta.url);
let session=null;
const server=createServer(async(req,res)=>{
 if(req.url.startsWith('/session.json')){res.writeHead(session?200:404,{'Content-Type':'application/json'});res.end(JSON.stringify(session));return;}
 try{const path=req.url==='/'?'index.html':req.url.slice(1);if(path.includes('..'))throw Error();const bytes=await readFile(new URL(path,root));res.writeHead(200,{'Content-Type':path.endsWith('.js')?'application/javascript':'text/html'});res.end(bytes)}catch{res.writeHead(404);res.end()}
});
await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
const browser=await chromium.launch({headless:true,executablePath:process.env.PLAYWRIGHT_CHROME||(process.platform==='darwin'?'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome':undefined)});
try{
 const page=await browser.newPage();const external=[];page.on('request',r=>{if(!r.url().startsWith('http://127.0.0.1:'))external.push(r.url())});
 const url=`http://127.0.0.1:${server.address().port}`;await page.goto(url);await page.getByRole('status').filter({hasText:'Ожидаем разрешённую сессию'}).waitFor();
 session={livekit_url:'wss://example.livekit.cloud',livekit_client_token:'test-only',expires_at:Date.now()-1000};await page.getByRole('status').filter({hasText:'Срок доступа к сессии истёк'}).waitFor();assert.equal(external.length,0);
 session={status:'ended'};await page.reload();await page.getByRole('status').filter({hasText:'Sandbox-сессия завершена'}).waitFor();assert.equal(external.length,0);
 console.log('PASS: waiting, expired credentials blocked before network, ended session');
}finally{await browser.close();await new Promise(resolve=>server.close(resolve))}
