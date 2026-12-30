// 上次來之後才出現的 PR 標「新」，可以只看新的。上次來的時間只存在這個瀏覽器。
(function(){
  if(CPRS.mode==='review') return;
  var key='visit.'+CPRS.role+CPRS.mode, v=(CPRS.load(key)||'').split('|'), now=new Date().toISOString(), HOUR=3600000;
  // v[0] 這次要比的時間，v[1] 最後一次打開。隔一小時以上才算「又來一次」，重新整理不會把新的洗掉
  var last=v[1]||'', since=!last?'':(Date.now()-Date.parse(last)>HOUR?last:v[0]); CPRS.save(key,since+'|'+now);
  if(!since) return;
  var at=CPRS.mode==='done'?'at':'created', n=0;
  CPRS.rows.forEach(function(r){if(r.dataset[at]>since){r.dataset.fresh='1'; n++; r.querySelector('td.title>div').insertAdjacentHTML('afterbegin','<span class="fresh">新</span>');}});
  if(n) CPRS.toggles.unshift(['fresh','上次來之後新的','上次打開這頁是 '+new Date(since).toLocaleString('zh-TW',{month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit'})]);
})();
