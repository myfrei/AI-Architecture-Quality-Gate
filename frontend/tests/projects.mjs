// Dedicated fixture. The same subject is a developer in Orders and a curator in Quiz.
import { chromium } from "playwright";
import assert from "node:assert/strict";
import { join } from "node:path";
import { readFileSync } from "node:fs";
const {
  ARCHGUARD_PORT: port,
  ARCHGUARD_SECRETS_DIR: dir,
  PROJECT_PATCH: patch,
  PROJECT_SHOTS: shots,
} = process.env;
assert(dir && /^\d+$/.test(port) && patch);
const origin = "http://127.0.0.1:" + port;
const browser = await chromium.launch();
const context = await browser.newContext({
  viewport: { width: 1366, height: 858 },
  reducedMotion: "reduce",
  serviceWorkers: "block",
});
context.setDefaultTimeout(18000);
const page = await context.newPage();
const locator = (q) => page.locator(q);
const button = (name) => page.getByRole("button", { name, exact: true });
const shot = async (name) => {
  if (shots) await page.screenshot({ path: join(shots, name + ".png") });
  assert(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  );
};
const errors = [];
context.on("weberror", (e) => errors.push(e.error().name));
await context.route("**/*", (route) =>
  new URL(route.request().url()).origin === origin
    ? route.continue()
    : route.abort(),
);
const pick = async (name, tab = page) => {
  await tab.locator(".project-choice").filter({ hasText: name }).click();
  await tab.locator(".switch-project").filter({ hasText: name }).waitFor();
};
async function login(tab) {
  await tab.goto(origin);
  await tab
    .locator('input[aria-label="Файл доступа"]')
    .setInputFiles(join(dir, "api_A.header"));
  await tab.locator(".project-choice").first().waitFor();
}
async function recognize(tab) {
  const responses = [];
  tab.on("response", (r) => {
    if (r.url().endsWith("/quiz/imports")) responses.push(r.status());
  });
  await tab.getByRole("button", { name: "Распознать пакет проекта" }).click();
  // A rejected batch can never render a crop. Surface the actual failure immediately.
  const img = tab.locator(".source-layout .proof img");
  const alerts = tab.getByRole("alert");
  await img.or(alerts).first().waitFor({ timeout: 135000 });
  assert.deepEqual(
    await alerts.allTextContents(),
    [],
    "Quiz imports HTTP " + responses,
  );
  assert.equal(await tab.locator(".doc-row code").count(), 5);
  assert.equal(
    await img.evaluate(async (el) => {
      await el.decode();
      return el.naturalWidth > 0;
    }),
    true,
  );
  return responses;
}
try {
  await login(page);
  await shot("projects");
  await pick("Orders");
  await locator(".chooser .primary:enabled").waitFor();
  assert.equal(await button("Запустить проверку").count(), 0);
  await shot("orders");
  assert.equal(await locator('a[href="#sources"]').count(), 0);
  const files = await page.evaluateHandle(
    (content) => {
      const data = new DataTransfer();
      data.items.add(
        new File([content], "orders.json", { type: "application/json" }),
      );
      return data;
    },
    readFileSync(patch, "utf8"),
  );
  await locator(".upload-json").dispatchEvent("drop", { dataTransfer: files });
  await files.dispose();
  await locator(".entry .chooser .muted")
    .filter({ hasText: "change.sql" })
    .waitFor();
  await button("Запустить проверку").click();
  await locator(".pill.BLOCK").waitFor({ timeout: 135000 });
  await shot("orders-block");
  await button("DB-01").click();
  await locator("dialog img").waitFor();
  await page.keyboard.press("Escape");
  await button("Проверить другую версию").click();
  assert.equal(await locator(".comparison").count(), 0);
  await page.getByRole("button", { name: /^Сменить проект · / }).click();
  await pick("Quiz");
  await locator("#example").selectOption("P01");
  const admitted = page.waitForResponse(
    (r) => r.request().method() === "POST" && r.url().endsWith("/quiz/reviews"),
  );
  await button("Запустить проверку").click();
  assert.equal((await admitted).status(), 202);
  await page.getByRole("button", { name: /^Сменить проект · / }).click();
  await pick("Orders");
  await locator(".chooser .primary:enabled").waitFor();
  assert.equal(await button("Запустить проверку").count(), 0);
  assert.equal(await locator(".pill,.proof,.patch,.graph,dialog").count(), 0);
  await page.setViewportSize({ width: 390, height: 844 });
  await shot("orders-mobile");
  await page.getByRole("button", { name: /^Сменить проект · / }).click();
  await pick("Quiz");
  await locator("#example").selectOption("P01");
  await button("Запустить проверку").click();
  await locator(".pill.BLOCK").waitFor({ timeout: 135000 });
  await shot("quiz-mobile");
  await page.setViewportSize({ width: 1366, height: 858 });
  await shot("quiz");
  await button("Проверить другую версию").click();
  assert.equal(await locator("#example").inputValue(), "P03");
  await page.locator('a[href="#sources"]').click();
  if (process.argv.includes("--contention")) {
    const peer = await context.newPage();
    await login(peer);
    await pick("Quiz", peer);
    await peer.locator('a[href="#sources"]').click();
    const results = await Promise.all([recognize(page), recognize(peer)]);
    assert.ok(results.flat().includes(429), "No decoder contention observed");
    console.log("Quiz imports HTTP", results);
    await peer.close();
  } else {
    await recognize(page);
  }
  await shot("quiz-draft");
  const approvals = locator(".confirm-row progress");
  assert.equal(await approvals.getAttribute("value"), "0");
  assert.equal(await approvals.getAttribute("max"), "10");
  await page.setViewportSize({ width: 375, height: 812 });
  await locator(".doc-row").nth(1).locator("button").first().click();
  await locator(".facts:focus").waitFor();
  assert((await locator(".facts").boundingBox()).y < 160);
  await locator(".facts img").waitFor();
  assert(await button("Опубликовать редакцию").isDisabled());
  await shot("quiz-source-mobile");
  await button("Выйти").click();
  await locator("#token").waitFor();
  assert.equal(
    await locator(
      ".doc-row,.proof,.account,.project-line,.comparison,.history",
    ).count(),
    0,
  );
  assert.deepEqual(errors, []);
  console.log(
    "Orders TEAM / Quiz FULL, switch during review, mapped sources, mobile and logout OK",
  );
} finally {
  await browser.close();
}
