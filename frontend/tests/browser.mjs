// Run against a dedicated local Compose project. No traces or credential captures.
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { readFileSync, lstatSync } from "node:fs";
import { homedir } from "node:os";
import { join, resolve } from "node:path";
import { parseArgs } from "node:util";
import { chromium } from "playwright";

const { values: options } = parseArgs({
  options: {
    project: { type: "string" },
    port: { type: "string" },
    "publish-demo": { type: "boolean" },
  },
});
const { project, port } = options;
assert(
  project &&
    /^[a-z0-9][a-z0-9_-]{0,47}$/.test(project) &&
    project !== "archguard",
  "Use a dedicated --project",
);
assert(
  port && /^\d{1,5}$/.test(port) && +port > 0 && +port < 65536,
  "Missing --port",
);
const root = resolve(import.meta.dirname, "../..");
const local = "http://127.0.0.1:" + port;
const secrets =
  process.env.ARCHGUARD_SECRETS_DIR ||
  join(homedir(), ".config/archguard", project);
const command = (name, args) =>
  execFileSync(name, args, { cwd: root, encoding: "utf8" }).trim();
assert.equal(
  command("docker", ["port", project + "-gateway-1", "8088/tcp"]),
  "127.0.0.1:" + port,
);
const browser = await chromium.launch();
const context = await browser.newContext({
  viewport: { width: 1366, height: 858 },
  reducedMotion: "reduce",
  serviceWorkers: "block",
});
const page = await context.newPage();
const errors = [];
page.on("pageerror", () => errors.push("Uncaught browser error"));
page.on("console", (msg) => {
  if (msg.type() === "error") errors.push("Browser console error");
});
await page.route("**/*", (route) => {
  if (new URL(route.request().url()).origin !== local) {
    errors.push("Unexpected origin");
    return route.abort();
  }
  return route.continue();
});
page.setDefaultTimeout(15000);
const get = (s) => page.locator(s);
const button = (name) => page.getByRole("button", { name, exact: true });
const input = (name) => get('input[aria-label="' + name + '"]');
const noOverflow = async () =>
  assert(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
    "Horizontal overflow",
  );
async function clean() {
  assert.deepEqual(
    await page.evaluate(() => [
      localStorage.length,
      sessionStorage.length,
      document.cookie.length,
    ]),
    [0, 0, 0],
  );
  assert.equal((await context.cookies()).length, 0);
  assert.equal(
    await get("dialog,.proof,.pill,.patch,.graph,.account").count(),
    0,
  );
  assert.equal(await get("#token").inputValue(), "");
}
async function login(alias) {
  const key = join(secrets, "api_" + alias + ".header");
  const stat = lstatSync(key);
  assert(stat.isFile() && (stat.mode & 0o777) === 0o600);
  await input("Файл доступа").setInputFiles(key);
  await get(".project-choice,.switch-project").first().waitFor();
  if (await get(".project-choice").count()) {
    await get(".project-choice").filter({ hasText: "Quiz" }).click();
  }
  await get(".switch-project").filter({ hasText: "Quiz" }).waitFor();
  if (alias === "A" && options["publish-demo"]) return;
  await page.waitForFunction(
    () => document.querySelector("#example option")?.value === "P01",
  );
}
async function review(id, verdict) {
  if (id) await get("#example").selectOption(id);
  await button("Запустить проверку").click();
  await get(".pill").waitFor({ timeout: 135000 });
  assert.equal(await get(".pill").innerText(), verdict);
  await noOverflow();
}
async function publish() {
  // Share the CLI fixture hashes. Only these immutable bytes can receive automated approval.
  const hashes = JSON.parse(
    command("python3", [
      "-B",
      "-c",
      "import json,sys; sys.path.insert(0,'tests/api'); from check_api import FILES; print(json.dumps(FILES))",
    ]),
  );
  const files = Object.entries(hashes).map(([name, [, expected]]) => {
    const buffer = readFileSync(join(root, "examples/quiz/sources", name));
    assert.equal(createHash("sha256").update(buffer).digest("hex"), expected);
    return {
      name,
      mimeType: name.endsWith(".png") ? "image/png" : "application/pdf",
      buffer,
    };
  });
  assert.equal(files.length, 5);
  await get(".offline").waitFor();
  await page.getByRole("link", { name: "Проверка", exact: true }).click();
  assert(await button("Запустить проверку").isDisabled());
  await page.getByRole("link", { name: "Источники", exact: true }).click();
  const activate = button("Опубликовать редакцию");
  assert(await activate.isDisabled());
  await input("Документы проекта").setInputFiles(files);
  await get(".assertion").waitFor({ timeout: 160000 });
  assert.equal(await get(".doc-row.failed").count(), 0);
  assert.equal(await get(".pager span").innerText(), "1 / 10");
  const confirmed = button("Подтвердить факт");
  for (let i = 0; i < 10; i++) {
    assert(await activate.isDisabled());
    await confirmed.click();
  }
  await button("Отменить подтверждение").click();
  assert(await get(".complete input").isDisabled());
  await confirmed.click();
  assert(await activate.isDisabled());
  await get(".complete input").check();
  await activate.click();
  await get(".notice.success").waitFor({ timeout: 190000 });
  await page.getByRole("link", { name: "К проверке" }).click();
  console.log("Published 5 verified Quiz documents and 10 facts");
}
async function proof(locator) {
  await locator.click();
  await get("dialog .image-btn").waitFor();
  await page.waitForFunction(
    () => document.querySelector("dialog img")?.naturalWidth > 0,
  );
  await button("Изменить масштаб").click();
  await page.keyboard.press("Escape");
  await get("dialog").waitFor({ state: "detached" });
}

