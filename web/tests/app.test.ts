import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import HTML_INDEX from "../index.html?raw";

const RESPOSTA_1_FONTE = {
  encontrou: true,
  resposta: "Saiu convocação para professor em Maceió.",
  fontes: [
    {
      municipio: "Maceió",
      data: "2026-08-15",
      pagina: 12,
      link: "https://exemplo.org/diario-12.pdf",
      trecho: "Fica convocado o candidato aprovado para professor.",
    },
  ],
  aviso: "Versão em testes. As respostas podem conter erros, confira sempre a fonte.",
};

const RESPOSTA_5_FONTES = {
  encontrou: true,
  resposta: "Foram encontradas cinco publicações sobre o tema.",
  fontes: [1, 2, 3, 4, 5].map((n) => ({
    municipio: "Maceió",
    data: `2026-08-0${n}`,
    pagina: 10 + n,
    link: `https://exemplo.org/diario-${10 + n}.pdf`,
    trecho: `Trecho oficial número ${n}.`,
  })),
  aviso: "Versão em testes. As respostas podem conter erros, confira sempre a fonte.",
};

const EXEMPLOS_FIXTURE = [
  {
    pergunta: "Qual é a duração mínima da avaliação psicológica?",
    resposta: "A avaliação tem duração mínima de 3 horas.",
    fontes: [
      {
        municipio: "Maceió",
        data: "2026-10-29",
        pagina: 14,
        link: "https://data.queridodiario.ok.org.br/2704302/2026-10-29/exemplo.pdf",
        trecho: "A Avaliação Psicológica terá duração mínima de 3 (três) horas.",
      },
    ],
    provisorio: true,
  },
  {
    pergunta: "Exemplo já conferido sem provisório",
    resposta: "Resposta conferida.",
    fontes: [
      {
        municipio: "Maceió",
        data: "2026-11-27",
        pagina: 27,
        link: "https://data.queridodiario.ok.org.br/2704302/2026-11-27/exemplo2.pdf",
        trecho: "Trecho conferido.",
      },
    ],
    provisorio: false,
  },
];

const atualizarTaxaSpy = vi.fn();

function prepararStubsJsdom(): void {
  atualizarTaxaSpy.mockClear();
  if (!("getAnimations" in Element.prototype)) {
    Object.defineProperty(Element.prototype, "getAnimations", {
      configurable: true,
      value: () => [{ updatePlaybackRate: atualizarTaxaSpy }],
    });
  } else {
    vi.spyOn(Element.prototype, "getAnimations").mockImplementation(
      () => [{ updatePlaybackRate: atualizarTaxaSpy } as unknown as Animation],
    );
  }
  window.scrollTo = vi.fn();
}

function stubFetch(opcoes: {
  saude?: (url: string, init?: RequestInit) => Promise<Response>;
  aquecer?: (url: string, init?: RequestInit) => Promise<Response>;
  perguntas?: (url: string, init?: RequestInit) => Promise<Response>;
  exemplos?: () => Promise<Response>;
} = {}) {
  const perguntasSpy = vi.fn(
    opcoes.perguntas ??
      (async () =>
        new Response(JSON.stringify(RESPOSTA_1_FONTE), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        })),
  );
  const aquecerSpy = vi.fn(
    opcoes.aquecer ??
      (async () => new Response(JSON.stringify({ status: "ok" }), { status: 200 })),
  );
  const saudeSpy = vi.fn(
    opcoes.saude ??
      (async () =>
        new Response(JSON.stringify({ status: "ok" }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        })),
  );
  const exemplosSpy = vi.fn(
    opcoes.exemplos ??
      (async () =>
        new Response(JSON.stringify(EXEMPLOS_FIXTURE), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        })),
  );

  const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.endsWith("/saude")) return saudeSpy(url, init);
    if (url.endsWith("/aquecer")) return aquecerSpy(url, init);
    if (url.endsWith("/perguntas")) return perguntasSpy(url, init);
    if (url.endsWith("exemplos.json")) return exemplosSpy();
    return Promise.reject(new Error(`URL inesperada no teste: ${url}`));
  });
  vi.stubGlobal("fetch", fetchMock);
  return { fetchMock, perguntasSpy, saudeSpy, exemplosSpy, aquecerSpy };
}

async function montarApp(): Promise<void> {
  vi.resetModules();
  const parser = new DOMParser();
  const doc = parser.parseFromString(HTML_INDEX, "text/html");
  document.documentElement.replaceWith(doc.documentElement);
  await import("../src/main");
}

