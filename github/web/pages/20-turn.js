// 表格上面那排按鈕：現在輪到誰（一次選一個），還有可以疊加的條件。數字是「按下去會剩幾個」。
(function(){
  var bar=document.getElementById('bar'), turn=CPRS.get('turn'), on={}; if(!CPRS.tabs.length&&!CPRS.toggles.length) return;
  CPRS.get('only').split(',').forEach(function(k){if(k) on[k]=true;});
  CPRS.filter({name:'turn', on:function(){return turn;}, clear:function(){turn='';}, test:function(r){return r.dataset.turn===turn;}});
  CPRS.toggles.forEach(function(t){
    CPRS.filter({name:'only:'+t[0], on:function(){return on[t[0]];}, clear:function(){on[t[0]]=false;}, test:function(r){return r.dataset[t[0]]==='1';}});
  });
  function pill(attr,label,tip){return '<button type="button" class="pill" '+attr+' title="'+CPRS.esc(tip)+'">'+CPRS.esc(label)+'<b></b></button>';}
  bar.insertAdjacentHTML('afterbegin',
    (CPRS.tabs.length?pill('data-turn=""','全部','不管輪到誰')+CPRS.tabs.map(function(t){return pill('data-turn="'+t[0]+'"',t[1],t[2]);}).join(''):'')
    +(CPRS.tabs.length&&CPRS.toggles.length?'<span class="gap"></span>':'')
    +CPRS.toggles.map(function(t){return pill('data-only="'+t[0]+'"',t[1],t[2]);}).join(''));
  bar.hidden=false;
  bar.addEventListener('click',function(ev){
    var b=ev.target.closest('.pill'); if(!b||b.disabled) return;
    if('turn' in b.dataset) turn=turn===b.dataset.turn?'':b.dataset.turn;
    else if('only' in b.dataset) on[b.dataset.only]=!on[b.dataset.only];
    else return;
    CPRS.set('turn',turn); CPRS.set('only',Object.keys(on).filter(function(k){return on[k];}).join(','));
    CPRS.apply();
  });
  function uniq(rs){return new Set(rs.map(function(r){return r.url;})).size;}
  CPRS.after(function(){
    CPRS.set('turn',turn); CPRS.set('only',Object.keys(on).filter(function(k){return on[k];}).join(','));
    bar.querySelectorAll('.pill').forEach(function(b){
      var n, p; if('turn' in b.dataset){var v=b.dataset.turn; p=turn===v; n=uniq(CPRS.facet('turn').filter(function(r){return !v||r.dataset.turn===v;}));}
      else if('only' in b.dataset){var k=b.dataset.only; p=!!on[k]; n=uniq(CPRS.facet('only:'+k).filter(function(r){return r.dataset[k]==='1';}));}
      else return;
      b.setAttribute('aria-pressed',String(p)); b.querySelector('b').textContent=n; b.disabled=!n&&!p;
    });
  });
  function size(){document.documentElement.style.setProperty('--bar-h',bar.offsetHeight+'px');}
  new ResizeObserver(size).observe(bar); size();
})();
