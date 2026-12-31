// 篩選、左邊的人、右邊的表格。其他 js 檔用 CPRS.filter() 加篩選條件、CPRS.after() 在每次篩選後更新自己的部分。
(function(){
  var $=function(i){return document.getElementById(i);}, MODE=CPRS.mode, tbody=document.querySelector('.prs tbody');
  var q=$('q'), sel=$('repo'), sum=$('sum'), cnt=$('count'), chip=$('fchip'), empty=$('empty');
  var rows=Array.from(document.querySelectorAll('tr.pr')), groups=Array.from(document.querySelectorAll('tr.grp'));
  var ths=Array.from(document.querySelectorAll('.summary th')), sortKey='n', sortAsc=false;
  var esc=CPRS.esc;
  rows.forEach(function(r){r.url=r.querySelector('.num a').href; r.text=(r.dataset.login+' '+r.dataset.repo+' '+r.textContent+' '+(r.dataset.text||'')).toLowerCase();});
  CPRS.rows=rows; CPRS.groups=groups; CPRS.tbody=tbody;

  // --- 網址上的條件：打開別人給的網址會看到一樣的畫面；網址上沒有條件時才用上次選的專案 ---
  var url=new URLSearchParams(location.search);
  CPRS.get=function(k){return url.get(k)||'';};
  CPRS.set=function(k,v){if(v) url.set(k,v); else url.delete(k);};
  function flush(){var s=url.toString(); if(s!==location.search.slice(1)) history.replaceState(null,'',(s?'?'+s:location.pathname)+location.hash);}   // 一次篩選只寫一次，Safari 會擋太頻繁的

  // --- 篩選條件：{name, on(): 有沒有開, test(row), label(): 清除按鈕上的字, clear()} ---
  var filters=[], hooks=[];
  CPRS.filter=function(f){filters.push(f); return f;};
  CPRS.after=function(fn){hooks.push(fn);};
  var words=[];
  CPRS.filter({name:'repo', on:function(){return sel.value;}, clear:function(){sel.value='';},
    test:function(r){return sel.value.indexOf('/')<0?r.dataset.proj===sel.value:r.dataset.repo===sel.value;}});
  CPRS.filter({name:'q', on:function(){return words.length;}, clear:function(){q.value='';},
    test:function(r){return words.every(function(w){return w[0]==='-'&&w[1]?r.text.indexOf(w.slice(1))<0:r.text.indexOf(w)>=0;});}});
  // 按狀態、reviewer 的結論或 pending，只看一樣的；再按一次取消
  var badge=null;
  CPRS.filter({name:'badge', on:function(){return badge;}, label:function(){return badge.label;}, clear:function(){badge=null;}, test:function(r){return r.dataset[badge.k]===badge.v;}});
  // 不分組的時候，按左邊的人就只看他的
  var who='';
  CPRS.filter({name:'who', on:function(){return who;}, label:function(){return who;}, clear:function(){who='';}, test:function(r){return r.dataset.login===who;}});
  CPRS.who=function(){return who;};
  CPRS.only=function(l){who=who===l?'':l; apply();};   // 空字串是取消

  function apply(){
    words=q.value.toLowerCase().split(/\s+/).filter(Boolean);
    var active=filters.filter(function(f){return f.on();}), per={}, seen=new Set(), shown=0, facet={};
    // facet[條件][值]：只差這個條件沒過的也算，按鈕上的數字就是「按下去會有幾個」
    rows.forEach(function(r){
      var fails=active.filter(function(f){return !f.test(r);});
      r.ok=!fails.length; if(fails.length<2) (facet[fails.length?fails[0].name:'']=facet[fails.length?fails[0].name:'']||[]).push(r);
      r.hidden=!r.ok; if(!r.ok) return;
      shown++; seen.add(r.url);
      var d=r.dataset, p=per[d.login]||(per[d.login]={n:0,nr:0,st:0,cf:0,ap:0,cr:0,days:0,repos:{}});
      p.n++; if(d.status==='no review') p.nr++; if(d.stale) p.st++; if(d.conflict) p.cf++;
      if(d.mine==='APPROVED') p.ap++; if(d.mine==='CHANGES_REQUESTED') p.cr++;
      p.days+=(+d.days||0); p.repos[d.repo]=1;
    });
    CPRS.facet=function(name){return (facet['']||[]).concat(facet[name]||[]);};
    groups.forEach(function(g){
      var p=per[g.dataset.login]; g.hidden=!p; if(!p) return;
      g.querySelector('small').textContent=p.n;
      g.querySelector('.gstat').innerHTML=MODE==='review'
        ?(p.ap?'<b class="ap">'+p.ap+' approved</b>':'')+(p.cr?'<b class="cr">'+p.cr+' changes requested</b>':'')
        :MODE==='open'
        ?(p.nr?'<b class="nr">'+p.nr+' no review</b>':'')+(p.st?'<b class="sl">'+p.st+' 個超過 '+CPRS.waitDays+' 天</b>':'')+(p.cf?'<b class="cf">'+p.cf+' conflict</b>':'')
        :'<b>平均 '+Math.round(p.days/p.n)+' 天 merge</b>';
    });
    Object.keys(per).forEach(function(l){var p=per[l]; p.rp=Object.keys(p.repos).length; p.ad=Math.round(p.days/p.n);});
    var me=CPRS.load('me'), logins=Object.keys(per).sort(function(a,b){
      if(a===me||b===me) return a===me?-1:1;
      var d=sortKey==='login'?0:per[a][sortKey]-per[b][sortKey], n=a.toLowerCase().localeCompare(b.toLowerCase());
      return (sortAsc?d:-d)||(sortKey==='login'&&!sortAsc?-n:n);
    });
    ths.forEach(function(t){if(t.dataset.k===sortKey) t.setAttribute('aria-sort',sortAsc?'ascending':'descending'); else t.removeAttribute('aria-sort');});
    sum.innerHTML=logins.map(function(l){var p=per[l];
      var c=MODE==='review'?'<td>'+(p.ap||'')+'</td><td class="rp">'+p.rp+'</td>'
           :MODE==='open'?'<td>'+(p.nr||'')+'</td><td>'+(p.st||'')+'</td>':'<td class="rp">'+p.rp+'</td><td>'+p.ad+'d</td>';
      return '<tr data-login="'+l+'"><td><a href="#u-'+l+'">'+l+'</a>'+(l===me?'（你）':'')+'</td><td>'+p.n+'</td>'+c+'</tr>';}).join('');
    cnt.textContent=seen.size+CPRS.counted+logins.length+' 人';
    document.body.classList.toggle('onerepo',sel.value.indexOf('/')>0);
    var chips=active.filter(function(f){return f.label;});
    chip.hidden=!chips.length; chip.innerHTML=chips.map(function(f){return '<button type="button" data-f="'+f.name+'" title="拿掉這個條件">'+esc(f.label())+' ×</button>';}).join('');
    empty.hidden=!!shown; if(!shown) empty.innerHTML=rows.length?'沒有符合條件的 PR。<button type="button" class="link" id="clear">清掉全部條件</button>':'現在沒有 PR。';
    CPRS.set('repo',sel.value); CPRS.set('q',q.value.trim());
    CPRS.set('st',badge?badge.k+':'+badge.v:''); CPRS.set('who',who);
    CPRS.per=per; hooks.forEach(function(fn){fn();}); flush();
    curLogin=null; spy();   // the list was rebuilt: re-mark who is on screen
  }
  CPRS.apply=apply;
  CPRS.clear=function(){filters.forEach(function(f){if(f.clear) f.clear();}); CPRS.save('repo',''); apply();};

  function pick(v){if(Array.from(sel.options).some(function(o){return o.value===v;})) sel.value=v;}
  if(CPRS.get('repo')) pick(CPRS.get('repo')); else if(!location.search) pick(CPRS.load('repo')||'');
  q.value=CPRS.get('q'); who=CPRS.get('who');   // 網址是人打的，大小寫不同也認得
  if(who) rows.some(function(r){if(r.dataset.login.toLowerCase()===who.toLowerCase()){who=r.dataset.login; return true;}});
  if(CPRS.get('st')){var kv=CPRS.get('st').split(':'); badge={k:kv[0],v:kv[1],label:kv[0]==='todo'?'pending':kv[1].toLowerCase().replace(/_/g,' ')};}

  tbody.addEventListener('click',function(ev){
    var b=ev.target.closest('.st,.mv,.todo'), r=b&&b.closest('tr.pr'); if(!r) return;
    var f=b.classList.contains('todo')?{k:'todo',v:'1'}:b.classList.contains('mv')?{k:'mine',v:r.dataset.mine}:{k:'status',v:r.dataset.status};
    f.label=b.textContent; badge=badge&&badge.k===f.k&&badge.v===f.v?null:f;
    apply(); r.scrollIntoView({block:'nearest'});
  });
  chip.addEventListener('click',function(ev){var n=ev.target.dataset.f; filters.forEach(function(f){if(f.name===n) f.clear();}); apply();});
  empty.addEventListener('click',function(ev){if(ev.target.id==='clear') CPRS.clear();});
  ths.forEach(function(t){
    t.innerHTML='<button type="button">'+t.innerHTML+'</button>';
    t.addEventListener('click',function(){
      if(sortKey===t.dataset.k) sortAsc=!sortAsc; else {sortKey=t.dataset.k; sortAsc=sortKey==='login';}
      apply();
    });
  });
  var timer; q.addEventListener('input',function(){clearTimeout(timer); timer=setTimeout(apply,120);});
  sel.addEventListener('change',function(){CPRS.save('repo',sel.value); apply();});
  document.addEventListener('keydown',function(ev){
    if(ev.key==='/'&&!/^(INPUT|SELECT|TEXTAREA)$/.test(document.activeElement.tagName)&&!ev.ctrlKey&&!ev.metaKey){ev.preventDefault(); q.focus(); q.select();}
    if(ev.key==='Escape'&&!$('about').open){if(document.activeElement===q){q.value=''; q.blur(); apply();} else if(badge){badge=null; apply();}}
  });

  // keep the left list in step with the right: highlight the person on screen,
  // flash the group header that a click on the left jumps to
  // the head cells (not the thead) are sticky, and so are the group header rows
  var root=document.documentElement, thead=document.querySelector('.prs thead th'), curLogin='';
  function setHead(){root.style.setProperty('--thead-h',thead.getBoundingClientRect().height+'px');}
  setHead(); window.addEventListener('resize',setHead);
  function mark(l){
    if(l===curLogin) return; curLogin=l;
    sum.querySelectorAll('tr').forEach(function(r){
      var on=r.dataset.login===l; r.classList.toggle('cur',on);
      if(on){var box=r.closest('.people'), rt=r.getBoundingClientRect(), bt=box.getBoundingClientRect();
        if(rt.top<bt.top+30||rt.bottom>bt.bottom) box.scrollTop+=rt.top-bt.top-box.clientHeight/3;}
    });
  }
  function spy(){
    if(CPRS.flat){mark(who); return;}
    var y=thead.getBoundingClientRect().bottom+4, l='';
    for(var i=0;i<groups.length;i++){if(groups[i].hidden) continue; if(groups[i].getBoundingClientRect().top<=y) l=groups[i].dataset.login; else break;}
    mark(l);
  }
  var busy=false;
  window.addEventListener('scroll',function(){if(busy) return; busy=true; requestAnimationFrame(function(){busy=false; spy();});},{passive:true});
  // A group header that was scrolled past stays stuck at the top, so the browser treats it
  // as already visible and scrollIntoView does nothing. Work out where the header would sit
  // from its first PR row, which is never sticky.
  function jump(g){
    var r=g.nextElementSibling;
    while(r&&r.hidden) r=r.nextElementSibling;
    if(!r||r.classList.contains('grp')){g.scrollIntoView({block:'start'}); return;}
    var top=parseFloat(root.style.getPropertyValue('--bar-h'))||0;
    window.scrollTo(0,Math.max(0,r.getBoundingClientRect().top+window.scrollY-g.offsetHeight-thead.getBoundingClientRect().height-top));
  }
  function go(l){
    var g=$('u-'+l); if(!g||g.hidden) return;
    jump(g); g.classList.remove('hit'); void g.offsetWidth; g.classList.add('hit'); mark(l);
  }
  sum.addEventListener('click',function(ev){
    var a=ev.target.closest('a'); if(!a) return; ev.preventDefault();
    var l=a.closest('tr').dataset.login; if(CPRS.flat){CPRS.only(l); return;}
    history.replaceState(null,'',location.pathname+location.search+'#u-'+l); go(l);
  });

  CPRS.start=function(){apply(); if(location.hash.indexOf('#u-')===0) go(decodeURIComponent(location.hash.slice(3)));};
})();
