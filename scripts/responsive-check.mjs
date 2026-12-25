// Responsive check with real Chromium (Playwright).
// For several viewport widths: measures horizontal overflow, key computed
// styles (grid columns, display toggles, subtitle cqw size) and screenshots.
// Writes .responsive-check/report.json, REPORT.md and shot-*.jpg files.
import { chromium } from "playwright";
import { mkdirSync, writeFileSync } from "node:fs";

const BASE = process.env.BASE_URL || "http://127.0.0.1:8123";
const OUT = ".responsive-check";
mkdirSync(OUT, { recursive: true });

const VIEWPORTS = [
  { name: "320", width: 320, height: 640, mobile: true },
  { name: "360", width: 360, height: 740, mobile: true },
  { name: "390", width: 390, height: 844, mobile: true },
  { name: "768", width: 768, height: 1024, mobile: false },
  { name: "1024", width: 1024, height: 768, mobile: false },
  { name: "1440", width: 1440, height: 900, mobile: false },
  { name: "1920", width: 1920, height: 1080, mobile: false },
];
const MOBILE_UA =
  "Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36";

const MEASURE = () => {
  const de = document.documentElement;
  const q = (s) => document.querySelector(s);
  const cs = (sel, prop) => {
    const el = q(sel);
    return el ? getComputedStyle(el)[prop] : null;
  };
  let widest = null, widestRight = 0;
  document.querySelectorAll("body *").forEach((el) => {
    const r = el.getBoundingClientRect();
    if (r.width > 0 && r.right > widestRight) {
      widestRight = r.right;
      const cls =
        typeof el.className === "string" ? el.className.split(" ").join(".") : "";
      widest = el.tagName.toLowerCase() + (cls ? "." + cls : "") + (el.id ? "#" + el.id : "");
    }
  });
  // Force a subtitle cue visible to measure the cqw-based font-size.
  const cue = document.getElementById("cueText");
  const overlay = document.getElementById("subtitleOverlay");
  const wrap = document.getElementById("videoWrap");
  let subFont1 = null, subFont18 = null;
  if (cue && overlay && wrap) {
    cue.textContent = "این یک متن آزمایشی زیرنویس است";
    overlay.hidden = false;
    wrap.style.setProperty("--sub-scale", "1");
    subFont1 = getComputedStyle(cue).fontSize;
    wrap.style.setProperty("--sub-scale", "1.8");
    subFont18 = getComputedStyle(cue).fontSize;
    wrap.style.setProperty("--sub-scale", "1");
  }
  const dlList = q(".dl-list");
  return {
    innerWidth: window.innerWidth,
    innerHeight: window.innerHeight,
    visualWidth: window.visualViewport ? Math.round(window.visualViewport.width) : null,
    docScrollWidth: de.scrollWidth,
    docClientWidth: de.clientWidth,
    overflowX: de.scrollWidth - de.clientWidth,
    widestElement: widest,
    widestRight: Math.round(widestRight),
    viewportMeta: (document.querySelector('meta[name="viewport"]') || {}).content || null,
    mq48: matchMedia("(max-width: 48em)").matches,
    supportsCqw: CSS.supports("width: 1cqw"),
    supportsContainer: CSS.supports("container-type: inline-size"),
    h1FontSize: cs("h1", "fontSize"),
    stepsCols: cs(".steps", "gridTemplateColumns"),
    navlinksDisplay: cs(".navlinks", "display"),
    bottomNavDisplay: cs(".bottom-nav", "display"),
    dlGridCols: cs(".dl-grid", "gridTemplateColumns"),
    dlRowDir: cs(".dl-row", "flexDirection"),
    dlListInnerOverflow: dlList ? dlList.scrollWidth - dlList.clientWidth : null,
    heroHeight: q(".hero") ? Math.round(q(".hero").getBoundingClientRect().height) : null,
    videoWrapWidth: q(".video-wrap") ? Math.round(q(".video-wrap").getBoundingClientRect().width) : null,
    subFontScale1: subFont1,
    subFontScale18: subFont18,
    playerBtnFlexBasis: cs(".player-actions .btn", "flexBasis"),
    subGridCols: cs(".sub-grid", "gridTemplateColumns"),
    rootFontSize: cs("html", "fontSize"),
  };
};

