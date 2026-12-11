"""Junta imagem e som: cria a trilha e os efeitos (se o pedido pedir), abaixa a música, os efeitos e os sons de
ambiente quando a voz fala, põe os sons de ambiente das cenas (Freesound, out/sons/som-N.mp3, normalizados,
em estéreo e em loop com crossfade quando são mais curtos que a cena) e grava o video.mp4.

Uso: python scripts/juntar.py out
Lê out/props.json, out/narracao.mp3 e out/video-sem-audio.mp4. Grava out/video.mp4 e, com música, out/trilha.mp3.
"""

import json
import os
import subprocess
import sys

AQUI = os.path.dirname(os.path.abspath(__file__))


def roda(*args):
    subprocess.run(args, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


def duracao(arq):
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", arq],
        check=True, capture_output=True, text=True,
    )
    return float(r.stdout.strip())


VOLUME_PADRAO = 50  # % do volume da trilha (musicaVolume no pedido)
VOLUME_EFEITOS = 0.18  # ganho base dos efeitos sonoros (antes 0.30, alto demais perto da voz do Fish)
# o mesmo abaixamento da música: a voz fala, o som abaixa; na pausa, volta
SIDECHAIN_VOZ = "sidechaincompress=threshold=0.03:ratio=4:attack=20:release=400"
# ambiente abaixa menos (ratio menor): ele já toca baixinho, é só não competir com a voz
SIDECHAIN_AMBIENTE = "sidechaincompress=threshold=0.03:ratio=2.5:attack=20:release=400"
# cada prévia do Freesound vem num volume; o loudnorm põe todas no mesmo patamar (-20 LUFS)
# antes do ganho escolhido (sonsVolume) e do ducking, para o volume da tela significar o mesmo
NORMALIZA_AMBIENTE = "loudnorm=I=-20:TP=-2:LRA=11"


def ganho_trilha(volume):
    """musicaVolume (0 a 100) -> ganho da trilha antes de abaixar na voz. 50% = 0,30 (antes era fixo em 0,20, e abaixava muito)."""
    try:
        v = max(0, min(100, int(volume)))
    except (TypeError, ValueError):
        v = VOLUME_PADRAO
    return round(0.6 * v / 100, 3)


def ganho_ambiente(volume):
    """sonsVolume (0 a 100, padrão 50) -> ganho dos sons de ambiente. 50% = 0,32: baixinho, por baixo da voz."""
    try:
        v = max(0, min(100, int(volume)))
    except (TypeError, ValueError):
        v = VOLUME_PADRAO
    return round(0.64 * v / 100, 3)


def sons_das_cenas(props, pasta):
    """[(arquivo, início em s, duração da cena em s, duração do som em s)] dos sons de ambiente
    (cena.somArquivo) que chegaram em <pasta>/sons/. A duração do som decide o loop com crossfade."""
    fps = props.get("fps") or 30
    out, inicio = [], 0.0
    for i, c in enumerate(props.get("cenas") or []):
        dur = (c.get("frames") or 4 * fps) / fps
        nome = c.get("somArquivo")
        if nome:
            arq = os.path.join(pasta, "sons", os.path.basename(str(nome)))
            if os.path.exists(arq):
                try:
                    dur_som = duracao(arq)
                except Exception:
                    dur_som = 0.0
                out.append((arq, round(inicio, 3), round(dur, 3), round(dur_som, 3)))
            else:
                print(f"Aviso: o som {nome} da cena {i + 1} não chegou; a cena fica sem som de ambiente.")
        inicio += dur
    return out


