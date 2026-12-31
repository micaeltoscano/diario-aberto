export interface ConfigTela {
  /** Endereço base da API sem barra no final. Vazio = mesmo domínio (proxy do Vite/nginx). */
  apiUrl: string;
  urlSaude: string;
  urlAquecer: string;
  urlPerguntas: string;
  /** URL pública do vídeo de demonstração (http/https). Vazio = exibe "Vídeo em breve". */
  videoUrl: string;
  /** Link público do código-fonte no GitHub. */
  codigoUrl: string;
  /** Caminho base onde os arquivos estáticos são servidos (sempre termina com "/"). */
  baseUrl: string;
}

export const CODIGO_URL_PADRAO = 'https://github.com/micaeltoscano/diario-aberto';

/** Devolve a URL http(s) sem barra final, ou string vazia se inválida ou ausente. */
export function normalizarUrlHttp(valor?: string | null): string {
  const texto = (valor ?? '').trim();
  if (!texto) return '';
  try {
    const parsed = new URL(texto);
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return '';
    return parsed.toString().replace(/\/+$/, '');
  } catch {
    return '';
  }
}

/** Extrai apenas a origem (esquema + host + porta) de uma URL http(s). */
export function extrairOrigemHttp(valor?: string | null): string | null {
  const limpa = normalizarUrlHttp(valor);
  if (!limpa) return null;
  return new URL(limpa).origin;
}

/** Normaliza o base path do Vite para sempre começar e terminar com "/". */
export function normalizarBaseUrl(base?: string | null): string {
  const texto = (base ?? '').trim();
  if (!texto || texto === '/') return '/';
  const comInicio = texto.startsWith('/') ? texto : `/${texto}`;
  return comInicio.endsWith('/') ? comInicio : `${comInicio}/`;
}

/** Lê e valida as variáveis públicas da tela a partir de um único ponto. */
export function lerConfig(env: {
  VITE_API_URL?: string;
  VITE_VIDEO_URL?: string;
  VITE_CODIGO_URL?: string;
  BASE_URL?: string;
}): ConfigTela {
  const apiUrl = normalizarUrlHttp(env.VITE_API_URL);
  const videoUrl = normalizarUrlHttp(env.VITE_VIDEO_URL);
  const codigoUrl = normalizarUrlHttp(env.VITE_CODIGO_URL) || CODIGO_URL_PADRAO;
  const baseUrl = normalizarBaseUrl(env.BASE_URL);

  return {
    apiUrl,
    urlSaude: apiUrl ? `${apiUrl}/saude` : '/saude',
    urlAquecer: apiUrl ? `${apiUrl}/aquecer` : '/aquecer',
    urlPerguntas: apiUrl ? `${apiUrl}/perguntas` : '/perguntas',
    videoUrl,
    codigoUrl,
    baseUrl,
  };
}

export const CONFIG: ConfigTela = lerConfig({
  VITE_API_URL: import.meta.env.VITE_API_URL,
  VITE_VIDEO_URL: import.meta.env.VITE_VIDEO_URL,
  VITE_CODIGO_URL: import.meta.env.VITE_CODIGO_URL,
  BASE_URL: import.meta.env.BASE_URL,
});
