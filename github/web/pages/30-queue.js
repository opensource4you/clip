// 「依人」照人分組，「排隊」把所有人的 PR 排成一列，最該先看的在最前面。
(function(){
  var bar=document.getElementById('bar'), original=Array.from(CPRS.tbody.children), key='view.'+CPRS.role+CPRS.mode;
  var SORTS=CPRS.mode==='open'?[['wait','等最久'],['size','改動最小'],['new','最新開的'],['at','剛更新']]:[['at',CPRS.mode==='done'?'剛 merge':'剛 review'],['size','改動最小']];
  if(CPRS.mode==='review') SORTS.pop();
  var name=CPRS.mode==='open'?'排隊':'依時間', sort=CPRS.get('sort')||SORTS[0][0];
  CPRS.flat=(CPRS.get('view')||(location.search?'':CPRS.load(key)))==='queue';
  bar.insertAdjacentHTML('beforeend','<span class="grow"></span>'+(SORTS.length>1?'<select id="sort" aria-label="排序">'+SORTS.map(function(s){return '<option value="'+s[0]+'">'+s[1]+'</option>';}).join('')+'</select>':'')
    +'<span class="seg" role="group" aria-label="排法"><button type="button" data-view="">依人</button><button type="button" data-view="queue">'+name+'</button></span>');
  bar.hidden=false;
  var pick=document.getElementById('sort'); if(pick) pick.value=sort;
  // 排隊時同一個 PR 只留一列（等我們 review 那頁，一個 PR 會在好幾個人底下）
  var dup=CPRS.role==='requested', first={}, asked={};
  if(dup) CPRS.rows.forEach(function(r){(asked[r.url]=asked[r.url]||[]).push(r.dataset.login);});
  var ORDER={reviewer:0,merge:0,author:1,draft:2};
  function cmp(a,b){
    var x=a.dataset, y=b.dataset;
    if(sort==='size') return (ORDER[x.turn]||0)-(ORDER[y.turn]||0)||(+x.size||0)-(+y.size||0);
    if(sort==='new') return x.created<y.created?1:-1;
    if(sort==='at') return x.at<y.at?1:-1;
    return (ORDER[x.turn]||0)-(ORDER[y.turn]||0)||((x.since||x.created)<(y.since||y.created)?-1:1);
  }
  var shown=null;
  function lay(){
    var want=CPRS.flat?sort:''; document.body.classList.toggle('flat',CPRS.flat); if(pick) pick.hidden=!CPRS.flat;
    if(shown!==want){
      var f=document.createDocumentFragment();
      (CPRS.flat?CPRS.groups.concat(CPRS.rows.slice().sort(cmp)):original).forEach(function(r){f.appendChild(r);});
      CPRS.tbody.appendChild(f); shown=want;
    }
    bar.querySelectorAll('[data-view]').forEach(function(b){b.setAttribute('aria-pressed',String((b.dataset.view==='queue')===CPRS.flat));});
    if(!CPRS.flat) return;
    CPRS.groups.forEach(function(g){g.hidden=true;});
    if(dup){first={}; CPRS.rows.forEach(function(r){
      if(r.hidden) return; if(first[r.url]){r.hidden=true; return;} first[r.url]=1;
      if(!r.querySelector('.asked')){var n=asked[r.url], s=document.createElement('span'); s.className='asked'; s.textContent='等 '+n.slice(0,4).join('、')+(n.length>4?' 等 '+n.length+' 人':''); s.title=n.join('、'); r.querySelector('td.title>div').firstChild.after(s);}
    });}
    else if(CPRS.mode==='review') CPRS.rows.forEach(function(r){if(!r.hidden&&!r.querySelector('.asked')){var s=document.createElement('span'); s.className='asked'; s.textContent=r.dataset.login+' review'; r.querySelector('td.title>div').prepend(s);}});
  }
  CPRS.after(function(){lay(); CPRS.set('view',CPRS.flat?'queue':''); CPRS.set('sort',CPRS.flat&&sort!==SORTS[0][0]?sort:'');});
  bar.addEventListener('click',function(ev){
    var b=ev.target.closest('[data-view]'); if(!b) return;
    CPRS.flat=b.dataset.view==='queue'; CPRS.save(key,CPRS.flat?'queue':''); if(!CPRS.flat) CPRS.only('');
    else CPRS.apply();
    window.scrollTo(0,Math.min(window.scrollY,bar.offsetTop));
  });
  if(pick) pick.addEventListener('change',function(){sort=pick.value; CPRS.apply();});
})();