def copias_ambiente(dur, dur_som):
    """Quantas cópias do som entram no filtro e o crossfade entre elas (s).
    Som que cobre a cena (ou duração desconhecida): 1 cópia, sem loop. Som curto: cópias
    suficientes para cobrir a cena, emendadas com crossfade (sem clique na emenda)."""
    if not dur_som or dur_som >= dur:
        return 1, 0.0
    xfade = round(min(1.0, dur_som * 0.25), 3)
    passo = max(0.1, dur_som - xfade)
    copias = int(-(-dur // passo)) + 1  # teto(dur/passo) + margem
    return min(copias, 40), xfade


def filtro_ambiente(ks, inicio, dur, i, ganho, dur_som=0.0, xfade=0.0):
    """Um som de ambiente a partir das entradas ks (1 ou mais cópias do mesmo arquivo):
    emenda as cópias com crossfade quando o som é mais curto que a cena, corta na duração da
    cena, normaliza o volume (loudnorm), mantém estéreo, entra e sai devagar e começa junto
    com a cena. O ducking sob a voz é aplicado depois, no filtro_mistura."""
    if isinstance(ks, int):
        ks = [ks]
    partes = []
    atual = None
    for j, k in enumerate(ks):
        rotulo = f"amb{i}c{j}"
        partes.append(f"[{k}:a]aresample=44100,aformat=channel_layouts=stereo,asetpts=PTS-STARTPTS[{rotulo}]")
        if atual is None:
            atual = rotulo
        else:
            emenda = f"amb{i}x{j}"
            partes.append(f"[{atual}][{rotulo}]acrossfade=d={xfade:.3f}:c1=tri:c2=tri[{emenda}]")
            atual = emenda
    saida = max(0.0, dur - 0.8)
    atraso = int(round(inicio * 1000))
    partes.append(
        f"[{atual}]atrim=0:{dur:.3f},asetpts=PTS-STARTPTS,{NORMALIZA_AMBIENTE},aresample=44100,"
        f"atrim=0:{dur:.3f},asetpts=PTS-STARTPTS,"
        f"afade=t=in:d=0.4,afade=t=out:st={saida:.3f}:d=0.8,volume={ganho},adelay={atraso}:all=1[amb{i}pre]"
    )
    return ";".join(partes)


def filtro_mistura(com_musica, com_efeitos, ganho=None, ambientes=(), ganho_amb=None):
    """Monta o filtro do ffmpeg. Entradas: 0 = voz, depois a trilha (se houver), os efeitos (se houver)
    e os sons de ambiente (cada um com 1 ou mais cópias do arquivo, para o loop com crossfade).
    A música, os efeitos e os ambientes abaixam quando a voz fala (sidechain); a voz manda.
    A voz é dividida em 3 + 1 por ambiente: v1 é o lado da música, v2 vai para a mistura,
    v3 é o lado dos efeitos e v4 em diante são os lados de cada som de ambiente."""
    ganho = ganho_trilha(VOLUME_PADRAO) if ganho is None else ganho
    ganho_amb = ganho_ambiente(VOLUME_PADRAO) if ganho_amb is None else ganho_amb
    ambientes = list(ambientes)
    lados = [f"v{n + 1}" for n in range(3 + len(ambientes))]
    partes = [f"[0:a]aresample=44100,aformat=channel_layouts=stereo,asplit={len(lados)}{''.join(f'[{v}]' for v in lados)}"]
    mistura, k = ["[v2]"], 1
    if com_musica:
        partes.append(f"[{k}:a]aresample=44100,aformat=channel_layouts=stereo,volume={ganho}[m]")
        partes.append(f"[m][v1]{SIDECHAIN_VOZ}[md]")
        mistura.append("[md]")
        k += 1
    else:
        partes.append("[v1]anullsink")
    if com_efeitos:
        partes.append(f"[{k}:a]aresample=44100,aformat=channel_layouts=stereo,volume={VOLUME_EFEITOS}[fx0]")
        partes.append(f"[fx0][v3]{SIDECHAIN_VOZ}[fx]")
        mistura.append("[fx]")
        k += 1
    else:
        partes.append("[v3]anullsink")
    for i, ambiente in enumerate(ambientes):
        _arq, inicio, dur = ambiente[0], ambiente[1], ambiente[2]
        dur_som = ambiente[3] if len(ambiente) > 3 else 0.0
        copias, xfade = copias_ambiente(dur, dur_som)
        ks = list(range(k, k + copias))
        k += copias
        partes.append(filtro_ambiente(ks, inicio, dur, i, ganho_amb, dur_som, xfade))
        partes.append(f"[amb{i}pre][v{4 + i}]{SIDECHAIN_AMBIENTE}[amb{i}]")
        mistura.append(f"[amb{i}]")
    partes.append(f"{''.join(mistura)}amix=inputs={len(mistura)}:duration=first:normalize=0,alimiter=limit=0.95[a]")
    return ";".join(partes)


def principal(pasta):
    with open(os.path.join(pasta, "props.json"), encoding="utf-8") as f:
        props = json.load(f)
    voz = os.path.join(pasta, "narracao.mp3")
    imagem = os.path.join(pasta, "video-sem-audio.mp4")
    saida = os.path.join(pasta, "video.mp4")
    estilo = props.get("musica") or "nenhuma"
    com_efeitos = bool(props.get("efeitos", True))  # true ou o nome do estilo (completo, suave, transicoes, arcade)
    entradas, temporarios = ["-i", voz], []
    if estilo != "nenhuma":
        trilha_wav = os.path.join(pasta, "trilha.wav")
        roda(sys.executable, os.path.join(AQUI, "musica.py"), estilo, f"{duracao(voz):.2f}", trilha_wav)
        roda("ffmpeg", "-y", "-i", trilha_wav, "-c:a", "libmp3lame", "-b:a", "160k", os.path.join(pasta, "trilha.mp3"))
        entradas += ["-i", trilha_wav]
        temporarios.append(trilha_wav)
    if com_efeitos:
        efeitos_wav = os.path.join(pasta, "efeitos.wav")
        try:
            roda(sys.executable, os.path.join(AQUI, "efeitos.py"), os.path.join(pasta, "props.json"), efeitos_wav)
            entradas += ["-i", efeitos_wav]
            temporarios.append(efeitos_wav)
        except subprocess.CalledProcessError as erro:  # efeito é enfeite: sem ele o vídeo sai do mesmo jeito
            print("Aviso: os efeitos sonoros não saíram:", erro.stderr.decode(errors="replace")[-400:])
            com_efeitos = False
    ambientes = sons_das_cenas(props, pasta)
    for arq, _inicio, dur, dur_som in ambientes:
        # som curto entra repetido: o filtro emenda as cópias com crossfade até cobrir a cena
        copias, _xfade = copias_ambiente(dur, dur_som)
        entradas += ["-i", arq] * copias
    if estilo == "nenhuma" and not com_efeitos and not ambientes:
        roda("ffmpeg", "-y", "-i", imagem, "-i", voz, "-c:v", "copy", "-c:a", "aac", "-b:a", "160k", "-shortest", saida)
        print("Vídeo pronto (sem música e sem efeitos)")
        return
    n_audio = len(entradas) // 2
    roda(
        "ffmpeg", "-y", *entradas, "-i", imagem,
        "-filter_complex",
        filtro_mistura(
            estilo != "nenhuma",
            com_efeitos,
            ganho_trilha(props.get("musicaVolume", VOLUME_PADRAO)),
            ambientes,
            ganho_ambiente(props.get("sonsVolume", VOLUME_PADRAO)),
        ),
        "-map", f"{n_audio}:v", "-map", "[a]",
        "-c:v", "copy", "-c:a", "aac", "-b:a", "160k", "-shortest", saida,
    )
    for t in temporarios:
        os.remove(t)
    vol = props.get("musicaVolume", VOLUME_PADRAO)
    print(f"Vídeo pronto ({'trilha ' + estilo + f' a {vol}%' if estilo != 'nenhuma' else 'sem música'}{', com efeitos' if com_efeitos else ''}{f', {len(ambientes)} som(ns) de ambiente' if ambientes else ''})")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Uso: python scripts/juntar.py out")
    principal(sys.argv[1])
