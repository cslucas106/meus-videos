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
