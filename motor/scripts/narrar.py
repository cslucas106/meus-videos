"""Gera a narração do vídeo com as vozes grátis do Microsoft Edge (edge-tts)
ou com o Fish Audio, via o proxy /api/tts do app (quando o pedido pede Fish).

Uso: python scripts/narrar.py out/pedido.json out

Para cada cena: gera a fala, mede quanto tempo ela dura e define a duração da
cena no vídeo a partir disso. Assim a imagem e a voz ficam sincronizadas.

A fala vai como SSML (um documento <speak> por frase, com <prosody> na
velocidade do pedido) e uma frase por pedido: o serviço do Edge deixa ~0,9 s
de silêncio no fim de cada pedido, e o fim de cada trecho é cortado para a
pausa entre frases ficar ~0,5 s. Os tempos das palavras (legenda animada)
são deslocados pela duração medida de cada trecho cortado, então a legenda
continua no tempo certo.

Limite do serviço (medido em 2026-12-07): o endpoint de leitura em voz alta
só aceita <speak>/<voice>/<prosody>; <break>, <emphasis>, <say-as> e 3 ou
mais <prosody> no mesmo documento são rejeitados com erro 1007 ("SSML is
invalid"). Por isso não há <break> aqui: a pausa vem do pedido por frase.

Com o Fish (provedorVoz "fish" no pedido, vozFish com o reference_id ou
ausente para a voz padrão): cada pedaço vira um POST no proxy /api/tts, que
devolve o mp3 e os tempos por palavra; os tempos são validados contra a
duração medida do mp3 (tolerância 0,5 s) e a cauda de silêncio é cortada
igual à do Edge. Na primeira falha do Fish (proxy fora do ar, sem chave,
voz inválida, limite ou tempos inválidos), o resto da execução usa o Edge
e a cena que falhou já sai no Edge — o vídeo nunca trava por causa do Fish.
O proxy é chamado com o token de TTS_CALLER_KEY (variável de ambiente, só
para este processo); sem proxy ou sem token, tudo cai no Edge sozinho.

Grava em out/:
  narracao.mp3   a voz do vídeo inteiro, separada (para usar em outro editor)
  legendas.srt   legendas frase por frase, já no tempo certo
  props.json     o pedido + a duração de cada cena (o Remotion lê este arquivo)
  notas.md       texto da página do Release, com as fontes

Pedido do tipo "voz" (modo Mídia do PocketCode): {"tipo": "voz", "titulo", "texto", "voz", "velocidade",
"provedorVoz", "vozFish"} vira só narracao.mp3 + legendas.srt + notas.md, sem vídeo.

Pedido do tipo "trocar-narracao" (trocar só a voz de um vídeo que já existe): {"tipo": "trocar-narracao",
"origem": "video-<nome>-<n>", "duracoes": [...], "fontesSeg": 5, ...} gera a voz nova nas durações
originais das cenas (o vídeo já está desenhado; o juntar.py junta depois com o video-sem-audio.mp4
do Release original). A voz nova pode ser no máximo 25% mais lenta que a cena — acima disso, falha
em vez de dessincronizar. O pedido de troca é montado por scripts/troca.mjs a partir do props.json
ou do legendas.srt do Release original.

Para testar sem internet: SEM_VOZ=1 cria silêncio no lugar da voz.
"""

import asyncio
import base64
import json
import math
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from xml.sax.saxutils import escape

FPS = 30
PAUSA = 0.35  # segundos de respiro depois de cada fala (pouco, para o vídeo ter ritmo)
MIN_CENA = 2.0  # nenhuma cena fica menor que isso
FONTES_SEG = 5  # tela final com as fontes (sem voz; com falarFontes, o tempo da fala, se for maior)
VOZ_PADRAO = "pt-BR-FranciscaNeural"
PAUSA_FRASE = 0.35  # segundos de voz que ficam depois da última palavra de cada frase; com o silêncio inicial do trecho seguinte (~0,15 s), a pausa entre frases fica ~0,5 s
TTS_PROXY_URL_PADRAO = "https://pocket-code-ai.pages.dev/api/tts"  # o workflow passa TTS_PROXY_URL; sem ela, vale este endereço
UA_NAVEGADOR = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"  # o Cloudflare barra o UA padrão do urllib com 403 (error 1010, Browser Integrity Check); um UA de navegador passa
TTS_TIMEOUT_SEG = 60  # o proxy sugere 60 s por chamada (TTS demora; o passo do Actions tem 30 min de teto)
TOLERANCIA_TEMPOS = 0.5  # segundos: o fim da última palavra do Fish tem que ficar perto da duração medida do mp3
LIMITE_ATEMPO = 1.25  # troca de narração: a voz nova pode ser no máximo 25% mais lenta que a cena (atempo até 1.25)


class ErroFish(Exception):
    """O Fish (via proxy /api/tts) não entregou áudio+tempos usáveis: quem chama cai no Edge."""


_FISH_TRAVADO = None  # motivo da primeira falha do Fish nesta execução; None = o Fish ainda pode ser tentado


def fish_travado():
    """True depois da primeira falha do Fish: o resto da execução usa o Edge."""
    return _FISH_TRAVADO is not None


def trava_fish(motivo):
    """Trava (latch) por execução: a partir da primeira falha, não tenta o Fish de novo."""
    global _FISH_TRAVADO
    if _FISH_TRAVADO is None:
        _FISH_TRAVADO = str(motivo)
        print(f"Fish indisponível ({motivo}); o resto da narração sai no Edge.", file=sys.stderr)


def decide_provedor(provedor_pedido):
    """Fish só quando o pedido pediu fish e a trava ainda não entrou; o resto é Edge."""
    return "fish" if (provedor_pedido or "edge") == "fish" and not fish_travado() else "edge"


