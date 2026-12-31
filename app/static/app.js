const $=(s)=>document.querySelector(s);
const $$=(s)=>Array.from(document.querySelectorAll(s));
let csrf=null,currentPath='',editorPath='',selectedFiles=new Set(),currentRole='admin',currentUserId=null;
function esc(s){return String(s??'').replace(/[&<>'"`]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;',"'":'&#39;','"':'&quot;','`':'&#96;'}[c]));}
function bytes(n){if(n==null)return'-';const u=['B','KB','MB','GB','TB'];let i=0,v=Number(n);while(v>=1024&&i<u.length-1){v/=1024;i++}return v.toFixed(v<10&&i?1:0)+' '+u[i];}
function time(t){return t?new Date(t*1000).toLocaleString('zh-CN',{hour12:false}):'-';}
function toast(m,e){const x=$('#toast');x.textContent=m;x.className='toast '+(e?'error':'');clearTimeout(x._t);x._t=setTimeout(()=>x.classList.add('hidden'),3600);}
function pct(x){return Number(x||0).toFixed(1)+'%';}
async function api(path,opt={}){const h={...(opt.headers||{})};const m=(opt.method||'GET').toUpperCase();if(csrf&&m!=='GET')h['X-CSRF-Token']=csrf;if(opt.body&&!(opt.body instanceof Blob)){h['Content-Type']='application/json';opt.body=JSON.stringify(opt.body);}const r=await fetch(path,{credentials:'same-origin',...opt,headers:h});const txt=await r.text();let d={};if(txt){try{d=JSON.parse(txt)}catch{d={raw:txt}}}if(r.status===401){showLogin();throw new Error(d.error||'未登录');}if(!r.ok)throw new Error(d.error||('HTTP '+r.status));return d.data??d;}
function showLogin(){$('#app').classList.add('hidden');$('#login-screen').classList.remove('hidden');}
function showApp(){$('#login-screen').classList.add('hidden');$('#app').classList.remove('hidden');}
$('#login-form').addEventListener('submit',async e=>{e.preventDefault();$('#login-error').textContent='';try{const r=await api('/api/login',{method:'POST',body:{username:$('#login-username').value,password:$('#login-password').value}});csrf=r.csrf;if(r.two_factor_required){for(let i=0;i<3;i++){const code=prompt('请输入验证器的 6 位动态码：');if(code===null)throw new Error('已取消两步验证');try{await api('/api/auth/2fa/verify',{method:'POST',body:{code}});break;}catch(err){if(i===2)throw err;}}} $('#current-user').textContent=r.username;showApp();initApp();}catch(err){$('#login-error').textContent=err.message;}});
$('#logout-btn').addEventListener('click',async()=>{try{await api('/api/logout',{method:'POST'})}finally{csrf=null;showLogin();}});
const titles={overview:['系统概览','CPU、内存、磁盘、网络与运行时间'],files:['文件管理','浏览、编辑、上传、下载和删除文件'],terminal:['命令执行','单条命令降级执行，不等同交互式终端'],sites:['站点 / Nginx','基础站点配置、校验、启停和重载'],firewall:['防火墙','UFW 规则管理'],cron:['计划任务','系统 crontab 与内置任务'],backups:['备份','文件、SQLite 与数据库基础备份'],system:['系统服务','systemd 服务、日志与进程列表'],databases:['数据库','MySQL/PostgreSQL/Redis 只读状态、连接测试与恢复计划'],users:['用户管理','创建用户、重置密码、调整角色与启停账号'],security:['安全中心','RBAC、TOTP、通知通道与审计导出'],certs:['证书 / HTTPS','自签生成、导入校验与到期检查'],approvals:['审批流','高风险操作申请、批准与驳回'],transactions:['变更事务','快照、自动回滚与手动回滚'],audit:['审计日志','登录和写操作记录'],settings:['设置','运行方式与安全说明'],vhosts:['虚拟主机','多租户资源隔离：归属、配额、暂停/恢复'],docker:['Docker / Compose','容器、镜像与 Compose 项目管理'],store:['软件商店','一键安装 Nginx / MySQL / PHP / Node 等'],nodes:['多机节点','agent / ssh 节点、测试与批量执行'],updates:['在线升级','检查 GitHub Release、校验并一键更新'],webterm:['Web 终端','PTY + WebSocket 交互式终端']};
function navigate(n){$$('#nav button').forEach(b=>b.classList.toggle('active',b.dataset.view===n));$$('.view').forEach(v=>v.classList.toggle('active',v.id==='view-'+n));$('#page-title').textContent=titles[n][0];$('#page-subtitle').textContent=titles[n][1];if(n==='overview')loadOverview();if(n==='files')loadFiles(currentPath);if(n==='terminal')loadCommandHistory();if(n==='sites')loadSites();if(n==='certs')loadCerts();if(n==='firewall')loadFirewall();if(n==='cron'){loadCron();loadPanelJobs();loadJobRuns();loadAlerts();loadSchedulerHealth();}if(n==='backups'){loadBackups();loadBackupJobs();loadBackupRuns();loadRestoreReports();loadBackupKeyStatus();loadOffsite();}if(n==='system'){loadServiceStatus();loadProcesses();}if(n==='databases')loadDatabaseStatus();if(n==='users')loadUsers();if(n==='security')loadSecurity();if(n==='approvals')loadApprovals();if(n==='transactions')loadTransactions();if(n==='audit')loadAudit();if(n==='settings')loadSettings();if(n==='vhosts')loadVhosts();if(n==='docker')loadDocker();if(n==='store'){loadStore();loadStoreJobs();}if(n==='nodes')loadNodes();if(n==='updates')loadUpdates();if(n==='certs'){loadAcme();}}
function setNavOpen(open){const sidebar=$('#sidebar'),overlay=$('#nav-overlay'),btn=$('#nav-toggle');if(!sidebar||!overlay||!btn)return;sidebar.classList.toggle('open',open);overlay.classList.toggle('hidden',!open);btn.setAttribute('aria-expanded',String(open));btn.setAttribute('aria-label',open?'关闭导航菜单':'打开导航菜单');}
function closeNav(){setNavOpen(false);}
$('#nav-toggle').addEventListener('click',()=>setNavOpen(!$('#sidebar').classList.contains('open')));
$('#nav-overlay').addEventListener('click',closeNav);
document.addEventListener('keydown',e=>{if(e.key==='Escape')closeNav();});
window.addEventListener('resize',()=>{if(window.innerWidth>820)closeNav();});
$('#nav').addEventListener('click',e=>{const b=e.target.closest('button[data-view]');if(b){navigate(b.dataset.view);if(window.matchMedia('(max-width:820px)').matches)closeNav();}});
function card(label,value,sub,percent){return '<div class="card"><div class="label">'+esc(label)+'</div><div class="value">'+esc(value)+'</div><div class="sub">'+esc(sub||'')+'</div>'+(percent==null?'':'<div class="bar"><i style="width:'+Math.min(100,Number(percent)||0)+'%"></i></div>')+'</div>';}
function uptime(s){s=Number(s||0);return Math.floor(s/86400)+'天 '+Math.floor(s%86400/3600)+'时 '+Math.floor(s%3600/60)+'分';}
function chart(h){const c=$('#trend-chart');if(!c)return;const dpr=devicePixelRatio||1,w=c.clientWidth,hg=260;c.width=w*dpr;c.height=hg*dpr;const x=c.getContext('2d');x.scale(dpr,dpr);x.clearRect(0,0,w,hg);const pad=34;[0,25,50,75,100].forEach(v=>{const y=hg-pad-(hg-2*pad)*v/100;x.strokeStyle='#e6eef0';x.beginPath();x.moveTo(pad,y);x.lineTo(w-12,y);x.stroke();x.fillStyle='#7a8a90';x.fillText(v,6,y+4);});const line=(k,col)=>{x.beginPath();x.strokeStyle=col;x.lineWidth=2;h.forEach((p,i)=>{const px=pad+(w-pad-12)*i/Math.max(h.length-1,1),py=hg-pad-(hg-2*pad)*Math.min(p[k]||0,100)/100;i?x.lineTo(px,py):x.moveTo(px,py)});x.stroke()};line('cpu','#0f766e');line('mem','#b45309');x.fillStyle='#0f766e';x.fillText('CPU',pad,16);x.fillStyle='#b45309';x.fillText('内存',pad+55,16);}
async function loadOverview(){try{const d=await api('/api/overview'),c=d.current||d;$('#metric-cards').innerHTML=[card('CPU',pct(c.cpu?.usage),(c.cpu?.model||'-')+' · '+(c.cpu?.cores||0)+' 核',c.cpu?.usage),card('内存',pct(c.memory?.percent),bytes(c.memory?.used)+' / '+bytes(c.memory?.total),c.memory?.percent),card('网络入',bytes(c.network?.rx_speed||0)+'/s','出 '+bytes(c.network?.tx_speed||0)+'/s'),card('运行时间',uptime(c.uptime?.seconds),'负载 '+(c.uptime?.loadavg||[]).map(v=>Number(v).toFixed(2)).join(' / '))].join('');$('#disk-rows').innerHTML=(c.disks||[]).map(d=>'<tr><td>'+esc(d.device)+'</td><td>'+esc(d.mount)+'</td><td>'+esc(d.fstype)+'</td><td>'+bytes(d.total)+'</td><td>'+bytes(d.used)+'</td><td>'+bytes(d.free)+'</td><td>'+pct(d.percent)+'</td><td>'+esc(d.inode_used||0)+' / '+esc(d.inode_total||0)+' ('+pct(d.inode_percent)+')</td><td>'+bytes(d.read_speed||0)+'/s · '+bytes(d.write_speed||0)+'/s</td></tr>').join('')||'<tr><td colspan=9 class=hint>未读取到磁盘</td></tr>';window.__overviewHistory=d.history||[];chart(window.__overviewHistory);}catch(e){toast(e.message,true);}}
$('#refresh-overview').addEventListener('click',loadOverview);setInterval(()=>{if($('#view-overview').classList.contains('active'))loadOverview();},5000);
let overviewResizeTimer;window.addEventListener('resize',()=>{clearTimeout(overviewResizeTimer);overviewResizeTimer=setTimeout(()=>{if($('#view-overview')?.classList.contains('active'))chart(window.__overviewHistory||[]);},150);});
function rangeParams(){
  const s=$('#monitor-start').value,e=$('#monitor-end').value;
  const p=new URLSearchParams({limit:'2000'});
  if(s)p.set('start',String(new Date(s).getTime()/1000));
  if(e)p.set('end',String(new Date(e).getTime()/1000));
  return p;
}
async function queryMonitor(){
  try{
    const p=rangeParams(),d=await api('/api/monitor/query?'+p.toString());
    $('#monitor-query-rows').innerHTML=(d.items||[]).map(x=>'<tr><td>'+time(x.created_at)+'</td><td>'+pct(x.cpu)+'</td><td>'+pct(x.mem)+'</td><td>'+bytes(x.rx)+'/s</td><td>'+bytes(x.tx)+'/s</td></tr>').join('')||'<tr><td colspan=5 class=hint>所选范围无持久化采样</td></tr>';
    $('#monitor-export').href='/api/monitor/export?'+p.toString();
  }catch(err){toast(err.message,true);}
}
$('#monitor-query').addEventListener('click',queryMonitor);
$('#monitor-start').addEventListener('change',queryMonitor);
$('#monitor-end').addEventListener('change',queryMonitor);
async function loadFiles(path){try{const d=await api('/api/files?path='+encodeURIComponent(path||''));currentPath=d.path;selectedFiles.clear();$('#file-path').value=d.path;$('#file-rows').innerHTML=d.items.map(x=>{const act=x.is_dir?'<button class=link data-open="'+esc(x.path)+'">打开</button>':'<button class=link data-edit="'+esc(x.path)+'">编辑</button><a class=link href="/api/files/download?path='+encodeURIComponent(x.path)+'">下载</a>';return '<tr><td><input type=checkbox data-select="'+esc(x.path)+'"'+(selectedFiles.has(x.path)?' checked':'')+'></td><td><button class=link data-open="'+esc(x.path)+'">'+(x.is_dir?'📁':'📄')+' '+esc(x.name)+'</button></td><td>'+(x.is_dir?'目录':'文件')+'</td><td>'+(x.is_dir?'-':bytes(x.size))+'</td><td>'+esc(x.mode)+'</td><td>'+esc(x.owner)+':'+esc(x.group)+'</td><td>'+time(x.mtime)+'</td><td class=row-actions>'+act+'<button class=link data-rename="'+esc(x.path)+'">重命名</button><button class=link data-move="'+esc(x.path)+'">移动</button><button class=link data-copy="'+esc(x.path)+'">复制</button><button class=link data-chmod="'+esc(x.path)+'">权限</button><button class="link danger" data-del="'+esc(x.path)+'">删除</button></td></tr>';}).join('')||'<tr><td colspan=8 class=hint>空目录</td></tr>';}catch(e){toast(e.message,true);}}
$('#file-path').addEventListener('change',e=>loadFiles(e.target.value));
$('#file-refresh').addEventListener('click',()=>loadFiles(currentPath));
$('#file-up').addEventListener('click',()=>{const p=currentPath.replace(/\/$/,'');loadFiles(p.split('/').slice(0,-1).join('/')||'/');});
$('#file-mkdir').addEventListener('click',async()=>{const n=prompt('新建目录名');if(!n)return;try{await api('/api/files/mkdir',{method:'POST',body:{path:currentPath.replace(/\/$/,'')+'/'+n}});loadFiles(currentPath);toast('目录已创建');}catch(e){toast(e.message,true);}});
$('#file-upload-btn').addEventListener('click',()=>$('#file-upload-input').click());
$('#file-upload-input').addEventListener('change',async e=>{const f=e.target.files[0];if(!f)return;try{await api('/api/files/upload?path='+encodeURIComponent(currentPath.replace(/\/$/,'')+'/'+f.name),{method:'POST',body:f});toast('上传成功');loadFiles(currentPath);}catch(err){toast(err.message,true)}finally{e.target.value=''}});
$('#file-rows').addEventListener('click',async e=>{const open=e.target.dataset.open,edit=e.target.dataset.edit,del=e.target.dataset.del;if(open)return loadFiles(open);if(del){if(!confirm('确认删除 '+del+' ？'))return;try{await api('/api/files/delete',{method:'POST',body:{path:del}});toast('已删除');loadFiles(currentPath);}catch(err){toast(err.message,true)}}if(edit){try{const d=await api('/api/files/read?path='+encodeURIComponent(edit));editorPath=edit;$('#editor-title').textContent='编辑：'+edit;$('#editor-content').value=d.content;$('#editor-modal').classList.remove('hidden');}catch(err){toast(err.message,true)}}});
$('#editor-cancel').addEventListener('click',()=>$('#editor-modal').classList.add('hidden'));
$('#editor-save').addEventListener('click',async()=>{try{await api('/api/files/write',{method:'POST',body:{path:editorPath,content:$('#editor-content').value}});$('#editor-modal').classList.add('hidden');toast('已保存');loadFiles(currentPath);}catch(e){toast(e.message,true)}});
$('#file-rows').addEventListener('change',e=>{const p=e.target.dataset.select;if(!p)return;if(e.target.checked)selectedFiles.add(p);else selectedFiles.delete(p);});
$('#file-rows').addEventListener('click',async e=>{
  const t=e.target;
  const path=t.dataset.rename||t.dataset.move||t.dataset.copy||t.dataset.chmod;
  if(!path)return;
  try{
    if(t.dataset.rename){
      const name=prompt('新名称',path.split('/').pop());if(!name)return;
      const dir=path.slice(0,path.lastIndexOf('/'))||'/';
      await api('/api/files/move',{method:'POST',body:{source:path,target:(dir==='/'?'/':dir+'/')+name}});
    }else if(t.dataset.move){
      const target=prompt('目标目录或完整路径',currentPath);if(!target)return;
      await api('/api/files/move',{method:'POST',body:{source:path,target}});
    }else if(t.dataset.copy){
      const target=prompt('目标目录或完整路径',currentPath);if(!target)return;
      await api('/api/files/copy',{method:'POST',body:{source:path,target}});
    }else if(t.dataset.chmod){
      const mode=prompt('八进制权限，例如 755、0644','644');if(!mode)return;
      await api('/api/files/chmod',{method:'POST',body:{path,mode}});
    }
    toast('操作成功');loadFiles(currentPath);
  }catch(err){toast(err.message,true);}
});
$('#file-archive').addEventListener('click',async()=>{
  const paths=[...selectedFiles];if(!paths.length)return toast('请先勾选要压缩的文件/目录',true);
  const archiveName=prompt('压缩包名称','archive.zip');if(!archiveName)return;
  try{await api('/api/files/archive',{method:'POST',body:{paths,archive_name:archiveName}});toast('压缩完成');loadFiles(currentPath);}catch(e){toast(e.message,true);}
});
$('#file-extract').addEventListener('click',async()=>{
  const paths=[...selectedFiles].filter(p=>/\.(zip|tar|tar\.gz|tgz)$/i.test(p));
  if(!paths.length)return toast('请勾选要解压的 .zip 文件',true);
  try{for(const archive of paths){await api('/api/files/extract',{method:'POST',body:{archive,destination:currentPath}});}toast('解压完成');loadFiles(currentPath);}catch(e){toast(e.message,true);}
});
$('#file-trash-view').addEventListener('click',async()=>{
  const panel=$('#trash-panel');panel.classList.toggle('hidden');
  if(!panel.classList.contains('hidden'))loadTrash();
});
async function loadTrash(){
  try{const d=await api('/api/files/trash');$('#trash-rows').innerHTML=(d.items||[]).map(x=>'<tr><td class=wrap>'+esc(x.original)+'</td><td>'+time(x.deleted_at)+'</td><td class=row-actions><button class=link data-trash-restore="'+esc(x.id)+'">恢复</button><button class="link danger" data-trash-purge="'+esc(x.id)+'">彻底删除</button></td></tr>').join('')||'<tr><td colspan=3 class=hint>回收站为空</td></tr>';}catch(e){toast(e.message,true);}
}
$('#trash-rows').addEventListener('click',async e=>{
  const id=e.target.dataset.trashRestore||e.target.dataset.trashPurge;if(!id)return;
  try{
    if(e.target.dataset.trashRestore)await api('/api/files/trash/restore',{method:'POST',body:{id}});
    else{if(!confirm('彻底删除后不可恢复，确认？'))return;await api('/api/files/trash/delete',{method:'POST',body:{id}});}
    toast('回收站操作完成');loadTrash();loadFiles(currentPath);
  }catch(err){toast(err.message,true);}
});
$('#term-run').addEventListener('click',async()=>{const command=$('#term-command').value.trim();if(!command)return;const out=$('#term-output');out.textContent='执行中...';try{const r=await api('/api/terminal/exec',{method:'POST',body:{command,timeout:60}});out.textContent='$ '+command+'\n\n'+(r.stdout||'')+(r.stderr?'\n[stderr] '+r.stderr:'')+'\n[exit '+r.code+']';}catch(e){out.textContent='执行失败: '+e.message}});
$('#term-command').addEventListener('keydown',e=>{if(e.key==='Enter')$('#term-run').click()});
async function loadCommandHistory(){
  try{
    const d=await api('/api/terminal/history?limit=100');
    $('#term-history-rows').innerHTML=(d.items||[]).map(x=>'<tr><td>'+time(x.created_at)+'</td><td class=wrap>'+esc(x.command)+'</td><td>'+esc(x.code==null?'-':x.code)+'</td><td>'+(x.duration_ms||0)+' ms</td><td><a class=link href="/api/terminal/download?id='+encodeURIComponent(x.id)+'">下载输出</a></td></tr>').join('')||'<tr><td colspan=5 class=hint>暂无命令历史</td></tr>';
  }catch(e){toast(e.message,true);}
}
$('#term-history-refresh').addEventListener('click',loadCommandHistory);
async function loadCertOptions(){try{const c=await api('/api/certs');const sel=$('#site-cert');if(sel){const cur=sel.value;sel.innerHTML='<option value="">未选择证书</option>'+(c.items||[]).map(x=>'<option value="'+esc(x.name)+'">'+esc(x.name)+' ('+esc(x.status)+', '+x.days_left+'天)</option>').join('');sel.value=cur;}}catch(e){}}
async function loadSites(){loadCertOptions();try{const d=await api('/api/sites');$('#site-list').innerHTML=(d.sites||[]).map(s=>'<div class=site-card><div><b>'+esc(s.name)+'</b> <span class="badge '+(s.enabled?'on':'off')+'">'+(s.enabled?'已启用':'未启用')+'</span></div><div class=meta>'+esc(s.domains||'无域名')+' · '+esc(s.root||'未配置根目录')+'</div><pre>'+esc(s.config||'')+'</pre><div class=toolbar><button class="link" data-site-edit="'+esc(s.name)+'">编辑/diff/回滚</button>'+(s.enabled?'<button class="link" data-site-off="'+esc(s.name)+'">停用</button>':'<button class="link" data-site-on="'+esc(s.name)+'">启用</button>')+'<button class="link danger" data-site-del="'+esc(s.name)+'">删除</button></div></div>').join('')||'<p class=hint>暂无站点配置；可使用上方模板生成本地配置。</p>';}catch(e){$('#site-list').innerHTML='<p class=error>'+esc(e.message)+'</p>';}}
function siteFormPayload(){return {name:$('#site-name').value.trim(),domain:$('#site-domain').value.trim(),root:$('#site-root').value.trim(),upstream:$('#site-upstream').value.trim(),cache:$('#site-cache').checked,rate_limit:$('#site-rate').checked,security_headers:$('#site-sec').checked,https:$('#site-https').checked,cert_name:$('#site-cert').value,redirect_https:$('#site-redirect').checked,allow_ips:$('#site-allow-ips').value.split(/[\s,]+/).map(x=>x.trim()).filter(Boolean)};}
$('#site-create').addEventListener('click',async()=>{try{const p=siteFormPayload();const t=await api('/api/sites/template',{method:'POST',body:p});const r=await api('/api/sites/save',{method:'POST',body:{name:p.name,content:t.config,rate_limit:p.rate_limit}});toast(r.validation&&r.validation.validated?'站点已保存并通过 nginx 校验':'配置已保存；当前为本地写入，未验证真实 nginx');$('#site-name').value='';$('#site-domain').value='';$('#site-root').value='';$('#site-upstream').value='';loadSites();}catch(e){toast(e.message,true)}});
$('#site-template-preview').addEventListener('click',async()=>{try{const t=await api('/api/sites/template',{method:'POST',body:siteFormPayload()});nginxState.name=$('#site-name').value.trim();$('#nginx-title').textContent='模板预览：'+nginxState.name;$('#nginx-content').value=t.config;$('#nginx-diff-out').classList.add('hidden');$('#nginx-modal').classList.remove('hidden');}catch(e){toast(e.message,true)}});
$('#site-reload').addEventListener('click',async()=>{try{await api('/api/sites/reload',{method:'POST',body:{}});toast('Nginx 已重载');}catch(e){toast(e.message,true)}});
$('#site-list').addEventListener('click',async e=>{const on=e.target.dataset.siteOn,off=e.target.dataset.siteOff,del=e.target.dataset.siteDel,edit=e.target.dataset.siteEdit;try{if(edit)return openNginxEditor(edit);if(on)await api('/api/sites/enable',{method:'POST',body:{name:on}});if(off)await api('/api/sites/disable',{method:'POST',body:{name:off}});if(del&&confirm('确认删除站点配置？会先备份到 data/backups/nginx。'))await api('/api/sites/delete',{method:'POST',body:{name:del}});loadSites();}catch(err){toast(err.message,true)}});
let nginxState={name:''};
async function openNginxEditor(name){nginxState.name=name;try{const [cfg,bks]=await Promise.all([api('/api/sites/config?name='+encodeURIComponent(name)),api('/api/sites/backups?name='+encodeURIComponent(name))]);$('#nginx-title').textContent='编辑 Nginx：'+name;$('#nginx-content').value=cfg.content||'';$('#nginx-diff-out').classList.add('hidden');$('#nginx-backups').innerHTML='<option value="">选择备份...</option>'+(bks.items||[]).map(b=>'<option value="'+esc(b.filename)+'">'+esc(b.filename)+' ('+bytes(b.size)+')</option>').join('');$('#nginx-modal').classList.remove('hidden');}catch(e){toast(e.message,true);}}
$('#nginx-cancel').addEventListener('click',()=>$('#nginx-modal').classList.add('hidden'));
$('#nginx-diff').addEventListener('click',async()=>{try{const d=await api('/api/sites/diff',{method:'POST',body:{name:nginxState.name,content:$('#nginx-content').value}});$('#nginx-diff-out').textContent=d.diff||'无差异';$('#nginx-diff-out').classList.remove('hidden');}catch(e){toast(e.message,true);}});
$('#nginx-save').addEventListener('click',async()=>{try{const r=await api('/api/sites/save',{method:'POST',body:{name:nginxState.name,content:$('#nginx-content').value,rate_limit:true}});toast(r.validation&&r.validation.validated?'保存成功并通过校验':'已保存；本地未执行 nginx 校验');$('#nginx-modal').classList.add('hidden');loadSites();}catch(e){toast(e.message,true)}});
$('#nginx-rollback').addEventListener('click',async()=>{const backup=$('#nginx-backups').value;if(!backup)return toast('请选择备份',true);if(!confirm('确认用该备份覆盖当前配置？当前配置会先另存为 prerollback。'))return;try{await api('/api/sites/rollback',{method:'POST',body:{name:nginxState.name,backup}});toast('已回滚');$('#nginx-modal').classList.add('hidden');loadSites();}catch(e){toast(e.message,true)}});
async function loadFirewall(){try{const d=await api('/api/firewall');$('#fw-status').textContent=d.status||d.raw||'无状态';}catch(e){$('#fw-status').textContent='读取失败: '+e.message;}}
$('#fw-apply').addEventListener('click',async()=>{try{const r=await api('/api/firewall/action',{method:'POST',body:{action:$('#fw-action').value,rule:$('#fw-rule').value}});$('#fw-status').textContent=JSON.stringify(r.result||r,null,2);toast('规则已执行');}catch(e){toast(e.message,true)}});
$('#fw-enable').addEventListener('click',async()=>{if(!confirm('启用 UFW 前必须确认 SSH 端口已放行。确认启用？'))return;try{await api('/api/firewall/action',{method:'POST',body:{action:'enable',rule:'',confirm_enable:true}});loadFirewall();}catch(e){toast(e.message,true)}});
$('#fw-disable').addEventListener('click',async()=>{if(!confirm('确认禁用 UFW？'))return;try{await api('/api/firewall/action',{method:'POST',body:{action:'disable',rule:''}});loadFirewall();}catch(e){toast(e.message,true)}});
$('#fw-reset').addEventListener('click',async()=>{if(!confirm('重置 UFW 会清空规则，确认？'))return;try{await api('/api/firewall/action',{method:'POST',body:{action:'reset',rule:''}});loadFirewall();}catch(e){toast(e.message,true)}});
async function loadCron(){try{const d=await api('/api/cron');$('#cron-rows').innerHTML=(d.jobs||[]).map(j=>'<tr><td>'+j.id+'</td><td>'+esc(j.schedule.join(' '))+'</td><td class=wrap>'+esc(j.command)+'</td><td><button class="link danger" data-cron-del="'+j.id+'">删除</button></td></tr>').join('')||'<tr><td colspan=4 class=hint>暂无任务</td></tr>';}catch(e){toast(e.message,true)}}
$('#cron-add').addEventListener('click',async()=>{try{await api('/api/cron/add',{method:'POST',body:{schedule:$('#cron-schedule').value,command:$('#cron-command').value}});toast('任务已添加');$('#cron-schedule').value='';$('#cron-command').value='';loadCron();}catch(e){toast(e.message,true)}});
$('#cron-rows').addEventListener('click',async e=>{const id=e.target.dataset.cronDel;if(id==null)return;if(!confirm('确认删除该计划任务？'))return;try{await api('/api/cron/delete',{method:'POST',body:{index:Number(id)}});loadCron();}catch(err){toast(err.message,true)}});
$('#panel-job-type').addEventListener('change',()=>{const cron=$('#panel-job-type').value==='cron';$('#panel-job-cron-wrap').classList.toggle('hidden',!cron);$('#panel-job-interval-wrap').classList.toggle('hidden',cron);});
$('#panel-job-save').addEventListener('click',async()=>{try{const type=$('#panel-job-type').value;await api('/api/jobs/save',{method:'POST',body:{name:$('#panel-job-name').value.trim(),command:$('#panel-job-command').value.trim(),schedule_type:type,schedule_value:type==='cron'?$('#panel-job-cron').value.trim():Number($('#panel-job-interval').value),timezone:$('#panel-job-tz').value.trim(),timeout_seconds:Number($('#panel-job-timeout').value),retries:Number($('#panel-job-retries').value),missed_policy:$('#panel-job-missed').value,max_catchup:Number($('#panel-job-catchup').value||3),enabled:$('#panel-job-enabled').checked}});toast('面板任务已保存');$('#panel-job-name').value='';$('#panel-job-command').value='';loadPanelJobs();}catch(e){toast(e.message,true)}});
async function loadPanelJobs(){try{const d=await api('/api/jobs');const rows=(d.items||[]).map(j=>'<tr><td>'+esc(j.name)+'</td><td class=wrap>'+esc(j.command)+'</td><td>'+(j.schedule_type==='cron'?esc(j.schedule_value):j.schedule_type+' '+j.schedule_value)+(j.timezone?'<br><small>'+esc(j.timezone)+'</small>':'')+'</td><td>'+(j.enabled?'启用':'停用')+'</td><td>'+j.timeout_seconds+'s / '+j.retries+'次<br><small>'+esc(j.missed_policy||'run_once')+' / '+esc(j.max_catchup||3)+'</small></td><td class=row-actions><button class=link data-job-run="'+j.id+'">执行</button><button class="link danger" data-job-del="'+j.id+'">删除</button></td></tr>').join('');$('#panel-job-table-body').innerHTML=rows||'<tr><td colspan=6 class=hint>暂无面板托管任务</td></tr>';}catch(e){toast(e.message,true)}}
async function loadSchedulerHealth(){try{const d=await api('/api/scheduler/health');$('#scheduler-health-out').textContent=JSON.stringify(d,null,2);}catch(e){$('#scheduler-health-out').textContent='加载失败：'+e.message;}}
$('#scheduler-health-refresh').addEventListener('click',loadSchedulerHealth);
async function loadJobRuns(){try{const d=await api('/api/jobs/runs?limit=100');$('#job-run-rows').innerHTML=(d.items||[]).map(r=>'<tr><td>'+time(r.started_at)+'</td><td>'+esc(r.job_name||r.job_id||'-')+'</td><td>'+r.attempt+'</td><td><span class="badge '+esc(r.status)+'">'+esc(r.status)+'</span></td><td>'+esc(r.code==null?'-':r.code)+'</td><td>'+(r.duration_ms||0)+'ms</td><td><a class=link href="/api/jobs/download?id='+encodeURIComponent(r.id)+'">输出</a></td></tr>').join('')||'<tr><td colspan=7 class=hint>暂无执行历史</td></tr>';}catch(e){toast(e.message,true)}}
async function loadAlerts(){try{const d=await api('/api/jobs/alerts');$('#alert-rows').innerHTML=(d.items||[]).map(a=>'<tr><td>'+time(a.created_at)+'</td><td>'+esc(a.source)+'</td><td>'+esc(a.level)+'</td><td>'+esc(a.status)+'</td><td class=wrap>'+esc(a.message)+'</td></tr>').join('')||'<tr><td colspan=5 class=hint>暂无告警</td></tr>';}catch(e){toast(e.message,true)}}
$('#panel-job-table-body').addEventListener('click',async e=>{const id=e.target.dataset.jobRun||e.target.dataset.jobDel;if(!id)return;try{if(e.target.dataset.jobRun){const r=await api('/api/jobs/run',{method:'POST',body:{id:Number(id)}});toast('执行完成：'+r.status);setTimeout(loadJobRuns,300);}else{if(!confirm('确认删除该任务？'))return;await api('/api/jobs/delete',{method:'POST',body:{id:Number(id)}});loadPanelJobs();}}catch(err){toast(err.message,true)}});
async function loadBackups(){try{const d=await api('/api/backups');$('#backup-rows').innerHTML=(d.items||[]).map(b=>'<tr><td>'+esc(b.filename)+'</td><td>'+esc(b.kind)+'</td><td>'+bytes(b.actual_size||b.size)+'</td><td>'+time(b.created_at)+'</td><td>'+esc(b.verify_status||'未校验')+'</td><td class=wrap>'+esc(b.note||'')+'</td><td class=row-actions>'+(b.exists?'<a class=link href="/api/backups/download?filename='+encodeURIComponent(b.filename)+'">下载</a><button class=link data-backup-verify="'+esc(b.filename)+'">校验</button>':'')+'<button class="link danger" data-backup-del="'+esc(b.filename)+'">删除</button></td></tr>').join('')||'<tr><td colspan=7 class=hint>暂无备份</td></tr>';}catch(e){toast(e.message,true)}}
$('#backup-files').addEventListener('click',async()=>{const paths=$('#backup-paths').value.split('\n').map(x=>x.trim()).filter(Boolean);if(!paths.length)return toast('请输入备份路径',true);try{await api('/api/backups/create-files',{method:'POST',body:{paths,note:$('#backup-note').value,encrypt:$('#backup-encrypt').checked}});toast('备份已创建');loadBackups();}catch(e){toast(e.message,true)}});
$('#backup-db').addEventListener('click',async()=>{try{await api('/api/backups/create-database',{method:'POST',body:{}});toast('数据库备份完成');loadBackups();}catch(e){toast(e.message,true)}});
$('#backup-rows').addEventListener('click',async e=>{const f=e.target.dataset.backupDel,v=e.target.dataset.backupVerify;try{if(v){const r=await api('/api/backup/verify?filename='+encodeURIComponent(v));toast(r.status==='ok'?'校验通过：'+r.message:'校验失败：'+r.message,r.status!=='ok');loadBackups();}if(f){if(!confirm('确认删除备份 '+f+' ？'))return;await api('/api/backups/delete',{method:'POST',body:{filename:f}});loadBackups();}}catch(err){toast(err.message,true)}});
$('#job-backup-type').addEventListener('change',()=>{const cron=$('#job-backup-type').value==='cron';$('#job-backup-cron-wrap').classList.toggle('hidden',!cron);$('#job-backup-interval-wrap').classList.toggle('hidden',cron);});
$('#backup-job-save').addEventListener('click',async()=>{try{const paths=$('#job-backup-paths').value.split('\n').map(x=>x.trim()).filter(Boolean);const type=$('#job-backup-type').value;await api('/api/backup/jobs/save',{method:'POST',body:{name:$('#job-backup-name').value.trim(),kind:$('#job-backup-kind').value,paths,schedule_type:type,schedule_value:type==='cron'?$('#job-backup-cron').value.trim():Number($('#job-backup-interval').value),timezone:$('#job-backup-tz').value.trim(),retention:Number($('#job-backup-keep').value),retention_days:Number($('#job-backup-days').value||0),retention_weekly:Number($('#job-backup-weekly').value||0),retention_monthly:Number($('#job-backup-monthly').value||0),missed_policy:$('#job-backup-missed').value,max_catchup:Number($('#job-backup-catchup').value||3),encrypted:$('#job-backup-encrypted').checked,offsite_target_id:$('#job-backup-offsite').value?Number($('#job-backup-offsite').value):null,enabled:$('#job-backup-enabled').checked}});toast('备份任务已保存');loadBackupJobs();}catch(e){toast(e.message,true)}});
$('#backup-inspect').addEventListener('click',async()=>{try{const r=await api('/api/backup/inspect',{method:'POST',body:{}});$('#backup-inspect-result').textContent='巡检完成：总计 '+r.total+'，正常 '+r.ok+'，损坏 '+r.invalid+'，缺失 '+r.missing;loadBackups();}catch(e){toast(e.message,true)}});
$('#backup-drill').addEventListener('click',async()=>{const filename=$('#restore-preview-file').value.trim();if(!filename)return toast('请先在恢复预览框填写备份文件名',true);try{const r=await api('/api/backup/drill',{method:'POST',body:{filename}});$('#backup-inspect-result').textContent='只读演练通过：'+JSON.stringify(r.drill);}catch(e){$('#backup-inspect-result').textContent='演练失败：'+e.message;toast(e.message,true)}});
async function loadBackupKeyStatus(){try{const info=await api('/api/security/info');$('#backup-key-status').textContent=JSON.stringify(info.backup_key_rotation||{configured:false},null,2);}catch(e){$('#backup-key-status').textContent='加载失败：'+e.message;}}
$('#backup-rotate').addEventListener('click',async()=>{const filename=$('#backup-rotate-file').value.trim();if(!filename)return toast('请输入 .enc 文件名',true);if(!confirm('将使用当前密钥重加密该备份，原文件会被替换。确认已备份并继续？'))return;try{const r=await api('/api/backup/rotate-key',{method:'POST',body:{filename}});toast('重加密完成：'+r.key_id);loadBackups();loadBackupKeyStatus();}catch(e){toast(e.message,true)}});
$('#restore-preview').addEventListener('click',async()=>{try{const r=await api('/api/backup/restore-preview',{method:'POST',body:{filename:$('#restore-preview-file').value.trim(),destination:$('#restore-preview-dir').value.trim(),limit:500}});$('#restore-preview-out').textContent='新增 '+r.added+'，变更 '+r.changed+'，未变 '+r.unchanged+'\n'+(r.items||[]).map(x=>x.status+': '+x.path).join('\n');}catch(e){$('#restore-preview-out').textContent=e.message;toast(e.message,true)}});
async function loadRestoreReports(){try{const d=await api('/api/backup/reports');$('#restore-report-rows').innerHTML=(d.items||[]).map(r=>'<tr><td>'+time(r.created_at)+'</td><td>'+esc(r.kind)+'</td><td>'+esc(r.filename||'')+'</td><td><span class="badge '+esc(r.status)+'">'+esc(r.status)+'</span></td><td>'+(r.entries||0)+' / '+bytes(r.bytes||0)+'</td><td class=wrap>'+esc(r.snapshot||'')+' '+esc(r.message||'')+'</td></tr>').join('')||'<tr><td colspan=6 class=hint>暂无恢复报告</td></tr>';}catch(e){toast(e.message,true)}}
async function loadBackupJobs(){try{const d=await api('/api/backup/jobs');const rows=(d.items||[]).map(j=>'<tr><td>'+esc(j.name)+'</td><td>'+esc(j.kind)+'</td><td>'+(j.schedule_type==='cron'?esc(j.schedule_value):j.schedule_value+'s')+(j.timezone?'<br><small>'+esc(j.timezone)+'</small>':'')+'</td><td>'+j.retention+' 份'+(j.retention_days?' / '+j.retention_days+'天':'')+(j.retention_weekly?' / 周'+j.retention_weekly:'')+(j.retention_monthly?' / 月'+j.retention_monthly:'')+'<br><small>'+esc(j.missed_policy||'run_once')+' / '+esc(j.max_catchup||3)+'</small></td><td>'+(j.enabled?'启用':'停用')+'</td><td class=row-actions><button class=link data-backup-job-run="'+j.id+'">执行</button><button class=link data-backup-job-toggle="'+j.id+'" data-enabled="'+(j.enabled?0:1)+'">'+(j.enabled?'停用':'启用')+'</button><button class="link danger" data-backup-job-del="'+j.id+'">删除</button></td></tr>').join('');$('#backup-job-rows').innerHTML=rows||'<tr><td colspan=6 class=hint>暂无定时任务</td></tr>';}catch(e){toast(e.message,true)}}
async function loadBackupRuns(){try{const d=await api('/api/backup/runs');$('#backup-run-rows').innerHTML=(d.items||[]).map(r=>'<tr><td>'+time(r.started_at)+'</td><td>'+esc(r.job_name||r.job_id||'手动')+'</td><td><span class="badge '+esc(r.status)+'">'+esc(r.status)+'</span></td><td class=wrap>'+esc(r.filename||'')+'</td><td>'+(r.duration_ms||0)+'ms</td><td class=wrap>'+esc(r.message||'')+'</td></tr>').join('')||'<tr><td colspan=6 class=hint>暂无执行记录</td></tr>';}catch(e){toast(e.message,true)}}
$('#backup-job-rows').addEventListener('click',async e=>{const t=e.target;try{if(t.dataset.backupJobRun){await api('/api/backup/jobs/run',{method:'POST',body:{id:Number(t.dataset.backupJobRun)}});toast('任务已触发');setTimeout(()=>{loadBackupRuns();loadBackups();},1200);}else if(t.dataset.backupJobToggle){await api('/api/backup/jobs/toggle',{method:'POST',body:{id:Number(t.dataset.backupJobToggle),enabled:t.dataset.enabled==='1'}});loadBackupJobs();}else if(t.dataset.backupJobDel){if(!confirm('确认删除该定时任务？'))return;await api('/api/backup/jobs/delete',{method:'POST',body:{id:Number(t.dataset.backupJobDel)}});loadBackupJobs();}}catch(err){toast(err.message,true)}});
$('#restore-files').addEventListener('click',async()=>{const filename=$('#restore-filename').value.trim(),destination=$('#restore-destination').value.trim();if(!filename||!destination)return toast('请填写备份文件名和恢复目录',true);if(!confirm('将把文件备份恢复到 '+destination+'，目标目录非空时会先快照。确认？'))return;try{const r=await api('/api/backup/restore-files',{method:'POST',body:{filename,destination}});toast('恢复完成：'+r.entries+' 个条目');loadBackups();}catch(e){toast(e.message,true)}});
$('#restore-database').addEventListener('click',async()=>{const filename=$('#restore-filename').value.trim();if(!filename)return toast('请填写数据库备份文件名',true);try{const r=await api('/api/backup/restore-database',{method:'POST',body:{filename,create_current_backup:true}});$('#db-restore-result').textContent=r.instructions+'\n\n暂存文件：'+r.staging_path+'\n当前库备份：'+r.current_backup;alert(r.instructions+'\n\n暂存文件：'+r.staging_path+'\n当前库备份：'+r.current_backup);loadRestoreReports();}catch(e){toast(e.message,true)}});
async function loadAudit(){try{const d=await api('/api/audit');$('#audit-rows').innerHTML=(d.items||[]).map(a=>'<tr><td>'+time(a.created_at)+'</td><td>'+esc(a.username||a.user_id||'-')+'</td><td>'+esc(a.action)+'</td><td class=wrap>'+esc(a.target||'')+'</td><td>'+esc(a.status)+'</td><td class=wrap>'+esc(a.detail||'')+'</td><td>'+esc(a.ip||'')+'</td></tr>').join('')||'<tr><td colspan=7 class=hint>暂无日志</td></tr>';}catch(e){toast(e.message,true)}}
$('#audit-refresh').addEventListener('click',loadAudit);
async function loadSettings(){try{const d=await api('/api/me');$('#settings-box').innerHTML='<div>当前用户：<b>'+esc(d.username)+'</b>（'+esc(d.role||'admin')+'）</div><div class=hint>面板版本：v1.4.0（HTTPS 证书、IP 白名单、审批流、变更事务回滚、邮件/IM 通知、加密异地备份、在线自动恢复）；SQLite 数据库、文件根目录、备份目录和 Nginx 目录由环境变量配置，详见 docs/DEPLOY.md。</div>';}catch(e){toast(e.message,true)}}
async function initApp(){try{const me=await api('/api/me');csrf=(await api('/api/csrf')).csrf;currentRole=me.role||'admin';currentUserId=me.id||null;$('#current-user').textContent=me.username;$$('.admin-only').forEach(b=>b.classList.toggle('hidden',currentRole!=='admin'));navigate('overview');}catch(e){showLogin();}}
if(csrf)initApp();else api('/api/me').then(()=>initApp()).catch(()=>showLogin());

