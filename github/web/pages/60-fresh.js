// 「幾分鐘前更新」，太久沒更新就明講；開著沒關的分頁，有新資料時問要不要重新載入。
(function(){
  var t=document.getElementById('built'), at=new Date(t.dateTime), abs=t.textContent.replace('generated ','').replace(' (Taipei)','');
  function ago(){
    var m=Math.max(0,Math.round((Date.now()-at)/60000));
    t.textContent=(m<1?'剛剛':m<60?m+' 分鐘前':m<2880?Math.floor(m/60)+' 小時前':Math.floor(m/1440)+' 天前')+'更新（'+abs.slice(5)+'）'; t.title='台北時間 '+abs;
    var old=document.getElementById('stale'), limit=CPRS.mode==='open'?720:840;   // GitHub 的排程一天約 4 次，隔 11 小時還算正常；已 merge 和看過的每 2 小時才重抓
    if(m>=limit&&!old) document.getElementById('main').insertAdjacentHTML('afterbegin','<div id="stale" role="status">這頁超過 '+Math.floor(m/60)+' 小時沒更新了，看到的可能是舊的。通常是 GitHub Actions 排隊或失敗，可以<a href="https://github.com/opensource4you/clip/actions/workflows/community-prs.yml" target="_blank" rel="noopener">到這裡看</a>。</div>');
  }
  ago(); setInterval(ago,60000);
  var asked=Date.now(), mine=Date.parse(document.lastModified);
  document.addEventListener('visibilitychange',function(){
    if(document.hidden||Date.now()-asked<300000||document.getElementById('reload')) return; asked=Date.now(); ago();
    fetch(location.pathname,{method:'HEAD',cache:'no-store'}).then(function(r){
      var now=Date.parse(r.headers.get('last-modified')); if(!r.ok||!(now-mine>60000)) return;
      document.body.insertAdjacentHTML('beforeend','<button type="button" id="reload">有新資料，重新載入</button>');
      document.getElementById('reload').addEventListener('click',function(){location.reload();});
    }).catch(function(){});
  });
})();
