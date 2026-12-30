// 每一頁都有的：記在這個瀏覽器的設定、左上角的「說明」和顏色按鈕。
(function(){
  var $=function(i){return document.getElementById(i);}, root=document.documentElement, store={};
  CPRS.esc=function(s){return String(s).replace(/[&<>"']/g,function(c){return '&#'+c.charCodeAt(0)+';';});};
  CPRS.load=function(k){try{return localStorage.getItem('cprs.'+k);}catch(e){return store[k]||null;}};
  CPRS.save=function(k,v){store[k]=v; try{if(v) localStorage.setItem('cprs.'+k,v); else localStorage.removeItem('cprs.'+k);}catch(e){}};
  $('about-b').addEventListener('click',function(){$('about').showModal();});
  $('about').addEventListener('click',function(ev){if(ev.target===this) this.close();});
  var tb=$('theme'), modes=['auto','light','dark'], names={auto:'跟系統',light:'淺色',dark:'深色'};
  function cur(){return root.getAttribute('data-theme')||'auto';}
  function show(){tb.textContent=names[cur()];}
  tb.addEventListener('click',function(){
    var n=modes[(modes.indexOf(cur())+1)%3];
    if(n==='auto') root.removeAttribute('data-theme'); else root.setAttribute('data-theme',n);
    CPRS.save('theme',n==='auto'?'':n); show();
  });
  show();
})();
