"""Capta: baixador local de vídeos de redes sociais em MP4 ou MP3, com transcrição - uso educativo."""
import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import ProxyHandler, build_opener

import imageio_ffmpeg
import yt_dlp

BASE = Path(__file__).resolve().parent
DOWNLOADS = BASE / "downloads"
BIN = BASE / "bin"
MODELOS = BASE / "modelos"
IDIOMAS = ("", "pt", "en", "es")
PRECISAO = ("small", "medium", "large-v3-turbo")
COOKIES = BASE / "cookies.txt"  # opcional, para sites que pedem login
HOST, PORT = "127.0.0.1", 8765  # só este computador acessa
ANSI = re.compile(r"\x1b\[[0-9;]*m")

tarefas = {}
trava = threading.Lock()


def preparar_ferramentas():
    """Deixa o FFmpeg (e o Deno, exigido pelo YouTube) prontos para o yt-dlp."""
    BIN.mkdir(exist_ok=True)
    DOWNLOADS.mkdir(exist_ok=True)
    destino = BIN / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
    if not destino.exists():
        shutil.copy2(imageio_ffmpeg.get_ffmpeg_exe(), destino)
    caminhos = [str(BIN)]
    try:
        import deno
        caminhos.append(str(Path(deno.find_deno_bin()).parent))
    except Exception:
        print("Aviso: Deno não encontrado; downloads do YouTube podem falhar.")
    os.environ["PATH"] = os.pathsep.join(caminhos + [os.environ.get("PATH", "")])
    return destino


def url_valida(url):
    """Aceita qualquer link público http(s); recusa o próprio PC e a rede local."""
    try:
        p = urlparse(url)
        host = p.hostname or ""
        if p.scheme not in ("http", "https") or "." not in host and ":" not in host:
            return False
        enderecos = socket.getaddrinfo(host, p.port or 443, type=socket.SOCK_STREAM)
        return all(ipaddress.ip_address(e[4][0].split("%")[0]).is_global for e in enderecos)
    except (ValueError, OSError):
        return False