def provedor_efetivo(usados, pedido):
    """O que de fato narrou o vídeo: fish, edge ou misto (a trava entrou no meio)."""
    if not usados:
        return pedido or "edge"
    if all(u == "fish" for u in usados):
        return "fish"
    if all(u == "edge" for u in usados):
        return "edge"
    return "misto"


def nome_voz_legivel(voz_edge, provedor, ref=None):
    """O que vai no notas.md: 'Antonio (Edge)', 'Fish (voz padrão)' ou o misto, com o motivo da queda."""
    if provedor == "fish":
        return f"Fish ({ref or 'voz padrão'})"
    if provedor == "misto":
        return f"Fish ({ref or 'voz padrão'}) e {voz_edge} (Edge — Fish indisponível: {_FISH_TRAVADO})"
    if fish_travado():
        return f"{voz_edge} (Edge — Fish indisponível: {_FISH_TRAVADO})"
    return f"{voz_edge} (Edge)"


def roda(*args):
    subprocess.run(args, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


def duracao(arq):
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", arq],
        check=True, capture_output=True, text=True,
    )
    return float(r.stdout.strip())


def sem_colchetes(texto):
    """Tira indicações entre colchetes, como [raivoso] ou [sussurrando]: as vozes do Edge não têm emoção e liam o colchete como texto."""
    return re.sub(r"\s{2,}", " ", re.sub(r"\[[^\]]*\]", " ", str(texto or ""))).strip()


def divide_frases(texto):
    """Divide a narração em frases: fim de frase (. ! ? …) seguido de espaço.
    O ponto de número (2.428.708) não divide, porque não vem seguido de espaço."""
    return [f for f in re.split(r"(?<=[.!?…])\s+", (texto or "").strip()) if f]


def voz_ssml(voz):
    """Nome da voz no formato que o serviço espera: espelha o TTSConfig do
    edge-tts 7.3.1 (data_classes.py): "pt-BR-FranciscaNeural" vira
    "Microsoft Server Speech Text to Speech Voice (pt-BR, FranciscaNeural)".
    Voz fora do padrão (sem -Neural) passa como está. Função pura (sem
    edge-tts) para o teste rodar no CI, onde o pacote não está instalado."""
    m = re.match(r"^([a-z]{2,})-([A-Z]{2,})-(.+Neural)$", voz or "")
    if not m:
        return voz
    lang, regiao, nome = m.group(1), m.group(2), m.group(3)
    if "-" in nome:
        regiao = f"{regiao}-{nome[:nome.find('-')]}"
        nome = nome[nome.find("-") + 1:]
    return f"Microsoft Server Speech Text to Speech Voice ({lang}-{regiao}, {nome})"


def ssml_de(texto, voz, velocidade="+0%", pitch="+0Hz"):
    """Monta o SSML de um trecho: <speak><voice><prosody rate pitch volume>.
    O texto é escapado antes de virar SSML, para `<`/`&` do roteiro não
    virarem tag. O pitch fica em +0Hz: nenhum desvio fixo foi medido como
    melhor, e mudar às cegas seria enfeite."""
    return (
        "<speak version='1.0' xmlns='http://www.w3.org/2001/10/synthesis' xml:lang='en-US'>"
        f"<voice name='{voz_ssml(voz)}'>"
        f"<prosody pitch='{pitch}' rate='{velocidade}' volume='+0%'>"
        f"{escape(texto)}</prosody></voice></speak>"
    )


def divide_texto(texto, max_bytes=3500):
    """Divide o texto em pedaços de até max_bytes, cortando entre frases e, se
    uma frase sozinha passar do limite, na vírgula e depois entre palavras.
    Cada pedaço vira um pedido SSML (a pausa entre pedidos é a pausa entre frases).
    Uma cena tem no máximo 600 letras, então o corte no meio da frase só
    acontece no modo Mídia (texto de até 3000 letras)."""

    def corta_em(pedaco, sep):
        partes, atual = [], ""
        for p in pedaco.split(sep):
            junto = p if not atual else atual + sep + p
            if len(junto.encode("utf-8")) > max_bytes and atual:
                partes.append(atual + sep)  # o separador fica no fim do pedaço (a vírgula não some)
                atual = p
            else:
                atual = junto
        if atual:
            partes.append(atual)
        return partes

    pedacos = []
    for frase in divide_frases(texto):
        for p in corta_em(frase, ", "):
            pedacos.extend(corta_em(p, " ") if len(p.encode("utf-8")) > max_bytes else [p])
    return [p for p in pedacos if p]


async def _sintetiza(pedaco, voz, velocidade, arq, ssml):
    """Um pedido ao Edge: SSML pronto (ssml=True) ou texto puro (ssml=False, o
    edge-tts embrulha como sempre). Devolve as palavras com início/fim em
    segundos, relativos ao trecho.

    O edge-tts 7.3.1 (fixo no instala.sh) escapa o texto e embrulha tudo em
    <speak><voice><prosody>; mandar SSML próprio só funciona passando o
    documento pronto por cima do mkssml dele. O desvio só vale para o
    documento <speak> e é desfeito no finally, então o resto do programa
    (e outros usos do edge-tts) não muda."""
    import edge_tts
    import edge_tts.communicate as _com

    original = _com.mkssml
    if ssml:
        doc = ssml_de(pedaco, voz, velocidade)

        def _mkssml(tc, texto):
            if isinstance(texto, str) and texto.lstrip().startswith("<speak"):
                return texto
            return original(tc, texto)

        _com.mkssml = _mkssml
        textos = [doc]
    else:
        textos = [escape(pedaco)]
    try:
        com = edge_tts.Communicate(pedaco, voz, rate=velocidade, boundary="WordBoundary")
        com.texts = textos
        frases = []
        with open(arq, "wb") as f:
            async for parte in com.stream():
                if parte["type"] == "audio":
                    f.write(parte["data"])
                elif parte["type"] in ("SentenceBoundary", "WordBoundary"):
                    ini = parte["offset"] / 1e7
                    frases.append((ini, ini + parte["duration"] / 1e7, parte["text"]))
        return frases or [(0.0, duracao(arq), pedaco)]
    finally:
        _com.mkssml = original


