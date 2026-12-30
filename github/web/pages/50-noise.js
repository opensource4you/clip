// 等我們 review 那頁先收起 bot 開的，和很久沒有任何動靜的，並寫清楚收了幾個。
(function(){
  var note=document.getElementById('note'), all=CPRS.get('all')==='1', has=CPRS.rows.some(function(r){return r.dataset.noise;}); if(!has) return;
  CPRS.filter({name:'noise', on:function(){return !all;}, test:function(r){return !r.dataset.noise;}, clear:function(){all=true;}});
  CPRS.after(function(){
    CPRS.set('all',all?'1':'');
    var n={bot:new Set(),old:new Set()}, old=note.querySelector('.noise'); if(old) old.remove();
    CPRS.facet('noise').forEach(function(r){if(r.dataset.noise) n[r.dataset.noise].add(r.url);});
    var t=n.bot.size+n.old.size; if(!t) return;
    note.insertAdjacentHTML('beforeend','<p class="noise">'+(all?'包含 ':'先收起 ')+t+' 個：'+[n.bot.size?'bot 開的 '+n.bot.size+' 個':'',n.old.size?CPRS.sleepDays+' 天沒動靜的 '+n.old.size+' 個':''].filter(Boolean).join('、')
      +'。<button type="button" class="link">'+(all?'收起來':'一起顯示')+'</button></p>'); note.hidden=false;
  });
  note.addEventListener('click',function(ev){if(ev.target.closest('.noise button')){all=!all; CPRS.apply();}});
})();