async function loadServiceStatus(){
  const name=$('#svc-name').value.trim()||'nginx';
  try{const d=await api('/api/system/services?name='+encodeURIComponent(name));
    $('#svc-status-out').textContent=JSON.stringify(d,null,2);
  }catch(e){$('#svc-status-out').textContent=e.message;}
}
async function loadProcesses(){
  try{const d=await api('/api/system/processes?limit=50');
    $('#process-rows').innerHTML=(d.items||[]).map(p=>'<tr><td>'+esc(p.PID)+'</td><td>'+esc(p.PPID)+'</td><td>'+esc(p.USER)+'</td><td>'+esc(p['%CPU'])+'</td><td>'+esc(p['%MEM'])+'</td><td>'+esc(p.RSS)+'</td><td class=wrap>'+esc(p.ARGS||p.COMM)+'</td></tr>').join('')||'<tr><td colspan=7 class=hint>暂无进程数据</td></tr>';
  }catch(e){toast(e.message,true);}
}
$('#svc-status').addEventListener('click',loadServiceStatus);
$('#svc-logs').addEventListener('click',async()=>{try{const name=$('#svc-name').value.trim()||'nginx';const d=await api('/api/system/service/logs?name='+encodeURIComponent(name)+'&lines=200');$('#svc-logs-out').textContent=d.logs||d.message||'';}catch(e){toast(e.message,true)}});
document.querySelectorAll('[data-svc-action]').forEach(btn=>btn.addEventListener('click',async()=>{
  const action=btn.dataset.svcAction,name=$('#svc-name').value.trim();
  if(!name)return toast('请输入服务名',true);
  if(!confirm('确认对 '+name+' 执行 '+action+'？该操作会影响真实服务。'))return;
  try{await api('/api/system/service/action',{method:'POST',body:{name,action,confirm:true}});toast(action+' 已执行');loadServiceStatus();}catch(e){toast(e.message,true)}
}));
async function loadDatabaseStatus(){
  try{const d=await api('/api/databases/status');
    $('#db-status').innerHTML=Object.entries(d).filter(([k])=>k!=='note').map(([k,v])=>'<div class="db-status-item"><b>'+esc(k)+'</b><pre>'+esc(JSON.stringify(v,null,2))+'</pre></div>').join('')+'<p class=hint>'+esc(d.note||'')+'</p>';
  }catch(e){toast(e.message,true)}
}
$('#db-backup').addEventListener('click',async()=>{
  const body={kind:$('#db-kind').value,database:$('#db-name').value.trim(),host:$('#db-host').value.trim(),port:Number($('#db-port').value||0),user:$('#db-user').value.trim(),password:$('#db-password').value};
  if(!body.database)return toast('请填写数据库名或 Redis db 编号',true);
  try{const r=await api('/api/databases/backup',{method:'POST',body});toast('数据库备份完成：'+r.filename);$('#db-password').value='';loadBackups();}catch(e){toast(e.message,true)}
});