async def _fala_trechos(pedacos, voz, velocidade, arq, ssml):
    """Sintetiza cada pedaço (um pedido por frase), corta a cauda de silêncio
    de cada trecho e junta tudo no mp3 final. Devolve as palavras com início/fim
    em segundos, já no tempo do mp3 final (deslocadas pela duração medida de
    cada trecho cortado)."""
    base = arq[:-4] if arq.endswith(".mp3") else arq
    palavras, partes = [], []
    relogio = 0.0
    for i, pedaco in enumerate(pedacos):
        bruto = f"{base}-trecho{i}.mp3"
        ditas = await _sintetiza(pedaco, voz, velocidade, bruto, ssml)
        # corta a cauda de silêncio do pedido: deixa PAUSA_FRASE depois da última palavra
        fim_voz = ditas[-1][1] if ditas else 0.0
        corte = f"{base}-trecho{i}-corto.mp3"
        alvo = min(fim_voz + PAUSA_FRASE, duracao(bruto))
        roda("ffmpeg", "-y", "-i", bruto, "-t", f"{alvo:.3f}", "-c:a", "libmp3lame", "-b:a", "128k", corte)
        seg = duracao(corte)
        for ini, fim, txt in ditas:
            palavras.append((relogio + ini, relogio + min(fim, seg), txt))
        partes.append(corte)
        relogio += seg
    lista = f"{base}-lista.txt"
    with open(lista, "w", encoding="utf-8") as f:
        for p in partes:
            f.write(f"file '{os.path.abspath(p)}'\n")
    roda("ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", lista, "-c:a", "libmp3lame", "-b:a", "128k", arq)
    return palavras or [(0.0, duracao(arq), " ".join(pedacos))]


def velocidade_para_speed(velocidade="+0%"):
    """'+10%' -> 1.1, '-5%' -> 0.95: o proxy recebe speed numérico (0,5 a 2,0).
    Função pura, para o teste rodar sem rede."""
    m = re.match(r"^([+-])(\d{1,2})%$", (velocidade or "+0%").strip())
    if not m:
        return 1.0
    pct = int(m.group(2)) * (1 if m.group(1) == "+" else -1)
    return round(min(2.0, max(0.5, 1 + pct / 100)), 3)


def segmentos_para_palavras(segments):
    """segments do Fish [{text, start, end}] -> [(ini, fim, texto), ...] no
    formato do Edge. Descarta segmento vazio, só pontuação ou sem tempo válido
    (o Fish não devolve tempos para eles). O texto do segmento vai como está:
    ele cobre a palavra escrita, mesmo quando a fala normaliza números
    ("2022" falado como "dois mil e vinte e dois"). Função pura."""
    palavras = []
    for s in segments or []:
        txt = str(s.get("text") or "").strip()
        if not txt or re.fullmatch(r"[^\w]+", txt):
            continue
        try:
            ini, fim = float(s["start"]), float(s["end"])
        except (TypeError, ValueError, KeyError):
            continue
        if fim <= ini:
            continue
        palavras.append((ini, fim, txt))
    return palavras


def tempos_validos(palavras, duracao_medida, tolerancia=TOLERANCIA_TEMPOS):
    """O fim da última palavra tem que ficar perto da duração medida do mp3.
    Se divergir (ou não houver palavra nenhuma), o pedaço é refeito no Edge."""
    if not palavras:
        return False
    return abs(palavras[-1][1] - duracao_medida) <= tolerancia


def detalhe_erro_proxy(e):
    """Lê o corpo de um HTTPError do proxy e devolve ': <mensagem>' com o
    campo error do JSON, ou '' quando não há corpo/mensagem. O proxy devolve
    502 com {error: ...} dizendo o que o Fish respondeu; sem o detalhe, o
    vídeo só registra o código. Nunca inclui cabeçalhos nem segredos."""
    try:
        corpo = e.read()
    except Exception:
        return ''
    if not corpo:
        return ''
    try:
        dados = json.loads(corpo.decode('utf-8'))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return ''
    msg = dados.get('error') if isinstance(dados, dict) else None
    return f": {msg}" if msg else ''


def chama_proxy_fish(texto, ref, speed):
    """POST /api/tts -> (audio_bytes, segments, duration_s). ErroFish em
    qualquer falha: HTTP 4xx/5xx, timeout, JSON inválido ou resposta sem áudio.
    No HTTPError, a mensagem carrega o campo error do proxy (o que o Fish
    respondeu), para o log dizer o motivo e não só o código.
    O token vai no cabeçalho X-Video-Token (variável de ambiente
    TTS_CALLER_KEY) e nunca aparece em log nem em mensagem de erro; sem token,
    o proxy responde 401 e quem chama cai no Edge. O pedido leva User-Agent de
    navegador (UA_NAVEGADOR): o Cloudflare barra o UA padrão do urllib com 403
    antes de chegar à Function. Só urllib da stdlib."""
    url = os.environ.get("TTS_PROXY_URL") or TTS_PROXY_URL_PADRAO
    corpo = {"text": texto, "speed": speed, "language": "pt-BR"}
    if ref:
        corpo["reference_id"] = ref
    req = urllib.request.Request(
        url,
        data=json.dumps(corpo).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": UA_NAVEGADOR},
        method="POST",
    )
    token = os.environ.get("TTS_CALLER_KEY")
    if token:
        req.add_header("X-Video-Token", token)
    try:
        with urllib.request.urlopen(req, timeout=TTS_TIMEOUT_SEG) as resp:
            dados = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise ErroFish(f"proxy respondeu HTTP {e.code}{detalhe_erro_proxy(e)}") from e
    except (urllib.error.URLError, TimeoutError, UnicodeDecodeError, json.JSONDecodeError) as e:
        raise ErroFish(f"não consegui falar com o proxy: {e}") from e
    if not dados.get("ok") or not dados.get("audio_base64"):
        raise ErroFish(f"proxy respondeu sem áudio ({dados.get('error') or 'resposta inválida'})")
    try:
        audio = base64.b64decode(dados["audio_base64"], validate=True)
    except Exception as e:
        raise ErroFish("áudio do proxy não é base64 válido") from e
    return audio, dados.get("segments") or [], dados.get("duration_s")


