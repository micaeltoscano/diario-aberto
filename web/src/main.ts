import '@fontsource-variable/schibsted-grotesk';
import './estilo.css';
import { CONFIG, normalizarUrlHttp } from './config';

interface Fonte { municipio: string; data: string; pagina: number; link: string; trecho: string }
interface Resposta { encontrou: boolean; titulo?: string | null; resposta: string; fontes: Fonte[]; aviso: string }
interface ExemploGravado { pergunta: string; resposta: string; fontes: Fonte[]; provisorio?: boolean }
interface OpcoesResposta { ehExemplo?: boolean; provisorio?: boolean }

const LIMITE = 1000;
const TEMPO_MINIMO = 1400; // a parede precisa de tempo para acelerar antes de a página voar
const TEMPO_MAXIMO = 60_000;
const TEMPO_ACORDANDO = 2_000;
const TEMPO_SAUDE_MAXIMO = 20_000;
// Espera máxima pelo aquecimento (carga do modelo) antes de enviar a primeira pergunta.
const TEMPO_AQUECER_MAXIMO = 40_000;
const ACELERACAO = 32; // 70 s por volta parada, cerca de 2,2 s procurando
const ARQUIVO_VIDEO_DIRETO = /\.(mp4|webm|ogg)(\?|#|$)/i;
const ICONE_EXTERNO = '<svg aria-hidden="true" width="16" height="16" viewBox="0 0 18 18" fill="none" stroke="currentColor" stroke-width="2.2"><path d="M7 3H3v12h12v-4M10 3h5v5M15 3L8 10"/></svg>';
const EXEMPLOS = [
  'Saiu resultado da seleção de cuidadores em João Pessoa?',
  'Abriu processo seletivo para professor em Itaporanga/PB?',
  'Qual o prazo de posse dos aprovados na Câmara de Maceió?',
];
const MESES = ['janeiro', 'fevereiro', 'março', 'abril', 'maio', 'junho', 'julho', 'agosto', 'setembro', 'outubro', 'novembro', 'dezembro'];
const AVISO_LEGAL = 'Versão em testes. As respostas podem conter erros, confira sempre a fonte.';
const AVISO_VAZIO = 'Tente com outras palavras ou outro período.';
const TITULO_RESERVA = 'A demonstração ao vivo está indisponível agora';

const pegar = <T extends HTMLElement>(id: string): T => document.getElementById(id) as T;
const app = pegar('app');
const abertura = pegar('abertura');
const resultado = pegar('resultado');
const conteudo = pegar('conteudo');
const titulo = pegar('titulo-abertura');
const form = pegar<HTMLFormElement>('form');
const campo = pegar<HTMLTextAreaElement>('pergunta');
const enviar = pegar<HTMLButtonElement>('enviar');
const mensagem = pegar('mensagem');
const status = pegar('status');
const reserva = pegar('reserva');
const plano = pegar('plano');
const seta = enviar.innerHTML;

let ocupado = false;
let espera = 0;
let relogio: number | undefined;
let emReserva = false;
let voltouDeExemplo = false;
let exemplosCache: ExemploGravado[] | null = null;
let promessaExemplos: Promise<ExemploGravado[]> | null = null;
let saudeConcluida = false;
// Aquecimento em andamento: a primeira pergunta espera por ele para cair no mesmo servidor
// já aquecido, em vez de acordar outro do zero.
let aquecimento: Promise<void> = Promise.resolve();
let aquecendo = false;

function aquecerServidor(): void {
  const controlador = new AbortController();
  const timer = window.setTimeout(() => controlador.abort(), TEMPO_AQUECER_MAXIMO);
  aquecendo = true;
  aquecimento = fetch(CONFIG.urlAquecer, { method: 'GET', signal: controlador.signal })
    .then(() => undefined)
    .catch(() => undefined)
    .finally(() => {
      clearTimeout(timer);
      aquecendo = false;
    });
}
let timerAcordando: number | undefined;

/** Cria um elemento. Texto da API entra sempre por textContent, nunca por innerHTML. */
function el<K extends keyof HTMLElementTagNameMap>(tag: K, classe = '', texto = ''): HTMLElementTagNameMap[K] {
  const no = document.createElement(tag);
  if (classe) no.className = classe;
  if (texto) no.textContent = texto;
  return no;
}

// ---------- Parede ----------
const GRIFADAS = new Set(['0-2', '2-1', '3-3']); // coluna-linha
for (let c = 0; c < 5; c++) {
  const coluna = el('div', 'coluna');
  // 5 páginas repetidas duas vezes: a volta de -50% emenda sem salto
  for (let i = 0; i < 10; i++) coluna.append(el('div', GRIFADAS.has(`${c}-${i % 5}`) ? 'mini grifada' : 'mini'));
  plano.append(coluna);
}
function velocidade(v: number): void {
  // updatePlaybackRate acelera sem as páginas pularem de lugar
  plano.querySelectorAll('.coluna').forEach((c) => c.getAnimations().forEach((a) => a.updatePlaybackRate(v)));
}

// ---------- Estados ----------
function mostrarInicio(texto = ''): void {
  emReserva = false;
  voltouDeExemplo = false;
  app.dataset.estado = 'inicio';
  resultado.hidden = true;
  abertura.hidden = false;
  form.hidden = false;
  reserva.hidden = true;
  titulo.textContent = 'O Diário Oficial responde.';
  status.textContent = '';
  campo.value = texto;
  velocidade(1);
}

function mostrarBusca(): void {
  voltouDeExemplo = false;
  app.dataset.estado = 'buscando';
  resultado.hidden = true;
  abertura.hidden = false;
  form.hidden = true;
  reserva.hidden = true;
  mensagem.replaceChildren();
  titulo.textContent = 'Procurando a página…';
  status.textContent = 'Folheando os diários. Isso leva alguns segundos.';
  velocidade(ACELERACAO);
  titulo.focus({ preventScroll: true });
  window.scrollTo(0, 0);
}

function mostrarAvisoErro(tituloErro: string, texto: string): void {
  const caixa = el('div', 'aviso-erro');
  caixa.append(el('strong', '', tituloErro), el('span', '', texto));
  mensagem.replaceChildren(caixa);
}

function mostrarErro(tituloErro: string, texto: string, pergunta: string): void {
  mostrarInicio(pergunta);
  mostrarAvisoErro(tituloErro, texto);
  campo.focus();
}

function bloquear(segundos: number): void {
  clearInterval(relogio);
  espera = segundos;
  const pintar = (): void => {
    enviar.disabled = espera > 0;
    if (espera > 0) {
      enviar.textContent = `${espera}s`;
      enviar.setAttribute('aria-label', 'Aguarde para perguntar de novo');
    } else {
      clearInterval(relogio);
      enviar.innerHTML = seta;
      enviar.setAttribute('aria-label', 'Perguntar');
      if (!emReserva) mensagem.replaceChildren();
    }
  };
  pintar();
  relogio = window.setInterval(() => { espera -= 1; pintar(); }, 1000);
}

function abrirResultado(estado: string, ...nos: HTMLElement[]): void {
  app.dataset.estado = estado;
  velocidade(1);
  abertura.hidden = true;
  resultado.hidden = false;
  conteudo.replaceChildren(...nos);
  window.scrollTo(0, 0);
  conteudo.querySelector<HTMLElement>('h1')?.focus({ preventScroll: true });
}

function mostrarVazio(pergunta: string, textoResposta = '', tituloResposta = ''): void {
  const caixa = el('div', 'vazio');
  const h1 = el('h1', '', tituloResposta || 'Não encontrei isso nos diários');
  h1.tabIndex = -1;
  const detalhe = typeof textoResposta === 'string' && textoResposta.trim()
    ? textoResposta.trim()
    : AVISO_VAZIO;
  caixa.append(el('p', 'feita', pergunta), h1, el('p', '', detalhe));
  abrirResultado('vazio', caixa);
}

function criarFolha(f: Fonte): HTMLElement {
  const [ano, mes, dia] = f.data.split('-');
  const folha = el('article', 'folha');
  const topo = el('div', 'folha-topo');
  const nome = el('strong');
  nome.append('Diário Oficial', el('br'), `de ${f.municipio}`);
  const ref = el('span');
  ref.append(`${dia}/${mes}/${ano}`, el('br'), `página ${f.pagina}`);
  topo.append(nome, ref);

  const linhas = el('div', 'linhas');
  const resto = el('div', 'linhas resto');
  linhas.setAttribute('aria-hidden', 'true');
  resto.setAttribute('aria-hidden', 'true');
  const trecho = el('p', f.trecho.length > 260 ? 'trecho longo' : 'trecho');
  trecho.append(el('mark', '', f.trecho));
  folha.append(topo, linhas, trecho, resto);

  // O link vem só da API ou do arquivo de exemplos. Se não for http(s), não vira link.
  const linkSeguro = normalizarUrlHttp(f.link);
  if (linkSeguro) {
    const a = el('a', 'abrir-pdf', 'Abrir PDF em nova aba');
    a.href = linkSeguro;
    a.target = '_blank';
    a.rel = 'noopener noreferrer';
    a.insertAdjacentHTML('beforeend', ICONE_EXTERNO);
    folha.append(a);
  }
  return folha;
}

function mostrarResposta(pergunta: string, r: Resposta, opcoes: OpcoesResposta = {}): void {
  const texto = el('section', 'resposta');
  const h1 = el('h1', '', pergunta);
  h1.tabIndex = -1;
  const lista = el('div', 'lista');
  lista.setAttribute('role', 'group');
  lista.setAttribute('aria-label', 'Escolha a página do diário');

  let avisoTexto = r.aviso;
  if (opcoes.ehExemplo) {
    avisoTexto = opcoes.provisorio
      ? `Exemplo gravado (exemplo provisório, ainda não conferido manualmente). ${AVISO_LEGAL}`
      : `Exemplo gravado para demonstração, sem consultar a API ao vivo. ${AVISO_LEGAL}`;
  }

  texto.append(
    h1,
    el('p', r.resposta.length > 180 ? 'resposta-texto longa' : 'resposta-texto', r.resposta),
    lista,
    el('p', 'resposta-aviso', avisoTexto),
  );

  const pilha = el('div', 'pilha');
  const folhas = r.fontes.map(criarFolha);
  const botoes = r.fontes.map((f, i) => {
    const [ano, mes, dia] = f.data.split('-');
    const b = el('button');
    b.type = 'button';
    b.append(el('span', '', `${Number(dia)} de ${MESES[Number(mes) - 1]} de ${ano}`), el('span', '', `pág. ${f.pagina}`));
    b.addEventListener('click', () => escolher(i));
    return b;
  });
  function escolher(i: number): void {
    folhas.forEach((folha, k) => {
      const atras = (k - i + folhas.length) % folhas.length;
      folha.dataset.atras = atras > 2 ? 'fora' : String(atras);
      folha.inert = atras !== 0;
    });
    botoes.forEach((b, k) => b.setAttribute('aria-pressed', String(k === i)));
  }
  lista.append(...botoes);
  pilha.append(...folhas);
  escolher(0);
  abrirResultado('resposta', texto, pilha);
}

// ---------- Modo de reserva ----------
function validarExemplo(item: unknown): item is ExemploGravado {
  if (!item || typeof item !== 'object') return false;
  const ex = item as Record<string, unknown>;
  if (typeof ex.pergunta !== 'string' || typeof ex.resposta !== 'string' || !Array.isArray(ex.fontes)) return false;
  return ex.fontes.length > 0 && ex.fontes.every((f) => {
    if (!f || typeof f !== 'object') return false;
    const fonte = f as Record<string, unknown>;
    return (
      typeof fonte.municipio === 'string' &&
      typeof fonte.data === 'string' &&
      typeof fonte.pagina === 'number' &&
      typeof fonte.link === 'string' &&
      typeof fonte.trecho === 'string'
    );
  });
}

async function carregarExemplos(): Promise<ExemploGravado[]> {
  if (exemplosCache) return exemplosCache;
  if (promessaExemplos) return promessaExemplos;
  promessaExemplos = (async () => {
    const res = await fetch(`${CONFIG.baseUrl}exemplos.json`, { method: 'GET' });
    if (!res.ok) throw new Error('exemplos_indisponiveis');
    const json = (await res.json()) as unknown;
    if (!Array.isArray(json)) throw new Error('exemplos_invalidos');
    exemplosCache = json.filter(validarExemplo);
    return exemplosCache;
  })();
  try {
    return await promessaExemplos;
  } catch {
    promessaExemplos = null;
    return [];
  }
}

function criarBlocoVideo(): HTMLElement {
  const videoUrl = normalizarUrlHttp(CONFIG.videoUrl);
  if (!videoUrl) {
    return el('div', 'reserva-video-bloco', 'Vídeo em breve');
  }
  if (ARQUIVO_VIDEO_DIRETO.test(videoUrl)) {
    const video = el('video', 'reserva-midia');
    video.controls = true;
    video.preload = 'metadata';
    video.src = videoUrl;
    return video;
  }
  const iframe = el('iframe', 'reserva-midia');
  iframe.src = videoUrl;
  iframe.title = 'Vídeo de demonstração do Diário Aberto';
  iframe.loading = 'lazy';
  iframe.referrerPolicy = 'strict-origin-when-cross-origin';
  iframe.allow = 'fullscreen; picture-in-picture';
  iframe.allowFullscreen = true;
  return iframe;
}

function preencherReserva(exemplos: ExemploGravado[], carregando: boolean): void {
  const nos: HTMLElement[] = [el('p', 'reserva-titulo', 'Exemplos já respondidos')];

  if (carregando) {
    nos.push(el('p', 'reserva-vazio', 'Carregando exemplos…'));
  } else if (exemplos.length > 0) {
    const lista = el('div', 'lista');
    lista.setAttribute('role', 'group');
    lista.setAttribute('aria-label', 'Exemplos gravados de perguntas respondidas');
    for (const ex of exemplos) {
      const b = el('button');
      b.type = 'button';
      b.append(el('span', '', ex.pergunta), el('span', '', 'Ver'));
      b.addEventListener('click', () => {
        voltouDeExemplo = true;
        mostrarResposta(
          ex.pergunta,
          { encontrou: true, resposta: ex.resposta, fontes: ex.fontes, aviso: AVISO_LEGAL },
          { ehExemplo: true, provisorio: Boolean(ex.provisorio) },
        );
      });
      lista.append(b);
    }
    nos.push(lista);
  } else {
    nos.push(el('p', 'reserva-vazio', 'Não foi possível carregar os exemplos gravados.'));
  }

  const extras = el('div', 'reserva-extras');
  const video = criarBlocoVideo();
  const codigoUrl = normalizarUrlHttp(CONFIG.codigoUrl);
  if (codigoUrl) {
    const linkCodigo = el('a', 'botao-nova reserva-codigo', 'Ver o código');
    linkCodigo.href = codigoUrl;
    linkCodigo.target = '_blank';
    linkCodigo.rel = 'noopener noreferrer';
    linkCodigo.insertAdjacentHTML('beforeend', ICONE_EXTERNO);
    extras.append(video, linkCodigo);
  } else {
    extras.append(video);
  }

  nos.push(extras);
  reserva.replaceChildren(...nos);
}

async function mostrarReserva(detalhe: string, pergunta: string, focarCampo: boolean): Promise<void> {
  emReserva = true;
  clearTimeout(timerAcordando);
  app.dataset.estado = 'reserva';
  resultado.hidden = true;
  abertura.hidden = false;
  form.hidden = false;
  reserva.hidden = false;
  titulo.textContent = 'O Diário Oficial responde.';
  status.textContent = '';
  campo.value = pergunta;
  velocidade(1);
  mostrarAvisoErro(TITULO_RESERVA, detalhe);
  if (focarCampo) campo.focus();

  if (exemplosCache) {
    preencherReserva(exemplosCache, false);
    return;
  }
  preencherReserva([], true);
  const exemplos = await carregarExemplos();
  if (emReserva) preencherReserva(exemplos, false);
}

async function verificarSaude(): Promise<void> {
  saudeConcluida = false;
  clearTimeout(timerAcordando);
  timerAcordando = window.setTimeout(() => {
    if (!saudeConcluida && app.dataset.estado === 'inicio' && !emReserva) {
      status.textContent = 'Acordando o servidor…';
    }
  }, TEMPO_ACORDANDO);

  const controlador = new AbortController();
  const timerTimeout = window.setTimeout(() => controlador.abort(), TEMPO_SAUDE_MAXIMO);
  try {
    const res = await fetch(CONFIG.urlSaude, {
      method: 'GET',
      signal: controlador.signal,
    });
    if (!res.ok) throw new Error('saude_indisponivel');
    saudeConcluida = true;
    aquecerServidor();
    clearTimeout(timerAcordando);
    if (app.dataset.estado === 'inicio' && status.textContent === 'Acordando o servidor…') {
      status.textContent = '';
    }
  } catch {
    saudeConcluida = true;
    clearTimeout(timerAcordando);
    // Só entra automaticamente no modo de reserva se a pessoa ainda estiver na abertura
    // e não tiver enviado uma pergunta.
    if (app.dataset.estado === 'inicio' && !ocupado && !emReserva) {
      void mostrarReserva(
        'O servidor não respondeu. Enquanto isso, veja exemplos reais já respondidos ou confira o vídeo e o código.',
        campo.value,
        false,
      );
    }
  } finally {
    clearTimeout(timerTimeout);
  }
}

// ---------- Pergunta ----------
async function perguntar(bruta: string): Promise<void> {
  if (ocupado || espera > 0) return;
  const pergunta = bruta.trim();
  if (!pergunta) return mostrarErro('Escreva uma pergunta primeiro', 'Pode ser curta, como “tem concurso aberto?”.', '');
  if (pergunta.length > LIMITE) return mostrarErro('Sua pergunta ficou longa demais', 'O limite é de 1.000 caracteres.', pergunta);

  ocupado = true;
  emReserva = false;
  mostrarBusca();
  const minimo = new Promise((ok) => setTimeout(ok, TEMPO_MINIMO));
  try {
    if (aquecendo) await aquecimento;
    const res = await fetch(CONFIG.urlPerguntas, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ pergunta }),
      signal: AbortSignal.timeout(TEMPO_MAXIMO),
    });
    const dados = res.ok ? ((await res.json()) as Resposta) : null;
    await minimo;
    if (dados) {
      if (dados.encontrou && dados.fontes.length > 0) mostrarResposta(pergunta, dados);
      else mostrarVazio(pergunta, dados.encontrou ? '' : dados.resposta, dados.titulo ?? '');
    } else if (res.status === 422) {
      mostrarErro('Não entendi essa pergunta', 'Ela pode estar vazia ou passar de 1.000 caracteres. Ajuste e envie de novo.', pergunta);
    } else if (res.status === 429) {
      mostrarErro('Muitas perguntas seguidas', 'Espere a contagem terminar para perguntar de novo. Seu texto continua aqui.', pergunta);
      bloquear(Math.max(1, Math.ceil(Number(res.headers.get('Retry-After')) || 60)));
    } else if (res.status === 503) {
      await mostrarReserva(
        'Seu texto continua aqui. Enquanto isso, veja exemplos reais já respondidos ou confira o vídeo e o código.',
        pergunta,
        true,
      );
    } else {
      mostrarErro('Não consegui responder agora', 'O serviço está fora do ar ou chegou ao limite de hoje. Tente mais tarde. Seu texto continua aqui.', pergunta);
    }
  } catch {
    await minimo;
    await mostrarReserva(
      'Confira sua internet ou tente de novo mais tarde. Enquanto isso, veja exemplos reais já respondidos.',
      pergunta,
      true,
    );
  } finally {
    ocupado = false;
  }
}

form.addEventListener('submit', (e) => { e.preventDefault(); void perguntar(campo.value); });
campo.addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); void perguntar(campo.value); }
});
campo.addEventListener('input', () => { if (espera === 0 && !emReserva) mensagem.replaceChildren(); });
pegar('nova').addEventListener('click', () => {
  if (voltouDeExemplo) {
    voltouDeExemplo = false;
    void mostrarReserva(
      'Enquanto a demonstração ao vivo não volta, veja exemplos reais já respondidos ou confira o vídeo e o código.',
      '',
      true,
    );
  } else {
    mostrarInicio();
    campo.focus();
  }
});
for (const texto of EXEMPLOS) {
  const b = el('button', '', texto);
  b.type = 'button';
  b.addEventListener('click', () => void perguntar(texto));
  pegar('exemplos').append(b);
}

void verificarSaude();