async function loadSecurity(){
  try{
    const [info,status]=await Promise.all([api('/api/security/info'),api('/api/security/2fa/status')]);
    $('#security-info').textContent=JSON.stringify(info,null,2);
    $('#totp-setup-out').textContent='当前状态：'+JSON.stringify(status);loadIpAllowlist();
  }catch(e){$('#security-info').textContent='加载失败：'+e.message;}
}
$('#security-refresh').addEventListener('click',loadSecurity);
$('#notify-test').addEventListener('click',async()=>{try{const r=await api('/api/notifications/test',{method:'POST',body:{}});const detail=(r.results||[]).map(x=>x.channel+':'+x.status).join(', ');toast('通知分发：'+r.status+(detail?'（'+detail+'）':''));}catch(e){toast(e.message,true)}});
$('#totp-status').addEventListener('click',loadSecurity);
$('#totp-setup').addEventListener('click',async()=>{try{const r=await api('/api/security/2fa/setup',{method:'POST',body:{}});$('#totp-setup-out').classList.remove('hidden');$('#totp-setup-out').textContent='密钥：'+r.secret+'\n验证器链接：'+r.otpauth_url+'\n'+r.note;}catch(e){toast(e.message,true)}});
$('#totp-enable').addEventListener('click',async()=>{try{await api('/api/security/2fa/enable',{method:'POST',body:{code:$('#totp-code').value.trim()}});toast('2FA 已启用');$('#totp-code').value='';loadSecurity();}catch(e){toast(e.message,true)}});
$('#totp-disable').addEventListener('click',async()=>{if(!confirm('确认关闭当前账号的两步验证？'))return;try{await api('/api/security/2fa/disable',{method:'POST',body:{code:$('#totp-code').value.trim()}});toast('2FA 已关闭');$('#totp-code').value='';loadSecurity();}catch(e){toast(e.message,true)}});
$('#kill-process').addEventListener('click',async()=>{
  const pid=Number($('#kill-pid').value),signal=$('#kill-signal').value;
  if(!pid)return toast('请输入 PID',true);
  if(!confirm('确认向进程 '+pid+' 发送 '+signal+'？该操作可能中断服务或造成数据丢失。'))return;
  try{await api('/api/system/process/kill',{method:'POST',body:{pid,signal,confirm:true}});toast('信号已发送');loadProcesses();}catch(e){toast(e.message,true)}
});
$('#db-test').addEventListener('click',async()=>{
  const body={kind:$('#db-kind').value,host:$('#db-host').value.trim(),port:Number($('#db-port').value||0),user:$('#db-user').value.trim(),password:$('#db-password').value,database:$('#db-name').value.trim()};
  try{const r=await api('/api/databases/test',{method:'POST',body});toast((r.ok?'连接成功：':'连接未成功：')+(r.message||''),!r.ok);}catch(e){toast(e.message,true)}
});
$('#db-restore-plan').addEventListener('click',async()=>{
  try{const r=await api('/api/databases/restore-plan',{method:'POST',body:{kind:$('#db-kind').value,filename:$('#db-restore-file').value.trim(),database:$('#db-name').value.trim(),host:$('#db-host').value.trim(),port:Number($('#db-port').value||0),user:$('#db-user').value.trim()}});
    $('#db-restore-out').textContent='恢复计划（不会在线执行）\n恢复命令：\n'+r.command_preview+'\n\n恢复前备份：\n'+(r.prebackup_command||'')+'\n\n恢复后校验：\n'+(r.verify_command||'')+'\n\n失败回滚：\n'+(r.rollback_command||'')+'\n\n步骤：\n'+(r.steps||[]).map((x,i)=> (i+1)+'. '+x).join('\n')+'\n\n'+r.warning;
  }catch(e){$('#db-restore-out').textContent=e.message;toast(e.message,true)}
});

