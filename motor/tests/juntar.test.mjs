// Testes do juntar.py (mistura de áudio: a música e os efeitos abaixam quando a voz fala):
// rodam sem rede e sem ffmpeg, só com o python3 do runner.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const RAIZ = join(dirname(fileURLToPath(import.meta.url)), '..');
// roda uma expressão do juntar.py e devolve o valor como JSON
const py = expr =>
  JSON.parse(
    execFileSync('python3', ['-c', `import sys, json; sys.path.insert(0, 'scripts'); import juntar; print(json.dumps(${expr}))`], {
      cwd: RAIZ,
      encoding: 'utf-8'
    })
  );

test('filtro_mistura: efeitos abaixam na voz (sidechain) e ficam mais baixos que antes', () => {
  const f = py(`juntar.filtro_mistura(False, True)`);
  // o efeito passa pelo mesmo sidechain da música, com a voz como lado
  assert.match(f, /\[fx0\]\[v3\]sidechaincompress=threshold=0\.03:ratio=4:attack=20:release=400\[fx\]/);
  // volume base 0.18, não mais 0.30
  assert.match(f, /volume=0\.18\[fx0\]/);
  assert.doesNotMatch(f, /volume=0\.3\[fx\]/);
  // a voz é dividida em 3: v1 (lado da música), v2 (mistura) e v3 (lado dos efeitos)
  assert.match(f, /asplit=3\[v1\]\[v2\]\[v3\]/);
  // sem música, o lado da música vai para o ralo
  assert.match(f, /\[v1\]anullsink/);
});

test('filtro_mistura: música e efeitos abaixam juntos, cada um com seu lado da voz', () => {
  const f = py(`juntar.filtro_mistura(True, True)`);
  assert.match(f, /\[m\]\[v1\]sidechaincompress=threshold=0\.03:ratio=4:attack=20:release=400\[md\]/);
  assert.match(f, /\[fx0\]\[v3\]sidechaincompress=threshold=0\.03:ratio=4:attack=20:release=400\[fx\]/);
  // nenhum lado da voz sobra sem uso
  assert.doesNotMatch(f, /anullsink/);
});

test('filtro_mistura: sem música e sem efeitos, os dois lados vão para o ralo', () => {
  const f = py(`juntar.filtro_mistura(False, False)`);
  assert.match(f, /\[v1\]anullsink/);
  assert.match(f, /\[v3\]anullsink/);
  assert.doesNotMatch(f, /sidechaincompress/);
  // a voz continua na mistura
  assert.match(f, /\[v2\]amix=inputs=1/);
});

test('ambiente: normalizado (loudnorm), estéreo, com ducking leve sob a voz', () => {
  const f = py(`juntar.filtro_mistura(False, False, ambientes=[('som-1.mp3', 5, 10, 20)])`);
  // normalização antes do ganho, sem virar mono
  assert.match(f, /loudnorm=I=-20:TP=-2:LRA=11/);
  assert.match(f, /aformat=channel_layouts=stereo/);
  assert.doesNotMatch(f, /channel_layouts=mono/);
  // ducking leve (ratio 2.5) com um lado da voz só para o ambiente: asplit de 4
  assert.match(f, /asplit=4\[v1\]\[v2\]\[v3\]\[v4\]/);
  assert.match(f, /\[amb0pre\]\[v4\]sidechaincompress=threshold=0\.03:ratio=2\.5:attack=20:release=400\[amb0\]/);
  // som que cobre a cena não entra em loop
  assert.doesNotMatch(f, /acrossfade/);
  // começa junto com a cena (5 s de atraso) e sai devagar
  assert.match(f, /adelay=5000:all=1\[amb0pre\]/);
  assert.match(f, /afade=t=out:st=9\.200:d=0\.8/);
});

test('ambiente curto: loop com crossfade até cobrir a cena', () => {
  // som de 2 s numa cena de 10 s: cópias emendadas com crossfade de 0,5 s
  assert.deepEqual(py(`juntar.copias_ambiente(10, 2.0)`), [8, 0.5]);
  assert.deepEqual(py(`juntar.copias_ambiente(10, 20)`), [1, 0]);
  assert.deepEqual(py(`juntar.copias_ambiente(10, 0)`), [1, 0]);
  const f = py(`juntar.filtro_mistura(True, True, ambientes=[('som-1.mp3', 0, 10, 2.0)])`);
  const emendas = f.match(/acrossfade=d=0\.500:c1=tri:c2=tri/g) || [];
  assert.equal(emendas.length, 7); // 8 cópias, 7 emendas
  // entradas: 0 voz, 1 trilha, 2 efeitos, 3..10 as cópias do ambiente
  assert.match(f, /\[10:a\]aresample=44100,aformat=channel_layouts=stereo/);
  assert.doesNotMatch(f, /\[11:a\]/);
  // música e efeitos continuam com o ducking forte de sempre
  assert.match(f, /\[m\]\[v1\]sidechaincompress=threshold=0\.03:ratio=4/);
  assert.match(f, /\[fx0\]\[v3\]sidechaincompress=threshold=0\.03:ratio=4/);
});

test('ambiente: dois sons, cada um com seu lado da voz; sem ambiente, filtro antigo intacto', () => {
  const f = py(
    `juntar.filtro_mistura(False, False, ambientes=[('a.mp3', 0, 8, 20), ('b.mp3', 8, 8, 20)])`
  );
  assert.match(f, /asplit=5\[v1\]\[v2\]\[v3\]\[v4\]\[v5\]/);
  assert.match(f, /\[amb0pre\]\[v4\]sidechaincompress/);
  assert.match(f, /\[amb1pre\]\[v5\]sidechaincompress/);
  assert.match(f, /amix=inputs=3/);
  const sem = py(`juntar.filtro_mistura(False, False)`);
  assert.match(sem, /asplit=3\[v1\]\[v2\]\[v3\]/);
  assert.doesNotMatch(sem, /loudnorm|acrossfade/);
});
