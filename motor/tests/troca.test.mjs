// Testes do troca.mjs (reconstrução das durações e pedido de troca): rodam sem rede,
// só com o node do runner. Os tempos são sintéticos e seguem a conta do narrar.py:
// a voz da cena acaba 0,35 s depois da última palavra e a cena dura a voz + 0,35 s.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, readFileSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { duracoesDeProps, duracoesDeSrt, montaTroca, normalizaPalavra, parseSrt } from '../scripts/troca.mjs';

const RAIZ = join(dirname(fileURLToPath(import.meta.url)), '..');
const pedido = () => ({
  titulo: 'T',
  voz: 'pt-BR-AntonioNeural',
  cenas: [{ narracao: 'Olá mundo cruel.' }, { narracao: 'Tudo bem?' }],
  dados: []
});
// cena 1: última palavra acaba aos 3,0 s -> voz 3,35 s -> cena 3,7 s
// cena 2: começa aos 3,7 s, última palavra acaba aos 5,0 s -> voz 1,65 s -> cena 2,0 s (mínimo)
const SRT = `1
00:00:00,100 --> 00:00:03,000
Olá mundo cruel.

2
00:00:03,800 --> 00:00:05,000
Tudo bem?
`;

test('parseSrt: blocos com início, fim e texto', () => {
  assert.deepEqual(parseSrt(SRT), [
    { ini: 0.1, fim: 3.0, texto: 'Olá mundo cruel.' },
    { ini: 3.8, fim: 5.0, texto: 'Tudo bem?' }
  ]);
  assert.throws(() => parseSrt('sem tempo nenhum'), /sem tempo/);
  assert.throws(() => parseSrt(''), /não tem nenhum bloco/);
});

test('duracoesDeSrt: SRT sintético de 2 cenas -> durações reconstruídas exatas', () => {
  const { duracoes, fontesSeg } = duracoesDeSrt(pedido(), parseSrt(SRT), 10.7);
  assert.deepEqual(duracoes, [3.7, 2.0]);
  assert.equal(fontesSeg, 5.0); // total 10,7 - 5,7 de cenas
});

test('duracoesDeProps: props.json sintético -> durações e fontesSeg exatos', () => {
  const props = {
    fps: 30,
    fontesFrames: 150,
    cenas: [
      { frames: 111, narracao: 'Olá mundo cruel.' },
      { frames: 60, narracao: 'Tudo bem?' }
    ]
  };
  const { duracoes, fontesSeg } = duracoesDeProps(props, pedido());
  assert.deepEqual(duracoes, [3.7, 2.0]);
  assert.equal(fontesSeg, 5.0);
});

test('duracoesDeProps: roteiro mudado depois do vídeo -> erro claro', () => {
  const props = {
    fps: 30,
    fontesFrames: 150,
    cenas: [
      { frames: 111, narracao: 'Olá mundo cruel.' },
      { frames: 60, narracao: 'Tudo bem?' }
    ]
  };
  const mudado = pedido();
  mudado.cenas[1].narracao = 'Tudo bem, e você?';
  assert.throws(() => duracoesDeProps(props, mudado), /roteiro mudou.*cena 2/);
  const menosCenas = { ...props, cenas: props.cenas.slice(0, 1) };
  assert.throws(() => duracoesDeProps(menosCenas, pedido()), /roteiro mudou/);
  const semFrames = { ...props, cenas: [{ narracao: 'Olá mundo cruel.' }, { frames: 60, narracao: 'Tudo bem?' }] };
  assert.throws(() => duracoesDeProps(semFrames, pedido()), /não tem a duração.*cena 1/);
});

test('duracoesDeSrt: contagem de palavras a não bater -> erro claro', () => {
  const curto = `1
00:00:00,100 --> 00:00:03,000
Olá mundo.

2
00:00:03,800 --> 00:00:05,000
Tudo bem?
`;
  assert.throws(() => duracoesDeSrt(pedido(), parseSrt(curto), 10.7), /tem 4 palavras.*têm 5/);
  const trocada = SRT.replace('cruel', 'grande');
  assert.throws(() => duracoesDeSrt(pedido(), parseSrt(trocada), 10.7), /não é a da narração/);
});

test('normalizaPalavra: tira pontuação do início/fim e ignora caixa', () => {
  assert.equal(normalizaPalavra('flores.'), 'flores');
  assert.equal(normalizaPalavra('Flores,'), 'flores');
  assert.equal(normalizaPalavra('Brasil?'), 'brasil');
  assert.equal(normalizaPalavra('Fim:'), 'fim');
  assert.equal(normalizaPalavra('tudo;'), 'tudo');
  assert.equal(normalizaPalavra('agora…'), 'agora');
  assert.equal(normalizaPalavra('«Olá»'), 'olá');
  assert.equal(normalizaPalavra('17,'), '17');
  assert.equal(normalizaPalavra('café'), 'café');
});

test('duracoesDeSrt: SRT sem pontuação final (tempos do Edge) vs narração com pontuação -> passa', () => {
  // O SRT real traz as palavras sem a pontuação final (WordBoundary do Edge);
  // a narração do pedido mantém-na. Antes disto, a guarda rebentava na 1ª
  // palavra de fim de frase (regressão da run #55: "flores" vs "flores.").
  const semPontuacao = SRT.replace('cruel.', 'cruel').replace('bem?', 'bem');
  const { duracoes, fontesSeg } = duracoesDeSrt(pedido(), parseSrt(semPontuacao), 10.7);
  assert.deepEqual(duracoes, [3.7, 2.0]);
  assert.equal(fontesSeg, 5.0);
});

