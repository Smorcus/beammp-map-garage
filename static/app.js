const $=id=>document.getElementById(id);
let snapshot,filter='All',selected,busy=false,refreshing=false;
async function api(path,data,opts={}){
 const r=await fetch('/api/'+path,{method:data===undefined?'GET':'POST',headers:data===undefined?{}:{'Content-Type':'application/json','X-Map-Manager':'1'},body:data===undefined?undefined:JSON.stringify(data),...opts});
 const j=await r.json();if(!r.ok){const e=Error(j.error||'Request failed');e.status=r.status;throw e}return j;
}
const el=(tag,text,cls)=>{const e=document.createElement(tag);if(text!==undefined)e.textContent=text;if(cls)e.className=cls;return e};
function notice(t){$('notice').textContent=t}
function working(){return !!(snapshot?.busy||snapshot?.operation?.active)}
function blocked(){return busy||working()}
function canSwitch(){return !blocked()&&!snapshot.pending&&snapshot.status.verified&&[0,20].includes(snapshot.status.state)}
function showLogin(){snapshot=undefined;$('login').hidden=false;$('dashboard').hidden=true;$('logout').hidden=true}
async function refresh(){
 if(refreshing)return;
 refreshing=true;
 try{snapshot=await api('state');$('login').hidden=true;$('dashboard').hidden=false;$('logout').hidden=false;render()}
 catch(e){if(e.status===401||!snapshot)showLogin();else notice(e.message)}
 finally{refreshing=false}
}
function renderStatus(){
 const s=snapshot,st=s.status,j=s.operation;
 $('state').textContent=working()?'Operation in progress':st.verified?({0:'Server stopped',20:s.backend==='standalone'?'Server running':'Server ready'}[st.state]||'Server transitioning ('+st.state+')'):'Server not verified';
 $('current').textContent=s.maps.find(m=>m.id===st.current)?.title||st.current||(working()?'Checking…':'Not connected');
 $('statusDetail').textContent=working()?(j?.active?j.phase:'Refreshing configuration')+' · last known map':st.error||'Map configuration verified';
 if(j?.active)notice(j.phase+'… You can leave this page open or return later.');
 else if(s.pending&&!working())notice((j?.ok===false?j.message+' ':'')+'An interrupted transaction needs administrator recovery before switching.');
}
function updateControls(){
 if(!snapshot)return;
 const s=snapshot;
 for(const b of $('maps').querySelectorAll('[data-switch]'))b.disabled=!canSwitch()||b.dataset.conflict==='1';
 for(const b of $('maps').querySelectorAll('[data-configure]'))b.disabled=blocked()||b.dataset.conflict==='1';
 $('confirmSwitch').disabled=!canSwitch();
 $('recover').hidden=s.role!=='admin'||!s.pending||working();
 $('recover').disabled=blocked();
 $('uploadForm').querySelector('button').disabled=blocked()||s.pending;
 $('file').disabled=blocked()||s.pending;
 $('profileMap').disabled=blocked();
 for(const c of $('mods').querySelectorAll('input'))c.disabled=blocked()||s.pending||c.dataset.fixed==='1';
 profileControls();
}
function render(){
 const s=snapshot, st=s.status;
 $('mode').textContent=s.demo?'Demo mode · no live server':'Live · '+(s.backend==='standalone'?'Standalone':'AMP')+' · '+s.role+' access';
 $('admin').hidden=false;$('uploadTools').hidden=s.role!=='admin';$('garageTools').classList.toggle('familyTools',s.role!=='admin');
 renderStatus();renderMaps();
 const sel=$('profileMap'), old=sel.value;sel.replaceChildren(...s.maps.map(m=>{const o=el('option',m.title);o.value=m.id;return o}));
 if(s.maps.some(m=>m.id===old))sel.value=old;else if(s.maps.some(m=>m.id===st.current))sel.value=st.current;renderMods();
 updateControls();
}
async function poll(){
 try{
  if(snapshot&&!refreshing){
   const old=snapshot.operation, data=await api('progress'), j=data.operation;
   if(!snapshot||snapshot.operation?.id!==old?.id)return;
   if(j?.active){
    snapshot.operation=j;snapshot.busy=true;snapshot.pending=data.pending;
    renderStatus();updateControls();
   }else if(!busy&&(snapshot.busy||old?.id!==j?.id||old?.active||snapshot.pending!==data.pending)){
    await refresh();
    if(snapshot&&!working()&&!snapshot.pending&&j)notice(j.message||'Done.');
   }
  }
 }catch(e){if(e.status===401)showLogin();else if(snapshot&&working())notice('Progress connection interrupted; retrying. Do not submit another switch.')}
 finally{setTimeout(poll,2000)}
}
function renderMaps(){
 const query=$('search').value.toLowerCase();let maps=snapshot.maps.filter(m=>(filter==='All'||m.kind===filter)&&(m.title+' '+m.id+' '+(m.archive||'')).toLowerCase().includes(query));
 maps.sort((a,b)=>+(b.id===snapshot.status.current)-+(a.id===snapshot.status.current)||a.title.localeCompare(b.title));
 $('count').textContent=maps.length+' maps';$('maps').replaceChildren();
 for(const m of maps){
  const current=m.id===snapshot.status.current, card=el('article',undefined,'map'+(current?' current':''));
  const pic=el('div',undefined,'preview'), fallback=el('div',m.title.substring(0,2).toUpperCase(),'fallback');pic.append(fallback);
  if(m.preview&&!working()){const img=el('img');img.alt=m.title;img.loading='lazy';img.src='/api/preview?id='+encodeURIComponent(m.id);img.onload=()=>fallback.remove();img.onerror=()=>img.remove();pic.append(img)}
  const body=el('div',undefined,'mapbody');body.append(el('span',current?'Current map':m.kind,'pill'),el('strong',m.title),el('span',m.conflict?'Conflicting map ID':m.archive||m.id,'meta'));
  const b=el('button',current?'Restart this map':'Switch map');b.dataset.switch='1';b.dataset.conflict=m.conflict?'1':'0';b.disabled=!canSwitch()||!!m.conflict;b.onclick=()=>{selected=m;$('confirmText').textContent='Load '+m.title+'?';$('confirm').showModal()};body.append(b);const mb=el('button','Configure mods','quiet');mb.dataset.configure='1';mb.dataset.conflict=m.conflict?'1':'0';mb.disabled=blocked()||!!m.conflict;mb.onclick=()=>{$('profileMap').value=m.id;renderMods();$('admin').scrollIntoView({behavior:'smooth'})};body.append(mb);card.append(pic,body);$('maps').append(card)
 }
 if(!maps.length)$('maps').append(el('p','No maps match your search.'));
}
function renderMods(){
 const id=$('profileMap').value, map=snapshot.maps.find(m=>m.id===id), p=snapshot.profiles[id];
 $('mods').replaceChildren();for(const m of snapshot.mods){const l=el('label'),c=el('input');c.type='checkbox';c.value=m.name;c.dataset.addon=m.maps.length?'0':'1';c.checked=m.name===map?.archive||(p?p.includes(m.name):m.active&&!m.maps.length);c.dataset.fixed=m.error||m.name===map?.archive?'1':'0';c.disabled=blocked()||snapshot.pending||c.dataset.fixed==='1';l.append(c,document.createTextNode(m.name+' · '+Math.round(m.bytes/1048576)+' MB'+(m.error?' · invalid':m.active?' · active':' · staged')));$('mods').append(l)}
 if(!snapshot.mods.length)$('mods').append(el('p','No client ZIPs found.'));
 filterMods();profileControls();
}
function filterMods(){
 const q=$('modSearch').value.toLowerCase();
 for(const l of $('mods').querySelectorAll('label'))l.hidden=!l.textContent.toLowerCase().includes(q);
}
function profileControls(){
 const m=snapshot.maps.find(x=>x.id===$('profileMap').value), disabled=blocked()||snapshot.pending||!m||!!m.conflict;
 for(const id of ['saveProfile','resetProfile','enableMods','disableMods'])$(id).disabled=disabled;
 $('applyProfile').disabled=disabled||!canSwitch();
}
function profileData(){
 return {map:$('profileMap').value,mods:[...$('mods').querySelectorAll('input:checked')].map(x=>x.value)};
}
async function action(fn,msg){
 if(blocked())return;
 busy=true;updateControls();notice(msg);
 try{
  const result=await fn();
  if(result.accepted){
   snapshot.operation=result.operation;snapshot.busy=true;renderStatus();
  }else{notice('Done.');await refresh()}
 }catch(e){notice(e.message);await refresh()}
 finally{busy=false;updateControls()}
}
$('loginForm').onsubmit=async e=>{e.preventDefault();try{await api('login',{user:$('user').value,password:$('password').value});$('password').value='';$('loginError').textContent='';await refresh()}catch(e){$('loginError').textContent=e.message}};
$('logout').onclick=async()=>{await api('logout',{});location.reload()};
$('refresh').onclick=()=>refresh();$('search').oninput=renderMaps;
document.querySelectorAll('[data-filter]').forEach(b=>b.onclick=()=>{filter=b.dataset.filter;document.querySelectorAll('[data-filter]').forEach(x=>x.classList.toggle('selected',x===b));renderMaps()});
$('cancel').onclick=()=>$('confirm').close();
$('confirmSwitch').onclick=()=>{$('confirm').close();action(()=>api('switch',{map:selected.id,confirm:true}),'Switching map — waiting for server shutdown, configuration and startup…')};
$('profileMap').onchange=renderMods;
$('modSearch').oninput=filterMods;
$('enableMods').onclick=()=>{for(const c of $('mods').querySelectorAll('input'))if(!c.disabled&&c.dataset.addon==='1')c.checked=true};
$('disableMods').onclick=()=>{for(const c of $('mods').querySelectorAll('input'))if(!c.disabled)c.checked=false};
$('applyProfile').onclick=()=>{
 const data=profileData(), m=snapshot.maps.find(x=>x.id===data.map);
 if(m&&confirm('Save this profile and restart on '+m.title+'? Connected players will be disconnected.')){
  action(()=>api('profile',{...data,apply:true,confirm:true}),'Saving profile and restarting server…');
 }
};
$('saveProfile').onclick=()=>action(()=>api('profile',{map:$('profileMap').value,mods:[...$('mods').querySelectorAll('input:checked')].map(x=>x.value)}),'Saving profile…');
$('resetProfile').onclick=()=>action(()=>api('profile',{map:$('profileMap').value,mods:[],reset:true}),'Resetting profile…');
$('recover').onclick=()=>{if(confirm('Restore the settings and ZIP locations from before the interrupted switch?'))action(()=>api('recover',{}),'Recovering previous configuration…')};
$('uploadForm').onsubmit=e=>{e.preventDefault();const f=$('file').files[0];if(!f||blocked())return;action(()=>new Promise((resolve,reject)=>{const x=new XMLHttpRequest();x.open('POST','/api/upload');x.setRequestHeader('X-Map-Manager','1');x.setRequestHeader('X-Filename',f.name);x.setRequestHeader('Content-Type','application/zip');$('progress').hidden=false;x.upload.onprogress=e=>{if(e.lengthComputable)$('progress').value=e.loaded/e.total*100};x.onload=()=>{ $('progress').hidden=true;try{const j=JSON.parse(x.responseText);if(x.status===200){$('file').value='';resolve(j)}else reject(Error(j.error))}catch(e){reject(e)}};x.onerror=()=>{$('progress').hidden=true;reject(Error('Upload failed'))};x.send(f)}),'Uploading and inspecting ZIP…')};
refresh();
setTimeout(poll,2000);
