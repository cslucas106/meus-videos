// Reconstrói as durações originais de um vídeo e monta o pedido de troca de narração.
//
// Uso: node scripts/troca.mjs <pedido.json> <legendas.srt> <props.json-ou--> <totalSeg> <origemTag> <saida.json>
//   <pedido.json>     o pedido com a voz nova (mesmo roteiro, mesmos textos)
//   <legendas.srt>    o legendas.srt do Release original
//   <props.json-ou-->  o props.json do Release original, ou "-" quando o Release não o tem (vídeos antigos)
//   <totalSeg>        a duração total da narracao.mp3 do Release original, em segundos (ffprobe)
//   <origemTag>       a tag do Release do vídeo original (video-<nome>-<n>)
//   <saida.json>      o pedido de troca (para o narrar.py)
//
// Caminho preferido (props.json existe): as durações saem dos frames do props, exatas.
// Caminho legado (sem props.json): as durações são reconstruídas do legendas.srt,
// palavra por palavra — a última palavra da cena termina no fim do bloco SRT que a
// contém, e a duração da cena sai da mesma conta do narrar.py. Se o roteiro da pasta
// mudou depois do vídeo, falha com mensagem clara em vez de trocar a voz do vídeo errado.
import { readFileSync, writeFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';

export const FPS = 30;
export const PAUSA = 0.35; // igual ao narrar.py: o respiro depois de cada fala
export const PAUSA_FRASE = 0.35; // igual ao narrar.py: a voz fica 0,35 s depois da última palavra de cada frase
export const MIN_CENA = 2.0; // igual ao narrar.py: nenhuma cena fica menor que isso
const TOLERANCIA_TOTAL = 0.05; // segundos de tolerância no arredondamento da duração total
const ORIGEM_RE = /^video-[a-z0-9][a-z0-9-]*-\d+$/;

const erro = m => {
  throw new Error(m);
};

/** Igual ao sem_colchetes do narrar.py: tira indicações entre colchetes, como [raivoso]. */
export function semColchetes(texto) {
  return String(texto || '')
    .replace(/\[[^\]]*\]/g, ' ')
    .replace(/\s{2,}/g, ' ')
    .trim();
}

export function palavrasDoTexto(texto) {
  const limpo = semColchetes(texto);
  return limpo ? limpo.split(/\s+/) : [];
}

/**
 * Normaliza uma palavra para a guarda do caminho legado: tira a pontuação do
 * início/fim e ignora maiúsculas/minúsculas. O SRT traz as palavras sem a
 * pontuação final — os tempos de palavra do Edge (WordBoundary) devolvem
 * "flores", não "flores." — por isso a comparação exata rebentava em fim de
 * frase mesmo com o roteiro igual. Palavra trocada, acrescentada ou removida
 * continua a falhar (a contagem e o resto da comparação não mudam).
 */
export function normalizaPalavra(palavra) {
  return String(palavra || '')
    .replace(/^[^\p{L}\p{N}]+|[^\p{L}\p{N}]+$/gu, '')
    .toLowerCase();
}

function segundosDoTempo(t) {
  const m = /^(\d+):(\d{2}):(\d{2}),(\d{3})$/.exec(t.trim());
  if (!m) erro(`tempo de legenda inválido: ${t}`);
  return Number(m[1]) * 3600 + Number(m[2]) * 60 + Number(m[3]) + Number(m[4]) / 1000;
}

/** legendas.srt -> [{ ini, fim, texto }], um por bloco. */
export function parseSrt(texto) {
  const blocos = [];
  for (const parte of String(texto || '')
    .replace(/\r\n/g, '\n')
    .split(/\n\s*\n/)) {
    const linhas = parte
      .split('\n')
      .map(l => l.trim())
      .filter(Boolean);
    if (!linhas.length) continue;
    const linhaTempo = linhas.find(l => l.includes('-->'));
    if (!linhaTempo) erro(`bloco de legenda sem tempo: ${linhas[0]}`);
    const [ini, fim] = linhaTempo.split('-->').map(segundosDoTempo);
    if (fim <= ini) erro(`bloco de legenda com fim antes do início: ${linhaTempo}`);
    blocos.push({ ini, fim, texto: linhas.slice(linhas.indexOf(linhaTempo) + 1).join(' ') });
  }
  if (!blocos.length) erro('o legendas.srt não tem nenhum bloco');
  return blocos;
}

/** As palavras do SRT por ordem, cada uma com o fim do bloco que a contém. */
export function palavrasDoSrt(blocos) {
  const palavras = [];
  for (const b of blocos)
    for (const p of b.texto.split(/\s+/).filter(Boolean)) palavras.push({ palavra: p, fim: b.fim });
  return palavras;
}

/** Caminho preferido: as durações saem dos frames do props.json original. */
export function duracoesDeProps(props, pedido) {
  if (!props || typeof props !== 'object') erro('o props.json original não é um objeto JSON');
  const fps = props.fps;
  if (!(typeof fps === 'number' && fps > 0)) erro('o props.json original não tem fps válido');
  const cenasProps = props.cenas;
  const cenasPedido = pedido.cenas || [];
  if (!Array.isArray(cenasProps) || cenasProps.length !== cenasPedido.length)
    erro(
      `o roteiro mudou depois do vídeo: o props.json original tem ${Array.isArray(cenasProps) ? cenasProps.length : 0} cenas e o pedido tem ${cenasPedido.length}. Gere o vídeo de novo em vez de trocar só a narração.`
    );
  const duracoes = cenasProps.map((c, i) => {
    if (!(c && typeof c.frames === 'number' && c.frames > 0))
      erro(`o props.json original não tem a duração (frames) da cena ${i + 1}`);
    if (c.narracao !== cenasPedido[i].narracao)
      erro(
        `o roteiro mudou depois do vídeo: a narração da cena ${i + 1} não é a mesma do original. Gere o vídeo de novo em vez de trocar só a narração.`
      );
    return c.frames / fps;
  });
  const fontesSeg = Math.round(((props.fontesFrames || 0) / fps) * 1000) / 1000;
  if (!(fontesSeg >= 0 && fontesSeg <= 60)) erro(`o props.json original tem fontesSeg inválido (${fontesSeg})`);
  return { duracoes, fontesSeg };
}

