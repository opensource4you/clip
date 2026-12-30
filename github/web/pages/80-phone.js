(function(){
  var people=document.querySelector('.people'), narrow=window.matchMedia('(max-width:1000px)');
  function fit(){people.open=!narrow.matches;} fit(); narrow.addEventListener('change',fit);
  people.addEventListener('click',function(ev){if(narrow.matches&&ev.target.closest('td a')) people.open=false;},true);
  CPRS.after(function(){people.querySelector('summary').textContent='依人看（'+Object.keys(CPRS.per).length+' 人）';});
  document.body.insertAdjacentHTML('beforeend','<button type="button" id="topb" aria-label="回到最上面">↑</button>');
  var b=document.getElementById('topb'); b.addEventListener('click',function(){window.scrollTo(0,0);});
  window.addEventListener('scroll',function(){b.classList.toggle('on',window.scrollY>1200);},{passive:true});
})();
