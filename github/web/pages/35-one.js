// 只看一個人的時候：每個 PR 寫下一步，可以複製請人看的訊息或整份清單，也可以在他開的和等他 review 的之間切換。
(function(){
  if(CPRS.mode!=='open') return;
  var note=document.getElementById('note'), own=CPRS.role==='author', shown=[];
  function name(r){return r.dataset.repo.split('/')[1]+r.querySelector('.num').textContent;}
  function title(r){return r.querySelector('a.t').textContent;}
  function ask(r){
    var d=Math.floor((Date.now()-Date.parse(r.dataset.since))/86400000), s=r.querySelector('.size');
    return '['+name(r)+'] '+title(r)+'\n'+r.url+'\n'+[s?s.textContent:'',r.querySelector('.ci-ok')?'CI 都過了':'',d>0?'等 review '+d+' 天':''].filter(Boolean).join('，')+'，有空的話麻煩幫忙看一下，謝謝！';
  }
  function copy(b,t){
    function done(ok){var o=b.textContent; b.textContent=ok?'已複製':'複製不了，瀏覽器擋住了'; setTimeout(function(){b.textContent=o;},1800);}
    if(navigator.clipboard) navigator.clipboard.writeText(t).then(function(){done(true);},function(){done(false);}); else done(false);
  }
  CPRS.after(function(){
    var who=CPRS.who(), old=note.querySelector('.one'); if(old) old.remove();
    shown.forEach(function(r){var x=r.querySelector('.next'); if(x) x.remove();}); shown=[]; if(!who) return;
    shown=CPRS.rows.filter(function(r){return !r.hidden;});
    if(own) shown.forEach(function(r){
      var d=r.dataset, hot=d.turn==='author'||d.conflict||r.querySelector('.ci-bad');
      r.querySelector('td.title').insertAdjacentHTML('beforeend','<div class="next'+(hot?' hot':'')+'">'+CPRS.esc(d.next||'')+(d.turn==='reviewer'&&!hot?' <button type="button" class="copy" title="複製一段請人 review 的訊息，貼到 Slack">複製請人看的訊息</button>':'')+'</div>');
    });
    var l=CPRS.esc(who), me=CPRS.load('me')===who, to=own?'requests.html':'index.html';
    note.insertAdjacentHTML('afterbegin','<p class="one">'+(own?'只看 <b>'+l+'</b> 開的 PR。':'只看等 <b>'+l+'</b> review 的 PR。')
      +'<a href="'+to+'?view=queue&amp;who='+encodeURIComponent(who)+'">'+(own?'改看等 '+l+' review 的':'改看 '+l+' 開的')+'</a>'
      +(own&&shown.length?'<button type="button" class="link" data-one="all">複製整份清單</button>':'')
      +'<button type="button" class="link" data-one="me" title="只記在這個瀏覽器，左邊的名單會把你排第一個">'+(me?'這不是我':'這是我')+'</button><button type="button" class="link" data-one="off">看所有人</button></p>');
    note.hidden=false;
  });
  CPRS.tbody.addEventListener('click',function(ev){var b=ev.target.closest('.copy'); if(b) copy(b,ask(b.closest('tr')));});
  note.addEventListener('click',function(ev){
    var b=ev.target.closest('[data-one]'), k=b&&b.dataset.one; if(!k) return;
    if(k==='all') copy(b,shown.map(function(r){return '- ['+name(r)+']('+r.url+') '+title(r)+'：'+(r.dataset.next||'');}).join('\n'));
    else if(k==='me'){CPRS.save('me',CPRS.load('me')===CPRS.who()?'':CPRS.who()); CPRS.apply();}
    else CPRS.only('');
  });
})();
