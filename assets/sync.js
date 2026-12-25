if ('serviceWorker' in navigator && !document.querySelector('form[action="/pair"]')) navigator.serviceWorker.register('/sw.js').catch(()=>{});
const join = location.hash.match(/^#join=([a-f0-9]{16})$/);
const pairing = document.querySelector('form[action="/pair"]');
if(join) {
    history.replaceState(null,'',location.pathname);
    if(pairing){pairing.elements.key.value=join[1];pairing.submit()}
}
// The site uses no-referrer. Mark only the next in-app navigation.
const navKey='reis-internal-navigation';
function markNavigation(){
    try{sessionStorage.setItem(navKey,String(Date.now()))}catch{}
}
function internalNavigation(){
    const type=performance.getEntriesByType('navigation')[0]?.type;
    let marked=0;
    try{
        marked=Number(sessionStorage.getItem(navKey));
        sessionStorage.removeItem(navKey);
    }catch{}
    return type==='back_forward'||(type!=='reload'&&Date.now()-marked<15000);
}
const internal=internalNavigation();
window.addEventListener('click',event=>{
    const a=event.target.closest('a[href]');
    if(!a||event.defaultPrevented||event.button!==0||event.ctrlKey||event.metaKey||
       event.shiftKey||event.altKey||a.target||a.download||a.origin!==location.origin)return;
    if(a.pathname!==location.pathname||a.search!==location.search||!a.hash)markNavigation();
});
window.addEventListener('submit',event=>{
    if(!event.defaultPrevented&&!event.target.target)markNavigation();
});
function refreshPage(url){
    markNavigation();
    location.replace(url);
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
                if(doc.querySelector('form[action="/login"],form[action="/pair"]'))refreshPage('/');
                else throw Error();
                return;
            }
            const changed=safe&&doc.querySelector('main').innerHTML!==original;
            if(changed&&!document.querySelector("details[open]")&&!dirty&&!leaving&&!document.activeElement?.matches('input,textarea,select')){
                refreshPage(location.href);return;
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
    if(internal)return;
    if(document.hidden){
        const onVisible=()=>{
            if(document.hidden)return;
            document.removeEventListener('visibilitychange',onVisible);
            showOpening();
        };
        document.addEventListener('visibilitychange',onVisible);
        return;
    }
    const opening=document.createElement('div');
    opening.className='opening';
    opening.setAttribute('aria-hidden','true');
    opening.innerHTML='<div><svg viewBox="0 0 84 84" fill="none" stroke="currentColor" stroke-width="8" stroke-linecap="round" stroke-linejoin="round"><path pathLength="100" d="M12 71L68 15M23 15H68V60"/></svg><strong>Рейс<span>.</span></strong></div>';
    const routes={
        north:[
            'M-8 177 C103 191 68 87 169 91 S276 65 298 -9',
            'M-8 125 C53 140 70 53 131 55 S206 53 233 -9',
            'M-8 223 C118 237 112 121 201 131 S325 96 337 -9'
        ],
        south:[
            'M-8 146 C75 186 121 138 133 89 S191 44 227 -9',
            'M-8 98 C91 138 60 41 139 -9',
            'M-8 205 C96 229 144 186 178 122 S290 101 320 -9'
        ]
    };
    for(const [corner,paths] of Object.entries(routes)){
        const tracks=paths.map(d=>`<path d="${d}" pathLength="100"/>`).join('');
        opening.insertAdjacentHTML('beforeend',`<svg class="route-lines ${corner}" viewBox="0 0 340 240" fill="none" stroke="currentColor" stroke-linecap="round"><g opacity=".14">${tracks}</g><g class="runners">${tracks}</g></svg>`);
    }
    const close=()=>{opening.remove();document.removeEventListener('keydown',close)};
    opening.onclick=close;
    document.addEventListener('keydown',close);
    window.addEventListener('pagehide',close,{once:true});
    document.body.append(opening);
    opening.addEventListener('animationend',event=>{
        if(event.target===opening && event.animationName==='leaveIntro')close();
    });
    setTimeout(close,2900);
}
showOpening();

// Highlight outstanding fields only when turning a request into a trip.
const assignment=document.querySelector('form[action="/trips/save"] input[name="request_id"]')?.form;
if(assignment){
    const inputs=[...assignment.querySelectorAll('.form-grid input, .form-grid select')];
    const summary=document.createElement('p');
    summary.className='assignment-progress';
    summary.setAttribute('role','status');
    assignment.prepend(summary);
    for(const input of inputs)input.required=true;
    function updateAssignment(){
        let missing=0;
        for(const input of inputs){
            const empty=!input.value.trim();
            if(empty)missing++;
            input.closest('label').classList.toggle('needs-value',empty);
            if(input.type==='text')input.setCustomValidity(empty?'Заполните поле.':'');
        }
        const text=missing?'Осталось заполнить полей: '+missing:'Все обязательные поля заполнены';
        if(summary.textContent!==text)summary.textContent=text;
        summary.classList.toggle('complete',!missing);
    }
    assignment.addEventListener('input',updateAssignment);
    assignment.addEventListener('change',updateAssignment);
    window.addEventListener('pageshow',updateAssignment);
    updateAssignment();
}
