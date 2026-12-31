// Review 頁的「該看的」和「看過的」：換邊時帶著選的專案、人和搜尋，不用重選。
(function(){
  var links=document.querySelectorAll('nav.sides a:not([aria-current])'); if(!links.length) return;
  CPRS.after(function(){
    var u=new URLSearchParams(); [['repo',document.getElementById('repo').value],['q',document.getElementById('q').value.trim()],['who',CPRS.who()]].forEach(function(k){if(k[1]) u.set(k[0],k[1]);});
    if(String(u)&&CPRS.flat) u.set('view','queue');
    links.forEach(function(a){a.href=a.getAttribute('href').split('?')[0]+(String(u)?'?'+u:'');});
  });
})();
