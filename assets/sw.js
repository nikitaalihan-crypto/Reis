// Never store authenticated pages or form responses in offline storage.
self.addEventListener('fetch',event=>{
    if(event.request.mode==='navigate' && event.request.method==='GET'){
        event.respondWith(fetch(event.request).catch(()=>new Response(
            '<meta charset="utf-8"><meta name="viewport" content="width=device-width"><main style="font:18px system-ui;padding:8vw"><h1>Рейс</h1>Нет связи с ПК. Проверьте подключение и запуск сервера.<p><a href="/">Повторить</a></p></main>',
            {headers:{'Content-Type':'text/html;charset=utf-8'}})));
    }
});