const ROLE_LABELS={viewer:'viewer · 只读',operator:'operator · 运维',user:'user · 虚拟主机用户',admin:'admin · 管理员'};
async function loadUsers(){
  try{
    const d=await api('/api/users');
    const items=d.items||[];
    $('#user-rows').innerHTML=items.map(u=>{
      const self=Number(u.id)===Number(currentUserId);
      const options=['viewer','operator','user','admin'].map(role=>'<option value="'+role+'"'+(u.role===role?' selected':'')+'>'+esc(ROLE_LABELS[role]||role)+'</option>').join('');
      const status=u.enabled?'<span class="badge on">启用</span>':'<span class="badge off">停用</span>';
      return '<tr>'+
        '<td>'+esc(u.id)+'</td>'+
        '<td>'+esc(u.username)+(self?' <small class="hint">(当前账号)</small>':'')+'</td>'+
        '<td><select data-user-role="'+esc(u.id)+'" data-current-role="'+esc(u.role)+'"'+(self?' disabled':'')+'>'+options+'</select></td>'+
        '<td>'+status+'</td>'+
        '<td>'+time(u.last_login_at)+'</td>'+
        '<td><div class="row-actions">'+
          '<button class="link" data-user-password="'+esc(u.id)+'" data-username="'+esc(u.username)+'">重置密码</button>'+
          '<button class="link" data-user-toggle="'+esc(u.id)+'" data-enabled="'+(u.enabled?0:1)+'" data-username="'+esc(u.username)+'">'+(u.enabled?'停用':'启用')+'</button>'+
          '<button class="link danger" data-user-delete="'+esc(u.id)+'" data-username="'+esc(u.username)+'"'+(self?' disabled':'')+'>删除</button>'+
        '</div></td>'+
      '</tr>';
    }).join('')||'<tr><td colspan=6 class=hint>暂无用户</td></tr>';
  }catch(e){toast(e.message,true);}
}
$('#user-refresh').addEventListener('click',loadUsers);
$('#user-create-form').addEventListener('submit',async e=>{
  e.preventDefault();
  const payload={
    username:$('#user-username').value.trim(),
    password:$('#user-password').value,
    role:$('#user-role').value,
  };
  try{
    await api('/api/users/create',{method:'POST',body:payload});
    toast('用户已创建');
    e.target.reset();
    loadUsers();
  }catch(err){toast(err.message,true);}
});
$('#user-rows').addEventListener('click',async e=>{
  const passwordId=e.target.dataset.userPassword;
  const toggleId=e.target.dataset.userToggle;
  const deleteId=e.target.dataset.userDelete;
  try{
    if(passwordId){
      const username=e.target.dataset.username||'';
      const password=prompt('为用户 “'+username+'” 设置新密码（至少 8 位）：');
      if(password===null)return;
      if(password.length<8){toast('密码至少 8 位',true);return;}
      await api('/api/users/password',{method:'POST',body:{id:Number(passwordId),password}});
      toast('密码已重置，该用户其他会话已失效');
    }else if(toggleId){
      const enable=e.target.dataset.enabled==='1';
      const username=e.target.dataset.username||'';
      if(!confirm((enable?'确认启用用户 “':'确认停用用户 “')+username+'”？'))return;
      await api('/api/users/enabled',{method:'POST',body:{id:Number(toggleId),enabled:enable}});
      toast(enable?'用户已启用':'用户已停用');
      loadUsers();
    }else if(deleteId){
      const username=e.target.dataset.username||'';
      if(!confirm('确认删除用户 “'+username+'”？其会话将被删除，历史审计/命令记录会保留但不再关联该登录账号。'))return;
      await api('/api/users/delete',{method:'POST',body:{id:Number(deleteId)}});
      toast('用户已删除');
      loadUsers();
    }
  }catch(err){toast(err.message,true);loadUsers();}
});
$('#user-rows').addEventListener('change',async e=>{
  const id=e.target.dataset.userRole;
  if(!id)return;
  const role=e.target.value;
  if(!confirm('确认将该用户角色调整为 '+ROLE_LABELS[role]+'？')){loadUsers();return;}
  try{
    await api('/api/users/role',{method:'POST',body:{id:Number(id),role}});
    toast('角色已更新');
    loadUsers();
  }catch(err){toast(err.message,true);loadUsers();}
});
// ===== v1.0: 证书 / HTTPS =====
async function loadCerts(){try{const d=await api('/api/certs');$('#cert-rows').innerHTML=(d.items||[]).map(c=>'<tr><td>'+esc(c.name)+'</td><td>'+esc(c.subject||'-')+'</td><td class=wrap>'+esc((c.domains||[]).join(', ')||'-')+'</td><td>'+time(c.not_after)+'</td><td>'+esc(c.days_left)+'</td><td><span class="badge '+(c.status==='ok'?'on':(c.status==='expiring'?'timeout':'failed'))+'">'+esc(c.status)+'</span></td><td><button class="link danger" data-cert-del="'+esc(c.name)+'">删除</button></td></tr>').join('')||'<tr><td colspan=7 class=hint>暂无证书</td></tr>';loadCertOptions();}catch(e){toast(e.message,true)}}
$('#cert-refresh').addEventListener('click',loadCerts);
$('#cert-generate').addEventListener('click',async()=>{try{const r=await api('/api/certs/generate',{method:'POST',body:{name:$('#cert-name').value.trim(),domains:$('#cert-domains').value.trim(),days:Number($('#cert-days').value||365)}});toast('已生成自签证书：'+r.name+'（'+r.days_left+' 天）');$('#cert-name').value='';$('#cert-domains').value='';loadCerts();}catch(e){toast(e.message,true)}});
$('#cert-import').addEventListener('click',async()=>{try{const r=await api('/api/certs/import',{method:'POST',body:{name:$('#cert-import-name').value.trim(),cert:$('#cert-import-cert').value,key:$('#cert-import-key').value}});toast('已导入证书：'+r.name);$('#cert-import-cert').value='';$('#cert-import-key').value='';loadCerts();}catch(e){toast(e.message,true)}});
$('#cert-rows').addEventListener('click',async e=>{const name=e.target.dataset.certDel;if(!name)return;if(!confirm('确认删除证书 '+name+' ？引用它的站点配置需要另行修改。'))return;try{await api('/api/certs/delete',{method:'POST',body:{name}});toast('证书已删除');loadCerts();}catch(err){toast(err.message,true)}});