const results = [];
const browser = await chromium.launch();
try {
  for (const vp of VIEWPORTS) {
    const context = await browser.newContext({
      viewport: { width: vp.width, height: vp.height },
      isMobile: vp.mobile,
      hasTouch: vp.mobile,
      deviceScaleFactor: vp.mobile ? 2 : 1,
      userAgent: vp.mobile ? MOBILE_UA : undefined,
    });
    const page = await context.newPage();
    const errors = [];
    page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
    page.on("pageerror", (e) => errors.push(String(e)));
    // Keep the test fast and offline: abort everything except the local server.
    await page.route("**/*", (route) => {
      const url = route.request().url();
      if (url.startsWith(BASE) || url.startsWith("data:") || url.startsWith("blob:")) route.continue();
      else route.abort();
    });
    try {
      await page.goto(BASE + "/index.html", { waitUntil: "load", timeout: 30000 });
      await page.waitForTimeout(1200);
      // Scroll through the page so reveal animations trigger.
      await page.evaluate(async () => {
        const step = Math.max(300, Math.floor(window.innerHeight * 0.8));
        for (let y = 0; y <= document.body.scrollHeight; y += step) {
          window.scrollTo(0, y);
          await new Promise((r) => setTimeout(r, 220));
        }
        window.scrollTo(0, 0);
        document.querySelectorAll(".reveal").forEach((el) => el.classList.add("in"));
      });
      await page.waitForTimeout(900);
      const m = await page.evaluate(MEASURE);
      await page.evaluate(() => window.scrollTo(0, 0));
      await page.waitForTimeout(400);
      await page.screenshot({ path: `${OUT}/shot-${vp.name}.jpg`, type: "jpeg", quality: 62, fullPage: true });
      results.push({ viewport: vp.name, mobile: vp.mobile, ...m, consoleErrors: errors.slice(0, 5) });
      console.log(`[${vp.name}] overflowX=${m.overflowX} widest=${m.widestElement}@${m.widestRight}px h1=${m.h1FontSize} stepsCols=${m.stepsCols}`);
    } catch (err) {
      results.push({ viewport: vp.name, mobile: vp.mobile, error: String(err), consoleErrors: errors.slice(0, 5) });
      console.log(`[${vp.name}] ERROR ${err}`);
    }
    await context.close();
  }
} finally {
  await browser.close();
}

writeFileSync(`${OUT}/report.json`, JSON.stringify(results, null, 2));
const lines = [
  "# Chromium responsive check",
  "",
  "| viewport | overflowX | widest | h1 | steps cols | navlinks | bottomNav | dlGrid | dlRow | subFont 1x/1.8x |",
  "|---|---|---|---|---|---|---|---|---|---|",
];
for (const r of results) {
  if (r.error) { lines.push(`| ${r.viewport} | ERROR: ${r.error} | | | | | | | | |`); continue; }
  const cols = r.stepsCols ? String(r.stepsCols).split(" ").length : "?";
  lines.push(
    `| ${r.viewport} | ${r.overflowX} | ${r.widestElement} @${r.widestRight}px (IW ${r.innerWidth}) | ${r.h1FontSize} | ${cols} | ${r.navlinksDisplay} | ${r.bottomNavDisplay} | ${r.dlGridCols} | ${r.dlRowDir} | ${r.subFontScale1} / ${r.subFontScale18} |`
  );
}
lines.push("", "Full measurements in report.json; screenshots shot-<width>.jpg.");
writeFileSync(`${OUT}/REPORT.md`, lines.join("\n") + "\n");
console.log("Report written to " + OUT + "/REPORT.md");
