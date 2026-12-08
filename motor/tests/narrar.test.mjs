// Testes do narrar.py (SSML e divisão em frases): rodam sem rede, sem edge-tts
// e sem ffmpeg, só com o python3 do runner. O áudio de verdade (pausas, tempos
// das palavras, duração da cena) é validado localmente; veja a descrição do PR.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const RAIZ = join(dirname(fileURLToPath(import.meta.url)), '..');
// roda uma expressão do narrar.py e devolve o valor como JSON
const py = expr =>
  JSON.parse(
    execFileSync('python3', ['-c', `import sys, json; sys.path.insert(0, 'scripts'); import narrar; print(json.dumps(${expr}))`], {
      cwd: RAIZ,
      encoding: 'utf-8'
    })
  );

test('divide_frases: ponto de número não divide, fim de frase sim', () => {
  assert.deepEqual(py(`narrar.divide_frases('No Censo de 2022, eram 2.428.708 habitantes. E já passa de 2 milhões!')`), [
    'No Censo de 2022, eram 2.428.708 habitantes.',
    'E já passa de 2 milhões!'
  ]);
  assert.deepEqual(py(`narrar.divide_frases('Só uma frase sem ponto final')`), ['Só uma frase sem ponto final']);
  assert.deepEqual(py(`narrar.divide_frases('')`), []);
  assert.deepEqual(py(`narrar.divide_frases('O quê? Sério... Até mais!')`), ['O quê?', 'Sério...', 'Até mais!']);
});

test('ssml_de: envelope speak/voice/prosody, voz normalizada e texto escapado', () => {
  const s = py(`narrar.ssml_de('A & B <C>', 'pt-BR-FranciscaNeural', '+10%')`);
  assert.match(s, /^<speak version='1\.0' xmlns='http:\/\/www\.w3\.org\/2001\/10\/synthesis' xml:lang='en-US'>/);
  assert.match(s, /<voice name='Microsoft Server Speech Text to Speech Voice \(pt-BR, FranciscaNeural\)'>/);
  assert.match(s, /<prosody pitch='\+0Hz' rate='\+10%' volume='\+0%'>A &amp; B &lt;C&gt;<\/prosody><\/voice><\/speak>$/);
  // o endpoint só aceita speak/voice/prosody: sem <break>, <emphasis> ou <say-as>
  assert.doesNotMatch(s, /<(break|emphasis|say-as)/);
  // uma <prosody> por documento (3 ou mais num documento só são rejeitadas)
  assert.equal(s.split('<prosody').length - 1, 1);
});

test('voz_ssml: as 5 vozes do app normalizam como o edge-tts', () => {
  assert.deepEqual(
    py(`[narrar.voz_ssml(v) for v in ['pt-BR-FranciscaNeural', 'pt-BR-AntonioNeural', 'pt-BR-ThalitaMultilingualNeural', 'pt-PT-RaquelNeural', 'pt-PT-DuarteNeural']]`),
    [
      'Microsoft Server Speech Text to Speech Voice (pt-BR, FranciscaNeural)',
      'Microsoft Server Speech Text to Speech Voice (pt-BR, AntonioNeural)',
      'Microsoft Server Speech Text to Speech Voice (pt-BR, ThalitaMultilingualNeural)',
      'Microsoft Server Speech Text to Speech Voice (pt-PT, RaquelNeural)',
      'Microsoft Server Speech Text to Speech Voice (pt-PT, DuarteNeural)'
    ]
  );
  assert.equal(py(`narrar.voz_ssml('voz-estranha')`), 'voz-estranha');
});

test('divide_texto: uma frase por pedaço; frase longa demais corta na vírgula', () => {
  const curto = py(`narrar.divide_texto('Olá mundo. Tudo bem? Até mais!')`);
  assert.deepEqual(curto, ['Olá mundo.', 'Tudo bem?', 'Até mais!']);
  const longo = 'a'.repeat(100) + ', ' + 'b'.repeat(100) + '. Fim.';
  const pedacos = py(`narrar.divide_texto(${JSON.stringify(longo)}, 150)`);
  assert.ok(pedacos.length >= 2, 'frase longa corta');
  assert.ok(pedacos.every(p => Buffer.byteLength(p, 'utf8') <= 150), 'nenhum pedaço passa do limite');
  // os pedaços são pedidos separados: o espaço entre frases some na divisão (o áudio não precisa dele)
  assert.equal(pedacos.join(' ').replace(/\s+/g, ' '), 'a'.repeat(100) + ', ' + 'b'.repeat(100) + '. Fim.');
  assert.deepEqual(py(`narrar.divide_texto('')`), []);
});

test('blocos_legenda: a pausa entre frases (~0,5 s) quebra o bloco da legenda', () => {
  const palavras = [
    [0.1, 0.4, 'Olá'],
    [0.41, 0.8, 'mundo.'],
    [1.3, 1.6, 'Tudo'], // 0,5 s depois: nova linha
    [1.61, 1.9, 'bem?']
  ];
  assert.deepEqual(py(`narrar.blocos_legenda(${JSON.stringify(palavras)})`), [
    [0.1, 0.8, 'Olá mundo.'],
    [1.3, 1.9, 'Tudo bem?']
  ]);
});

test('sem_colchetes: tira indicação de emoção sem comer o texto', () => {
  assert.equal(py(`narrar.sem_colchetes('Oi [raivoso] tudo bem?')`), 'Oi tudo bem?');
  assert.equal(py(`narrar.sem_colchetes('2 < 3 & 4 > 1')`), '2 < 3 & 4 > 1');
});
