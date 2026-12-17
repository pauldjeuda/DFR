// Scénario 13 : parcours d'une personne non technique dans l'interface (Playwright, navigateur réel).
// Lancé par journey_two_machines.sh dans l'espace réseau de chaque conteneur (nsenter) : l'interface écoute sur 127.0.0.1:8080.
// Usage : node journey.mjs show SORTIE_DIR | join SORTIE_DIR HOTE CODE | files SORTIE_DIR NOM_ATTENDU
import { createRequire } from "node:module";
const require = createRequire(import.meta.url);
const { chromium } = require("playwright");
const [mode, out, a1, a2] = process.argv.slice(2);
const base = "http://127.0.0.1:8080";
const browser = await chromium.launch();
const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 }, locale: "fr-FR", reducedMotion: "reduce" });
const page = await ctx.newPage();
const errors = [];
page.on("pageerror", (e) => errors.push(String(e)));
let code = 0;
// Premier lancement : l'assistant de bienvenue (nom, dossier, appareils) s'affiche avant tout le reste, comme pour un vrai utilisateur.
async function welcome(name) {
  await page.goto(base + "/");
  await page.waitForLoadState("load");
  if (!page.url().includes("/bienvenue")) return;
  await page.fill("input[type=text]", name);
  await page.screenshot({ path: `${out}/0a-bienvenue.png` });
  await page.click("button:has-text('Continuer')");
  await page.waitForURL("**/assistant/dossier");
  await page.screenshot({ path: `${out}/0b-dossier.png` });
  await page.click("button:has-text('Continuer')");
  await page.waitForURL("**/assistant/appareils");
  await page.click("a:has-text('Passer')");
  await page.waitForURL(base + "/");
}
try {
  await welcome(mode === "join" ? "Bob" : "Alice");
  if (mode === "show") {
    await page.goto(base + "/ajouter");
    await page.click("button:has-text('Afficher un code sur cet ordinateur')");
    await page.waitForSelector(".codebox");
    const text = (await page.textContent(".codebox")).replace(/\s/g, "");
    if (!/^\d{6}$/.test(text)) throw new Error("code inattendu : " + text);
    await page.screenshot({ path: `${out}/1-afficher-code.png` });
    console.log("CODE=" + text);
  } else if (mode === "join") {
    await page.goto(base + "/ajouter");
    await page.click("button:has-text('Saisir l’adresse à la main')");
    await page.fill("#j-host", a1);
    await page.fill("#j-code", a2);
    await page.screenshot({ path: `${out}/2-saisir-code.png` });
    await page.click("button:has-text('Connecter')");
    await page.waitForSelector("text=Appareil ajouté", { timeout: 60000 });
    await page.screenshot({ path: `${out}/3-appareil-ajoute.png` });
    console.log("JOIN=ok");
  } else if (mode === "files") {
    await page.goto(base + "/fichiers");
    await page.waitForSelector(`text=${a1}`, { timeout: 60000 });
    await page.screenshot({ path: `${out}/4-fichier-recu.png` });
    await page.goto(base + "/appareils");
    await page.waitForTimeout(1500);
    const body = await page.innerText("body");
    await page.screenshot({ path: `${out}/5-appareils.png` });
    console.log("DEVICES_TEXT=" + body.replace(/\s+/g, " ").slice(0, 300));
    console.log("FILE_VISIBLE=ok");
  }
} catch (e) {
  console.log("ECHEC " + e.message);
  await page.screenshot({ path: `${out}/echec-${mode}.png` }).catch(() => {});
  code = 1;
}
if (errors.length) console.log("ERREURS_PAGE=" + JSON.stringify(errors));
await browser.close();
process.exit(code);