/** Caminho legado: as durações são reconstruídas do legendas.srt, palavra por palavra. */
export function duracoesDeSrt(pedido, blocos, totalSeg) {
  const palavrasSrt = palavrasDoSrt(blocos);
  const cenas = pedido.cenas || [];
  const esperadas = cenas.flatMap(c => palavrasDoTexto(c.narracao || ''));
  if (palavrasSrt.length !== esperadas.length)
    erro(
      `o legendas.srt tem ${palavrasSrt.length} palavras e as narrações do pedido têm ${esperadas.length}: os tempos não batem com o roteiro. Gere o vídeo de novo em vez de trocar só a narração.`
    );
  for (let i = 0; i < esperadas.length; i++)
    if (normalizaPalavra(palavrasSrt[i].palavra) !== normalizaPalavra(esperadas[i]))
      erro(
        `a palavra ${i + 1} do legendas.srt ("${palavrasSrt[i].palavra}") não é a da narração ("${esperadas[i]}"): o roteiro mudou depois do vídeo. Gere o vídeo de novo em vez de trocar só a narração.`
      );
  const duracoes = [];
  let inicio = 0; // início da cena, em segundos
  let k = 0; // próxima palavra do SRT
  for (const [i, cena] of cenas.entries()) {
    const n = palavrasDoTexto(cena.narracao || '').length;
    if (!n) erro(`a narração da cena ${i + 1} não tem palavras`);
    const ultima = palavrasSrt[k + n - 1];
    if (!ultima) erro(`faltam palavras no legendas.srt para a cena ${i + 1}`);
    // a voz da cena acaba PAUSA_FRASE depois da última palavra; a cena dura a voz + PAUSA (a mesma conta do narrar.py)
    const vozSeg = ultima.fim - inicio + PAUSA_FRASE;
    // o -1e-9 é só poeira de float (3,35 + 0,35 dá 111,00000000000001 frames): nunca tira um frame de verdade
    const duracao = Math.ceil(Math.max(MIN_CENA, vozSeg + PAUSA) * FPS - 1e-9) / FPS;
    duracoes.push(duracao);
    inicio += duracao;
    k += n;
  }
  const soma = duracoes.reduce((a, b) => a + b, 0);
  let fontesSeg = totalSeg - soma;
  if (fontesSeg < -TOLERANCIA_TOTAL || fontesSeg > 60 + TOLERANCIA_TOTAL)
    erro(
      `a duração total do vídeo original (${totalSeg} s) não bate com as cenas reconstruídas (${soma.toFixed(2)} s): a tela final ficaria com ${fontesSeg.toFixed(2)} s. Gere o vídeo de novo em vez de trocar só a narração.`
    );
  fontesSeg = Math.min(60, Math.max(0, Math.round(fontesSeg * 1000) / 1000));
  return { duracoes, fontesSeg };
}

/** Monta o pedido de troca: o pedido com a voz nova + tipo, origem, duracoes e fontesSeg. */
export function montaTroca(pedido, srtTexto, props, totalSeg, origemTag) {
  if (!pedido || typeof pedido !== 'object' || !Array.isArray(pedido.cenas) || !pedido.cenas.length)
    erro('o pedido não tem cenas');
  if (!ORIGEM_RE.test(String(origemTag || '')))
    erro('a origem precisa ser a tag do Release do vídeo original (video-<nome>-<número>)');
  if (!(typeof totalSeg === 'number' && Number.isFinite(totalSeg) && totalSeg > 0))
    erro('a duração total do vídeo original precisa ser um número maior que 0');
  const { duracoes, fontesSeg } = props
    ? duracoesDeProps(props, pedido)
    : duracoesDeSrt(pedido, parseSrt(srtTexto), totalSeg);
  return { ...pedido, tipo: 'trocar-narracao', origem: origemTag, duracoes, fontesSeg };
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const [pedidoArq, srtArq, propsArq, totalArg, origemTag, saidaArq] = process.argv.slice(2);
  if (!pedidoArq || !srtArq || !propsArq || !totalArg || !origemTag || !saidaArq) {
    console.error(
      'Uso: node scripts/troca.mjs <pedido.json> <legendas.srt> <props.json-ou--> <totalSeg> <origemTag> <saida.json>'
    );
    process.exit(2);
  }
  try {
    const pedido = JSON.parse(readFileSync(pedidoArq, 'utf8'));
    const props = propsArq === '-' ? null : JSON.parse(readFileSync(propsArq, 'utf8'));
    const srtTexto = props ? '' : readFileSync(srtArq, 'utf8');
    const troca = montaTroca(pedido, srtTexto, props, Number(totalArg), origemTag);
    writeFileSync(saidaArq, JSON.stringify(troca, null, 2));
    console.log(
      `Pedido de troca pronto: ${troca.cenas.length} cenas (${troca.duracoes.map(d => d.toFixed(2)).join(' + ')} s) + ${troca.fontesSeg.toFixed(2)} s de tela final.`
    );
  } catch (err) {
    console.error(`::error::${err.message}`);
    process.exit(1);
  }
}
