"""Shared demonstration server. The public listener always requires pairing."""
import sys
import re
import secrets
import subprocess
import threading
import time
import webbrowser

from app import ROOT, RejsServer, setup, document, e

sys.path.append(str(ROOT / "qr-lib.zip"))
LOCAL = "http://127.0.0.1:8020"
class Link:
    url = ""
    message = "Подключаемся к интернету…"
    key = secrets.token_hex(8)
    proc = None
    stop = threading.Event()

    def run(self, port):
        while not self.stop.is_set():
            try:
                args = ["ssh.exe","-nT","-o","BatchMode=yes","-o","ConnectTimeout=15",
                        "-o","ServerAliveInterval=20","-o","ServerAliveCountMax=3",
                        "-o","StrictHostKeyChecking=accept-new","-o","UserKnownHostsFile=./.reis-hosts",
                        "-o","IdentityAgent=none","-o","IdentityFile=none","-o","ExitOnForwardFailure=yes",
                        "-R",f"80:127.0.0.1:{port}","nokey@localhost.run"]
                with subprocess.Popen(args,cwd=ROOT,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,
                                      stdin=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW) as p:
                    self.proc = p
                    for line in p.stdout:
                        match = re.search(rb'https://[a-z0-9-]+(?:\.app)?\.(?:lhr\.life|localhost\.run)\b',line)
                        if match and b"tunneled" in line:
                            self.url = match.group().decode()
                            print("Телефон:",self.url,flush=True)
                        if self.stop.is_set():
                            p.terminate()
                            break
            except FileNotFoundError:
                self.message = "Не установлен клиент OpenSSH для Windows."
                return
            self.url = ""
            self.message = "Нет соединения с localhost.run. Повторяем подключение…"
            self.stop.wait(10)

    def panel(self):
        if not self.url:
            content = f'<meta http-equiv="refresh" content="4"><p>{self.message}</p>'
        else:
            import qrcode
            from qrcode.image.svg import SvgPathImage
            svg = qrcode.make(self.url + "/#join=" + self.key, image_factory=SvgPathImage).to_string().decode()
            content = f"""<div class="qr">{svg}</div><b>Код устройства</b><h2>{self.key}</h2>
            <p>{e(self.url)}</p><p>Отсканируйте QR-код камерой телефона. Если приложение снова попросит код, введите его вручную.</p>
            <p>iPhone · Safari → Поделиться → На экран «Домой».<br>Android · Chrome → меню → Добавить на главный экран.</p>
            <p>Код открывает все учебные роли. Не публикуйте его. При смене адреса обновите эту страницу.</p>"""
        return document("Подключить телефон",f'<body class="login"><main class="panel pair"><h1>Подключить телефон</h1>{content}<a href="/">Открыть кабинет</a></main></body>')

def main():
    db = ROOT / "demo.sqlite3"
    setup(db)
    link = Link()
    with RejsServer(("127.0.0.1",8020), db) as pc, RejsServer(("127.0.0.1",0), db) as mobile:
        pc.link = link
        mobile.pair_key = link.key
        mobile.sessions = pc.sessions
        threading.Thread(target=mobile.serve_forever,daemon=True).start()
        threading.Thread(target=link.run,args=(mobile.server_port,),daemon=True).start()
        print("Рейс · Оставьте это окно открытым. Остановка: Ctrl+C",flush=True)
        print(LOCAL + "/connect",flush=True)
        if "--quiet" not in sys.argv:
            webbrowser.open(LOCAL+"/connect")
        try:
            pc.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            link.stop.set()
            if link.proc and link.proc.poll() is None:
                link.proc.terminate()
            mobile.shutdown()

if __name__ == "__main__":
    main()