try {
  const response = await page.goto(local);
  assert(
    response
      .headers()
      ["content-security-policy"]?.includes("connect-src 'self'"),
  );
  await get("#token").fill("invalid");
  await button("Войти по токену").click();
  await get("[role=alert]").waitFor();
  await clean();
  await login("A");
  if (options["publish-demo"]) await publish();
  await get(".online").waitFor();
  await review("P01", "BLOCK");
  assert.equal(await get(".add mark").innerText(), "notification.delivery");
  assert.equal(await get(".node").count(), 4);
  assert.equal(await get(".e0.added").count(), 1);
  await get("button.diff-line").click();
  assert(await get("#findings").evaluate((e) => e === document.activeElement));
  await proof(button("CDC-01"));
  await proof(get(".e2"));
  await proof(get(".e3"));
  await page.setViewportSize({ width: 375, height: 812 });
  await noOverflow();
  await button("Проверить другую версию").click();
  assert.equal(await get("#example").inputValue(), "P03");
  await review(null, "PASS");
  assert.equal(await get(".graph,.evidence").count(), 0);
  await button("Сведения о доступе").click();
  await button("Сменить пользователя").click();
  await clean();
  await login("B");
  assert.equal(await get('a[href="#sources"],.source-layout').count(), 0);
  await review("P01", "BLOCK");
  assert.equal(await get(".graph,.route").count(), 0);
  assert.equal(await get(".evidence button").count(), 1);
  await proof(button("CDC-01"));
  await button("Проверить другую версию").click();
  const file = (buffer) =>
    input("JSON-запрос").setInputFiles({
      name: "request.json",
      mimeType: "application/json",
      buffer: Buffer.from(buffer),
    });
  await file("{}");
  await get("[role=alert]").waitFor();
  assert(await button("Запустить проверку").isDisabled());
  await file(command("python3", ["-B", "examples/quiz/request.py", "P09"]));
  await get('#example option[value="local"]').waitFor({ state: "attached" });
  await review(null, "REVIEW");
  assert.equal(await get(".graph,.evidence,.rule").count(), 0);
  assert(!(await get("body").innerText()).includes("WS-01"));
  await page.reload();
  await get("#token").waitFor();
  await clean();
  assert.deepEqual(errors, []);
  console.log(
    "Browser OK · FULL P01 BLOCK + 3 crops, P03 PASS · TEAM P01 BLOCK + 1 crop, P09 REVIEW · state cleared",
  );
} finally {
  await browser.close();
}
