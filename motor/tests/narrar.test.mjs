// Testes do narrar.py (SSML, divisão em frases e voz do Fish): rodam sem rede, sem edge-tts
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
// roda um programa python inteiro (várias linhas) e devolve o JSON impresso:
// para os testes do Fish, que precisam trocar a função de rede por um dublê
const pyProg = prog =>
  JSON.parse(
    execFileSync('python3', ['-c', prog], {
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

test('velocidade_para_speed: "+10%" vira 1.1, "-5%" vira 0.95, fora do teto do proxy trava', () => {
  assert.equal(py(`narrar.velocidade_para_speed('+10%')`), 1.1);
  assert.equal(py(`narrar.velocidade_para_speed('-5%')`), 0.95);
  assert.equal(py(`narrar.velocidade_para_speed('+0%')`), 1.0);
  assert.equal(py(`narrar.velocidade_para_speed('-20%')`), 0.8);
  assert.equal(py(`narrar.velocidade_para_speed('+99%')`), 1.99);
  assert.equal(py(`narrar.velocidade_para_speed('-99%')`), 0.5); // o proxy só aceita de 0,5 a 2,0
  assert.equal(py(`narrar.velocidade_para_speed('ruim')`), 1.0);
  assert.equal(py(`narrar.velocidade_para_speed('')`), 1.0);
  assert.equal(py(`narrar.velocidade_para_speed(None)`), 1.0);
});

test('segmentos_para_palavras: segmentos do Fish viram palavras no formato do Edge', () => {
  assert.deepEqual(
    py(
      `narrar.segmentos_para_palavras([{"text": "No", "start": 0.0, "end": 0.08}, {"text": "Censo", "start": 0.08, "end": 0.5}, {"text": "2022", "start": 0.64, "end": 1.76}, {"text": "...", "start": 1.76, "end": 1.9}, {"text": " ", "start": 1.9, "end": 2.0}, {"text": "fim.", "start": 2.0, "end": 1.5}])`
    ),
    [
      [0.0, 0.08, 'No'],
      [0.08, 0.5, 'Censo'],
      [0.64, 1.76, '2022']
    ]
  );
  // "..." e " " são só pontuação e caem fora; "fim." tem fim antes do início e cai fora
  assert.deepEqual(py(`narrar.segmentos_para_palavras(None)`), []);
  assert.deepEqual(py(`narrar.segmentos_para_palavras([])`), []);
});

test('tempos_validos: o fim da última palavra tem que ficar perto da duração medida', () => {
  assert.equal(py(`narrar.tempos_validos([(0.0, 0.5, 'a'), (0.5, 1.8, 'b')], 1.9)`), true);
  assert.equal(py(`narrar.tempos_validos([(0.0, 0.5, 'a')], 1.0)`), true); // na tolerância (0,5 s)
  assert.equal(py(`narrar.tempos_validos([(0.0, 0.5, 'a')], 5.0)`), false);
  assert.equal(py(`narrar.tempos_validos([], 1.0)`), false);
});

test('decide_provedor e trava_fish: Fish só quando pedido e sem falha; a primeira falha trava o resto', () => {
  assert.equal(py(`narrar.decide_provedor('fish')`), 'fish');
  assert.equal(py(`narrar.decide_provedor('edge')`), 'edge');
  assert.equal(py(`narrar.decide_provedor(None)`), 'edge');
  assert.equal(py(`narrar.decide_provedor('')`), 'edge');
  assert.equal(py(`narrar.fish_travado()`), false);
  // a trava entra na primeira falha e não sai mais nesta execução
  assert.equal(py(`(narrar.trava_fish('proxy respondeu HTTP 502'), narrar.decide_provedor('fish'))[1]`), 'edge');
  assert.equal(py(`(narrar.trava_fish('proxy respondeu HTTP 502'), narrar.fish_travado())[1]`), true);
});

test('provedor_efetivo e nome_voz_legivel: o que de fato narrou vai para props.json e notas.md', () => {
  assert.equal(py(`narrar.provedor_efetivo(['fish', 'fish'], 'fish')`), 'fish');
  assert.equal(py(`narrar.provedor_efetivo(['edge', 'edge'], 'fish')`), 'edge');
  assert.equal(py(`narrar.provedor_efetivo(['fish', 'edge'], 'fish')`), 'misto');
  assert.equal(py(`narrar.provedor_efetivo([], 'fish')`), 'fish');
  assert.equal(py(`narrar.provedor_efetivo([], None)`), 'edge');
  assert.equal(py(`narrar.nome_voz_legivel('pt-BR-AntonioNeural', 'fish', '0ba1afd27db44eb2b4cb27fd331b93aa')`), 'Fish (0ba1afd27db44eb2b4cb27fd331b93aa)');
  assert.equal(py(`narrar.nome_voz_legivel('pt-BR-AntonioNeural', 'fish')`), 'Fish (voz padrão)');
  assert.equal(py(`narrar.nome_voz_legivel('pt-BR-AntonioNeural', 'edge')`), 'pt-BR-AntonioNeural (Edge)');
  assert.equal(
    py(`(narrar.trava_fish('proxy respondeu HTTP 502'), narrar.nome_voz_legivel('pt-BR-AntonioNeural', 'edge'))[1]`),
    'pt-BR-AntonioNeural (Edge — Fish indisponível: proxy respondeu HTTP 502)'
  );
});

test('_sintetiza_fish: chama o proxy com token no cabeçalho e converte segmentos em palavras', () => {
  const r = pyProg(`
import sys, json, base64, tempfile, os
sys.path.insert(0, 'scripts')
import narrar

class Resp:
    def __init__(self, payload): self.payload = payload
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def read(self): return json.dumps(self.payload).encode()

audio = base64.b64encode(b'\\xff\\xfb\\x90\\x00' * 100).decode()
payload = {"ok": True, "provider": "fish", "model": "s3-pro-free", "audio_base64": audio,
           "segments": [{"text": "No", "start": 0.0, "end": 0.08},
                        {"text": "Censo", "start": 0.08, "end": 0.5},
                        {"text": "2022", "start": 0.64, "end": 1.76}],
           "duration_s": 1.9}
vistos = {}
def falso_urlopen(req, timeout=None):
    vistos['url'] = req.full_url
    vistos['token'] = req.get_header('X-video-token')
    vistos['ua'] = req.get_header('User-agent')
    vistos['corpo'] = json.loads(req.data.decode())
    return Resp(payload)
narrar.urllib.request.urlopen = falso_urlopen
narrar.duracao = lambda arq: 1.9
os.environ['TTS_CALLER_KEY'] = 'token-de-teste'
tmp = tempfile.mktemp(suffix='.mp3')
palavras = narrar._sintetiza_fish('No Censo 2022.', '0ba1afd27db44eb2b4cb27fd331b93aa', '+10%', tmp)
print(json.dumps({"palavras": palavras, "url": vistos['url'], "token": vistos['token'],
                  "ua": vistos['ua'], "corpo": vistos['corpo'], "bytes": os.path.getsize(tmp)}))
`);
  assert.deepEqual(r.palavras, [
    [0.0, 0.08, 'No'],
    [0.08, 0.5, 'Censo'],
    [0.64, 1.76, '2022']
  ]);
  assert.equal(r.url, 'https://pocket-code-ai.pages.dev/api/tts');
  assert.equal(r.token, 'token-de-teste');
  // O Cloudflare barra o UA padrão do urllib com 403 (error 1010): o pedido
  // tem de levar User-Agent de navegador para chegar à Function.
  assert.ok(r.ua.startsWith('Mozilla/5.0'), 'User-Agent tem de ser de navegador');
  assert.ok(!r.ua.startsWith('Python-urllib'), 'User-Agent não pode ser o padrão do urllib');
  assert.equal(r.corpo.text, 'No Censo 2022.');
  assert.equal(r.corpo.reference_id, '0ba1afd27db44eb2b4cb27fd331b93aa');
  assert.equal(r.corpo.speed, 1.1);
  assert.equal(r.corpo.language, 'pt-BR');
  assert.equal(r.bytes, 400);
});

test('_sintetiza_fish: proxy com erro ou tempos que não batem viram ErroFish (sem vazar o token; o erro do proxy vem com o detalhe)', () => {
  const r = pyProg(`
import sys, json, os, tempfile, io
sys.path.insert(0, 'scripts')
import narrar, urllib.error

os.environ['TTS_CALLER_KEY'] = 'token-de-teste'
def erro_urlopen(req, timeout=None):
    raise urllib.error.HTTPError(req.full_url, 502, 'Bad Gateway', {}, None)
narrar.urllib.request.urlopen = erro_urlopen
saida = {}
try:
    narrar.chama_proxy_fish('Oi', None, 1.0)
    saida['http'] = None
except narrar.ErroFish as e:
    saida['http'] = str(e)
saida['http_tem_token'] = 'token-de-teste' in (saida['http'] or '')

# O proxy devolve 502 com {error: ...} dizendo o que o Fish respondeu: o
# detalhe tem de ir para a mensagem, para o log dizer o motivo e não só o código.
def erro_detalhe_urlopen(req, timeout=None):
    corpo = json.dumps({"error": "O Fish recusou a chave (401: confira o FISH_KEY)"}).encode()
    raise urllib.error.HTTPError(req.full_url, 502, 'Bad Gateway', {}, io.BytesIO(corpo))
narrar.urllib.request.urlopen = erro_detalhe_urlopen
try:
    narrar.chama_proxy_fish('Oi', None, 1.0)
    saida['http_detalhe'] = None
except narrar.ErroFish as e:
    saida['http_detalhe'] = str(e)
saida['http_detalhe_tem_token'] = 'token-de-teste' in (saida['http_detalhe'] or '')

# Corpo sem JSON: sem detalhe, a mensagem fica no formato antigo.
def erro_texto_urlopen(req, timeout=None):
    raise urllib.error.HTTPError(req.full_url, 502, 'Bad Gateway', {}, io.BytesIO(b'nao-json'))
narrar.urllib.request.urlopen = erro_texto_urlopen
try:
    narrar.chama_proxy_fish('Oi', None, 1.0)
    saida['http_texto'] = None
except narrar.ErroFish as e:
    saida['http_texto'] = str(e)

class Resp:
    def __init__(self, payload): self.payload = payload
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def read(self): return json.dumps(self.payload).encode()
import base64
payload = {"ok": True, "audio_base64": base64.b64encode(b'\\xff\\xfb\\x90\\x00' * 10).decode(),
           "segments": [{"text": "Oi", "start": 0.0, "end": 0.4}], "duration_s": 0.4}
narrar.urllib.request.urlopen = lambda req, timeout=None: Resp(payload)
narrar.duracao = lambda arq: 5.0  # a duração medida não bate com o fim do segmento
try:
    narrar._sintetiza_fish('Oi', None, '+0%', tempfile.mktemp(suffix='.mp3'))
    saida['tempos'] = None
except narrar.ErroFish as e:
    saida['tempos'] = str(e)
print(json.dumps(saida))
`);
  assert.equal(r.http, 'proxy respondeu HTTP 502');
  assert.equal(r.http_tem_token, false);
  assert.equal(r.http_detalhe, 'proxy respondeu HTTP 502: O Fish recusou a chave (401: confira o FISH_KEY)');
  assert.equal(r.http_detalhe_tem_token, false);
  assert.equal(r.http_texto, 'proxy respondeu HTTP 502');
  assert.equal(r.tempos, 'tempos do Fish não batem com a duração do áudio');
});

test('fala: Fish falha -> a cena sai no Edge na hora e a trava impede nova tentativa', () => {
  const r = pyProg(`
import sys, json, asyncio, os
sys.path.insert(0, 'scripts')
import narrar
os.environ.pop('SEM_VOZ', None)

async def falha(*a, **k):
    raise narrar.ErroFish('proxy respondeu HTTP 502')
async def ok_edge(*a, **k):
    return [(0.0, 0.5, 'Oi.')]
narrar._fala_trechos_fish = falha
narrar._fala_trechos = ok_edge
p1, u1 = asyncio.run(narrar.fala('Oi.', 'pt-BR-AntonioNeural', '+0%', '/tmp/x.mp3', 'fish', None))
travado = narrar.fish_travado()
p2, u2 = asyncio.run(narrar.fala('Oi.', 'pt-BR-AntonioNeural', '+0%', '/tmp/x.mp3', 'fish', None))
print(json.dumps({"p1": p1, "u1": u1, "travado": travado, "p2": p2, "u2": u2}))
`);
  assert.deepEqual(r.p1, [[0.0, 0.5, 'Oi.']]);
  assert.equal(r.u1, 'edge');
  assert.equal(r.travado, true);
  assert.deepEqual(r.p2, [[0.0, 0.5, 'Oi.']]);
  assert.equal(r.u2, 'edge');
});

test('fala: Fish funciona -> a cena sai no Fish; com Edge, o Fish nem é tentado', () => {
  const r = pyProg(`
import sys, json, asyncio, os
sys.path.insert(0, 'scripts')
import narrar
os.environ.pop('SEM_VOZ', None)

async def ok_fish(*a, **k):
    return [(0.0, 0.4, 'Oi.'), (0.4, 0.9, 'Tudo?')]
async def nunca_fish(*a, **k):
    raise AssertionError('o Fish não devia ser chamado com provedor edge')
async def ok_edge(*a, **k):
    return [(0.0, 0.5, 'Oi.')]
narrar._fala_trechos_fish = ok_fish
narrar._fala_trechos = ok_edge
p1, u1 = asyncio.run(narrar.fala('Oi. Tudo?', 'pt-BR-AntonioNeural', '+0%', '/tmp/x.mp3', 'fish', '0ba1afd27db44eb2b4cb27fd331b93aa'))
narrar._fala_trechos_fish = nunca_fish
p2, u2 = asyncio.run(narrar.fala('Oi.', 'pt-BR-AntonioNeural', '+0%', '/tmp/x.mp3', 'edge', None))
print(json.dumps({"p1": p1, "u1": u1, "travado": narrar.fish_travado(), "p2": p2, "u2": u2}))
`);
  assert.deepEqual(r.p1, [
    [0.0, 0.4, 'Oi.'],
    [0.4, 0.9, 'Tudo?']
  ]);
  assert.equal(r.u1, 'fish');
  assert.equal(r.travado, false);
  assert.deepEqual(r.p2, [[0.0, 0.5, 'Oi.']]);
  assert.equal(r.u2, 'edge');
});

test('fator_ajuste: cabe -> None; acelerar dentro do limite -> o tempo do atempo; 30% mais lenta -> ValueError', () => {
  assert.equal(py(`narrar.fator_ajuste(3.0, 5.0)`), null); // voz mais rápida: só preencher com silêncio
  assert.equal(py(`narrar.fator_ajuste(5.0, 5.0)`), null); // igual: cabe exato
  assert.equal(py(`narrar.fator_ajuste(5.5, 5.0)`), 1.1);
  assert.equal(py(`narrar.fator_ajuste(6.25, 5.0)`), 1.25); // no limite: 25% mais lenta ainda vale
  const r = pyProg(`
import sys, json
sys.path.insert(0, 'scripts')
import narrar
try:
    narrar.fator_ajuste(6.5, 5.0)
    print(json.dumps({"erro": None}))
except ValueError as e:
    print(json.dumps({"erro": str(e)}))
`);
  assert.match(r.erro, /6\.5 s.*5\.0 s/);
  assert.match(r.erro, /30% mais lenta/);
});

test('escala_palavras: tempos multiplicados pelo fator, texto intacto', () => {
  assert.deepEqual(
    py(`narrar.escala_palavras([(0.0, 0.5, 'Oi'), (0.6, 1.0, 'tudo?')], 0.5)`),
    [
      [0.0, 0.25, 'Oi'],
      [0.3, 0.5, 'tudo?']
    ]
  );
  assert.deepEqual(py(`narrar.escala_palavras([], 0.8)`), []);
  assert.deepEqual(py(`narrar.escala_palavras([(1.0, 2.0, 'x')], 1.0)`), [[1.0, 2.0, 'x']]);
});

test('principal_troca: duracoes com tamanho errado, duração inválida ou fontesSeg inválido -> SystemExit claro (sem ffmpeg nem rede)', () => {
  const r = pyProg(`
import sys, json, asyncio, tempfile
sys.path.insert(0, 'scripts')
import narrar

base = {"titulo": "T", "tipo": "trocar-narracao", "origem": "video-x-1",
        "cenas": [{"narracao": "Oi."}, {"narracao": "Tudo?"}],
        "dados": [], "fontesSeg": 5, "duracoes": [2.0, 2.0]}
def tenta(pedido):
    try:
        asyncio.run(narrar.principal_troca(pedido, tempfile.mkdtemp()))
        return None
    except SystemExit as e:
        return str(e)
saida = {
  "tamanho": tenta({**base, "duracoes": [2.0]}),
  "curta": tenta({**base, "duracoes": [2.0, 1.5]}),
  "longa": tenta({**base, "duracoes": [2.0, 181]}),
  "sem_fontes": tenta({k: v for k, v in base.items() if k != "fontesSeg"}),
  "fontes_negativa": tenta({**base, "fontesSeg": -1}),
}
print(json.dumps(saida))
`);
  assert.match(r.tamanho, /duracoes precisa ter uma duração por cena/);
  assert.match(r.curta, /duração da cena 2 é inválida/);
  assert.match(r.longa, /duração da cena 2 é inválida/);
  assert.match(r.sem_fontes, /fontesSeg precisa ser um número/);
  assert.match(r.fontes_negativa, /fontesSeg precisa ser um número/);
});


test('so_voz: Fish funciona -> pede o mp3, legendas.srt com os tempos e notas.md diz Fish', () => {
  const r = pyProg(`
import sys, json, asyncio, os, tempfile, io, contextlib
sys.path.insert(0, 'scripts')
import narrar
os.environ.pop('SEM_VOZ', None)

async def ok_fish(*a, **k):
    return [(0.0, 0.4, 'Oi.'), (0.4, 0.9, 'Tudo?')]
async def nunca_edge(*a, **k):
    raise AssertionError('o Edge não devia ser chamado com o Fish a funcionar')
chamadas = []
narrar._fala_trechos_fish = ok_fish
narrar._fala_trechos = nunca_edge
narrar.roda = lambda *a, **k: chamadas.append([str(x) for x in a])
narrar.duracao = lambda arq: 0.9
pasta = tempfile.mkdtemp()
tmp = tempfile.mkdtemp()
pedido = {"tipo": "voz", "titulo": "Teste", "texto": "Oi. Tudo?", "voz": "pt-BR-AntonioNeural", "provedorVoz": "fish", "vozFish": "eb81775a43bc469dafda02de59d13cb7", "velocidade": "+0%"}
with contextlib.redirect_stdout(io.StringIO()):
    asyncio.run(narrar.so_voz(pedido, pasta, tmp))
srt = open(os.path.join(pasta, 'legendas.srt')).read()
notas = open(os.path.join(pasta, 'notas.md')).read()
print(json.dumps({"srt": srt, "notas": notas, "chamadas": chamadas, "travado": narrar.fish_travado()}))
`);
  assert.ok(r.chamadas.some(c => c[c.length - 1].endsWith('narracao.mp3')), 'pede o ffmpeg para o narracao.mp3');
  assert.match(r.srt, /1\n00:00:00,000 --> 00:00:00,400\nOi\.\n\n2\n00:00:00,400 --> 00:00:00,900\nTudo\?\n/);
  assert.match(r.notas, /Voz: Fish \(eb81775a43bc469dafda02de59d13cb7\) · 1 s/);
  assert.equal(r.travado, false);
});

test('so_voz: voz Fish inválida (proxy 400) -> cai no Edge e o notas.md regista o motivo', () => {
  const r = pyProg(`
import sys, json, asyncio, os, tempfile, io, contextlib
sys.path.insert(0, 'scripts')
import narrar
os.environ.pop('SEM_VOZ', None)

async def voz_invalida(*a, **k):
    raise narrar.ErroFish('proxy respondeu HTTP 400: Voz inválida.')
async def ok_edge(*a, **k):
    return [(0.0, 0.5, 'Oi.')]
narrar._fala_trechos_fish = voz_invalida
narrar._fala_trechos = ok_edge
narrar.roda = lambda *a, **k: None
narrar.duracao = lambda arq: 0.5
pasta = tempfile.mkdtemp()
tmp = tempfile.mkdtemp()
pedido = {"tipo": "voz", "titulo": "Teste", "texto": "Oi.", "voz": "pt-BR-AntonioNeural", "provedorVoz": "fish", "vozFish": "id-invalido", "velocidade": "+0%"}
with contextlib.redirect_stdout(io.StringIO()):
    asyncio.run(narrar.so_voz(pedido, pasta, tmp))
srt = open(os.path.join(pasta, 'legendas.srt')).read()
notas = open(os.path.join(pasta, 'notas.md')).read()
print(json.dumps({"srt": srt, "notas": notas, "travado": narrar.fish_travado()}))
`);
  assert.match(r.srt, /Oi\./, 'a legenda sai na mesma, com a voz do Edge');
  assert.match(
    r.notas,
    /Voz: pt-BR-AntonioNeural \(Edge — Fish indisponível: proxy respondeu HTTP 400: Voz inválida\.\)/
  );
  assert.equal(r.travado, true);
});

test('so_voz: com provedor edge o Fish nem é tentado; Fish 502 -> cai no Edge', () => {
  const r = pyProg(`
import sys, json, asyncio, os, tempfile, io, contextlib
sys.path.insert(0, 'scripts')
import narrar
os.environ.pop('SEM_VOZ', None)

async def nunca_fish(*a, **k):
    raise AssertionError('o Fish não devia ser chamado com provedor edge')
async def falha_502(*a, **k):
    raise narrar.ErroFish('proxy respondeu HTTP 502: O Fish demorou demais. Tente de novo.')
async def ok_edge(*a, **k):
    return [(0.0, 0.5, 'Oi.')]
narrar._fala_trechos = ok_edge
narrar.roda = lambda *a, **k: None
narrar.duracao = lambda arq: 0.9
narrar._fala_trechos_fish = nunca_fish
pasta_a = tempfile.mkdtemp()
with contextlib.redirect_stdout(io.StringIO()):
    asyncio.run(narrar.so_voz({"tipo": "voz", "titulo": "Teste", "texto": "Oi.", "voz": "pt-BR-AntonioNeural", "velocidade": "+0%"}, pasta_a, tempfile.mkdtemp()))
notas_a = open(os.path.join(pasta_a, 'notas.md')).read()
travado_a = narrar.fish_travado()
narrar._fala_trechos_fish = falha_502
pasta_b = tempfile.mkdtemp()
with contextlib.redirect_stdout(io.StringIO()):
    asyncio.run(narrar.so_voz({"tipo": "voz", "titulo": "Teste", "texto": "Oi.", "voz": "pt-BR-AntonioNeural", "provedorVoz": "fish", "vozFish": "eb81775a43bc469dafda02de59d13cb7", "velocidade": "+0%"}, pasta_b, tempfile.mkdtemp()))
notas_b = open(os.path.join(pasta_b, 'notas.md')).read()
print(json.dumps({"notas_a": notas_a, "travado_a": travado_a, "notas_b": notas_b, "travado_b": narrar.fish_travado()}))
`);
  assert.match(r.notas_a, /Voz: pt-BR-AntonioNeural \(Edge\) · 1 s/);
  assert.equal(r.travado_a, false);
  assert.match(
    r.notas_b,
    /Voz: pt-BR-AntonioNeural \(Edge — Fish indisponível: proxy respondeu HTTP 502: O Fish demorou demais\. Tente de novo\.\)/
  );
  assert.equal(r.travado_b, true);
});
