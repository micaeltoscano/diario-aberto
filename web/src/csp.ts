const ARQUIVO_VIDEO_DIRETO = /\.(mp4|webm|ogg)(\?|#|$)/i;

function extrairOrigemHttp(valor?: string): string | null {
  const texto = (valor ?? "").trim();
  if (!texto) return null;
  try {
    const parsed = new URL(texto);
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") return null;
    return parsed.origin;
  } catch {
    return null;
  }
}

/** Monta a diretiva de Content-Security-Policy usada na meta tag do build estático. */
export function montarCsp(apiUrl?: string, videoUrl?: string): string {
  const origemApi = extrairOrigemHttp(apiUrl);
  const origemVideo = extrairOrigemHttp(videoUrl);
  const connectSrc = origemApi ? `'self' ${origemApi}` : "'self'";

  const diretivas = [
    "default-src 'self'",
    "script-src 'self'",
    "style-src 'self'",
    `connect-src ${connectSrc}`,
    "img-src 'self' data:",
    "base-uri 'self'",
    "form-action 'self'",
  ];

  if (origemVideo) {
    if (ARQUIVO_VIDEO_DIRETO.test((videoUrl ?? "").trim())) {
      diretivas.push(`media-src ${origemVideo}`);
    } else {
      diretivas.push(`frame-src ${origemVideo}`);
    }
  }

  return `${diretivas.join("; ")};`;
}
