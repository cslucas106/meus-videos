// Executa código de animação gerado pela IA fora da thread principal.
// O chamador encerra este Worker se o prazo expirar; um loop infinito não congela o render.
import { compila, montaApi } from './animacao.js';

self.onmessage = evento => {
  const p = evento.data || {};
  try {
    const { api, ehPeca } = montaApi({
      f: p.frame,
      fps: p.fps,
      dur: p.dur,
      L: p.L,
      A: p.A,
      u: p.u,
      vertical: p.vertical,
      cor: p.cor,
      tabela: p.tabela,
      ids: p.ids,
      // Árvore de dados simples: React.createElement permanece na thread principal.
      criar: (tag, props, ...filhos) => ({ tag, props, filhos })
    });
    const arvore = compila(p.codigo)(api);
    if (!ehPeca(arvore)) throw new Error('a animação não devolveu um desenho válido');
    self.postMessage({ arvore });
  } catch (erro) {
    self.postMessage({ erro: String(erro?.message || erro).slice(0, 300) });
  }
};
