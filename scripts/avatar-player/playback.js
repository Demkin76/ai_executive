// Subscribe to remote audio only. This module never requests capture devices.
export function remoteAudio(room, button, status) {
 const tracks=new Map();let closed=false;
 const blocked=()=>{if(closed)return;button.hidden=false;status.textContent='Браузер заблокировал звук аватара. Нажмите «Включить звук».'};
 const ready=()=>{if(closed||!tracks.size)return;button.hidden=true;status.textContent='Аудиодорожка аватара подключена';};
 const detach=(track)=>{
  const element=tracks.get(track);if(!element)return;
  element.pause();track.detach(element);element.srcObject=null;element.remove();tracks.delete(track);
  if(!closed&&!tracks.size){button.hidden=true;status.textContent='Ожидаем аудиодорожку аватара…';}
 };
 button.onclick=async()=>{
  if(closed)return;
  try{await room.startAudio();await Promise.all([...tracks.values()].map(element=>element.play()));ready();}catch{blocked();}
 };
 return {
  async attach(track){
   if(closed||track.kind!=='audio'||tracks.has(track))return;
   const element=document.createElement('audio');element.autoplay=true;element.dataset.avatarAudio='true';
   document.body.append(element);tracks.set(track,element);track.attach(element);
   try{await element.play();ready();}catch{blocked();}
  },
  detach,
  changed(){if(room.canPlaybackAudio)ready();else if(tracks.size)blocked();},
  close(){closed=true;for(const track of tracks.keys())detach(track);button.hidden=true;button.onclick=null;status.textContent='Звук отключён';}
 };
}
