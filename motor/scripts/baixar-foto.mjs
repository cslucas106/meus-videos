// Download seguro de imagens usadas como fotos de fundo.
// Cada salto é validado e o limite é aplicado enquanto o corpo chega.
const HOSTS_FOTO = new Set([
  'upload.wikimedia.org',
  'pixabay.com',
  'cdn.pixabay.com',
  'images-assets.nasa.gov'
]);
export const MAX_FOTO_BYTES = 15 * 1024 * 1024;
export const MAX_REDIRECTS_FOTO = 5;

export function urlFotoPermitida(valor) {
  try {
    const u = new URL(valor);
    return u.protocol === 'https:' &&
      !u.username && !u.password &&
      (!u.port || u.port === '443') &&
      HOSTS_FOTO.has(u.hostname.toLowerCase());
  } catch {
    return false;
  }
}

/** Baixa uma imagem com allowlist por salto e limite aplicado ao stream. */
export async function baixaFotoSegura(url, {
  fetchImpl = fetch,
  maxBytes = MAX_FOTO_BYTES,
  maxRedirects = MAX_REDIRECTS_FOTO,
  signal = AbortSignal.timeout(30000)
} = {}) {
  let atual = String(url || '');
  for (let salto = 0; ; salto++) {
    if (!urlFotoPermitida(atual)) throw new Error('domínio da imagem ou redirecionamento não permitido');
    const r = await fetchImpl(atual, {
      headers: { 'User-Agent': 'meus-videos/1.0 (PocketCode AI; github.com/cslucas106/meus-videos)' },
      redirect: 'manual',
      signal
    });
    if ([301, 302, 303, 307, 308].includes(r.status)) {
      if (salto >= maxRedirects) throw new Error('redirecionamentos demais');
      const location = r.headers.get('location');
      if (!location) throw new Error('redirecionamento sem destino');
      atual = new URL(location, atual).toString();
      try { await r.body?.cancel(); } catch {}
      continue;
    }
    if (!r.ok) throw new Error(`resposta ${r.status}`);
    const tipo = (r.headers.get('content-type') || '').split(';')[0].trim().toLowerCase();
    if (!['image/jpeg', 'image/png'].includes(tipo)) throw new Error(`tipo de imagem não permitido: ${tipo || 'desconhecido'}`);
    const tamanho = Number(r.headers.get('content-length'));
    if (Number.isFinite(tamanho) && tamanho > maxBytes) {
      try { await r.body?.cancel(); } catch {}
      throw new Error('arquivo maior que 15 MB');
    }
    if (!r.body) throw new Error('resposta sem conteúdo');
    const leitor = r.body.getReader();
    const partes = [];
    let total = 0;
    try {
      for (;;) {
        const { done, value } = await leitor.read();
        if (done) break;
        total += value.byteLength;
        if (total > maxBytes) {
          try { await leitor.cancel(); } catch {}
          throw new Error('arquivo maior que 15 MB');
        }
        partes.push(Buffer.from(value));
      }
    } catch (e) {
      try { await leitor.cancel(); } catch {}
      throw e;
    }
    if (!total) throw new Error('imagem vazia');
    return { buffer: Buffer.concat(partes, total), contentType: tipo };
  }
}