def _sintetiza_fish(pedaco, ref, velocidade, arq):
    """Um pedido ao proxy: recebe mp3 + segmentos, valida os tempos contra a
    duração medida e devolve as palavras relativas ao trecho. ErroFish se o
    proxy falhar ou os tempos não baterem (quem chama refaz no Edge)."""
    audio, segments, _dur = chama_proxy_fish(pedaco, ref, velocidade_para_speed(velocidade))
    with open(arq, "wb") as f:
        f.write(audio)
    palavras = segmentos_para_palavras(segments)
    if not tempos_validos(palavras, duracao(arq)):
        raise ErroFish("tempos do Fish não batem com a duração do áudio")
    return palavras


async def _fala_trechos_fish(pedacos, ref, velocidade, arq):
    """Espelho de _fala_trechos para o Fish: um pedido ao proxy por pedaço,
    corta a cauda de silêncio igual (PAUSA_FRASE depois da última palavra) e
    junta tudo no mp3 final. ErroFish no primeiro pedaço que falhar."""
    base = arq[:-4] if arq.endswith(".mp3") else arq
    palavras, partes = [], []
    relogio = 0.0
    for i, pedaco in enumerate(pedacos):
        bruto = f"{base}-trecho{i}.mp3"
        ditas = _sintetiza_fish(pedaco, ref, velocidade, bruto)
        # corta a cauda de silêncio do pedido: deixa PAUSA_FRASE depois da última palavra
        fim_voz = ditas[-1][1] if ditas else 0.0
        corte = f"{base}-trecho{i}-corto.mp3"
        alvo = min(fim_voz + PAUSA_FRASE, duracao(bruto))
        roda("ffmpeg", "-y", "-i", bruto, "-t", f"{alvo:.3f}", "-c:a", "libmp3lame", "-b:a", "128k", corte)
        seg = duracao(corte)
        for ini, fim, txt in ditas:
            palavras.append((relogio + ini, relogio + min(fim, seg), txt))
        partes.append(corte)
        relogio += seg
    lista = f"{base}-lista.txt"
    with open(lista, "w", encoding="utf-8") as f:
        for p in partes:
            f.write(f"file '{os.path.abspath(p)}'\n")
    roda("ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", lista, "-c:a", "libmp3lame", "-b:a", "128k", arq)
    return palavras or [(0.0, duracao(arq), " ".join(pedacos))]


async def fala(texto, voz, velocidade, arq, provedor="edge", ref=None):
    """Gera o mp3 e devolve (palavras, provedor_usado): as palavras com
    início/fim em segundos (para a legenda animada) e "fish" ou "edge"
    conforme o que de fato narrou. Com provedor "fish", a primeira falha do
    Fish trava o resto da execução no Edge — e a cena que falhou já sai no
    Edge, na hora. `voz` é a voz do Edge (o fallback); `ref` é o reference_id
    da voz do Fish (None = voz padrão do Fish)."""
    texto = sem_colchetes(texto) or "..."
    if os.environ.get("SEM_VOZ"):
        ditas = texto.split()
        seg = max(1.0, len(ditas) / 2.6)
        roda("ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=24000:cl=mono", "-t", f"{seg:.2f}", "-q:a", "9", arq)
        passo = seg / max(1, len(ditas))
        return [(i * passo, (i + 0.9) * passo, p) for i, p in enumerate(ditas)], "edge"

    pedacos = divide_texto(texto)
    if decide_provedor(provedor) == "fish":
        try:
            return await _fala_trechos_fish(pedacos, ref, velocidade, arq), "fish"
        except Exception as erro:  # qualquer falha do caminho Fish trava o resto no Edge
            trava_fish(erro)
    for tentativa in range(3):
        try:
            return await _fala_trechos(pedacos, voz, velocidade, arq, ssml=True), "edge"
        except Exception as erro:  # a conexão com o Edge às vezes cai; tenta de novo
            print(f"Tentativa {tentativa + 1} falhou: {erro}", file=sys.stderr)
            await asyncio.sleep(3 * (tentativa + 1))
    # o serviço rejeitou o SSML (ou mudou o que aceita): gera com texto puro, como antes, sem perder o vídeo
    print("SSML rejeitado 3 vezes; gerando com texto puro.", file=sys.stderr)
    try:
        return await _fala_trechos(pedacos, voz, velocidade, arq, ssml=False), "edge"
    except Exception as erro:
        raise SystemExit(f"Não consegui gerar a voz depois de 3 tentativas. ({erro})")