test('duracoesDeSrt: pontuação . , ! ? : ; … e caixa diferente -> passa; palavra mesmo trocada -> falha', () => {
  const p = {
    titulo: 'T',
    voz: 'pt-BR-AntonioNeural',
    cenas: [{ narracao: 'Flores, café! Brasil?' }, { narracao: 'Fim: tudo; agora…' }],
    dados: []
  };
  const srt = `1
00:00:00,100 --> 00:00:03,000
Flores café Brasil

2
00:00:03,800 --> 00:00:05,000
Fim tudo agora
`;
  const { duracoes, fontesSeg } = duracoesDeSrt(p, parseSrt(srt), 10.7);
  assert.deepEqual(duracoes, [3.7, 2.0]);
  assert.equal(fontesSeg, 5.0);
  // a guarda continua a barrar palavra mesmo trocada (só a pontuação/caixa é ignorada)
  const trocada = { ...p, cenas: [{ narracao: 'Rosas, café! Brasil?' }, p.cenas[1]] };
  assert.throws(() => duracoesDeSrt(trocada, parseSrt(srt), 10.7), /não é a da narração/);
});

test('duracoesDeSrt: fontesSeg negativo (total não bate com as cenas) -> erro claro', () => {
  assert.throws(() => duracoesDeSrt(pedido(), parseSrt(SRT), 5.0), /não bate com as cenas reconstruídas/);
  // dentro da tolerância de arredondamento (0,05 s), o negativo vira 0 em vez de erro
  assert.equal(duracoesDeSrt(pedido(), parseSrt(SRT), 5.67).fontesSeg, 0);
});

test('montaTroca: o pedido de troca leva tipo, origem, duracoes e fontesSeg', () => {
  const props = {
    fps: 30,
    fontesFrames: 150,
    cenas: [
      { frames: 111, narracao: 'Olá mundo cruel.' },
      { frames: 60, narracao: 'Tudo bem?' }
    ]
  };
  const t = montaTroca(pedido(), SRT, props, 10.7, 'video-teste-12');
  assert.equal(t.tipo, 'trocar-narracao');
  assert.equal(t.origem, 'video-teste-12');
  assert.deepEqual(t.duracoes, [3.7, 2.0]);
  assert.equal(t.fontesSeg, 5.0);
  assert.equal(t.titulo, 'T'); // o resto do pedido continua
  assert.equal(t.voz, 'pt-BR-AntonioNeural');
  // sem props.json, o caminho é o SRT
  const s = montaTroca(pedido(), SRT, null, 10.7, 'video-teste-12');
  assert.deepEqual(s.duracoes, [3.7, 2.0]);
  assert.equal(s.fontesSeg, 5.0);
  assert.throws(() => montaTroca(pedido(), SRT, props, 10.7, 'teste-12'), /origem precisa ser a tag/);
  assert.throws(() => montaTroca(pedido(), SRT, props, 10.7, 'video-teste'), /origem precisa ser a tag/);
  assert.throws(() => montaTroca({ cenas: [] }, SRT, props, 10.7, 'video-teste-12'), /não tem cenas/);
});

test('CLI: node scripts/troca.mjs escreve o pedido-troca.json (com props e com "-")', () => {
  const dir = mkdtempSync(join(tmpdir(), 'troca-'));
  const pedidoArq = join(dir, 'pedido.json');
  const srtArq = join(dir, 'legendas.srt');
  const propsArq = join(dir, 'props.json');
  const saidaArq = join(dir, 'pedido-troca.json');
  writeFileSync(pedidoArq, JSON.stringify(pedido()));
  writeFileSync(srtArq, SRT);
  writeFileSync(
    propsArq,
    JSON.stringify({
      fps: 30,
      fontesFrames: 150,
      cenas: [
        { frames: 111, narracao: 'Olá mundo cruel.' },
        { frames: 60, narracao: 'Tudo bem?' }
      ]
    })
  );
  execFileSync('node', ['scripts/troca.mjs', pedidoArq, srtArq, propsArq, '10.7', 'video-teste-12', saidaArq], {
    cwd: RAIZ,
    encoding: 'utf-8'
  });
  const comProps = JSON.parse(readFileSync(saidaArq, 'utf8'));
  assert.deepEqual(comProps.duracoes, [3.7, 2.0]);
  assert.equal(comProps.fontesSeg, 5.0);
  assert.equal(comProps.tipo, 'trocar-narracao');
  execFileSync('node', ['scripts/troca.mjs', pedidoArq, srtArq, '-', '10.7', 'video-teste-12', saidaArq], {
    cwd: RAIZ,
    encoding: 'utf-8'
  });
  const semProps = JSON.parse(readFileSync(saidaArq, 'utf8'));
  assert.deepEqual(semProps.duracoes, [3.7, 2.0]);
  assert.equal(semProps.fontesSeg, 5.0);
  // roteiro mudado: o CLI falha com a mensagem clara
  const ruim = pedido();
  ruim.cenas[0].narracao = 'Olá mundo diferente.';
  writeFileSync(pedidoArq, JSON.stringify(ruim));
  assert.throws(
    () => execFileSync('node', ['scripts/troca.mjs', pedidoArq, srtArq, propsArq, '10.7', 'video-teste-12', saidaArq], { cwd: RAIZ, encoding: 'utf-8' }),
    /roteiro mudou/
  );
});
