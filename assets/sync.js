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