function pegar<T extends HTMLElement>(id: string): T {
  return document.getElementById(id) as T;
}

function submeter(texto: string): void {
  const campo = pegar<HTMLTextAreaElement>("pergunta");
  const form = pegar<HTMLFormElement>("form");
  campo.value = texto;
  form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
}

async function esperarTempoMinimo(): Promise<void> {
  await vi.advanceTimersByTimeAsync(1500);
}

describe("Diário Aberto — tela A página voa", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    prepararStubsJsdom();
    stubFetch();
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  it("renderiza estado inicial com textos para o Brasil todo, aviso de 30 dias, exemplos e parede de 5 colunas", async () => {
    await montarApp();

    const app = pegar("app");
    const texto = document.body.textContent ?? "";
    const metaDesc = document
      .querySelector('meta[name="description"]')
      ?.getAttribute("content");
    const label = document.querySelector('label[for="pergunta"]')?.textContent;
    const placeholder = pegar<HTMLTextAreaElement>("pergunta").placeholder;
    const registro = pegar("registro").textContent ?? "";
    const botoesExemplos = Array.from(
      pegar("exemplos").querySelectorAll("button"),
    ).map((b) => b.textContent);

    expect(app.dataset.estado).toBe("inicio");
    expect(texto).toContain("O Diário Oficial responde.");
    expect(metaDesc).toBe(
      "Pergunte sobre concursos e seleções no Diário Oficial do seu município e veja a página onde está escrito.",
    );
    expect(metaDesc).not.toContain("de Maceió");
    expect(label).toBe(
      "Pergunte sobre concursos e seleções do seu município. Eu mostro a página onde está escrito.",
    );
    expect(placeholder).toBe("Teve convocação para professor em Patos?");
    expect(registro).toContain("30 dias");
    expect(registro).toContain("não substitui a leitura do diário oficial");
    expect(registro).toContain("Versão em testes. As respostas podem conter erros, confira sempre a fonte.");
    expect(registro).toContain("Usa só dados públicos de diários oficiais.");
    expect(registro).not.toContain("Querido Diário");
    expect(botoesExemplos).toEqual([
      "Saiu resultado da seleção de cuidadores em João Pessoa?",
      "Abriu processo seletivo para professor em Itaporanga/PB?",
      "Qual o prazo de posse dos aprovados na Câmara de Maceió?",
    ]);
    expect(pegar("reserva").hidden).toBe(true);
    expect(pegar("plano").querySelectorAll(".coluna")).toHaveLength(5);
    expect(pegar("plano").querySelectorAll(".mini")).toHaveLength(50);
  });

  it("mostra estado buscando, acelera a parede e foca o título", async () => {
    let liberar!: (res: Response) => void;
    stubFetch({
      perguntas: () =>
        new Promise<Response>((resolve) => {
          liberar = resolve;
        }),
    });
    await montarApp();

    submeter("Teve convocação para professor?");

    expect(pegar("app").dataset.estado).toBe("buscando");
    expect(pegar("form").hidden).toBe(true);
    expect(pegar("titulo-abertura").textContent).toBe("Procurando a página…");
    expect(document.activeElement).toBe(pegar("titulo-abertura"));
    expect(atualizarTaxaSpy).toHaveBeenCalledWith(32);

    liberar(
      new Response(JSON.stringify(RESPOSTA_1_FONTE), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    await esperarTempoMinimo();

    expect(pegar("app").dataset.estado).toBe("resposta");
    expect(atualizarTaxaSpy).toHaveBeenCalledWith(1);
  });

  it("evita envio duplo: dois cliques seguidos geram uma única requisição", async () => {
    let liberar!: (res: Response) => void;
    const { perguntasSpy } = stubFetch({
      perguntas: () =>
        new Promise<Response>((resolve) => {
          liberar = resolve;
        }),
    });
    await montarApp();

    const campo = pegar<HTMLTextAreaElement>("pergunta");
    const botao = pegar<HTMLButtonElement>("enviar");
    campo.value = "Quais concursos saíram?";
    pegar<HTMLFormElement>("form").dispatchEvent(
      new Event("submit", { bubbles: true, cancelable: true }),
    );
    botao.click();
    pegar<HTMLFormElement>("form").dispatchEvent(
      new Event("submit", { bubbles: true, cancelable: true }),
    );

    expect(perguntasSpy).toHaveBeenCalledTimes(1);

    liberar(
      new Response(JSON.stringify(RESPOSTA_1_FONTE), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    await esperarTempoMinimo();
  });

  it("exibe resposta com 1 fonte, link seguro e permite voltar com Nova pergunta", async () => {
    await montarApp();

    submeter("Teve convocação para professor?");
    await esperarTempoMinimo();

    expect(pegar("app").dataset.estado).toBe("resposta");
    expect(pegar("resultado").hidden).toBe(false);
    expect(pegar("abertura").hidden).toBe(true);
    expect(pegar("conteudo").textContent).toContain("Saiu convocação para professor em Maceió.");
    expect(pegar("conteudo").textContent).toContain("15 de agosto de 2026");
    expect(pegar("conteudo").textContent).toContain("pág. 12");
    expect(pegar("conteudo").querySelector("mark")?.textContent).toBe(
      "Fica convocado o candidato aprovado para professor.",
    );

    const link = pegar("conteudo").querySelector("a.abrir-pdf") as HTMLAnchorElement | null;
    expect(link).not.toBeNull();
    expect(link?.href).toBe("https://exemplo.org/diario-12.pdf");
    expect(link?.target).toBe("_blank");
    expect(link?.rel).toBe("noopener noreferrer");

    const h1 = pegar("conteudo").querySelector("h1");
    expect(document.activeElement).toBe(h1);

    pegar("nova").click();
    expect(pegar("app").dataset.estado).toBe("inicio");
    expect(document.activeElement).toBe(pegar("pergunta"));
  });

  it("exibe 5 fontes na lista e no máximo 3 folhas visíveis na pilha, trocando ao clicar", async () => {
    stubFetch({
      perguntas: async () =>
        new Response(JSON.stringify(RESPOSTA_5_FONTES), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
    });
    await montarApp();

    submeter("Mostre todas as datas");
    await esperarTempoMinimo();

    const botoes = Array.from(pegar("conteudo").querySelectorAll(".lista button"));
    const folhas = Array.from(
      pegar("conteudo").querySelectorAll(".pilha .folha"),
    ) as HTMLElement[];

    expect(botoes).toHaveLength(5);
    expect(folhas).toHaveLength(5);
    expect(folhas.map((f) => f.dataset.atras)).toEqual(["0", "1", "2", "fora", "fora"]);
    expect(folhas.filter((f) => f.dataset.atras !== "fora")).toHaveLength(3);
    expect(folhas.map((f) => f.inert)).toEqual([false, true, true, true, true]);
    expect(botoes.map((b) => b.getAttribute("aria-pressed"))).toEqual([
      "true",
      "false",
      "false",
      "false",
      "false",
    ]);

    (botoes[3] as HTMLButtonElement).click();
    expect(folhas.map((f) => f.dataset.atras)).toEqual(["2", "fora", "fora", "0", "1"]);
    expect(folhas.map((f) => f.inert)).toEqual([true, true, true, false, true]);
    expect(botoes.map((b) => b.getAttribute("aria-pressed"))).toEqual([
      "false",
      "false",
      "false",
      "true",
      "false",
    ]);
  });

  it("exibe estado vazio com frase fixa quando encontrou=false e resposta vazia", async () => {
    stubFetch({
      perguntas: async () =>
        new Response(
          JSON.stringify({ encontrou: false, resposta: "", fontes: [], aviso: "" }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
    });
    await montarApp();

    submeter("Algo inexistente");
    await esperarTempoMinimo();

    expect(pegar("app").dataset.estado).toBe("vazio");
    expect(pegar("conteudo").querySelector("h1")?.textContent).toBe("Não encontrei isso nos diários");
    expect(pegar("conteudo").textContent).toContain("Tente com outras palavras ou outro período.");
    expect(document.activeElement).toBe(pegar("conteudo").querySelector("h1"));
  });

  it("exibe texto da API por textContent quando encontrou=false e resposta não vazia", async () => {
    const msgFila = "Ainda não temos os diários de Campinas/SP. Ele entrou na lista de pedidos.";
    stubFetch({
      perguntas: async () =>
        new Response(
          JSON.stringify({ encontrou: false, resposta: msgFila, fontes: [], aviso: "" }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
    });
    await montarApp();

    submeter("Teve concurso em Campinas/SP?");
    await esperarTempoMinimo();

    expect(pegar("app").dataset.estado).toBe("vazio");
    expect(pegar("conteudo").querySelector("h1")?.textContent).toBe("Não encontrei isso nos diários");
    expect(pegar("conteudo").textContent).toContain(msgFila);
    expect(pegar("conteudo").textContent).not.toContain("Tente com outras palavras ou outro período.");
    expect(document.activeElement).toBe(pegar("conteudo").querySelector("h1"));
  });

  it("não interpreta HTML na resposta de encontrou=false", async () => {
    const msgXss = '<img src=x onerror="alert(1)">Ainda não temos os diários de X/SP.';
    stubFetch({
      perguntas: async () =>
        new Response(
          JSON.stringify({ encontrou: false, resposta: msgXss, fontes: [], aviso: "" }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
    });
    await montarApp();

    submeter("Teve concurso em X/SP?");
    await esperarTempoMinimo();

    expect(pegar("conteudo").querySelector("img")).toBeNull();
    expect(pegar("conteudo").textContent).toContain(msgXss);
  });

  it("valida pergunta vazia e longa demais sem chamar a API", async () => {
    const { perguntasSpy } = stubFetch();
    await montarApp();

    submeter("   ");
    expect(pegar("mensagem").textContent).toContain("Escreva uma pergunta primeiro");
    expect(document.activeElement).toBe(pegar("pergunta"));
    expect(perguntasSpy).not.toHaveBeenCalled();

    submeter("a".repeat(1001));
    expect(pegar("mensagem").textContent).toContain("Sua pergunta ficou longa demais");
    expect(document.activeElement).toBe(pegar("pergunta"));
    expect(perguntasSpy).not.toHaveBeenCalled();
  });

  it("trata HTTP 422 preservando o texto e devolvendo o foco ao campo", async () => {
    stubFetch({
      perguntas: async () =>
        new Response(JSON.stringify({ detail: "inválida" }), {
          status: 422,
          headers: { "Content-Type": "application/json" },
        }),
    });
    await montarApp();

    submeter("Pergunta recusada");
    await esperarTempoMinimo();

    expect(pegar("app").dataset.estado).toBe("inicio");
    expect(pegar("mensagem").textContent).toContain("Não entendi essa pergunta");
    expect(pegar<HTMLTextAreaElement>("pergunta").value).toBe("Pergunta recusada");
    expect(document.activeElement).toBe(pegar("pergunta"));
  });

  it("trata HTTP 429 com contagem regressiva do Retry-After", async () => {
    stubFetch({
      perguntas: async () =>
        new Response(JSON.stringify({ erro: "limite" }), {
          status: 429,
          headers: { "Content-Type": "application/json", "Retry-After": "15" },
        }),
    });
    await montarApp();

    const botao = pegar<HTMLButtonElement>("enviar");
    submeter("Pergunta no limite");
    await esperarTempoMinimo();

    expect(pegar("mensagem").textContent).toContain("Muitas perguntas seguidas");
    expect(pegar<HTMLTextAreaElement>("pergunta").value).toBe("Pergunta no limite");
    expect(botao.disabled).toBe(true);
    expect(botao.textContent).toBe("15s");

    await vi.advanceTimersByTimeAsync(5000);
    expect(botao.disabled).toBe(true);
    expect(botao.textContent).toBe("10s");

    await vi.advanceTimersByTimeAsync(10000);
    expect(botao.disabled).toBe(false);
    expect(botao.getAttribute("aria-label")).toBe("Perguntar");
    expect(pegar("mensagem").textContent).toBe("");
  });

  it("trata HTTP 503 entrando no modo de reserva e preservando o texto", async () => {
    stubFetch({
      perguntas: async () =>
        new Response(JSON.stringify({ erro: "llm_indisponivel" }), {
          status: 503,
          headers: { "Content-Type": "application/json" },
        }),
    });
    await montarApp();

    submeter("Pergunta com erro 503");
    await esperarTempoMinimo();

    expect(pegar("app").dataset.estado).toBe("reserva");
    expect(pegar("mensagem").textContent).toContain("A demonstração ao vivo está indisponível agora");
    expect(pegar("reserva").hidden).toBe(false);
    expect(pegar("reserva").textContent).toContain("Vídeo em breve");
    expect(pegar("reserva").querySelectorAll(".lista button")).toHaveLength(2);
    const linkCodigo = pegar("reserva").querySelector("a.reserva-codigo") as HTMLAnchorElement | null;
    expect(linkCodigo?.href).toBe("https://github.com/micaeltoscano/diario-aberto");
    expect(linkCodigo?.target).toBe("_blank");
    expect(linkCodigo?.rel).toBe("noopener noreferrer");
    expect(pegar<HTMLTextAreaElement>("pergunta").value).toBe("Pergunta com erro 503");
    expect(document.activeElement).toBe(pegar("pergunta"));
  });

  it("trata falha de rede (sem internet) entrando no modo de reserva e preservando o texto", async () => {
    stubFetch({
      perguntas: () => Promise.reject(new TypeError("Failed to fetch")),
    });
    await montarApp();

    submeter("Pergunta offline");
    await esperarTempoMinimo();

    expect(pegar("app").dataset.estado).toBe("reserva");
    expect(pegar("mensagem").textContent).toContain("A demonstração ao vivo está indisponível agora");
    expect(pegar("reserva").hidden).toBe(false);
    expect(pegar<HTMLTextAreaElement>("pergunta").value).toBe("Pergunta offline");
    expect(document.activeElement).toBe(pegar("pergunta"));
  });

  it("mostra 'Acordando o servidor…' após 2 s sem bloquear digitação nem envio", async () => {
    let liberarSaude!: (res: Response) => void;
    const { perguntasSpy } = stubFetch({
      saude: () =>
        new Promise<Response>((resolve) => {
          liberarSaude = resolve;
        }),
    });
    await montarApp();

    await vi.advanceTimersByTimeAsync(1900);
    expect(pegar("status").textContent).toBe("");

    await vi.advanceTimersByTimeAsync(150);
    expect(pegar("status").textContent).toBe("Acordando o servidor…");
    expect(pegar<HTMLTextAreaElement>("pergunta").disabled).toBe(false);
    expect(pegar<HTMLButtonElement>("enviar").disabled).toBe(false);

    // Se enviar enquanto acorda, a busca segue normalmente
    submeter("Pergunta enquanto acorda");
    expect(pegar("app").dataset.estado).toBe("buscando");
    expect(perguntasSpy).toHaveBeenCalledTimes(1);

    await esperarTempoMinimo();
    expect(pegar("app").dataset.estado).toBe("resposta");

    // Quando /saude finalmente responde, não altera a resposta já exibida
    liberarSaude(new Response(JSON.stringify({ status: "ok" }), { status: 200 }));
    await Promise.resolve();
    expect(pegar("app").dataset.estado).toBe("resposta");
  });

  it("limpa 'Acordando o servidor…' quando /saude responde OK antes de 20 s", async () => {
    let liberarSaude!: (res: Response) => void;
    stubFetch({
      saude: () =>
        new Promise<Response>((resolve) => {
          liberarSaude = resolve;
        }),
    });
    await montarApp();

    await vi.advanceTimersByTimeAsync(2100);
    expect(pegar("status").textContent).toBe("Acordando o servidor…");

    liberarSaude(new Response(JSON.stringify({ status: "ok" }), { status: 200 }));
    await vi.advanceTimersByTimeAsync(0);
    expect(pegar("status").textContent).toBe("");
    expect(pegar("app").dataset.estado).toBe("inicio");
  });

  it("aquece o servidor depois de /saude e a primeira pergunta espera o aquecimento", async () => {
    let liberarAquecer!: (res: Response) => void;
    const { aquecerSpy, perguntasSpy } = stubFetch({
      aquecer: () =>
        new Promise<Response>((resolve) => {
          liberarAquecer = resolve;
        }),
    });
    await montarApp();
    await vi.advanceTimersByTimeAsync(0);
    expect(aquecerSpy).toHaveBeenCalledTimes(1);

    submeter("Teve concurso em Maceió?");
    await vi.advanceTimersByTimeAsync(500);
    expect(perguntasSpy).not.toHaveBeenCalled();

    liberarAquecer(new Response(JSON.stringify({ status: "ok" }), { status: 200 }));
    await vi.advanceTimersByTimeAsync(0);
    expect(perguntasSpy).toHaveBeenCalledTimes(1);
  });

  it("não chama /aquecer se /saude falhar", async () => {
    const { aquecerSpy } = stubFetch({
      saude: async () => new Response("{}", { status: 503 }),
    });
    await montarApp();
    await vi.advanceTimersByTimeAsync(0);
    expect(aquecerSpy).not.toHaveBeenCalled();
  });

  it("entra no modo de reserva se /saude passar de 20 s", async () => {
    const { saudeSpy } = stubFetch({
      saude: (_url, init) =>
        new Promise<Response>((_resolve, reject) => {
          init?.signal?.addEventListener("abort", () => {
            reject(new DOMException("Aborted", "AbortError"));
          });
        }),
    });
    await montarApp();

    expect(saudeSpy).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(2000);
    expect(pegar("status").textContent).toBe("Acordando o servidor…");

    await vi.advanceTimersByTimeAsync(18_100);
    expect(pegar("app").dataset.estado).toBe("reserva");
    expect(pegar("mensagem").textContent).toContain("A demonstração ao vivo está indisponível agora");
    expect(pegar("reserva").querySelectorAll(".lista button")).toHaveLength(2);
  });

  it("entra no modo de reserva se /saude falhar na rede e abre exemplo sem chamar a API", async () => {
    const { saudeSpy, perguntasSpy } = stubFetch({
      saude: () => Promise.reject(new TypeError("Failed to fetch")),
    });
    await montarApp();
    await vi.advanceTimersByTimeAsync(0);

    expect(saudeSpy).toHaveBeenCalledTimes(1);
    expect(pegar("app").dataset.estado).toBe("reserva");

    const botoes = pegar("reserva").querySelectorAll(".lista button");
    expect(botoes).toHaveLength(2);

    (botoes[0] as HTMLButtonElement).click();
    expect(pegar("app").dataset.estado).toBe("resposta");
    expect(pegar("conteudo").textContent).toContain("A avaliação tem duração mínima de 3 horas.");
    expect(pegar("conteudo").textContent).toContain("Exemplo gravado");
    expect(pegar("conteudo").textContent).toContain("exemplo provisório");
    expect(pegar("conteudo").querySelector("mark")?.textContent).toBe(
      "A Avaliação Psicológica terá duração mínima de 3 (três) horas.",
    );
    expect(perguntasSpy).not.toHaveBeenCalled();
    expect(saudeSpy).toHaveBeenCalledTimes(1);

    pegar("nova").click();
    expect(pegar("app").dataset.estado).toBe("reserva");
    expect(document.activeElement).toBe(pegar("pergunta"));
  });

  it("escapa HTML no trecho e bloqueia links javascript: e data:", async () => {
    const xssTrecho = '<img src=x onerror="alert(1)"><script>window.__xss=1</script>';
    const xssResposta = '<svg onload="alert(2)">resposta segura</svg>';
    stubFetch({
      perguntas: async () =>
        new Response(
          JSON.stringify({
            encontrou: true,
            resposta: xssResposta,
            fontes: [
              {
                municipio: "<b>Maceió</b>",
                data: "2026-08-15",
                pagina: 1,
                link: "javascript:alert(3)",
                trecho: xssTrecho,
              },
              {
                municipio: "Maceió",
                data: "2026-08-16",
                pagina: 2,
                link: "data:text/html,<script>alert(4)</script>",
                trecho: "Outro trecho seguro.",
              },
            ],
            aviso: "Aviso",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
    });
    await montarApp();

    submeter("Teste XSS");
    await esperarTempoMinimo();

    const area = pegar("conteudo");
    expect(area.querySelector("script")).toBeNull();
    expect(area.querySelector("img")).toBeNull();
    expect(area.querySelector("b")).toBeNull();
    expect(area.querySelector("a.abrir-pdf")).toBeNull();
    expect(area.textContent).toContain(xssTrecho);
    expect(area.textContent).toContain(xssResposta);
    expect(area.textContent).toContain("<b>Maceió</b>");
  });

  it("envia com Enter e permite quebra de linha com Shift+Enter", async () => {
    const { perguntasSpy } = stubFetch();
    await montarApp();

    const campo = pegar<HTMLTextAreaElement>("pergunta");
    campo.value = "Linha 1";
    campo.dispatchEvent(
      new KeyboardEvent("keydown", { key: "Enter", shiftKey: true, bubbles: true, cancelable: true }),
    );
    expect(perguntasSpy).not.toHaveBeenCalled();

    campo.dispatchEvent(
      new KeyboardEvent("keydown", { key: "Enter", shiftKey: false, bubbles: true, cancelable: true }),
    );
    expect(perguntasSpy).toHaveBeenCalledTimes(1);
    await esperarTempoMinimo();
  });
});