// ===== v1.0: IP 白名单 =====
let ipAllowlist=null;
async function loadIpAllowlist(){try{const d=await api('/api/security/ip-allowlist');ipAllowlist=d;$('#ip-allowlist-entries').value=(d.entries||[]).join('\n');$('#ip-allowlist-enabled').checked=!!d.enabled;$('#ip-allowlist-status').textContent='当前 IP：'+d.current_ip+'（'+(d.allowed?'允许':'被拒绝')+'）\n启用：'+(d.enabled?'是':'否')+'\n面板名单：'+((d.entries||[]).join(', ')||'（空）')+'\n环境引导名单：'+((d.env_entries||[]).join(', ')||'（空）');}catch(e){$('#ip-allowlist-status').textContent='加载失败：'+e.message;}}
$('#ip-allowlist-fill').addEventListener('click',()=>{if(!ipAllowlist)return;const ip=ipAllowlist.current_ip;const lines=$('#ip-allowlist-entries').value.split('\n').map(x=>x.trim()).filter(Boolean);if(!lines.includes(ip)){lines.push(ip);$('#ip-allowlist-entries').value=lines.join('\n');}});
$('#ip-allowlist-form').addEventListener('submit',async e=>{e.preventDefault();const entries=$('#ip-allowlist-entries').value.split(/[\n,]+/).map(x=>x.trim()).filter(Boolean);try{await api('/api/security/ip-allowlist/save',{method:'POST',body:{enabled:$('#ip-allowlist-enabled').checked,entries}});toast('白名单已保存');loadIpAllowlist();loadSecurity();}catch(err){toast(err.message,true)}});

