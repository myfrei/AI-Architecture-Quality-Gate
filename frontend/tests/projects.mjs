// Dedicated fixture. The same subject is a developer in Orders and a curator in Quiz.
import { chromium } from "playwright";
import assert from "node:assert/strict";
import { join } from "node:path";
const {
  ARCHGUARD_PORT: port,
  ARCHGUARD_SECRETS_DIR: dir,
  PROJECT_PATCH: patch,
  PROJECT_SHOTS: shots,
} = process.env;
assert(dir && /^\d+$/.test(port) && patch);
const origin = "http://127.0.0.1:" + port;
const browser = await chromium.launch();
const page = await browser.newPage({
  viewport: { width: 1366, height: 858 },
  reducedMotion: "reduce",
  serviceWorkers: "block",
});
page.setDefaultTimeout(18000);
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
page.on("pageerror", (e) => errors.push(e.name));
await page.route("**/*", (route) =>
  new URL(route.request().url()).origin === origin
    ? route.continue()
    : route.abort(),
);
const pick = async (name) => {
  await locator(".project-choice").filter({ hasText: name }).click();
  await locator(".switch-project").filter({ hasText: name }).waitFor();
};
try {
  await page.goto(origin);
  await locator('input[aria-label="Файл доступа"]').setInputFiles(
    join(dir, "api_developer.header"),
  );
  await locator(".project-choice").first().waitFor();
  await shot("projects");
  await pick("Orders");
  await locator("text=Загрузите запрос из файла JSON").first().waitFor();
  await shot("orders");
  assert.equal(await locator('a[href="#sources"]').count(), 0);
  await locator("#localPatch").setInputFiles(patch);
  await button("Запустить проверку").click();
  await locator(".pill.BLOCK").waitFor({ timeout: 135000 });
  await shot("orders-block");
  await button("DB-01").click();
  await locator("dialog img").waitFor();
  await page.keyboard.press("Escape");
  await button("Сменить проект").click();
  await pick("Quiz");
  await locator("#example").selectOption("P01");
  const admitted = page.waitForResponse(
    (r) => r.request().method() === "POST" && r.url().endsWith("/quiz/reviews"),
  );
  await button("Запустить проверку").click();
  assert.equal((await admitted).status(), 202);
  await button("Сменить проект").click();
  await pick("Orders");
  await locator("text=Загрузите запрос из файла JSON").first().waitFor();
  assert.equal(await locator(".pill,.proof,.patch,.graph,dialog").count(), 0);
  await page.setViewportSize({ width: 390, height: 844 });
  await shot("orders-mobile");
  await button("Сменить проект").click();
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
  await button("Распознать пакет проекта").click();
  await locator(".proof img").waitFor({ timeout: 135000 });
  assert.equal(await locator(".doc-row").count(), 5);
  await shot("quiz-draft");
  await button("Выйти").click();
  await locator("#token").waitFor();
  assert.equal(
    await locator(".doc-row,.proof,.account,.project-line").count(),
    0,
  );
  assert.deepEqual(errors, []);
  console.log(
    "Orders TEAM / Quiz FULL, switch during review, mapped sources, mobile and logout OK",
  );
} finally {
  await browser.close();
}
