import {Room,RoomEvent,Track} from 'livekit-client';
import {remoteAudio} from './playback.js';
const status=document.getElementById('status'),video=document.getElementById('avatar');
const room=new Room({adaptiveStream:true,dynacast:true});
const audio=remoteAudio(room,document.getElementById('enable-audio'),document.getElementById('audio-status'));
let connected=false,stopped=false,timer;
const stop=async(message)=>{stopped=true;clearTimeout(timer);status.textContent=message;audio.close();video.pause();video.srcObject=null;await room.disconnect()};
room.on(RoomEvent.TrackSubscribed,(track)=>{
 if(stopped)return;
 if(track.kind===Track.Kind.Video){track.attach(video);video.play().catch(()=>{});status.textContent='Живой видеопоток LiveAvatar подключён';}
 if(track.kind===Track.Kind.Audio)audio.attach(track);
 // Only subscribe; never publish microphone or camera tracks from this page.
});
room.on(RoomEvent.TrackUnsubscribed,(track)=>audio.detach(track));
room.on(RoomEvent.AudioPlaybackStatusChanged,()=>audio.changed());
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
    await room.connect(data.livekit_url,data.livekit_client_token,{autoSubscribe:true});
    if(stopped)await room.disconnect();return;
   }
  }
 }catch(error){if(connected)return stop('Не удалось воспроизвести поток. Успешное участие не подтверждено.');}
 timer=setTimeout(poll,1000);
}
poll();
window.addEventListener('pagehide',()=>{stopped=true;clearTimeout(timer);audio.close();room.disconnect()});
