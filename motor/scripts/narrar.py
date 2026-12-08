"""Gera a narração do vídeo com as vozes grátis do Microsoft Edge (edge-tts).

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

Grava em out/:
  narracao.mp3   a voz do vídeo inteiro, separada (para usar em outro editor)
  legendas.srt   legendas frase por frase, já no tempo certo
  props.json     o pedido + a duração de cada cena (o Remotion lê este arquivo)
  notas.md       texto da página do Release, com as fontes

Pedido do tipo "voz" (modo Mídia do PocketCode): {"tipo": "voz", "titulo", "texto", "voz", "velocidade"}
vira só narracao.mp3 + legendas.srt + notas.md, sem vídeo.

Para testar sem internet: SEM_VOZ=1 cria silêncio no lugar da voz.
"""

import asyncio
import json
import math
import os
import re
import subprocess
import sys
from xml.sax.saxutils import escape

FPS = 30
PAUSA = 0.35  # segundos de respiro depois de cada fala (pouco, para o vídeo ter ritmo)
MIN_CENA = 2.0  # nenhuma cena fica menor que isso
FONTES_SEG = 5  # tela final com as fontes (sem voz; com falarFontes, o tempo da fala, se for maior)
VOZ_PADRAO = "pt-BR-FranciscaNeural"
PAUSA_FRASE = 0.35  # segundos de voz que ficam depois da última palavra de cada frase; com o silêncio inicial do trecho seguinte (~0,15 s), a pausa entre frases fica ~0,5 s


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


async def fala(texto, voz, velocidade, arq):
    """Gera o mp3 e devolve as palavras com início/fim em segundos (para a legenda animada)."""
    texto = sem_colchetes(texto) or "..."
    if os.environ.get("SEM_VOZ"):
        ditas = texto.split()
        seg = max(1.0, len(ditas) / 2.6)
        roda("ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=24000:cl=mono", "-t", f"{seg:.2f}", "-q:a", "9", arq)
        passo = seg / max(1, len(ditas))
        return [(i * passo, (i + 0.9) * passo, p) for i, p in enumerate(ditas)]

    pedacos = divide_texto(texto)
    for tentativa in range(3):
        try:
            return await _fala_trechos(pedacos, voz, velocidade, arq, ssml=True)
        except Exception as erro:  # a conexão com o Edge às vezes cai; tenta de novo
            print(f"Tentativa {tentativa + 1} falhou: {erro}", file=sys.stderr)
            await asyncio.sleep(3 * (tentativa + 1))
    # o serviço rejeitou o SSML (ou mudou o que aceita): gera com texto puro, como antes, sem perder o vídeo
    print("SSML rejeitado 3 vezes; gerando com texto puro.", file=sys.stderr)
    try:
        return await _fala_trechos(pedacos, voz, velocidade, arq, ssml=False)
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
    bruto = os.path.join(tmp, "voz.mp3")
    palavras = await fala(texto, voz, pedido.get("velocidade") or "+0%", bruto)
    roda("ffmpeg", "-y", "-i", bruto, "-c:a", "libmp3lame", "-b:a", "128k", os.path.join(pasta, "narracao.mp3"))
    grava_srt(pasta, blocos_legenda(palavras))
    with open(os.path.join(pasta, "notas.md"), "w", encoding="utf-8") as f:
        f.write(f"**{pedido.get('titulo') or 'Narração'}**\n\nVoz: {voz} · {duracao(bruto):.0f} s\n\n")
        f.write("Arquivos: `narracao.mp3` e `legendas.srt`.\n")
    print(f"Narração pronta: {duracao(bruto):.1f} s")


def url_bonita(u):
    """A API da Wikipédia (w/api.php?...titles=X) vira o link do artigo (wiki/X)."""
    import urllib.parse
    m = re.match(r"^https://([a-z]{2,3}\.wikipedia\.org)/w/api\.php\?.*[?&]titles=([^&]+)", u or "")
    return f"https://{m.group(1)}/wiki/{urllib.parse.unquote(m.group(2)).replace(' ', '_')}" if m else (u or "")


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
        partes.append("Fotos: " + "; ".join(f"{ft['autor']} ({ft['licenca']}, {ft.get('fonte') or 'Wikimedia Commons'})" for ft in fotos))
    sons = sons_do_pedido(pedido)
    if sons:
        partes.append("Sons: " + "; ".join(f"{s['autor']} ({s['licenca']}, Freesound)" for s in sons))
    tags = [t for t in (post.get("hashtags") or []) if isinstance(t, str) and t.startswith("#")]
    if tags:
        partes.append(" ".join(tags))
    return "\n\n".join(p for p in partes if p) + "\n"


async def principal(entrada, pasta):
    os.makedirs(pasta, exist_ok=True)
    tmp = os.path.join(pasta, "partes")
    os.makedirs(tmp, exist_ok=True)
    with open(entrada, encoding="utf-8") as f:
        pedido = json.load(f)
    if pedido.get("tipo") == "voz":
        return await so_voz(pedido, pasta, tmp)

    voz = pedido.get("voz") or VOZ_PADRAO
    velocidade = pedido.get("velocidade") or "+0%"
    cenas, partes, legendas = [], [], []
    relogio = 0.0

    for i, cena in enumerate(pedido["cenas"]):
        mp3 = os.path.join(tmp, f"cena{i}.mp3")
        palavras = await fala(cena["narracao"], voz, velocidade, mp3)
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
        print(f"Cena {i + 1}: {voz_seg:.1f}s de voz -> {exato:.1f}s no vídeo, {len(palavras)} palavras com tempo")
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
            await fala(texto_final, voz, velocidade, mp3)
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

    props = {**pedido, "voz": voz, "fps": FPS, "cenas": cenas, "fontesFrames": round(fontes_seg * FPS)}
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
        f.write(f"Duração: {relogio + fontes_seg:.0f} s · voz: {voz}\n\n### Fontes dos dados\n\n")
        for (fonte, url), rotulos in fontes.items():
            f.write(f"- [{fonte}]({url}): {', '.join(rotulos)}\n" if url else f"- {fonte}: {', '.join(rotulos)}\n")
        if not fontes:
            f.write("- nenhuma (sem dados conferidos)\n")
        fotos = fotos_do_pedido(pedido)
        if fotos:
            f.write("\n### Fotos\n\n")
            for ft in fotos:
                f.write(f"- [{ft['autor']}]({ft['pagina']}) · {ft['licenca']} · {ft.get('fonte') or 'Wikimedia Commons'}\n")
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
