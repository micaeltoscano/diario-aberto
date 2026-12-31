// @vitest-environment node
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const DIR = path.dirname(fileURLToPath(import.meta.url));
const DIST = path.resolve(DIR, "../dist");
const PUBLIC = path.resolve(DIR, "../public");

describe("saída do build de produção (dist/)", () => {
  it("usa base /diario-aberto/ no HTML, CSS e inclui exemplos.json", () => {
    const html = fs.readFileSync(path.join(DIST, "index.html"), "utf8");
    expect(html).toContain('src="/diario-aberto/assets/');
    expect(html).toContain('href="/diario-aberto/assets/');

    const matchCsp = html.match(
      /<meta[^>]+http-equiv="Content-Security-Policy"[^>]+content="([^"]+)"/i,
    );
    expect(matchCsp).not.toBeNull();
    const csp = matchCsp?.[1] ?? "";
    expect(csp).toContain("default-src 'self'");
    expect(csp).toContain("connect-src 'self' https://substituir-pela-url-da-api");
    expect(csp).toContain("img-src 'self' data:");
    expect(csp).not.toContain("frame-src");

    const assets = fs.readdirSync(path.join(DIST, "assets"));
    const cssFile = assets.find((nome) => nome.endsWith(".css"));
    expect(cssFile).toBeTruthy();
    const css = fs.readFileSync(path.join(DIST, "assets", cssFile), "utf8");
    const urlsFonte = [...css.matchAll(/url\(([^)]+)\)/g)].map((m) => m[1]);
    expect(urlsFonte.length).toBeGreaterThan(0);
    for (const u of urlsFonte) {
      expect(u.startsWith("/diario-aberto/assets/")).toBe(true);
    }

    const exemplosDist = fs.readFileSync(path.join(DIST, "exemplos.json"), "utf8");
    const exemplosPublic = fs.readFileSync(path.join(PUBLIC, "exemplos.json"), "utf8");
    expect(exemplosDist).toBe(exemplosPublic);
  });
});
