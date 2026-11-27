// Run after npm ci/build here and npm ci in frontend. Never contacts LiveAvatar.
import {chromium} from '../../frontend/node_modules/@playwright/test/index.mjs';
import {createServer} from 'node:http';
import {readFile} from 'node:fs/promises';
import {fileURLToPath} from 'node:url';
import assert from 'node:assert/strict';
const root=new URL('./dist/',import.meta.url);
let session=null;
const server=createServer(async(req,res)=>{
 if(req.url==='/playback.js'){res.writeHead(200,{'Content-Type':'application/javascript'});res.end(await readFile(new URL('./playback.js',import.meta.url)));return;}
 if(req.url==='/audio-check'){res.writeHead(200,{'Content-Type':'text/html; charset=utf-8'});res.end('<button id="enable-audio" hidden>Включить звук</button><span id="audio-status" role="status"></span>');return;}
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
 await page.goto(url+'/audio-check');
 await page.evaluate(async()=>{
  const {remoteAudio}=await import('/playback.js');
  const context=new AudioContext();const oscillator=context.createOscillator();const gain=context.createGain();gain.gain.value=0;
  const output=context.createMediaStreamDestination();oscillator.connect(gain).connect(output);oscillator.start();
  const track={kind:'audio',attach(element){element.srcObject=output.stream;},detach(element){element.srcObject=null;}};
  const play=HTMLMediaElement.prototype.play;
  HTMLMediaElement.prototype.play=function(){return Promise.reject(new DOMException('Autoplay blocked','NotAllowedError'));};
  const room={startAudio:async()=>{await context.resume();},canPlaybackAudio:false};
  window.audioCheck={controller:remoteAudio(room,document.getElementById('enable-audio'),document.getElementById('audio-status')),track,room,context,oscillator};
  await window.audioCheck.controller.attach(track);
  await window.audioCheck.controller.attach(track);
  HTMLMediaElement.prototype.play=play;
 });
 await page.getByRole('button',{name:'Включить звук'}).waitFor();assert.equal(await page.locator('audio').count(),1);
 await page.getByRole('button',{name:'Включить звук'}).click();
 await page.getByRole('status').filter({hasText:'Аудиодорожка аватара подключена'}).waitFor();
 assert.equal(await page.locator('audio').evaluate(el=>!el.paused&&el.srcObject.getAudioTracks().length===1),true);
 await page.evaluate(()=>{window.audioCheck.element=document.querySelector('audio');window.audioCheck.controller.detach(window.audioCheck.track);});
 assert.equal(await page.locator('audio').count(),0);
 assert.equal(await page.evaluate(()=>window.audioCheck.element.paused&&window.audioCheck.element.srcObject===null),true);
 await page.evaluate(async()=>{const t=window.audioCheck;await t.controller.attach(t.track);t.controller.close();await t.controller.attach(t.track);t.oscillator.stop();await t.context.close();});
 assert.equal(await page.locator('audio').count(),0);assert.equal(await page.getByRole('button').isVisible(),false);
 console.log('PASS: waiting, expired credentials blocked, ended session, autoplay recovery, no duplicate audio, unsubscribe and shutdown cleanup');
}finally{await browser.close();await new Promise(resolve=>server.close(resolve))}