// ===== v1.0: 审批流 =====
async function loadApprovals(){try{const status=$('#approval-status-filter').value;const [pol,list]=await Promise.all([api('/api/approvals/policy'),api('/api/approvals?limit=100'+(status?'&status='+encodeURIComponent(status):''))]);const active=new Set(pol.actions||[]);$('#approval-policy-box').innerHTML=Object.entries(pol.available||{}).map(([k,v])=>'<label><input type="checkbox" data-approval-action="'+esc(k)+'"'+(active.has(k)?' checked':'')+'> '+esc(k)+' · '+esc(v)+'</label>').join('');$('#approval-rows').innerHTML=(list.items||[]).map(a=>'<tr><td>'+esc(a.id)+'</td><td>'+time(a.created_at)+'</td><td>'+esc(a.action)+'</td><td class=wrap>'+esc(a.target||'')+'</td><td>'+esc(a.requested_by_name||a.requested_by||'-')+'</td><td class=wrap>'+esc(a.reason||'')+'</td><td><span class="badge '+esc(a.status)+'">'+esc(a.status)+'</span></td><td>'+esc(a.decided_by_name||'-')+'</td><td class=wrap>'+esc(a.message||'')+'</td><td class=row-actions>'+(a.status==='pending'?'<button class="link" data-approval-approve="'+esc(a.id)+'">批准</button><button class="link danger" data-approval-reject="'+esc(a.id)+'">驳回</button>':'')+'</td></tr>').join('')||'<tr><td colspan=10 class=hint>暂无审批单</td></tr>';}catch(e){toast(e.message,true)}}
$('#approval-refresh').addEventListener('click',loadApprovals);
$('#approval-policy-refresh').addEventListener('click',loadApprovals);
$('#approval-status-filter').addEventListener('change',loadApprovals);
$('#approval-policy-save').addEventListener('click',async()=>{try{const actions=$$('#approval-policy-box input[data-approval-action]').filter(x=>x.checked).map(x=>x.dataset.approvalAction);const r=await api('/api/approvals/policy',{method:'POST',body:{actions}});toast('审批策略已保存：'+(r.actions.length?r.actions.join(', '):'已关闭'));loadApprovals();}catch(e){toast(e.message,true)}});
$('#approval-rows').addEventListener('click',async e=>{const ap=e.target.dataset.approvalApprove,rj=e.target.dataset.approvalReject;try{if(ap){if(!confirm('确认批准审批单 #'+ap+' 并立即执行？'))return;const r=await api('/api/approvals/approve',{method:'POST',body:{id:Number(ap),note:''}});toast('审批已通过并执行：'+r.status);loadApprovals();}else if(rj){const note=prompt('驳回原因（可选）：','');if(note===null)return;await api('/api/approvals/reject',{method:'POST',body:{id:Number(rj),note}});toast('已驳回');loadApprovals();}}catch(err){toast(err.message,true);loadApprovals();}});

// ===== v1.0: 变更事务 =====
async function loadTransactions(){try{const d=await api('/api/transactions?limit=100');$('#tx-rows').innerHTML=(d.items||[]).map(t=>'<tr><td>'+esc(t.id)+'</td><td>'+time(t.created_at)+'</td><td>'+esc(t.username||'-')+'</td><td>'+esc(t.action)+'</td><td class=wrap>'+esc(t.target||'')+'</td><td><span class="badge '+esc(t.status)+'">'+esc(t.status)+'</span></td><td>'+esc((t.undo||[]).length)+'</td><td class=wrap>'+esc(t.message||'')+'</td><td class=row-actions>'+(t.status==='committed'&&(t.undo||[]).length?'<button class="link danger" data-tx-rollback="'+esc(t.id)+'">回滚</button>':'')+'</td></tr>').join('')||'<tr><td colspan=9 class=hint>暂无变更事务</td></tr>';}catch(e){toast(e.message,true)}}
$('#tx-refresh').addEventListener('click',loadTransactions);
$('#tx-rows').addEventListener('click',async e=>{const id=e.target.dataset.txRollback;if(!id)return;if(!confirm('确认回滚事务 #'+id+' ？将按记录的撤销步骤逆序执行。'))return;try{const r=await api('/api/transactions/rollback',{method:'POST',body:{id:Number(id)}});toast(r.rolled_back?'事务已回滚':'部分撤销步骤失败，请查看事务信息',!r.rolled_back);loadTransactions();}catch(err){toast(err.message,true)}});

// ===== v1.0: 异地备份 =====
async function loadOffsite(){try{const [t,u]=await Promise.all([api('/api/offsite/targets'),api('/api/offsite/uploads?limit=50')]);const targets=t.items||[];$('#offsite-target-rows').innerHTML=targets.map(x=>'<tr><td>'+esc(x.name)+'</td><td>'+esc(x.type)+'</td><td class=wrap>'+esc(JSON.stringify(x.config))+'</td><td>'+(x.enabled?'启用':'停用')+'</td><td class=row-actions><button class=link data-offsite-test="'+esc(x.id)+'">测试</button><button class="link danger" data-offsite-del="'+esc(x.id)+'">删除</button></td></tr>').join('')||'<tr><td colspan=5 class=hint>暂无异地目标</td></tr>';const opts='<option value="">选择目标...</option>'+targets.map(x=>'<option value="'+esc(x.id)+'">'+esc(x.name)+' ('+esc(x.type)+')</option>').join('');const sel=$('#offsite-upload-target');if(sel){const cur=sel.value;sel.innerHTML=opts;sel.value=cur;}const jobSel=$('#job-backup-offsite');if(jobSel){const cur=jobSel.value;jobSel.innerHTML='<option value="">不上传</option>'+targets.map(x=>'<option value="'+esc(x.id)+'">'+esc(x.name)+'</option>').join('');jobSel.value=cur;}$('#offsite-upload-rows').innerHTML=(u.items||[]).map(x=>'<tr><td>'+time(x.created_at)+'</td><td>'+esc(x.target_name||'')+'</td><td class=wrap>'+esc(x.filename||'')+'</td><td><span class="badge '+(x.status==='success'?'success':'failed')+'">'+esc(x.status)+'</span></td><td>'+bytes(x.size)+'</td><td class=wrap>'+esc(x.remote_path||x.message||'')+'</td></tr>').join('')||'<tr><td colspan=6 class=hint>暂无上传记录</td></tr>';}catch(e){toast(e.message,true)}}
$('#offsite-refresh').addEventListener('click',loadOffsite);
$('#offsite-type').addEventListener('change',()=>{const s3=$('#offsite-type').value==='s3';$('#offsite-s3-fields').classList.toggle('hidden',!s3);$('#offsite-dir-fields').classList.toggle('hidden',s3);});
$('#offsite-save').addEventListener('click',async()=>{try{const type=$('#offsite-type').value;const config=type==='dir'?{path:$('#offsite-dir-path').value.trim()}:{endpoint:$('#offsite-s3-endpoint').value.trim(),bucket:$('#offsite-s3-bucket').value.trim(),region:$('#offsite-s3-region').value.trim()||'us-east-1',prefix:$('#offsite-s3-prefix').value.trim()};await api('/api/offsite/targets/save',{method:'POST',body:{name:$('#offsite-name').value.trim(),type,config,enabled:$('#offsite-enabled').checked}});toast('异地目标已保存');$('#offsite-name').value='';loadOffsite();}catch(e){toast(e.message,true)}});
$('#offsite-target-rows').addEventListener('click',async e=>{const test=e.target.dataset.offsiteTest,del=e.target.dataset.offsiteDel;try{if(test){const r=await api('/api/offsite/targets/test',{method:'POST',body:{id:Number(test)}});toast('测试通过：'+r.message);}else if(del){if(!confirm('确认删除该异地目标？已上传的文件不会被删除。'))return;await api('/api/offsite/targets/delete',{method:'POST',body:{id:Number(del)}});toast('目标已删除');loadOffsite();}}catch(err){toast(err.message,true)}});
$('#offsite-upload-btn').addEventListener('click',async()=>{const filename=$('#offsite-upload-file').value.trim();const target=$('#offsite-upload-target').value;if(!filename||!target)return toast('请填写备份文件名并选择异地目标',true);try{const r=await api('/api/offsite/upload',{method:'POST',body:{filename,target_id:Number(target),encrypt:$('#offsite-upload-encrypt').checked}});toast('已上传：'+r.filename);loadOffsite();}catch(e){toast(e.message,true)}});

// ===== v1.0: 在线自动恢复 =====
$('#restore-database-auto').addEventListener('click',async()=>{const filename=$('#restore-filename').value.trim();if(!filename)return toast('请填写 SQLite 备份文件名',true);if(!confirm('在线自动恢复会用备份覆盖当前面板数据库（恢复前自动备份，失败自动回滚）。确认继续？'))return;try{const r=await api('/api/backup/restore-database-auto',{method:'POST',body:{filename}});if(r.approval_required){toast('已提交审批单 #'+r.approval_id);return;}$('#db-restore-result').textContent='自动恢复完成：'+r.filename+'，恢复前快照：'+r.prebackup+'，表数量：'+r.tables;toast('SQLite 已在线自动恢复');loadRestoreReports();loadBackups();}catch(e){toast(e.message,true)}});
$('#db-restore-auto').addEventListener('click',async()=>{const filename=$('#db-restore-file').value.trim();if(!filename)return toast('请填写数据库备份文件名',true);if(!confirm('在线自动恢复会覆盖目标数据库（先自动备份，失败自动回滚）。确认继续？'))return;try{const r=await api('/api/databases/restore-auto',{method:'POST',body:{kind:$('#db-kind').value,filename,database:$('#db-name').value.trim(),host:$('#db-host').value.trim(),port:Number($('#db-port').value||0),user:$('#db-user').value.trim(),password:$('#db-password').value}});$('#db-restore-out').textContent='自动恢复完成：'+JSON.stringify(r,null,2);toast('数据库已自动恢复');$('#db-password').value='';}catch(e){$('#db-restore-out').textContent='自动恢复失败：'+e.message;toast(e.message,true)}});


// ===== v1.3: 虚拟主机 / Docker / 软件商店 / 节点 / 在线升级 / Web 终端 / ACME =====
async function loadVhosts(){try{const d=await api('/api/vhosts');const items=d.items||[];$('#vh-summary').textContent='每用户上限 '+d.max_per_user+' 个虚拟主机；当前显示 '+items.length+' 个'+(d.can_manage_all?'（管理员视图）':'');$('#vh-rows').innerHTML=items.map(v=>'<tr><td>'+v.id+'</td><td>'+esc(v.name)+'</td><td>'+esc(v.owner_name||'-')+'</td><td>'+esc(v.domain)+'</td><td>'+esc(v.php_version||'-')+'</td><td>'+esc(v.quota_mb)+' MB</td><td>'+bytes(v.disk_used)+'</td><td>'+esc(v.status)+'</td><td class="row-actions">'+(v.status==='active'?'<button class="link" data-vh-suspend="'+v.id+'">暂停</button>':'<button class="link" data-vh-resume="'+v.id+'">恢复</button>')+'<button class="link danger" data-vh-delete="'+v.id+'">删除</button></td></tr>').join('')||'<tr><td colspan="9" class="empty">暂无虚拟主机</td></tr>';}catch(e){toast(e.message,true);}}
$('#vh-refresh').addEventListener('click',loadVhosts);
$('#vh-create').addEventListener('click',async()=>{try{const body={name:$('#vh-name').value.trim(),domain:$('#vh-domain').value.trim(),php_version:$('#vh-php').value.trim(),quota_mb:Number($('#vh-quota').value||1024),note:''};const owner=$('#vh-owner').value.trim();if(owner)body.owner_username=owner;await api('/api/vhosts/create',{method:'POST',body});toast('虚拟主机已创建');loadVhosts();}catch(e){toast(e.message,true);}});
document.addEventListener('click',async e=>{const t=e.target.closest('[data-vh-suspend],[data-vh-resume],[data-vh-delete]');if(!t)return;try{if(t.dataset.vhSuspend)await api('/api/vhosts/suspend',{method:'POST',body:{id:Number(t.dataset.vhSuspend)}});else if(t.dataset.vhResume)await api('/api/vhosts/resume',{method:'POST',body:{id:Number(t.dataset.vhResume)}});else if(t.dataset.vhDelete){if(!confirm('确定删除该虚拟主机？'))return;await api('/api/vhosts/delete',{method:'POST',body:{id:Number(t.dataset.vhDelete),remove_files:false}});}loadVhosts();}catch(err){toast(err.message,true);}});

