'use strict';
const $=id=>document.getElementById(id);
let data, period='today', loading=false,day;
const zone={timeZone:'Asia/Bangkok'};
const date=t=>new Date(t).toLocaleDateString('sv-SE',zone);
const sessionDay=t=>date(t-10*3600000);
const clock=t=>new Date(t).toLocaleTimeString('en-GB',zone);
const stamp=t=>date(t)+' · '+clock(t);
const paths=['4,0 30,0 25,5 9,5','33,2 33,26 28,23 28,7','33,30 33,54 28,49 28,33','4,56 30,56 25,51 9,51','1,30 6,33 6,49 1,54','1,2 6,7 6,23 1,26','2,28 8,25 26,25 32,28 26,31 8,31'];
const codes=['abcdef','bc','abdeg','abcdg','bcfg','acdfg','acdefg','abc','abcdefg','abcdfg'];
let currentImage=0,requestedImage=0;
function cameraStatus(){
 const button=$('play'),info=$('camtime');
 if(!button)return;
 const at=data?.camera?.capturedAt;
 if(Number.isSafeInteger(at)&&at>0&&at!==currentImage&&at!==requestedImage){
  requestedImage=at;
  const image=new Image();
  image.onload=()=>{
   if(requestedImage!==at)return;
   currentImage=at;
   button.style.backgroundImage='linear-gradient(#05071b22,#05071b88),url("./camera.jpg?t='+at+'")';
   cameraStatus();
  };
  image.onerror=()=>{if(requestedImage===at)requestedImage=0};
  image.src='./camera.jpg?t='+at;
 }
 if(currentImage){
  const stale=Date.now()-currentImage>75*60000;
  info.classList.toggle('stale',stale);
  info.textContent=(stale?'Last available':'Hourly capture')+' · '+stamp(currentImage)+' ICT';
 }
}
function machineStatus(){
 const m=data?.machine, now=Date.now();
 const fresh=Number.isSafeInteger(m?.observedAt)&&m.observedAt<=now+60000&&now-m.observedAt<1200000;
 const state=fresh&&['closed','open'].includes(m.state)?m.state:'unknown';
 const badge=$('machine');
 if(badge.dataset.state!==state){
  badge.dataset.state=state;
  badge.textContent={closed:'Closed · Covered',open:'Open',unknown:'Status unknown'}[state];
 }
 badge.title=m?.observedAt?'Last observation '+stamp(m.observedAt)+' ICT':'Waiting for the collector';
}
function photo(hit){
 if(!/^captures\/[a-f0-9-]{36}\.jpg$/.test(hit?.photo))return null;
 const button=document.createElement('button'),img=document.createElement('img');
 button.className='shot';button.setAttribute('aria-label','View player photo for '+hit.score);
 img.src=hit.photo;img.alt='';img.loading='lazy';
 img.onerror=()=>button.remove();
 button.append(img);
 button.onclick=()=>{
  $('picture').src=hit.photo;
  $('caption').textContent=(hit.allTimeRecord?'All-time record':'Daily record')+' · '+hit.score+' · '+stamp(hit.at)+' ICT';
  $('capture').showModal();
 };
 return button;
}
function render(){
 machineStatus();
 document.querySelectorAll('[data-key]').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.key===period)));
 const empty={rows:[],total:0};
 const groups={today:data?.day===sessionDay(Date.now())?data.today:empty,all:data?.all||empty};
 for(const k of ['today','all']){
  const hit=groups[k].rows[0],value=String(hit?.score||'---');
  const card=$(k).closest('article'),shot=photo(hit);
  card.querySelector('.shot')?.remove();
  if(shot)card.append(shot);
  $(k).setAttribute('aria-label',value);
  $(k).innerHTML=[...value].map(v=>'<svg viewBox="0 0 34 56">'+paths.map((p,j)=>'<polygon points="'+p+'" fill="currentColor" opacity="'+((codes[+v]||'g').includes('abcdefg'[j])?1:.1)+'"/>').join('')+'</svg>').join('');
  $(k).nextElementSibling.textContent=hit?stamp(hit.at):k==='today'?'Resets at 10:00 ICT':'No record yet';
 }
 const {rows,total}=groups[period], list=$('rows');
 $('count').textContent=total+' punch'+(total===1?'':'es')+(total>50?' · Top 50':'');
 list.className=rows.length?'list':'empty';
 list.replaceChildren();
 if(!rows.length)list.textContent=!data?'Waiting for scores…':period==='today'?'No punches this session':'No punches recorded yet';
 rows.forEach((h,i)=>{
  const row=document.createElement('div');row.className='row';
  ['#'+(i+1),h.score,period==='today'?clock(h.at):stamp(h.at)].forEach((value,k)=>{
   const el=document.createElement(k===1?'strong':'span');el.textContent=value;row.append(el);
  });
  const shot=photo(h);
  if(shot)row.firstChild.append(shot);
  list.append(row);
 });
}
async function refresh(){
 if(loading)return;
 loading=true;
 try{
  const res=await fetch('./scores.json?t='+Date.now(),{cache:'no-store',signal:AbortSignal.timeout(12000)});
  if(!res.ok)throw Error();
  const next=await res.json();
  for(const key of ['today','all']){
   if(!Array.isArray(next[key].rows)||!next[key].rows.every(h=>Number.isSafeInteger(h.at)&&Number.isInteger(h.score)&&h.score>0&&h.score<=9999))throw Error();
  }
  if(JSON.stringify(data)!==JSON.stringify(next)){data=next;render()}
  cameraStatus();
  $('notice').textContent='Checked '+clock(Date.now())+' ICT · Every 30s';
 }catch{$('notice').textContent='Refresh failed · Retrying in 30s'}
 finally{loading=false}
}
function tick(){
 machineStatus();
 $('time').textContent=clock(Date.now())+' ICT';
 const d=sessionDay(Date.now());if(day!==d){day=d;render();refresh()}
}
document.querySelectorAll('[data-key]').forEach(b=>b.onclick=()=>{period=b.dataset.key;render()});
$('play').onclick=()=>{
 $('camtime').textContent='YouTube stream';
 const el=document.createElement('iframe');el.title='SIN Punch Machine';el.allow='autoplay; fullscreen';
 el.src='https://www.youtube.com/embed/UNbOvsRAx9U?autoplay=1&mute=1';$('play').replaceWith(el);
};
$('refresh').onclick=refresh;
tick();setInterval(tick,1000);setInterval(refresh,30000);
document.addEventListener('visibilitychange',()=>{if(!document.hidden)refresh()});
