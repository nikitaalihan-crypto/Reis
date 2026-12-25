if ('serviceWorker' in navigator && !document.querySelector('form[action="/pair"]')) navigator.serviceWorker.register('/sw.js').catch(()=>{});
const join = location.hash.match(/^#join=([a-f0-9]{16})$/);
const pairing = document.querySelector('form[action="/pair"]');
if(join) {
    history.replaceState(null,'',location.pathname);
    if(pairing){pairing.elements.key.value=join[1];pairing.submit()}
}
const state = document.querySelector('#sync');
if(state){
    let dirty = false, running = false, leaving = false;
    const original = document.querySelector('main').innerHTML;
    document.addEventListener('input',()=>dirty=true);
    document.addEventListener('submit',()=>leaving=true);
    const safe = ['/', '/requests','/admin','/trips','/cards'].includes(location.pathname)
      && !new URLSearchParams(location.search).has('id') && !document.querySelector('.alerts');
    async function check(){
        if(document.hidden||running||leaving)return;
        running=true;
        const ctrl=new AbortController(), timer=setTimeout(()=>ctrl.abort(),25000);
        try{
            const res=await fetch(safe?location.href:'/',{cache:'no-store',signal:ctrl.signal});
            if(!res.ok)throw Error();
            const doc=new DOMParser().parseFromString(await res.text(),'text/html');
            if(!doc.querySelector('#sync')){
                if(doc.querySelector('form[action="/login"],form[action="/pair"]'))location.replace('/');
                else throw Error();
                return;
            }
            const changed=safe&&doc.querySelector('main').innerHTML!==original;
            if(changed&&!document.querySelector("details[open]")&&!dirty&&!leaving&&!document.activeElement?.matches('input,textarea,select')){
                location.replace(location.href);return;
            }
            state.textContent=changed?'Есть изменения':'На связи';
            state.dataset.live='yes';
        }catch{state.textContent='Нет связи';state.dataset.live='no'}
        finally{running=false;clearTimeout(timer)}
    }
    setInterval(check,5000);
    document.addEventListener('visibilitychange',check);
    window.addEventListener('pageshow',()=>{leaving=false;check()});
    window.addEventListener('online',check);
}

document.querySelectorAll('.theme-switch').forEach(button=>button.onclick=()=>{
    const root=document.documentElement;
    root.dataset.theme=root.dataset.theme==='light'?'dark':'light';
    try{localStorage.reisTheme=root.dataset.theme}catch{}
});
const password=document.querySelector('.login input[type=password]');
if(password){
    const wrapper=document.createElement('span');
    wrapper.className='password-box';
    password.replaceWith(wrapper);
    const toggle=document.createElement('button');
    toggle.type='button';
    toggle.textContent='Показать';
    toggle.setAttribute('aria-label','Показать пароль');
    toggle.onclick=()=>{
        password.type=password.type==='password'?'text':'password';
        toggle.textContent=password.type==='password'?'Показать':'Скрыть';
        toggle.setAttribute('aria-label',toggle.textContent+' пароль');
    };
    wrapper.append(password,toggle);
}
function showOpening(){
    if((!password&&!document.body.matches('.app'))||document.querySelector('.alerts')||
       matchMedia('(prefers-reduced-motion: reduce)').matches)return;
    try{
        if(sessionStorage.getItem('reis-opening'))return;
        sessionStorage.setItem('reis-opening','1');
    }catch{return}
    const opening=document.createElement('div');
    opening.className='opening';
    opening.setAttribute('aria-hidden','true');
    opening.innerHTML='<div><svg viewBox="0 0 84 84" fill="none" stroke="currentColor" stroke-width="8" stroke-linecap="round" stroke-linejoin="round"><path pathLength="100" d="M12 71L68 15M23 15H68V60"/></svg><strong>Рейс<span>.</span></strong></div>';
    const close=()=>{opening.remove();document.removeEventListener('keydown',close)};
    opening.onclick=close;
    document.addEventListener('keydown',close);
    document.body.append(opening);
    setTimeout(close,1750);
}
showOpening();