async function loadDocker(){try{const info=await api('/api/docker/info');$('#docker-info').textContent=info.available?('Docker '+info.version):(info.note||'docker 不可用');if(!info.available){$('#docker-containers').innerHTML='<tr><td colspan="6" class="empty">本机未安装 docker</td></tr>';$('#docker-images').innerHTML='';return;}const [c,i,comp]=await Promise.all([api('/api/docker/containers'),api('/api/docker/images'),api('/api/docker/compose')]);$('#docker-containers').innerHTML=(c.items||[]).map(x=>'<tr><td>'+esc(x.id)+'</td><td>'+esc(x.name)+'</td><td>'+esc(x.image)+'</td><td>'+esc(x.status||x.state)+'</td><td>'+esc(x.ports||'-')+'</td><td class="row-actions"><button class="link" data-dk-act="start" data-dk-id="'+esc(x.id)+'">启动</button><button class="link" data-dk-act="stop" data-dk-id="'+esc(x.id)+'">停止</button><button class="link" data-dk-act="restart" data-dk-id="'+esc(x.id)+'">重启</button><button class="link" data-dk-logs="'+esc(x.id)+'">日志</button><button class="link danger" data-dk-act="remove" data-dk-id="'+esc(x.id)+'">删除</button></td></tr>').join('')||'<tr><td colspan="6" class="empty">暂无容器</td></tr>';$('#docker-images').innerHTML=(i.items||[]).map(x=>'<tr><td>'+esc(x.repository)+'</td><td>'+esc(x.tag)+'</td><td>'+esc(x.id)+'</td><td>'+esc(x.size)+'</td><td><button class="link danger" data-dk-rmi="'+esc(x.repository)+':'+esc(x.tag)+'">删除</button></td></tr>').join('')||'<tr><td colspan="5" class="empty">暂无镜像</td></tr>';$('#docker-compose-select').innerHTML='<option value="">选择项目</option>'+(comp.items||[]).map(x=>'<option value="'+esc(x.name)+'">'+esc(x.name)+'</option>').join('');}catch(e){toast(e.message,true);}}
$('#docker-refresh').addEventListener('click',loadDocker);
$('#docker-pull').addEventListener('click',async()=>{const ref=$('#docker-pull-ref').value.trim();if(!ref)return;try{$('#docker-logs').textContent='拉取中...';const d=await api('/api/docker/image/pull',{method:'POST',body:{ref}});$('#docker-logs').textContent=d.output||'完成';loadDocker();}catch(e){toast(e.message,true);}});
$('#docker-prune').addEventListener('click',async()=>{try{const d=await api('/api/docker/prune',{method:'POST',body:{}});$('#docker-logs').textContent=d.output||'完成';}catch(e){toast(e.message,true);}});
document.addEventListener('click',async e=>{const b=e.target.closest('[data-dk-act],[data-dk-logs],[data-dk-rmi]');if(!b)return;try{if(b.dataset.dkLogs){const d=await api('/api/docker/containers/logs?id='+encodeURIComponent(b.dataset.dkLogs));$('#docker-logs').textContent=d.logs||'(空)';return;}if(b.dataset.dkRmi){await api('/api/docker/image/remove',{method:'POST',body:{ref:b.dataset.dkRmi}});loadDocker();return;}await api('/api/docker/container/action',{method:'POST',body:{id:b.dataset.dkId,action:b.dataset.dkAct}});loadDocker();}catch(err){toast(err.message,true);}});
$('#docker-compose-load').addEventListener('click',async()=>{const n=$('#docker-compose-select').value;if(!n)return;try{const d=await api('/api/docker/compose/config?name='+encodeURIComponent(n));$('#docker-compose-content').value=d.content||'';$('#docker-compose-name').value=n;}catch(e){toast(e.message,true);}});
$('#docker-compose-save').addEventListener('click',async()=>{try{await api('/api/docker/compose/save',{method:'POST',body:{name:$('#docker-compose-name').value.trim(),content:$('#docker-compose-content').value}});toast('已保存');loadDocker();}catch(e){toast(e.message,true);}});
$('#docker-compose-up').addEventListener('click',async()=>{try{const d=await api('/api/docker/compose/up',{method:'POST',body:{name:$('#docker-compose-name').value.trim()}});$('#docker-compose-out').textContent=d.output||'完成';}catch(e){toast(e.message,true);}});
$('#docker-compose-down').addEventListener('click',async()=>{try{const d=await api('/api/docker/compose/down',{method:'POST',body:{name:$('#docker-compose-name').value.trim()}});$('#docker-compose-out').textContent=d.output||'完成';}catch(e){toast(e.message,true);}});
$('#docker-compose-ps').addEventListener('click',async()=>{try{const d=await api('/api/docker/compose/ps?name='+encodeURIComponent($('#docker-compose-name').value.trim()));$('#docker-compose-out').textContent=JSON.stringify(d.items,null,2);}catch(e){toast(e.message,true);}});
$('#docker-compose-logs').addEventListener('click',async()=>{try{const d=await api('/api/docker/compose/logs?name='+encodeURIComponent($('#docker-compose-name').value.trim()));$('#docker-compose-out').textContent=d.logs||'(空)';}catch(e){toast(e.message,true);}});

async function loadStore(){try{const d=await api('/api/store/catalog');$('#store-apt').textContent=d.apt?'apt-get 可用':'apt-get 不可用（无法安装）';const installed={};(d.installed||[]).forEach(x=>installed[x.id]=x);$('#store-rows').innerHTML=(d.items||[]).map(x=>{const st=installed[x.id]||{};const ver=(st.installed_versions||[]).filter(Boolean).join(', ');const verSel=(x.versions&&x.versions.length)?'<select id="store-ver-'+esc(x.id)+'">'+x.versions.map(v=>'<option>'+esc(v)+'</option>').join('')+'</select>':'';return '<tr><td>'+esc(x.name)+'</td><td>'+esc(x.category)+'</td><td>'+esc(x.description||'')+'</td><td>'+(st.installed?('已安装 '+esc(ver||'是')):'未安装')+'</td><td class="row-actions">'+verSel+'<button class="link" data-store-install="'+esc(x.id)+'">安装</button><button class="link danger" data-store-uninstall="'+esc(x.id)+'">卸载</button></td></tr>';}).join('');}catch(e){toast(e.message,true);}}
$('#store-refresh').addEventListener('click',loadStore);
async function loadStoreJobs(){try{const d=await api('/api/store/jobs?limit=30');$('#store-job-rows').innerHTML=(d.items||[]).map(j=>'<tr><td>'+j.id+'</td><td>'+esc(j.software)+'</td><td>'+esc(j.version||'')+'</td><td>'+esc(j.action)+'</td><td>'+esc(j.status)+'</td><td>'+time(j.created_at)+'</td></tr>').join('')||'<tr><td colspan="6" class="empty">暂无任务</td></tr>';}catch(e){toast(e.message,true);}}
$('#store-jobs-refresh').addEventListener('click',loadStoreJobs);
document.addEventListener('click',async e=>{const b=e.target.closest('[data-store-install],[data-store-uninstall]');if(!b)return;try{if(b.dataset.storeInstall){const sel=$('#store-ver-'+b.dataset.storeInstall);const d=await api('/api/store/install',{method:'POST',body:{software:b.dataset.storeInstall,version:sel?sel.value:''}});toast('已提交安装任务 #'+d.job_id);}else{const d=await api('/api/store/uninstall',{method:'POST',body:{software:b.dataset.storeUninstall}});toast('已提交卸载任务 #'+d.job_id);}loadStoreJobs();}catch(err){toast(err.message,true);}});
document.addEventListener('click',async e=>{const tr=e.target.closest('#store-job-rows tr');if(!tr)return;const id=tr.firstChild.textContent;try{const j=await api('/api/store/job?id='+id);$('#store-job-log').textContent=j.log||'(无日志)';}catch(err){toast(err.message,true);}});

async function loadNodes(){try{const d=await api('/api/nodes');const agent=await api('/api/nodes/agent');$('#node-rows').innerHTML=(d.items||[]).map(n=>'<tr><td>'+n.id+'</td><td>'+esc(n.name)+'</td><td>'+esc(n.host)+':'+n.port+'</td><td>'+esc(n.mode)+'</td><td>'+esc(n.last_status||'-')+'</td><td>'+time(n.last_seen)+'</td><td class="row-actions"><button class="link" data-node-test="'+n.id+'">测试</button><button class="link" data-node-exec="'+n.id+'">执行</button><button class="link danger" data-node-del="'+n.id+'">删除</button></td></tr>').join('')||'<tr><td colspan="7" class="empty">暂无节点</td></tr>';if(agent.token)$('#node-output').textContent='本机节点令牌（对端 agent 模式填这个）：'+agent.token;else $('#node-output').textContent='本机节点 agent 已启用（端口 '+agent.port+'）';}catch(e){toast(e.message,true);}}
$('#node-refresh').addEventListener('click',loadNodes);
$('#node-add').addEventListener('click',async()=>{try{await api('/api/nodes/add',{method:'POST',body:{name:$('#node-name').value.trim(),host:$('#node-host').value.trim(),port:Number($('#node-port').value||8787),mode:$('#node-mode').value,token:$('#node-token').value.trim(),ssh_user:$('#node-ssh-user').value.trim()}});toast('节点已添加');loadNodes();}catch(e){toast(e.message,true);}});
document.addEventListener('click',async e=>{const b=e.target.closest('[data-node-test],[data-node-del],[data-node-exec]');if(!b)return;try{if(b.dataset.nodeTest){const d=await api('/api/nodes/test',{method:'POST',body:{id:Number(b.dataset.nodeTest)}});$('#node-output').textContent=JSON.stringify(d,null,2);}else if(b.dataset.nodeDel){if(!confirm('删除该节点？'))return;await api('/api/nodes/delete',{method:'POST',body:{id:Number(b.dataset.nodeDel)}});}else if(b.dataset.nodeExec){const cmd=prompt('在该节点执行的命令：');if(!cmd)return;const d=await api('/api/nodes/exec',{method:'POST',body:{id:Number(b.dataset.nodeExec),command:cmd}});$('#node-output').textContent=(d.stdout||'')+(d.stderr||'');}loadNodes();}catch(err){toast(err.message,true);}});

async function loadUpdates(){try{const d=await api('/api/updates/history?limit=20');$('#update-history-rows').innerHTML=(d.items||[]).map(u=>'<tr><td>'+time(u.created_at)+'</td><td>'+esc(u.from_version||'')+'</td><td>'+esc(u.to_version||'')+'</td><td>'+esc(u.status)+'</td><td>'+esc(u.message||'')+'</td></tr>').join('')||'<tr><td colspan="5" class="empty">暂无记录</td></tr>';}catch(e){toast(e.message,true);}}
$('#update-history-refresh').addEventListener('click',loadUpdates);
$('#update-check').addEventListener('click',async()=>{try{$('#update-info').textContent='检查中...';const d=await api('/api/updates/check');$('#update-info').textContent='当前 '+d.current+'，最新 '+d.latest+'，'+(d.has_update?'有新版本可更新':'已是最新版本');$('#update-out').textContent=(d.notes||'').slice(0,2000);}catch(e){$('#update-info').textContent='检查失败：'+e.message;}});
$('#update-apply').addEventListener('click',async()=>{if(!confirm('确认更新到最新版本？更新前会自动备份当前安装目录。'))return;try{const d=await api('/api/updates/apply',{method:'POST',body:{}});$('#update-out').textContent=JSON.stringify(d,null,2);toast('更新完成，请重启面板生效');loadUpdates();}catch(e){toast(e.message,true);}});

