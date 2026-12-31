import { describe, expect, it } from "vitest";
import EXEMPLOS_JSON from "../public/exemplos.json";
import { CODIGO_URL_PADRAO, lerConfig, normalizarBaseUrl } from "../src/config";
import { montarCsp } from "../src/csp";

describe("configuração, CSP e exemplos", () => {
  it("lê config corretamente em desenvolvimento (mesmo domínio) e em produção", () => {
    const dev = lerConfig({ BASE_URL: "/" });
    expect(dev.apiUrl).toBe("");
    expect(dev.urlSaude).toBe("/saude");
    expect(dev.urlAquecer).toBe("/aquecer");
    expect(dev.urlPerguntas).toBe("/perguntas");
    expect(dev.videoUrl).toBe("");
    expect(dev.codigoUrl).toBe(CODIGO_URL_PADRAO);
    expect(dev.baseUrl).toBe("/");

    const prod = lerConfig({
      VITE_API_URL: "https://api.exemplo.org/",
      VITE_VIDEO_URL: "https://www.youtube.com/embed/abc123",
      VITE_CODIGO_URL: "https://github.com/micaeltoscano/diario-aberto/",
      BASE_URL: "/diario-aberto",
    });
    expect(prod.apiUrl).toBe("https://api.exemplo.org");
    expect(prod.urlSaude).toBe("https://api.exemplo.org/saude");
    expect(prod.urlAquecer).toBe("https://api.exemplo.org/aquecer");
    expect(prod.urlPerguntas).toBe("https://api.exemplo.org/perguntas");
    expect(prod.videoUrl).toBe("https://www.youtube.com/embed/abc123");
    expect(prod.codigoUrl).toBe("https://github.com/micaeltoscano/diario-aberto");
    expect(prod.baseUrl).toBe("/diario-aberto/");

    const invalido = lerConfig({
      VITE_API_URL: "javascript:alert(1)",
      VITE_VIDEO_URL: "data:text/html,x",
      VITE_CODIGO_URL: "javascript:void(0)",
    });
    expect(invalido.apiUrl).toBe("");
    expect(invalido.videoUrl).toBe("");
    expect(invalido.codigoUrl).toBe(CODIGO_URL_PADRAO);
    expect(normalizarBaseUrl("diario-aberto")).toBe("/diario-aberto/");
  });

  it("gera CSP com apenas as origens permitidas e frame-src só quando há vídeo", () => {
    const semNada = montarCsp("", "");
    expect(semNada).toContain("default-src 'self'");
    expect(semNada).toContain("connect-src 'self';");
    expect(semNada).toContain("img-src 'self' data:");
    expect(semNada).not.toContain("frame-src");
    expect(semNada).not.toContain("media-src");

    const comApi = montarCsp("https://api.diario.exemplo.org/v1", "");
    expect(comApi).toContain("connect-src 'self' https://api.diario.exemplo.org");
    expect(comApi).not.toContain("frame-src");

    const comIframe = montarCsp(
      "https://api.diario.exemplo.org",
      "https://www.youtube-nocookie.com/embed/xyz",
    );
    expect(comIframe).toContain("frame-src https://www.youtube-nocookie.com");

    const comMp4 = montarCsp(
      "https://api.diario.exemplo.org",
      "https://cdn.exemplo.org/demo.mp4",
    );
    expect(comMp4).toContain("media-src https://cdn.exemplo.org");
    expect(comMp4).not.toContain("frame-src");

    const comUrlInsegura = montarCsp("javascript:alert(1)", "data:text/html,x");
    expect(comUrlInsegura).toContain("connect-src 'self';");
    expect(comUrlInsegura).not.toContain("frame-src");
  });

  it("valida exemplos.json com 4 itens conferidos pela avaliação, de Maceió e sem CPF", () => {
    expect(Array.isArray(EXEMPLOS_JSON)).toBe(true);
    expect(EXEMPLOS_JSON).toHaveLength(4);
    for (const ex of EXEMPLOS_JSON) {
      expect(ex.provisorio).toBe(false);
      expect(ex.pergunta.length).toBeGreaterThan(10);
      expect(ex.resposta.length).toBeGreaterThan(5);
      expect(ex.fontes.length).toBeGreaterThan(0);
      for (const f of ex.fontes) {
        expect(f.municipio).toBe("Maceió");
        expect(f.link).toMatch(/^https?:\/\//);
        expect(f.data).toMatch(/^\d{4}-\d{2}-\d{2}$/);
        expect(typeof f.pagina).toBe("number");
        expect(f.trecho.length).toBeGreaterThan(10);
      }
      const serializado = JSON.stringify(ex);
      expect(serializado).not.toMatch(/\b\d{3}\.\d{3}\.\d{3}-\d{2}\b/);
    }
  });
});
