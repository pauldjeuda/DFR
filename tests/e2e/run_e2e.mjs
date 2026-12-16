// Tests de bout en bout de l'interface (chantier C6) : 14 écrans, accessibilité (axe-core), ressources externes,
// cibles ≥ 44 px, focus visible, captures pour la comparaison visuelle.
// Usage : NODE_PATH=<racine node global>:<dossier node_modules avec axe-core> node run_e2e.mjs URL SORTIE.json DOSSIER_CAPTURES
import { createRequire } from "node:module";
import fs from "node:fs";
const require = createRequire(import.meta.url);
const { chromium } = require("playwright");
const axeSource = fs.readFileSync(require.resolve("axe-core/axe.min.js"), "utf8");
const [base, outFile, shots] = process.argv.slice(2);
fs.mkdirSync(shots, { recursive: true });

const SCREENS = [
  ["01-accueil", "/"], ["02-appareils", "/appareils"], ["03-fichiers", "/fichiers", async (p) => {
    await p.click("button.rowbtn:has-text('Projets')"); await p.waitForSelector("button.rowbtn:has-text('2026')");
    await p.click("button.rowbtn:has-text('2026')"); await p.waitForSelector("button.rowbtn:has-text('Rapport-audit')");
    await p.click("button.rowbtn:has-text('Rapport-audit')"); await p.waitForSelector("#detail:not([hidden]) a:has-text('Télécharger')");
  }],
  ["04-activite", "/activite"], ["05-conflits", "/conflits"], ["06-securite", "/securite"], ["07-appairage", "/ajouter"],
  ["08-suppression", "/suppression"], ["09-bienvenue-profil", "/bienvenue"], ["10-assistant-dossier", "/assistant/dossier"],
  ["11-assistant-appareils", "/assistant/appareils"], ["12-profil", "/profil"], ["13-parametres", "/parametres"], ["14-etats", "/etats"],
];
const JARGON = /\b(rsync|tombstone|sha-?256|daemon|fingerprint|sudo)\b/i;

const browser = await chromium.launch();
const results = [];
async function open(name, path, act, bypassCSP) {
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 1, locale: "fr-FR", reducedMotion: "reduce", bypassCSP });
  const page = await ctx.newPage();
  const external = [], errors = [];
  page.on("request", (r) => { const u = new URL(r.url()); if (!["127.0.0.1", "localhost"].includes(u.hostname) && u.protocol.startsWith("http")) external.push(r.url()); });
  page.on("pageerror", (e) => errors.push(String(e)));
  page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
  await page.goto(base + path, { waitUntil: "load" });
  await page.waitForTimeout(1500);
  if (act) await act(page);
  await page.waitForTimeout(300);
  return { ctx, page, external, errors };
}
for (const [name, path, act] of SCREENS) {
  // 1) avec la politique de sécurité réelle (CSP) : captures, erreurs, ressources externes, cibles, focus, jargon
  const { ctx, page, external, errors } = await open(name, path, act, false);
  await page.screenshot({ path: `${shots}/${name}.png`, fullPage: true });
  const small = await page.evaluate(() => [...document.querySelectorAll("a[href],button,input:not([type=hidden]),select,[role=switch],[role=radio]")]
    .filter((e) => e.offsetParent !== null && !e.closest("[hidden]") && !e.classList.contains("skip"))
    .map((e) => { const r = e.getBoundingClientRect(); return { inline: e.tagName === "A" && !e.classList.contains("btn") && !e.classList.contains("nv") && !e.classList.contains("logo") && !!e.closest("p,li,td,span.small,.small"), el: (e.tagName + (e.id ? "#" + e.id : "") + " " + (e.textContent || e.getAttribute("aria-label") || "").trim().slice(0, 30)), w: Math.round(r.width), h: Math.round(r.height) }; })
    .filter((x) => x.h < 44 && !x.inline));
  await page.keyboard.press("Tab"); await page.keyboard.press("Tab");
  const focus = await page.evaluate(() => { const e = document.activeElement; if (!e || e === document.body) return { ok: false }; const s = getComputedStyle(e); return { ok: s.outlineStyle !== "none" && parseFloat(s.outlineWidth) >= 2, tag: e.tagName }; });
  const text = await page.evaluate(() => document.body.innerText);
  await ctx.close();
  // 2) axe-core exige d'injecter un script : seconde passe, même état, CSP contournée uniquement pour cette injection
  const second = await open(name, path, act, true);
  await second.page.addScriptTag({ content: axeSource });
  const axe = await second.page.evaluate(async () => (await axe.run(document, { runOnly: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "best-practice"] })).violations.map((v) => ({ id: v.id, impact: v.impact, help: v.help, nodes: v.nodes.slice(0, 3).map((n) => n.target.join(" ")) })));
  await second.ctx.close();
  results.push({ name, path, axe, small, focus, external, errors, jargon: (text.match(JARGON) || []) });
}
await browser.close();
fs.writeFileSync(outFile, JSON.stringify(results, null, 1));
const bad = results.filter((r) => r.axe.length || r.small.length || !r.focus.ok || r.external.length || r.errors.length || r.jargon.length);
for (const r of results) console.log(r.name.padEnd(26), "axe:", r.axe.length, "petites cibles:", r.small.length, "focus:", r.focus.ok, "externes:", r.external.length, "erreurs:", r.errors.length, "jargon:", r.jargon.length);
process.exit(bad.length ? 1 : 0);