// ===== Web 终端：ANSI 屏幕缓冲 + 原始按键输入（行模式输入框保留给手机） =====
let webtermSocket=null,webtermHistory=[],webtermHistIdx=-1;
const termState={cols:120,rows:32,screen:[],r:0,c:0,fg:null,bold:false};
const TERM_COLORS={30:'#111',31:'#c0392b',32:'#27ae60',33:'#b7950b',34:'#2980b9',35:'#8e44ad',36:'#16a085',37:'#d0d0d0',90:'#666',91:'#ff6b6b',92:'#6bff8e',93:'#ffe066',94:'#74b9ff',95:'#d68fff',96:'#5ef1e0',97:'#fff'};
function termBlank(){return {ch:' ',fg:null,bold:false};}
function termBlankRow(){const row=[];for(let j=0;j<termState.cols;j++)row.push(termBlank());return row;}
function termReset(){termState.screen=[];for(let i=0;i<termState.rows;i++)termState.screen.push(termBlankRow());termState.r=0;termState.c=0;termState.fg=null;termState.bold=false;}
function termScroll(){termState.screen.shift();termState.screen.push(termBlankRow());termState.r=termState.rows-1;}
function termPut(ch){if(termState.c>=termState.cols){termState.c=0;termState.r++;if(termState.r>=termState.rows)termScroll();}termState.screen[termState.r][termState.c]={ch:ch,fg:termState.fg,bold:termState.bold};termState.c++;}
function termEraseLine(mode){const row=termState.screen[termState.r];if(!row)return;if(mode===0){for(let j=termState.c;j<termState.cols;j++)row[j]=termBlank();}else if(mode===1){for(let j=0;j<=termState.c;j++)row[j]=termBlank();}else{for(let j=0;j<termState.cols;j++)row[j]=termBlank();}}
function termEraseDisplay(mode){if(mode===2||mode===3){termReset();return;}if(mode===0){termEraseLine(0);for(let i=termState.r+1;i<termState.rows;i++)termState.screen[i]=termBlankRow();}else{for(let i=0;i<termState.r;i++)termState.screen[i]=termBlankRow();termEraseLine(1);}}
function termCsi(params,fin){
  const nums=(params||'').replace(/[?>=]/g,'').split(';').map(x=>x===''?0:Number(x));
  const n=nums[0]||1;
  if(fin==='m'){const ps=(params||'').split(';').map(x=>x===''?0:Number(x));if(!ps.length)ps.push(0);for(const p of ps){if(p===0){termState.fg=null;termState.bold=false;}else if(p===1){termState.bold=true;}else if(p===22){termState.bold=false;}else if(p===39){termState.fg=null;}else if(TERM_COLORS[p]){termState.fg=TERM_COLORS[p];}}return;}
  if(fin==='K'){termEraseLine(nums[0]||0);return;}
  if(fin==='J'){termEraseDisplay(nums[0]||0);return;}
  if(fin==='H'||fin==='f'){termState.r=Math.max(0,Math.min(termState.rows-1,(nums[0]||1)-1));termState.c=Math.max(0,Math.min(termState.cols-1,(nums[1]||1)-1));return;}
  if(fin==='A'){termState.r=Math.max(0,termState.r-n);return;}
  if(fin==='B'){termState.r=Math.min(termState.rows-1,termState.r+n);return;}
  if(fin==='C'){termState.c=Math.min(termState.cols-1,termState.c+n);return;}
  if(fin==='D'){termState.c=Math.max(0,termState.c-n);return;}
  if(fin==='G'){termState.c=Math.max(0,Math.min(termState.cols-1,n-1));return;}
  if(fin==='d'){termState.r=Math.max(0,Math.min(termState.rows-1,n-1));return;}
  if(fin==='P'){const row=termState.screen[termState.r];for(let j=termState.c;j<termState.cols-n;j++)row[j]=row[j+n];for(let j=Math.max(termState.c,termState.cols-n);j<termState.cols;j++)row[j]=termBlank();return;}
  if(fin==='@'){const row=termState.screen[termState.r];for(let j=termState.cols-1;j>=termState.c+n;j--)row[j]=row[j-n];for(let j=termState.c;j<Math.min(termState.cols,termState.c+n);j++)row[j]=termBlank();return;}
  if(fin==='L'){for(let k=0;k<n;k++){termState.screen.splice(termState.r,0,termBlankRow());termState.screen.pop();}return;}
  if(fin==='M'){for(let k=0;k<n;k++){termState.screen.splice(termState.r,1);termState.screen.push(termBlankRow());}return;}
}
function termFeed(text){
  let i=0;
  while(i<text.length){
    const ch=text[i];
    if(ch==='\x1b'){i++;const nx=text[i];
      if(nx==='['){i++;let params='';while(i<text.length&&!/[A-Za-z@`~]/.test(text[i])){params+=text[i];i++;}const fin=text[i]||'';i++;termCsi(params,fin);continue;}
      if(nx===']'){i++;while(i<text.length&&text[i]!=='\x07'&&!(text[i]==='\x1b'&&text[i+1]==='\\'))i++;if(text[i]==='\x1b')i+=2;else i++;continue;}
      if(nx==='('||nx===')'||nx==='*'||nx==='+'){i+=2;continue;}
      i++;continue;}
    if(ch==='\r'){termState.c=0;i++;continue;}
    if(ch==='\n'){termState.r++;if(termState.r>=termState.rows)termScroll();i++;continue;}
    if(ch==='\b'){if(termState.c>0)termState.c--;i++;continue;}
    if(ch==='\t'){termState.c=Math.min(termState.cols-1,(Math.floor(termState.c/8)+1)*8);i++;continue;}
    if(ch<' '){i++;continue;}
    termPut(ch);i++;
  }
  termRender();
}
function termRender(){
  const el=$('#webterm-screen');if(!el)return;
  let html='';
  for(let i=0;i<termState.rows;i++){
    const row=termState.screen[i];let line='',curFg=null,curBold=false,open=false;
    for(let j=0;j<termState.cols;j++){
      const cell=row[j]||termBlank();
      if(cell.fg!==curFg||cell.bold!==curBold){
        if(open){line+='</span>';open=false;}
        if(cell.fg||cell.bold){line+='<span style="'+(cell.fg?('color:'+cell.fg+';'):'')+(cell.bold?'font-weight:bold;':'')+'">';open=true;}
        curFg=cell.fg;curBold=cell.bold;
      }
      line+=esc(cell.ch);
    }
    if(open)line+='</span>';
    html+=line.replace(/\s+$/,'')+'\n';
  }
  el.innerHTML=html;
}
function webtermSetStatus(t){$('#webterm-status').textContent=t;}
function webtermSendRaw(text){if(!webtermSocket||webtermSocket.readyState!==1){toast('请先连接终端',true);return;}webtermSocket.send(new TextEncoder().encode(text));}
function webtermSize(){const el=$('#webterm-screen');const w=el.clientWidth||960,h=el.clientHeight||420;return {cols:Math.max(40,Math.min(240,Math.floor(w/8))),rows:Math.max(10,Math.min(80,Math.floor(h/17)))};}
function webtermConnect(){
  if(webtermSocket&&webtermSocket.readyState===1){toast('已连接');return;}
  const proto=location.protocol==='https:'?'wss://':'ws://';
  const ws=new WebSocket(proto+location.host+'/api/terminal/ws');
  ws.binaryType='arraybuffer';webtermSocket=ws;webtermSetStatus('连接中...');
  const sz=webtermSize();termState.cols=sz.cols;termState.rows=sz.rows;termReset();termRender();
  ws.onopen=()=>{webtermSetStatus('已连接（点击终端区域后可直接键入）');ws.send(JSON.stringify({type:'resize',cols:termState.cols,rows:termState.rows}));$('#webterm-screen').focus();};
  ws.onmessage=ev=>{const text=ev.data instanceof ArrayBuffer?new TextDecoder().decode(ev.data):String(ev.data);termFeed(text);};
  ws.onclose=()=>{webtermSetStatus('已断开');webtermSocket=null;};
  ws.onerror=()=>{webtermSetStatus('连接失败（需要登录且角色允许）');};
}
$('#webterm-connect').addEventListener('click',webtermConnect);
$('#webterm-disconnect').addEventListener('click',()=>{if(webtermSocket){webtermSocket.close();webtermSocket=null;webtermSetStatus('已断开');}});
$('#webterm-screen').addEventListener('click',()=>$('#webterm-screen').focus());
$('#webterm-screen').addEventListener('keydown',e=>{
  if(!webtermSocket||webtermSocket.readyState!==1)return;
  let seq=null;
  if(e.ctrlKey&&e.key&&e.key.length===1){const code=e.key.toUpperCase().charCodeAt(0);if(code>=64&&code<=95)seq=String.fromCharCode(code-64);}
  if(seq===null){const map={Enter:'\r',Backspace:'\x7f',Tab:'\t',Escape:'\x1b',ArrowUp:'\x1b[A',ArrowDown:'\x1b[B',ArrowRight:'\x1b[C',ArrowLeft:'\x1b[D',Home:'\x1b[H',End:'\x1b[F',Delete:'\x1b[3~',PageUp:'\x1b[5~',PageDown:'\x1b[6~'};if(map[e.key]!==undefined)seq=map[e.key];else if(e.key&&e.key.length===1)seq=e.key;}
  if(seq!==null){e.preventDefault();webtermSendRaw(seq);}
});
$('#webterm-input').addEventListener('keydown',e=>{if(e.key==='Enter'){const v=$('#webterm-input').value;if(v){webtermHistory.push(v);webtermHistIdx=webtermHistory.length;}webtermSendRaw(v+'\r');$('#webterm-input').value='';}else if(e.key==='ArrowUp'){if(webtermHistIdx>0){webtermHistIdx--;$('#webterm-input').value=webtermHistory[webtermHistIdx]||'';e.preventDefault();}}else if(e.key==='ArrowDown'){if(webtermHistIdx<webtermHistory.length-1){webtermHistIdx++;$('#webterm-input').value=webtermHistory[webtermHistIdx]||'';}else{webtermHistIdx=webtermHistory.length;$('#webterm-input').value='';}e.preventDefault();}});
window.addEventListener('resize',()=>{if(webtermSocket&&webtermSocket.readyState===1){const sz=webtermSize();if(sz.cols!==termState.cols||sz.rows!==termState.rows){termState.cols=sz.cols;termState.rows=sz.rows;termReset();termRender();webtermSocket.send(JSON.stringify({type:'resize',cols:sz.cols,rows:sz.rows}));}}});


async function loadAcme(){try{const d=await api('/api/acme/status');const m=d.meta||[];$('#acme-status').textContent='ACME 目录：'+d.directory+'；openssl：'+(d.openssl?'可用':'不可用')+'；账户密钥：'+(d.account_key?'已生成':'未生成')+'；已签发 '+(m||[]).length+' 张，待续期 '+((d.due||[]).length)+' 张';$('#acme-rows').innerHTML=(m||[]).map(x=>'<tr><td>'+esc(x.name)+'</td><td class=wrap>'+esc((x.domains||[]).join(', '))+'</td><td>'+esc(x.webroot||'')+'</td><td>'+time(x.issued_at)+'</td><td>'+esc(x.last_error||'-')+'</td></tr>').join('')||'<tr><td colspan="5" class="empty">暂无 ACME 证书</td></tr>';}catch(e){toast(e.message,true);}}
$('#acme-refresh').addEventListener('click',loadAcme);
$('#acme-issue').addEventListener('click',async()=>{try{const d=await api('/api/acme/issue',{method:'POST',body:{name:$('#acme-name').value.trim(),domains:$('#acme-domains').value.trim(),webroot:$('#acme-webroot').value.trim(),email:$('#acme-email').value.trim(),staging:$('#acme-staging').checked,challenge:$('#acme-challenge').value,dns_hook:$('#acme-dns-hook').value.trim()}});toast('证书已签发');loadCerts();loadAcme();}catch(e){toast(e.message,true);}});
$('#acme-dns-prepare').addEventListener('click',async()=>{try{const d=await api('/api/acme/dns/prepare',{method:'POST',body:{name:$('#acme-name').value.trim(),domains:$('#acme-domains').value.trim(),email:$('#acme-email').value.trim(),staging:$('#acme-staging').checked}});$('#acme-dns-out').textContent='请到 DNS 服务商添加以下 TXT 记录：\n'+(d.records||[]).map(r=>r.record+'  TXT  '+r.value).join('\n');}catch(e){toast(e.message,true);}});
$('#acme-dns-complete').addEventListener('click',async()=>{try{const d=await api('/api/acme/dns/complete',{method:'POST',body:{name:$('#acme-name').value.trim(),wait_timeout:120}});$('#acme-dns-out').textContent='已签发：'+JSON.stringify(d.cert);toast('证书已签发');loadCerts();loadAcme();}catch(e){toast(e.message,true);}});
$('#acme-renew').addEventListener('click',async()=>{try{const d=await api('/api/acme/renew',{method:'POST',body:{}});toast('续期完成：'+JSON.stringify(d.results||[]));loadCerts();loadAcme();}catch(e){toast(e.message,true);}});
