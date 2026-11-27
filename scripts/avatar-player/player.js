import {Room,RoomEvent,Track} from 'livekit-client';
const status=document.getElementById('status'),video=document.getElementById('avatar');
const room=new Room({adaptiveStream:true,dynacast:true});
let connected=false,stopped=false,timer;
const stop=async(message)=>{stopped=true;clearTimeout(timer);status.textContent=message;await room.disconnect();video.srcObject=null};
room.on(RoomEvent.TrackSubscribed,(track)=>{
 if(track.kind===Track.Kind.Video){track.attach(video);video.play().catch(()=>{});status.textContent='Живой видеопоток LiveAvatar подключён';}
 // Only subscribe; never publish microphone or camera tracks from this page.
});
room.on(RoomEvent.Disconnected,()=>{if(connected&&!stopped)stop('Sandbox-сессия завершена. Повторный запуск требует нового подтверждения.')});
const deadline=Date.now()+10*60*1000;
async function poll(){
 if(stopped)return;
 if(Date.now()>deadline)return stop('Время ожидания истекло. Сессия не запускалась.');
 try{
  const response=await fetch('./session.json?t='+Date.now(),{cache:'no-store',credentials:'omit',referrerPolicy:'no-referrer'});
  if(response.ok){
   const data=await response.json();
   if(data.status==='ended')return stop('Sandbox-сессия завершена.');
   if(data.livekit_url&&data.livekit_client_token){
    if(!Number.isFinite(data.expires_at)||data.expires_at<=Date.now())return stop('Срок доступа к сессии истёк.');
    const uri=new URL(data.livekit_url);
    if(uri.protocol!=='wss:'||!uri.hostname.endsWith('.livekit.cloud'))throw new Error('Unexpected stream host');
    connected=true;status.textContent='Подключаем живой поток…';
    timer=setTimeout(()=>stop('Лимит sandbox-сессии исчерпан.'),Math.min(65000,data.expires_at-Date.now()));
    await room.connect(data.livekit_url,data.livekit_client_token,{autoSubscribe:true});return;
   }
  }
 }catch(error){if(connected)return stop('Не удалось воспроизвести поток. Успешное участие не подтверждено.');}
 timer=setTimeout(poll,1000);
}
poll();
window.addEventListener('pagehide',()=>{stopped=true;room.disconnect()});
