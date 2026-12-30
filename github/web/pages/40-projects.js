// 專案按鈕：每個專案幾個 PR，按一下只看那個專案。選了專案就順便說 Slack 頻道在哪、最近誰在 review。
(function(){
  var box=document.getElementById('projects'), note=document.getElementById('note'), sel=document.getElementById('repo'), names={}, people=null;
  CPRS.rows.forEach(function(r){(names[r.dataset.proj]=names[r.dataset.proj]||{})[r.dataset.repo]=1;});
  // 有好幾個 repo 的專案（例如 yunikorn）用專案名稱，其他直接用 repo
  function value(p){return Array.from(sel.options).some(function(o){return o.value===p;})?p:Object.keys(names[p])[0];}
  var list=Object.keys(names); if(list.length<2) return;
  box.innerHTML='<button type="button" class="pill" data-v="">全部專案<b></b></button>'+list.map(function(p){return '<button type="button" class="pill" data-p="'+CPRS.esc(p)+'" data-v="'+CPRS.esc(value(p))+'">'+CPRS.esc(p)+'<b></b></button>';}).join('');
  box.hidden=false;
  var pills=Array.from(box.children), all=pills.shift();
  box.addEventListener('click',function(ev){
    var b=ev.target.closest('.pill'); if(!b||b.disabled) return;
    sel.value=sel.value===b.dataset.v?'':b.dataset.v; sel.dispatchEvent(new Event('change'));
  });
  function current(){
    var v=sel.value; if(!v) return ''; if(v.indexOf('/')<0) return v;
    return list.filter(function(p){return names[p][v];})[0]||'';
  }
  CPRS.after(function(){
    var n={}, total=new Set(); CPRS.facet('repo').forEach(function(r){(n[r.dataset.proj]=n[r.dataset.proj]||new Set()).add(r.url); total.add(r.url);});
    pills.forEach(function(b){var c=n[b.dataset.p]?n[b.dataset.p].size:0; b.c=c; b.querySelector('b').textContent=c; b.disabled=!c&&sel.value!==b.dataset.v; b.setAttribute('aria-pressed',String(sel.value===b.dataset.v));});
    all.querySelector('b').textContent=total.size; all.setAttribute('aria-pressed',String(!sel.value));
    if(!box.contains(document.activeElement)) pills.sort(function(a,b){return b.c-a.c||(a.dataset.p<b.dataset.p?-1:1);}).forEach(function(b){box.appendChild(b);});
    hint();
  });
  function user(l){return '<a href="https://github.com/'+CPRS.esc(l)+'" target="_blank" rel="noopener">'+CPRS.esc(l)+'</a>';}
  function hint(){
    var p=current(), old=note.querySelector('.who-hint'); if(old) old.remove();
    if(!p||CPRS.mode!=='open') return;
    if(people===null){people={}; fetch('reviewers.json').then(function(r){return r.ok?r.json():{};}).then(function(d){people=d; hint();}).catch(function(){});}
    var c=CPRS.projects[p], l=(people[p]||[]).slice(0,6), s=[];
    if(l.length) s.push('最近 30 天常幫忙 review '+CPRS.esc(p)+' 的夥伴：'+l.map(user).join('、'));
    if(c&&c.slack) s.push('討論在 Slack <a href="'+CPRS.esc(c.slack_url)+'" target="_blank" rel="noopener">#'+CPRS.esc(c.slack)+'</a>');
    s.push('<a href="'+CPRS.esc(CPRS.mentors)+'" target="_blank" rel="noopener">mentor 名單</a>');
    note.insertAdjacentHTML('afterbegin','<p class="who-hint">'+s.join('。')+'</p>'); note.hidden=false;
  }
})();
