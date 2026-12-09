import { test } from 'node:test';
import assert from 'node:assert/strict';
import { baixaFotoSegura, urlFotoPermitida } from '../scripts/baixar-foto.mjs';

const URL_OK = 'https://upload.wikimedia.org/a.jpg';

test('allowlist aceita apenas hosts HTTPS conhecidos', () => {
  assert.equal(urlFotoPermitida(URL_OK), true);
  assert.equal(urlFotoPermitida('http://upload.wikimedia.org/a.jpg'), false);
  assert.equal(urlFotoPermitida('https://upload.wikimedia.org.evil.test/a.jpg'), false);
  assert.equal(urlFotoPermitida('https://evil.test/a.jpg'), false);
  assert.equal(urlFotoPermitida('https://user@upload.wikimedia.org/a.jpg'), false);
});

test('valida novamente o destino de cada redirecionamento', async () => {
  let chamadas = 0;
  const fakeFetch = async () => {
    chamadas++;
    return new Response(null, { status: 302, headers: { location: 'https://evil.test/arquivo.jpg' } });
  };
  await assert.rejects(() => baixaFotoSegura(URL_OK, { fetchImpl: fakeFetch }), /redirecionamento não permitido/);
  assert.equal(chamadas, 1, 'não pode requisitar o destino não permitido');
});

test('permite redirecionamento entre hosts autorizados', async () => {
  const vistos = [];
  const fakeFetch = async url => {
    vistos.push(url);
    if (vistos.length === 1)
      return new Response(null, { status: 302, headers: { location: 'https://cdn.pixabay.com/a.jpg' } });
    return new Response(new Uint8Array([1, 2, 3]), { status: 200, headers: { 'content-type': 'image/jpeg' } });
  };
  const r = await baixaFotoSegura(URL_OK, { fetchImpl: fakeFetch });
  assert.deepEqual(vistos, [URL_OK, 'https://cdn.pixabay.com/a.jpg']);
  assert.deepEqual([...r.buffer], [1, 2, 3]);
  assert.equal(r.contentType, 'image/jpeg');
});

test('recusa content-length acima do limite antes de ler o corpo', async () => {
  let lido = false;
  const body = new ReadableStream({
    pull(c) { lido = true; c.enqueue(new Uint8Array([1])); c.close(); }
  }, { highWaterMark: 0 });
  const fakeFetch = async () => new Response(body, { status: 200, headers: {
    'content-type': 'image/jpeg', 'content-length': '11'
  }});
  await assert.rejects(() => baixaFotoSegura(URL_OK, { fetchImpl: fakeFetch, maxBytes: 10 }), /maior que 15 MB/);
  assert.equal(lido, false);
});

test('interrompe o stream assim que excede o limite, mesmo sem content-length', async () => {
  let cancelado = false;
  const body = new ReadableStream({
    pull(c) { c.enqueue(new Uint8Array(8)); },
    cancel() { cancelado = true; }
  }, { highWaterMark: 0 });
  const fakeFetch = async () => new Response(body, { status: 200, headers: { 'content-type': 'image/png' } });
  await assert.rejects(() => baixaFotoSegura(URL_OK, { fetchImpl: fakeFetch, maxBytes: 10 }), /maior que 15 MB/);
  assert.equal(cancelado, true);
});

test('limita a quantidade de redirecionamentos', async () => {
  const fakeFetch = async () => new Response(null, { status: 302, headers: { location: '/proximo.jpg' } });
  await assert.rejects(() => baixaFotoSegura(URL_OK, { fetchImpl: fakeFetch, maxRedirects: 2 }), /redirecionamentos demais/);
});
