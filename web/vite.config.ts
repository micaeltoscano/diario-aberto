import { defineConfig, loadEnv, type Plugin } from "vite";
import { montarCsp } from "./src/csp";

function pluginCsp(apiUrl?: string, videoUrl?: string): Plugin {
  return {
    name: "diario-aberto-csp",
    apply: "build",
    transformIndexHtml(html) {
      const csp = montarCsp(apiUrl, videoUrl);
      const tag = `  <meta http-equiv="Content-Security-Policy" content="${csp}">\n</head>`;
      return html.replace("</head>", tag);
    },
  };
}

export default defineConfig(({ command, mode }) => {
  const env = loadEnv(mode, process.cwd(), "VITE_");
  const apiUrl = process.env.VITE_API_URL ?? env.VITE_API_URL ?? "";
  const videoUrl = process.env.VITE_VIDEO_URL ?? env.VITE_VIDEO_URL ?? "";
  const base = process.env.VITE_BASE || (command === "build" ? "/diario-aberto/" : "/");

  return {
    base,
    plugins: [pluginCsp(apiUrl, videoUrl)],
    server: {
      host: "127.0.0.1",
      port: 5173,
      proxy: {
        "/perguntas": {
          target: "http://127.0.0.1:8000",
          changeOrigin: true,
        },
        "/saude": {
          target: "http://127.0.0.1:8000",
          changeOrigin: true,
        },
      },
    },
    build: {
      outDir: "dist",
      emptyOutDir: true,
      sourcemap: false,
    },
  };
});
