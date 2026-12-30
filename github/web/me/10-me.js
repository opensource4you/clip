// 個人頁：把其他幾頁的 JSON 裡跟這個人有關的挑出來。?u=帳號 可以直接傳給別人。
(function(){
  var $=function(i){return document.getElementById(i);}, box=$('me'), who=$('who'), data={}, DAY=86400000;
  var FILES={open:'open.json',requests:'requests.json',merged:'merged.json',reviews:'reviews.json'};
  var esc=CPRS.esc;
  function days(t){return Math.max(0,Math.floor((Date.now()-Date.parse(t))/DAY));}
  function ago(t){var d=days(t); return d?d+' 天前':'今天';}
  function name(l){l=l.trim().replace(/^@/,'').toLowerCase(); return CPRS.people.filter(function(p){return p.toLowerCase()===l;})[0];}
  function of(k,l){return ((data[k]||{}).items||[]).filter(function(d){return d.login===l;});}
  function title(d){return '<a href="'+esc(d.url)+'" target="_blank" rel="noopener">'+esc(d.title).replace(/`([^`]+)`/g,'<code>$1</code>')+'</a>';}
  function line(d,right,next,hot,extra){
    return '<div><div class="t"><small>'+esc(d.repo.split('/')[1])+' #'+d.number+'</small>'+title(d)+(next?'<div class="next'+(hot?' hot':'')+'">'+esc(next)+'</div>':'')
      +'<div class="m">'+(extra||[]).map(function(x){return '<span>'+x+'</span>';}).join('')+'</div></div><div class="r">'+right+'</div></div>';
  }
  function meta(d){
    var m=[]; if(d.additions!==undefined||d.deletions!==undefined) m.push('<span class="add">+'+(d.additions||0)+'</span> <span class="del">−'+(d.deletions||0)+'</span>');
    if(d.ci) m.push({passed:'✓ CI',failed:'✗ CI',pending:'… CI'}[d.ci]); if(d.reviewers) m.push('👀 '+esc(d.reviewers.slice(0,3).join('、'))); if(d.last) m.push('最後是 '+esc(d.last.who)+' '+esc(d.last.what)+'，'+ago(d.last.at)); return m;
  }
  function ask(d){return '['+d.repo.split('/')[1]+'#'+d.number+'] '+d.title+'\n'+d.url+'\n'+[d.additions!==undefined?'+'+(d.additions||0)+' −'+(d.deletions||0):'',d.ci==='passed'?'CI 都過了':'',d.wait?'等 review '+d.wait+' 天':''].filter(Boolean).join('，')+'，有空的話麻煩幫忙看一下，謝謝！';}
  function sec(id,h,p,list){return list.length?'<section class="sec" id="'+id+'"><h3>'+h+'<small>'+list.length+'</small></h3><p>'+p+'</p><div class="card">'+list.join('')+'</div></section>':'';}
  function fold(id,h,list){return list.length?'<details class="sec" id="'+id+'"><summary>'+h+' <small>'+list.length+'</small></summary><div class="card">'+list.join('')+'</div></details>':'';}

  var texts=[];
  function show(l){
    var me=CPRS.load('me'), you=l===me||!me?'你':' '+l+' ';
    var open=of('open',l), req=of('requests',l), merged=of('merged',l), revs=of('reviews',l); texts=[];
    var live=open.filter(function(d){return !d.draft;}), mine=live.filter(function(d){return d.turn==='author'||d.ci==='failed'||d.conflict;}), rest=live.filter(function(d){return mine.indexOf(d)<0;});
    var wait=rest.filter(function(d){return d.turn!=='merge';}), merge=rest.filter(function(d){return d.turn==='merge';}), draft=open.filter(function(d){return d.draft;});
    var quiet=req.filter(function(d){return d.bot||days(d.updated)>=CPRS.sleepDays;}), todo=req.filter(function(d){return quiet.indexOf(d)<0;});
    function byWait(a,b){return (b.wait||0)-(a.wait||0);} [wait,merge,todo].forEach(function(x){x.sort(byWait);}); mine.sort(function(a,b){return (a.wait||0)-(b.wait||0);});
    function own(d,hot){
      var i=texts.push(ask(d))-1;
      return line(d,(d.wait?'<div>'+({reviewer:'等 reviewer',merge:'等 merge',author:'輪到'+you}[d.turn]||'')+' '+d.wait+' 天</div>':'')+(hot||d.draft?'':'<button type="button" class="copy" data-i="'+i+'" title="複製一段請人 review 的訊息，貼到 Slack">複製請人看的訊息</button>'),d.next,hot,meta(d));
    }
    function asked(d){return line(d,'<div>等了 '+(d.wait||days(d.created))+' 天</div>','',false,['by '+esc(d.author)+(d.member?'（夥伴）':'')].concat(meta(d)));}
    var html=(me&&me!==l?'<div class="other">現在看的是 '+esc(l)+' 的頁面。<button type="button" class="link" data-me="'+esc(me)+'">回到我的（'+esc(me)+'）</button><button type="button" class="link" data-me="">我是 '+esc(l)+'</button></div>':'')+'<div class="hello"><img src="https://github.com/'+esc(l)+'.png?size=112" alt=""><div><h2>'+esc(l)+'</h2><p><a href="https://github.com/'+esc(l)+'" target="_blank" rel="noopener">GitHub</a></p></div>'
      +(open.length?'<button type="button" class="act" id="all">複製全部 PR 清單</button>':'')+'</div>';
    function tile(id,n,t,hot){return '<a href="#'+id+'"'+(hot&&n?' class="hot"':'')+'><b>'+n+'</b>'+t+'</a>';}
    html+='<div class="tiles">'+tile('s-mine',mine.length,'輪到'+you+'處理',1)+tile('s-todo',todo.length,'等'+you+' review')+tile('s-wait',wait.length,'在等別人看')+tile('s-merge',merge.length,'等 merge')+tile('s-merged',merged.length,'30 天內 merge')+tile('s-revs',revs.length,'30 天內 review 過')+'</div>';
    var k=CPRS.kudos[l]; if(k&&k.length) html+='<div class="praise">'+k.map(function(x){var r=(x.ref||'').split('#'); return '<p>'+esc(l)+' '+esc(x.text)+(r[1]?' <a href="https://github.com/'+esc(r[0])+'/pull/'+esc(r[1])+'" target="_blank" rel="noopener">'+esc(x.ref.split('/').pop())+'</a>':'')+'</p>';}).join('')+'</div>';
    html+=sec('s-mine','輪到'+you+'處理','CI 沒過、有 conflict，或有人看過在等作者回。最近的在前面。',mine.map(function(d){return own(d,true);}))
      +sec('s-merge','等 merge','已經有人 approve。',merge.map(function(d){return own(d);}))
      +sec('s-todo','等'+you+' review','GitHub 上指定'+you+' review 的，等最久的在前面。',todo.map(asked))
      +sec('s-wait','在等別人看','作者該做的都做了。等太久就複製訊息到 Slack 請人看。',wait.map(function(d){return own(d);}))
      +fold('s-draft','Draft',draft.map(function(d){return own(d);}))
      +fold('s-quiet','也指定'+you+' review，但是 bot 開的或 '+CPRS.sleepDays+' 天沒動靜',quiet.map(asked))
      +fold('s-merged','30 天內 merge',merged.map(function(d){return line(d,ago(d.merged||d.updated),'',false,meta(d));}))
      +fold('s-revs','30 天內 review 過',revs.map(function(d){return line(d,ago(d.reviewed)+(d.pending?'<div>還沒 approve</div>':''),'',false,['by '+esc(d.author),esc((d.verdict||'').toLowerCase().replace(/_/g,' '))]);}));
    if(!open.length&&!req.length&&!merged.length&&!revs.length) html+='<div class="none">最近 30 天在這些專案裡沒有找到 '+esc(l)+' 的 PR 或 review。</div>';
    var bad=Object.keys(FILES).filter(function(k){return data[k]===null;}); if(bad.length) html+='<div class="none">有些資料讀不到（'+bad.join('、')+'），上面的數字可能不完整，重新整理試試。</div>';
    box.innerHTML=html; document.title=l+' 的 PR · 源來適你 Dashboard';
    texts.all=open.map(function(d){return '- ['+d.repo.split('/')[1]+'#'+d.number+']('+d.url+') '+d.title+'：'+d.next;}).join('\n');
  }
  function go(l,save){
    var n=name(l); who.value=n||l;
    if(!n){box.innerHTML=l?'<div class="none">名單裡沒有「'+esc(l)+'」。名單是 opensource4you 這個 GitHub 組織的成員，還沒加入的話，按左上角的「說明」看怎麼申請。</div>':''; return;}
    if(save&&!CPRS.load('me')) CPRS.save('me',n);   // 第一次選的當成自己，之後看別人不會蓋掉
    history.replaceState(null,'','?u='+encodeURIComponent(n)+location.hash); show(n);
  }
  function copy(b,t){
    var done=function(ok){var o=b.textContent; b.textContent=ok?'已複製':'複製不了，瀏覽器擋住了'; setTimeout(function(){b.textContent=o;},1800);};
    if(navigator.clipboard) navigator.clipboard.writeText(t).then(function(){done(true);},function(){done(false);}); else done(false);
  }
  box.addEventListener('click',function(ev){
    var b=ev.target.closest('.copy'), a=ev.target.closest('.tiles a'); if(b) copy(b,texts[b.dataset.i]); if(ev.target.id==='all') copy(ev.target,texts.all);
    var m=ev.target.closest('[data-me]'); if(m){if(m.dataset.me) go(m.dataset.me); else {CPRS.save('me',who.value); go(who.value);}}
    if(a){var s=document.querySelector(a.getAttribute('href')); ev.preventDefault(); if(s){if(s.tagName==='DETAILS') s.open=true; s.scrollIntoView();}}
  });
  $('pick').addEventListener('submit',function(ev){ev.preventDefault(); go(who.value,true);});
  who.addEventListener('change',function(){if(name(who.value)) go(who.value,true);});
  var first=new URLSearchParams(location.search).get('u')||CPRS.load('me')||''; who.value=first; if(!first) who.focus();
  box.innerHTML=first?'<div class="none">讀取中…</div>':'';
  Promise.all(Object.keys(FILES).map(function(k){return fetch(FILES[k]).then(function(r){if(!r.ok) throw 0; return r.json();}).then(function(d){data[k]=d;},function(){data[k]=null;});}))
    .then(function(){
      var g=data.open&&data.open.generated, t=$('built'); if(g){t.dateTime=g; t.textContent='資料更新於 '+g.slice(5,16).replace('T',' ')+'（台北）';}
      go(first,false);
    });
})();