def montar_opcoes(url, formato, qualidade, ffmpeg, gancho, gancho_pp, pasta=None):
    opcoes = {
        "outtmpl": str((pasta or DOWNLOADS) / "%(title).80s [%(id)s].%(ext)s"),
        "noplaylist": True,
        "windowsfilenames": True,
        "ffmpeg_location": str(ffmpeg),
        "progress_hooks": [gancho],
        "postprocessor_hooks": [gancho_pp],
        "quiet": True,
        "noprogress": True,
        "overwrites": True,
    }
    if formato == "mp3":
        opcoes["format"] = "bestaudio/best"
        opcoes["postprocessors"] = [
            {"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "192"}
        ]
    elif formato == "txt":
        opcoes["format"] = "bestaudio/best"
    else:
        limite = f"[height<=?{qualidade}]" if qualidade else ""
        opcoes["format"] = f"bv*{limite}+ba/b{limite}/bv*+ba/b"
        # prioriza H.264 + AAC, que toca em qualquer celular, TV ou PC
        opcoes["format_sort"] = ["vcodec:h264", "res", "acodec:aac"]
        opcoes["merge_output_format"] = "mp4"
        opcoes["postprocessors"] = [{"key": "FFmpegVideoConvertor", "preferedformat": "mp4"}]
    if COOKIES.exists():
        opcoes["cookiefile"] = str(COOKIES)
    return opcoes


def pede_login(texto):
    baixo = texto.lower()
    sinais = ("login", "log in", "logged", "cookies", "sign in", "private", "rate-limit",
              "registered users", "403", "confirm your age")
    return any(s in baixo for s in sinais)


def traduzir_erro(texto):
    texto = ANSI.sub("", texto).replace("ERROR: ", "")
    baixo = texto.lower()
    if "firefox" in baixo and ("cookie" in baixo and ("could not find" in baixo or "database" in baixo)):
        dica = "Não encontrei o login do Firefox. Instale o Firefox, entre na sua conta no site e tente de novo."
    elif pede_login(texto):
        dica = ("O site pediu login, o conteúdo é privado ou há limite de acessos. Entre na sua conta "
                "pelo Firefox e marque 'Usar meu login do Firefox'.")
    elif "unsupported url" in baixo:
        dica = "Este site ou tipo de link não é suportado. Use o link direto do vídeo."
    elif "drm" in baixo:
        dica = "Este conteúdo é protegido (DRM) e não pode ser baixado."
    elif "unavailable" in baixo or "404" in baixo:
        dica = "Vídeo indisponível ou link errado."
    else:
        dica = "Não foi possível concluir. Rode o atualizar.bat e tente de novo."
    return f"{dica}\nDetalhe: {texto[:300]}"


modelo_atual = (None, None)  # (nome, modelo) para não recarregar a cada uso


def carregar_modelo(nome):
    global modelo_atual
    if modelo_atual[0] != nome:
        from faster_whisper import WhisperModel

        modelo_atual = (None, None)
        modelo = WhisperModel(nome, device="cpu", compute_type="int8", download_root=str(MODELOS))
        modelo_atual = (nome, modelo)
    return modelo_atual[1]


def marca_srt(segundos):
    ms = int(round(segundos * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02}:{m:02}:{s:02},{ms:03}"


def transcrever(tarefa, audio, nome_modelo, idioma, termos):
    tarefa.update(estado="carregando modelo", progresso=0)
    modelo = carregar_modelo(nome_modelo)
    tarefa["estado"] = "transcrevendo"
    segmentos, info = modelo.transcribe(
        str(audio),
        language=idioma or None,
        vad_filter=True,  # pula silêncios
        initial_prompt=f"Termos usados: {termos}." if termos else None,
    )
    linhas, legendas = [], []
    for s in segmentos:
        texto = s.text.strip()
        linhas.append(texto)
        legendas.append(f"{len(linhas)}\n{marca_srt(s.start)} --> {marca_srt(s.end)}\n{texto}\n")
        tarefa["texto"] = "\n".join(linhas)
        if info.duration:
            tarefa["progresso"] = min(99, int(s.end * 100 / info.duration))
    if not linhas:
        raise RuntimeError("Nenhuma fala foi identificada no áudio.")
    # utf-8-sig mantém os acentos corretos no Bloco de Notas
    for ext, conteudo in (("txt", tarefa["texto"]), ("srt", "\n".join(legendas))):
        destino = DOWNLOADS / f"{audio.stem}.{ext}"
        destino.write_text(conteudo, encoding="utf-8-sig")
        tarefa["arquivos"].append(destino.name)


def baixar(tid, url, formato, qualidade, ffmpeg, modelo="small", idioma="", termos="", usar_login=False):
    tarefa = tarefas[tid]

    def gancho(d):
        if d["status"] == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            if total:
                tarefa["progresso"] = min(99, int(d.get("downloaded_bytes", 0) * 100 / total))
            tarefa["estado"] = "baixando"

    def gancho_pp(d):
        if d["status"] == "started":
            tarefa["estado"] = "convertendo"
        caminho = d.get("info_dict", {}).get("filepath")
        if formato != "txt" and d["status"] == "finished" and d["postprocessor"] == "MoveFiles" and caminho:
            nome = Path(caminho).name
            if nome not in tarefa["arquivos"]:
                tarefa["arquivos"].append(nome)

    try:
        with trava, tempfile.TemporaryDirectory() as temp:  # uma tarefa por vez
            # na transcrição o áudio é temporário e apagado ao final
            pasta = Path(temp) if formato == "txt" else DOWNLOADS
            opcoes = montar_opcoes(url, formato, qualidade, ffmpeg, gancho, gancho_pp, pasta)
            try:
                with yt_dlp.YoutubeDL(opcoes) as ydl:
                    ydl.download([url])
            except yt_dlp.utils.DownloadError as e:
                # só lê o login do navegador se você autorizou e o site pediu
                if not (usar_login and pede_login(str(e))):
                    raise
                tarefa.update(estado="usando login", progresso=0)
                # os cookies ficam só na memória: sem "cookiefile", nada é gravado
                opcoes.pop("cookiefile", None)
                opcoes["cookiesfrombrowser"] = ("firefox",)
                with yt_dlp.YoutubeDL(opcoes) as ydl:
                    ydl.download([url])
            if formato == "txt":
                audios = sorted(p for p in pasta.iterdir() if p.is_file())
                if not audios:
                    raise RuntimeError("Nenhum vídeo encontrado neste link.")
                tarefa["arquivos"] = []
                textos = []
                for audio in audios:
                    transcrever(tarefa, audio, modelo, idioma, termos)
                    textos.append(tarefa["texto"])
                tarefa["texto"] = "\n\n".join(textos)
        if not tarefa["arquivos"]:
            raise RuntimeError("Nenhum vídeo encontrado neste link.")
        tarefa.update(estado="pronto", progresso=100)
    except Exception as e:
        tarefa.update(estado="erro", erro=traduzir_erro(str(e)))


class Servidor(BaseHTTPRequestHandler):
    ffmpeg = None

    def log_message(self, *args):
        pass

    def host_ok(self):
        # bloqueia DNS rebinding
        return self.headers.get("Host") in (f"127.0.0.1:{PORT}", f"localhost:{PORT}")

    def enviar(self, codigo, corpo, tipo="application/json"):
        if isinstance(corpo, dict):
            corpo = json.dumps(corpo).encode()
        self.send_response(codigo)
        self.send_header("Content-Type", tipo + "; charset=utf-8")
        self.send_header("Content-Length", str(len(corpo)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(corpo)

    def do_GET(self):
        if not self.host_ok():
            return self.enviar(403, {"erro": "Acesso negado"})
        caminho = urlparse(self.path).path
        if caminho == "/":
            return self.enviar(200, (BASE / "index.html").read_bytes(), "text/html")
        if caminho.startswith("/api/status/"):
            tarefa = tarefas.get(caminho.rsplit("/", 1)[1])
            return self.enviar(200, tarefa) if tarefa else self.enviar(404, {"erro": "Não encontrado"})
        self.enviar(404, {"erro": "Não encontrado"})

    def do_POST(self):
        # exigir JSON impede que outro site dispare downloads (CSRF)
        if not self.host_ok() or self.headers.get("Content-Type") != "application/json":
            return self.enviar(403, {"erro": "Acesso negado"})
        try:
            tamanho = int(self.headers.get("Content-Length", 0))
            if not 0 <= tamanho <= 8192:
                raise ValueError
            dados = json.loads(self.rfile.read(tamanho) or b"{}")
            assert isinstance(dados, dict)
        except (ValueError, AssertionError):
            return self.enviar(400, {"erro": "Pedido inválido"})
        if self.path == "/api/pasta":
            if os.name == "nt":
                os.startfile(DOWNLOADS)
            else:
                webbrowser.open(DOWNLOADS.as_uri())
            return self.enviar(200, {"ok": True})
        if self.path != "/api/baixar":
            return self.enviar(404, {"erro": "Não encontrado"})
        url = str(dados.get("url", "")).strip()
        formato = dados.get("formato")
        qualidade = str(dados.get("qualidade", ""))
        if not url_valida(url):
            return self.enviar(400, {"erro": "Link inválido ou sem conexão. Cole o endereço completo, começando com https://"})
        modelo = dados.get("modelo", "small")
        idioma = dados.get("idioma", "")
        termos = str(dados.get("termos", "")).strip()[:300]
        if modelo not in PRECISAO or idioma not in IDIOMAS:
            return self.enviar(400, {"erro": "Opção inválida."})
        if formato not in ("mp4", "mp3", "txt") or qualidade not in ("", "1080", "720", "480"):
            return self.enviar(400, {"erro": "Opção inválida."})
        usar_login = dados.get("usarLogin") is True
        tid = uuid.uuid4().hex
        tarefas[tid] = {"estado": "na fila", "progresso": 0, "arquivos": [], "erro": "", "texto": ""}
        threading.Thread(target=baixar, args=(tid, url, formato, qualidade, self.ffmpeg, modelo, idioma, termos, usar_login), daemon=True).start()
        self.enviar(200, {"id": tid})


def abrir_janela(endereco):
    """Abre em janela própria (Edge ou Chrome); se não achar, usa o navegador padrão."""
    if os.name == "nt":
        bases = [os.environ.get(v) for v in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA")]
        for exe in (r"Microsoft\Edge\Application\msedge.exe", r"Google\Chrome\Application\chrome.exe"):
            for base in filter(None, bases):
                caminho = Path(base) / exe
                if caminho.exists():
                    subprocess.Popen([str(caminho), f"--app={endereco}", "--window-size=700,900"])
                    return
    webbrowser.open(endereco)


def main():
    Servidor.ffmpeg = preparar_ferramentas()
    endereco = f"http://{HOST}:{PORT}"

    class Unico(ThreadingHTTPServer):
        # no Windows, impede duas cópias do app na mesma porta
        allow_reuse_address = os.name != "nt"

    try:
        servidor = Unico((HOST, PORT), Servidor)
    except OSError:
        try:  # confirma que quem está na porta é o próprio Capta
            local = build_opener(ProxyHandler({}))
            aberto = b"<title>Capta</title>" in local.open(endereco, timeout=3).read()
        except OSError:
            aberto = False
        if not aberto:
            sys.exit(f"A porta {PORT} está em uso por outro programa (ou pela versão antiga).")
        return abrir_janela(endereco)
    print(f"Capta rodando em {endereco}\nMantenha esta janela aberta. Feche-a para encerrar.")
    if "--sem-navegador" not in sys.argv:
        threading.Timer(1, abrir_janela, [endereco]).start()
    try:
        servidor.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
