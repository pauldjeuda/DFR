// Parcours « CRUD du dossier partagé depuis l'application » (Playwright, navigateur réel) : une étape par appel.
// Usage : node workflow.mjs OUT_DIR MODE ARGS...   (lancé dans l'espace réseau du conteneur par workflow_crud.sh)
//   welcome NOM | mkdir PARENT NOM | upload PARENT FICHIER_HOTE | list CHEMIN | download CHEMIN_FICHIER |
//   versions CHEMIN_FICHIER | restore CHEMIN_FICHIER | api METHODE URL [JSON]
import { createRequire } from "node:module";
import fs from "node:fs";
const require = createRequire(import.meta.url);
const { chromium } = require("playwright");
const [out, mode, a1, a2, a3] = process.argv.slice(2);
fs.mkdirSync(out, { recursive: true });
const base = "http://127.0.0.1:8080";
const browser = await chromium.launch();
const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 }, locale: "fr-FR", reducedMotion: "reduce", acceptDownloads: true });
const page = await ctx.newPage();
const errors = [];
page.on("pageerror", (e) => errors.push(String(e)));
let code = 0;

async function welcome(name) {
  await page.goto(base + "/");
  if (!page.url().includes("/bienvenue")) return;
  await page.fill("input[type=text]", name);
  await page.click("button:has-text('Continuer')"); await page.waitForURL("**/assistant/dossier");
  await page.click("button:has-text('Continuer')"); await page.waitForURL("**/assistant/appareils");
  await page.click("a:has-text('Passer')"); await page.waitForURL(base + "/");
}
// Ouvre /fichiers puis descend dans chaque dossier en cliquant, comme une personne.
async function browse(path) {
  await page.goto(base + "/fichiers");
  for (const part of (path || "").split("/").filter(Boolean)) {
    await page.click(`button.rowbtn:has-text("${part}")`);
    await page.waitForFunction((p) => [...document.querySelectorAll("#crumbs [aria-current=page]")].some((e) => e.textContent === p), part);
  }
  await page.waitForTimeout(500);
}
const names = async () => (await page.$$eval("#rows th button.rowbtn", (els) => els.map((e) => e.textContent.trim())));
const parts = (p) => { const i = p.lastIndexOf("/"); return [i < 0 ? "" : p.slice(0, i), p.slice(i + 1)]; };

try {
  if (mode === "welcome") { await welcome(a1); console.log("OK welcome"); }
  else if (mode === "mkdir") {
    await browse(a1);
    page.once("dialog", (d) => d.accept(a2));
    await page.click("#mkdir");
    await page.waitForSelector("text=Dossier créé");
    await page.waitForTimeout(500);
    const list = await names();
    if (!list.includes(a2)) throw new Error("dossier absent de la liste : " + list.join("|"));
    await page.screenshot({ path: `${out}/mkdir-${a2}.png` });
    console.log("OK mkdir " + a2);
  } else if (mode === "upload") {
    await browse(a1);
    await page.setInputFiles("#picker", a2);
    await page.waitForSelector("text=importé");
    await page.waitForTimeout(800);
    const name = a2.split("/").pop();
    if (!(await names()).includes(name)) throw new Error("fichier absent de la liste après import");
    await page.screenshot({ path: `${out}/upload-${name}.png` });
    console.log("OK upload " + name);
  } else if (mode === "list") {
    await browse(a1); console.log("LIST=" + (await names()).join("|"));
  } else if (mode === "download") {
    const [dir, file] = parts(a1);
    await browse(dir);
    await page.click(`button.rowbtn:has-text("${file}")`);
    await page.waitForSelector("#detail:not([hidden]) a:has-text('Télécharger')");
    const [dl] = await Promise.all([page.waitForEvent("download"), page.click("#detail a:has-text('Télécharger')")]);
    const dest = `${out}/dl-${file}`; await dl.saveAs(dest);
    console.log("DOWNLOADED=" + dest);
  } else if (mode === "versions") {
    const [dir, file] = parts(a1);
    await browse(dir);
    await page.click(`button.rowbtn:has-text("${file}")`);
    await page.waitForSelector("#detail:not([hidden]) a:has-text('Télécharger')");
    await page.waitForTimeout(800);
    console.log("VERSIONS=" + (await page.innerText("#detail")).replace(/\s+/g, " "));
    await page.screenshot({ path: `${out}/versions-${file}.png` });
  } else if (mode === "restore") {
    const [dir, file] = parts(a1);
    await browse(dir);
    await page.click(`button.rowbtn:has-text("${file}")`);
    await page.waitForSelector("#detail button:has-text('Restaurer')");
    page.once("dialog", (d) => d.accept());
    await page.click("#detail button:has-text('Restaurer')");
    await page.waitForSelector("text=Version restaurée");
    console.log("OK restore " + file);
  } else if (mode === "edit") {      // edit FICHIER TEXTE : bouton « Modifier » de l'interface
    const [dir, file] = parts(a1);
    await browse(dir);
    await page.click(`button.rowbtn:has-text("${file}")`);
    await page.click("#detail button[data-act=edit]");
    await page.fill("#editor", a2);
    await page.click("#detail button:has-text('Enregistrer')");
    await page.waitForSelector("text=Enregistré");
    console.log("OK edit " + file);
  } else if (mode === "rename") {    // rename FICHIER NOUVEAU_NOM
    const [dir, file] = parts(a1);
    await browse(dir);
    await page.click(`button.rowbtn:has-text("${file}")`);
    page.once("dialog", (d) => d.accept(a2));
    await page.click("#detail button[data-act=rename]");
    await page.waitForSelector("text=Renommé");
    await page.waitForTimeout(500);
    if (!(await names()).includes(a2)) throw new Error("nouveau nom absent de la liste");
    console.log("OK rename " + file);
  } else if (mode === "delete") {    // delete FICHIER
    const [dir, file] = parts(a1);
    await browse(dir);
    await page.click(`button.rowbtn:has-text("${file}")`);
    page.once("dialog", (d) => d.accept());
    await page.click("#detail button[data-act=delete]");
    await page.waitForSelector("text=Supprimé");
    await page.waitForTimeout(500);
    if ((await names()).includes(file)) throw new Error("fichier encore listé");
    console.log("OK delete " + file);
  } else if (mode === "delete-folder") {  // delete-folder DOSSIER : bouton « Supprimer ce dossier »
    await browse(a1);
    page.once("dialog", (d) => d.accept());
    await page.click("#folder-actions button[data-act=delete-folder]");
    await page.waitForSelector("text=Supprimé");
    console.log("OK delete-folder " + a1);
  } else if (mode === "api") {
    await welcome("Alice");
    const res = await page.evaluate(async ([method, url, body]) => {
      const r = await fetch(url, { method, headers: { "Content-Type": "application/json", "X-CSRF-Token": CSRF }, body: body || undefined });
      return { status: r.status, text: await r.text() };
    }, [a1, a2, a3]);
    console.log(`API ${res.status} ${res.text.replace(/\s+/g, " ").slice(0, 300)}`);
  }
} catch (e) { console.log("ECHEC " + String(e.message).split("\n")[0]); await page.screenshot({ path: `${out}/echec-${mode}.png` }).catch(() => {}); code = 1; }
if (errors.length) console.log("ERREURS_PAGE=" + JSON.stringify(errors));
await browser.close();
process.exit(code);