def tempo_srt(s):
    ms = int(round(s * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    seg, ms = divmod(ms, 1000)
    return f"{h:02}:{m:02}:{seg:02},{ms:03}"


def blocos_legenda(palavras, max_palavras=7, folga=0.35):
    """Junta palavras em linhas de legenda: até 7 palavras, quebrando em pausa ou pontuação."""
    linhas, atual = [], []
    for ini, fim, txt in palavras:
        if atual and (len(atual) >= max_palavras or ini - atual[-1][1] > folga):
            linhas.append(atual)
            atual = []
        atual.append((ini, fim, txt))
        if txt.rstrip()[-1:] in ".!?;:":
            linhas.append(atual)
            atual = []
    if atual:
        linhas.append(atual)
    return [(l[0][0], l[-1][1], " ".join(p[2] for p in l)) for l in linhas]


def silencio(arq, seg):
    roda("ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=24000:cl=mono", "-t", f"{seg:.3f}", arq)


def grava_srt(pasta, legendas):
    with open(os.path.join(pasta, "legendas.srt"), "w", encoding="utf-8") as f:
        for n, (ini, fim, txt) in enumerate(legendas, 1):
            f.write(f"{n}\n{tempo_srt(ini)} --> {tempo_srt(fim)}\n{txt}\n\n")


async def so_voz(pedido, pasta, tmp):
    texto = sem_colchetes(pedido.get("texto"))
    if not texto or len(texto) > 3000:
        raise SystemExit("O texto da narração precisa ter de 1 a 3000 letras.")
    voz = pedido.get("voz") or VOZ_PADRAO
    provedor = pedido.get("provedorVoz") or "edge"
    ref = pedido.get("vozFish")
    bruto = os.path.join(tmp, "voz.mp3")
    palavras, usado = await fala(texto, voz, pedido.get("velocidade") or "+0%", bruto, provedor, ref)
    roda("ffmpeg", "-y", "-i", bruto, "-c:a", "libmp3lame", "-b:a", "128k", os.path.join(pasta, "narracao.mp3"))
    grava_srt(pasta, blocos_legenda(palavras))
    with open(os.path.join(pasta, "notas.md"), "w", encoding="utf-8") as f:
        f.write(f"**{pedido.get('titulo') or 'Narração'}**\n\nVoz: {nome_voz_legivel(voz, usado, ref)} · {duracao(bruto):.0f} s\n\n")
        f.write("Arquivos: `narracao.mp3` e `legendas.srt`.\n")
    print(f"Narração pronta: {duracao(bruto):.1f} s")


def url_bonita(u):
    """A API da Wikipédia (w/api.php?...titles=X) vira o link do artigo (wiki/X)."""
    import urllib.parse
    m = re.match(r"^https://([a-z]{2,3}\.wikipedia\.org)/w/api\.php\?.*[?&]titles=([^&]+)", u or "")
    return f"https://{m.group(1)}/wiki/{urllib.parse.unquote(m.group(2)).replace(' ', '_')}" if m else (u or "")


def licenca_credito(ft):
    """Licença que vai no crédito; vazia ou a frase antiga do Brave não aparece."""
    lic = str(ft.get("licenca") or "").strip()
    return "" if lic.lower() == "confira a licença na fonte" else lic


def fotos_do_pedido(pedido):
    """Fotos do Commons que entraram no vídeo (uma vez cada), para o crédito."""
    vistas, out = set(), []
    for c in pedido.get("cenas", []):
        ft = c.get("foto")
        if ft and c.get("imagem") and ft.get("pagina") not in vistas:
            vistas.add(ft.get("pagina"))
            out.append(ft)
    return out


def sons_do_pedido(pedido):
    """Sons de ambiente do Freesound que entraram no vídeo (uma vez cada), para o crédito."""
    vistos, out = set(), []
    for c in pedido.get("cenas", []):
        s = c.get("som")
        if s and c.get("somArquivo") and s.get("pagina") not in vistos:
            vistos.add(s.get("pagina"))
            out.append(s)
    return out


def nomes_das_fontes(pedido):
    """Instituições das fontes (o que vem antes do "·": "IBGE · Censo 2022" -> IBGE), uma vez cada, na ordem da tabela,
    para falar no fim do vídeo."""
    vistos = []
    for d in pedido.get("dados", []):
        if (d.get("url") or d.get("manual")) and d.get("fonte"):
            nome = re.split(r"\s*·\s*", str(d["fonte"]).strip())[0]
            if nome not in vistos:
                vistos.append(nome)
    return vistos


def tem_tela_final(pedido):
    """A tela final existe se mostra as fontes ou, no roteiro livre, o aviso de IA."""
    return pedido.get("mostrarFontes") is not False or (bool(pedido.get("livre")) and pedido.get("avisoIA") is not False)


def fala_final(pedido):
    """O que a voz diz na tela final (falarFontes): o aviso de IA (roteiro livre) e as fontes. Vazio = tela sem voz."""
    if not pedido.get("falarFontes") or not tem_tela_final(pedido):
        return ""
    partes = []
    if pedido.get("livre") and pedido.get("avisoIA") is not False:
        partes.append("Texto escrito com inteligência artificial.")
    nomes = nomes_das_fontes(pedido) if pedido.get("mostrarFontes") is not False else []
    if nomes:
        lista = nomes[0] if len(nomes) == 1 else ", ".join(nomes[:-1]) + " e " + nomes[-1]
        partes.append(f"Fontes: {lista}.")
    return " ".join(partes)


def texto_do_post(pedido, fontes):
    """Kit para postar: o texto do post (escrito pela IA e conferido), as fontes e as hashtags, pronto para copiar."""
    post = pedido.get("post") or {}
    partes = [str(post.get("texto") or pedido.get("titulo") or "").strip()]
    if pedido.get("livre") and pedido.get("avisoIA") is not False:
        partes.append("✍️ Texto escrito com IA, sem fonte conferida." if not fontes else "✍️ Texto escrito com IA; só as datas e os números foram conferidos.")
    if fontes:
        partes.append("Fontes: " + "; ".join(sorted({fonte for (fonte, _url) in fontes})))
    fotos = fotos_do_pedido(pedido)
    if fotos:
        partes.append("Fotos: " + "; ".join(f"{ft['autor']} ({', '.join(x for x in [licenca_credito(ft), ft.get('fonte') or 'Wikimedia Commons'] if x)})" for ft in fotos))
    sons = sons_do_pedido(pedido)
    if sons:
        partes.append("Sons: " + "; ".join(f"{s['autor']} ({s['licenca']}, Freesound)" for s in sons))
    tags = [t for t in (post.get("hashtags") or []) if isinstance(t, str) and t.startswith("#")]
    if tags:
        partes.append(" ".join(tags))
    return "\n\n".join(p for p in partes if p) + "\n"


def fator_ajuste(voz_seg, alvo):
    """Quanto acelerar a voz nova para caber na cena: None se já cabe (só preencher
    com silêncio), o tempo do atempo se for preciso acelerar dentro do limite
    (a voz nova pode ser no máximo 25% mais lenta que a cena), ValueError se passar
    do limite — nunca gera vídeo dessincronizado. Função pura."""
    if voz_seg <= alvo:
        return None
    tempo = voz_seg / alvo
    if tempo <= LIMITE_ATEMPO:
        return tempo
    raise ValueError(
        f"a voz nova tem {voz_seg:.1f} s e a cena só tem {alvo:.1f} s "
        f"({(tempo - 1) * 100:.0f}% mais lenta; o limite é 25%)"
    )


def escala_palavras(palavras, fator):
    """Multiplica os tempos das palavras pelo fator (o atempo encurtou o áudio:
    o fator é medido — duração depois do atempo / duração antes — não o teórico).
    O texto não muda. Função pura."""
    return [(round(a * fator, 3), round(b * fator, 3), t) for a, b, t in palavras]


def ajusta_voz(arq, voz_seg, alvo, tmp, nome):
    """Ajusta o mp3 da voz ao tempo fixo da cena (ou da tela final) e grava o wav
    de 24 kHz mono. Devolve (fator, wav): o fator medido do atempo (None quando a
    voz cabe e só preencheu com silêncio) e o caminho do wav. ValueError se a voz
    é mais de 25% mais lenta que o alvo (nunca gera vídeo dessincronizado)."""
    tempo = fator_ajuste(voz_seg, alvo)
    wav = os.path.join(tmp, f"{nome}.wav")
    if tempo is None:
        roda("ffmpeg", "-y", "-i", arq, "-af", f"apad=whole_dur={alvo:.3f}", "-t", f"{alvo:.3f}", "-ar", "24000", "-ac", "1", wav)
        return None, wav
    ajustado = os.path.join(tmp, f"{nome}-ajustado.mp3")
    roda("ffmpeg", "-y", "-i", arq, "-af", f"atempo={tempo:.4f}", "-c:a", "libmp3lame", "-b:a", "128k", ajustado)
    fator = duracao(ajustado) / voz_seg  # medido, não o teórico: o atempo arredonda
    roda("ffmpeg", "-y", "-i", ajustado, "-af", f"apad=whole_dur={alvo:.3f}", "-t", f"{alvo:.3f}", "-ar", "24000", "-ac", "1", wav)
    return fator, wav


async def principal_troca(pedido, pasta):
    """Troca só a narração de um vídeo que já existe: a voz nova tem de caber nas
    durações originais das cenas (o vídeo já está desenhado; o juntar.py junta
    depois com o video-sem-audio.mp4 do Release original). Se a voz nova for mais
    de 25% mais lenta que a cena, falha em vez de dessincronizar. Espelho do
    principal(), com as durações fixas em vez de medidas da voz."""
    os.makedirs(pasta, exist_ok=True)
    tmp = os.path.join(pasta, "partes")
    os.makedirs(tmp, exist_ok=True)
    duracoes = pedido.get("duracoes")
    cenas_pedido = pedido.get("cenas") or []
    if not isinstance(duracoes, list) or len(duracoes) != len(cenas_pedido):
        raise SystemExit("Troca de narração: duracoes precisa ter uma duração por cena.")
    for i, d in enumerate(duracoes):
        if isinstance(d, bool) or not isinstance(d, (int, float)) or not 2 <= d <= 180:
            raise SystemExit(f"Troca de narração: a duração da cena {i + 1} é inválida ({d}).")
    fontes_seg = pedido.get("fontesSeg")
    if isinstance(fontes_seg, bool) or not isinstance(fontes_seg, (int, float)) or fontes_seg < 0:
        raise SystemExit("Troca de narração: fontesSeg precisa ser um número maior ou igual a 0.")
    fontes_seg = float(fontes_seg)

    voz = pedido.get("voz") or VOZ_PADRAO
    velocidade = pedido.get("velocidade") or "+0%"
    provedor = pedido.get("provedorVoz") or "edge"
    ref = pedido.get("vozFish")
    cenas, partes, legendas = [], [], []
    usados = []  # o provedor que de fato narrou cada fala ("fish" ou "edge")
    relogio = 0.0

    for i, cena in enumerate(cenas_pedido):
        alvo = float(duracoes[i])
        mp3 = os.path.join(tmp, f"cena{i}.mp3")
        palavras, usado = await fala(cena["narracao"], voz, velocidade, mp3, provedor, ref)
        usados.append(usado)
        voz_seg = duracao(mp3)
        try:
            fator, wav = ajusta_voz(mp3, voz_seg, alvo, tmp, f"cena{i}")
        except ValueError as erro:
            raise SystemExit(
                f"Cena {i + 1}: {erro} Gere o vídeo de novo com a voz nova ou escolha uma voz mais rápida."
            ) from erro
        if fator is not None:
            palavras = escala_palavras(palavras, fator)
        partes.append(wav)
        for ini, fim, txt in blocos_legenda(palavras):
            legendas.append((relogio + ini, relogio + min(fim, alvo), txt.strip()))
        # os frames são os do original (round recupera o frame exato: a duração veio de frames/FPS)
        nova = {**cena, "frames": round(alvo * FPS), "palavras": [[round(a, 3), round(min(b, alvo), 3), t] for a, b, t in palavras]}
        cenas.append(nova)
        print(f"Cena {i + 1} ({usado}): {voz_seg:.1f}s de voz -> {alvo:.1f}s no vídeo, {len(palavras)} palavras com tempo")
        if not palavras:
            print(f"Aviso: a cena {i + 1} veio sem o tempo das palavras; ela fica sem legenda animada.")
        relogio += alvo

    # tela final: só existe se o vídeo original tinha (fontesSeg > 0); sem ela, não inventa voz nenhuma
    if fontes_seg > 0:
        final = os.path.join(tmp, "fontes.wav")
        texto_final = fala_final(pedido)
        if texto_final:
            mp3 = os.path.join(tmp, "fontes.mp3")
            _palavras_final, usado = await fala(texto_final, voz, velocidade, mp3, provedor, ref)
            usados.append(usado)
            voz_seg = duracao(mp3)
            try:
                _fator, final = ajusta_voz(mp3, voz_seg, fontes_seg, tmp, "fontes")
            except ValueError as erro:
                raise SystemExit(
                    f"Tela final: {erro} Gere o vídeo de novo com a voz nova ou escolha uma voz mais rápida."
                ) from erro
            print(f"Tela final com voz: {texto_final} ({fontes_seg:.1f}s)")
        else:
            silencio(final, fontes_seg)
        partes.append(final)

    lista = os.path.join(tmp, "lista.txt")
    with open(lista, "w", encoding="utf-8") as f:
        for p in partes:
            f.write(f"file '{os.path.abspath(p)}'\n")
    roda("ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", lista, "-c:a", "libmp3lame", "-b:a", "128k", os.path.join(pasta, "narracao.mp3"))

    grava_srt(pasta, legendas)

    efetivo = provedor_efetivo(usados, provedor)
    props = {**pedido, "voz": voz, "provedorVoz": efetivo, "vozFish": ref or None, "fps": FPS, "cenas": cenas, "fontesFrames": round(fontes_seg * FPS)}
    with open(os.path.join(pasta, "props.json"), "w", encoding="utf-8") as f:
        json.dump(props, f, ensure_ascii=False, indent=2)

    fontes = {}
    for d in pedido.get("dados", []):
        if d.get("url") or d.get("manual"):
            fontes.setdefault((d["fonte"], url_bonita(d.get("url"))), []).append(
                d["rotulo"] + (" (informado por quem fez o vídeo)" if d.get("manual") else "")
            )
    with open(os.path.join(pasta, "notas.md"), "w", encoding="utf-8") as f:
        f.write(f"**{pedido['titulo']}**\n\n")
        if pedido.get("livre"):
            f.write("✍️ **Roteiro livre: texto escrito com IA, sem fonte conferida.** Só as datas e os números listados abaixo foram conferidos.\n\n")
        f.write(f"Duração: {relogio + fontes_seg:.0f} s · voz: {nome_voz_legivel(voz, efetivo, ref)}\n\n")
        f.write(f"Troca de narração do vídeo {pedido.get('origem')}: cenas e imagens iguais às do original; só a voz mudou.\n\n")
        f.write("### Fontes dos dados\n\n")
        for (fonte, url), rotulos in fontes.items():
            f.write(f"- [{fonte}]({url}): {', '.join(rotulos)}\n" if url else f"- {fonte}: {', '.join(rotulos)}\n")
        if not fontes:
            f.write("- nenhuma (sem dados conferidos)\n")
        fotos = fotos_do_pedido(pedido)
        if fotos:
            f.write("\n### Fotos\n\n")
            for ft in fotos:
                f.write(f"- [{ft['autor']}]({ft['pagina']}){' · ' + licenca_credito(ft) if licenca_credito(ft) else ''} · {ft.get('fonte') or 'Wikimedia Commons'}\n")
        sons = sons_do_pedido(pedido)
        if sons:
            f.write("\n### Sons de ambiente (Freesound)\n\n")
            for so in sons:
                f.write(f"- [{so.get('titulo') or 'som'}]({so['pagina']}) · {so['autor']} · {so['licenca']}\n")
        f.write("\nArquivos: `video.mp4` (com narração), `video-sem-audio.mp4`, `narracao.mp3`, `legendas.srt`")
        f.write(", `capa.jpg` e `post.txt` (texto pronto para postar).\n" if pedido.get("post") else " e `capa.jpg`.\n")
    # kit para postar: só quando o pedido tem post (a pessoa pode desligar o post e as hashtags no app)
    if pedido.get("post"):
        with open(os.path.join(pasta, "post.txt"), "w", encoding="utf-8") as f:
            f.write(texto_do_post(pedido, fontes))
    print(f"Narração pronta: {relogio + fontes_seg:.1f} s no total (troca de narração do vídeo {pedido.get('origem')})")


async def principal(entrada, pasta):
    os.makedirs(pasta, exist_ok=True)
    tmp = os.path.join(pasta, "partes")
    os.makedirs(tmp, exist_ok=True)
    with open(entrada, encoding="utf-8") as f:
        pedido = json.load(f)
    if pedido.get("tipo") == "voz":
        return await so_voz(pedido, pasta, tmp)
    if pedido.get("tipo") == "trocar-narracao":
        return await principal_troca(pedido, pasta)

    voz = pedido.get("voz") or VOZ_PADRAO
    velocidade = pedido.get("velocidade") or "+0%"
    provedor = pedido.get("provedorVoz") or "edge"
    ref = pedido.get("vozFish")
    cenas, partes, legendas = [], [], []
    usados = []  # o provedor que de fato narrou cada fala ("fish" ou "edge")
    relogio = 0.0

    for i, cena in enumerate(pedido["cenas"]):
        mp3 = os.path.join(tmp, f"cena{i}.mp3")
        palavras, usado = await fala(cena["narracao"], voz, velocidade, mp3, provedor, ref)
        usados.append(usado)
        voz_seg = duracao(mp3)
        frames = math.ceil(max(MIN_CENA, voz_seg + PAUSA) * FPS)
        exato = frames / FPS
        wav = os.path.join(tmp, f"cena{i}.wav")
        roda("ffmpeg", "-y", "-i", mp3, "-af", f"apad=whole_dur={exato:.3f}", "-t", f"{exato:.3f}", "-ar", "24000", "-ac", "1", wav)
        partes.append(wav)
        for ini, fim, txt in blocos_legenda(palavras):
            legendas.append((relogio + ini, relogio + min(fim, exato), txt.strip()))
        nova = {**cena, "frames": frames, "palavras": [[round(a, 3), round(min(b, exato), 3), t] for a, b, t in palavras]}
        # imagem de fundo: o workflow copia videos/<nome>/fundos/ para public/fundos/; sem o arquivo, a cena segue sem imagem
        if nova.get("imagem") and not os.path.exists(os.path.join("public", "fundos", os.path.basename(nova["imagem"]))):
            print(f"Aviso: a imagem {nova['imagem']} não chegou; a cena {i + 1} fica sem fundo.")
            nova.pop("imagem")
        cenas.append(nova)
        print(f"Cena {i + 1} ({usado}): {voz_seg:.1f}s de voz -> {exato:.1f}s no vídeo, {len(palavras)} palavras com tempo")
        if not palavras:
            print(f"Aviso: a cena {i + 1} veio sem o tempo das palavras; ela fica sem legenda animada.")
        relogio += exato

    # tela final: fontes e/ou aviso de IA (com falarFontes, a voz lê); sem nenhuma das duas, o vídeo acaba na última cena
    fontes_seg = 0.0
    if tem_tela_final(pedido):
        final = os.path.join(tmp, "fontes.wav")
        texto_final = fala_final(pedido)
        if texto_final:
            mp3 = os.path.join(tmp, "fontes.mp3")
            _palavras_final, usado = await fala(texto_final, voz, velocidade, mp3, provedor, ref)
            usados.append(usado)
            fontes_seg = math.ceil(max(FONTES_SEG, duracao(mp3) + 0.8) * FPS) / FPS
            roda("ffmpeg", "-y", "-i", mp3, "-af", f"apad=whole_dur={fontes_seg:.3f}", "-t", f"{fontes_seg:.3f}", "-ar", "24000", "-ac", "1", final)
            print(f"Tela final com voz: {texto_final} ({fontes_seg:.1f}s)")
        else:
            fontes_seg = float(FONTES_SEG)
            silencio(final, FONTES_SEG)
        partes.append(final)

    lista = os.path.join(tmp, "lista.txt")
    with open(lista, "w", encoding="utf-8") as f:
        for p in partes:
            f.write(f"file '{os.path.abspath(p)}'\n")
    roda("ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", lista, "-c:a", "libmp3lame", "-b:a", "128k", os.path.join(pasta, "narracao.mp3"))

    grava_srt(pasta, legendas)

    efetivo = provedor_efetivo(usados, provedor)
    props = {**pedido, "voz": voz, "provedorVoz": efetivo, "vozFish": ref or None, "fps": FPS, "cenas": cenas, "fontesFrames": round(fontes_seg * FPS)}
    with open(os.path.join(pasta, "props.json"), "w", encoding="utf-8") as f:
        json.dump(props, f, ensure_ascii=False, indent=2)

    fontes = {}
    for d in pedido.get("dados", []):
        if d.get("url") or d.get("manual"):
            fontes.setdefault((d["fonte"], url_bonita(d.get("url"))), []).append(
                d["rotulo"] + (" (informado por quem fez o vídeo)" if d.get("manual") else "")
            )
    with open(os.path.join(pasta, "notas.md"), "w", encoding="utf-8") as f:
        f.write(f"**{pedido['titulo']}**\n\n")
        if pedido.get("livre"):
            f.write("✍️ **Roteiro livre: texto escrito com IA, sem fonte conferida.** Só as datas e os números listados abaixo foram conferidos.\n\n")
        f.write(f"Duração: {relogio + fontes_seg:.0f} s · voz: {nome_voz_legivel(voz, efetivo, ref)}\n\n### Fontes dos dados\n\n")
        for (fonte, url), rotulos in fontes.items():
            f.write(f"- [{fonte}]({url}): {', '.join(rotulos)}\n" if url else f"- {fonte}: {', '.join(rotulos)}\n")
        if not fontes:
            f.write("- nenhuma (sem dados conferidos)\n")
        fotos = fotos_do_pedido(pedido)
        if fotos:
            f.write("\n### Fotos\n\n")
            for ft in fotos:
                f.write(f"- [{ft['autor']}]({ft['pagina']}){' · ' + licenca_credito(ft) if licenca_credito(ft) else ''} · {ft.get('fonte') or 'Wikimedia Commons'}\n")
        sons = sons_do_pedido(pedido)
        if sons:
            f.write("\n### Sons de ambiente (Freesound)\n\n")
            for so in sons:
                f.write(f"- [{so.get('titulo') or 'som'}]({so['pagina']}) · {so['autor']} · {so['licenca']}\n")
        f.write("\nArquivos: `video.mp4` (com narração), `video-sem-audio.mp4`, `narracao.mp3`, `legendas.srt`")
        f.write(", `capa.jpg` e `post.txt` (texto pronto para postar).\n" if pedido.get("post") else " e `capa.jpg`.\n")
    # kit para postar: só quando o pedido tem post (a pessoa pode desligar o post e as hashtags no app)
    if pedido.get("post"):
        with open(os.path.join(pasta, "post.txt"), "w", encoding="utf-8") as f:
            f.write(texto_do_post(pedido, fontes))
    print(f"Narração pronta: {relogio + fontes_seg:.1f} s no total")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("Uso: python scripts/narrar.py out/pedido.json out")
    asyncio.run(principal(sys.argv[1], sys.argv[2]))

