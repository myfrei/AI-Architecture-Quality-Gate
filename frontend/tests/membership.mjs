// Dedicated operator fixture. A single assignment becomes zero, then one again.
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { join } from "node:path";
import { chromium } from "playwright";

const {
  ARCHGUARD_PORT: port,
  ARCHGUARD_SECRETS_DIR: dir,
  TEST_STACK: stack,
} = process.env;
assert(dir && /^\d+$/.test(port) && stack && stack !== "archguard");
const run = (cmd, args) =>
  execFileSync(cmd, args, {
    encoding: "utf8",
    cwd: join(import.meta.dirname, "../.."),
  }).trim();
assert.equal(
  run("docker", ["port", stack + "-gateway-1", "8088/tcp"]),
  "127.0.0.1:" + port,
);
const alias = "demo" + Date.now();
const change = (action) =>
  run("python3", [
    "infra/access.py",
    action,
    alias,
    "--project",
    stack,
    "--project-id",
    "orders",
  ]);
const browser = await chromium.launch();
try {
  const page = await browser.newPage({ serviceWorkers: "block" });
  const url = "http://127.0.0.1:" + port;
  await page.route("**/*", (route) =>
    new URL(route.request().url()).origin === url
      ? route.continue()
      : route.abort(),
  );
  run("python3", [
    "infra/projects.py",
    "grant",
    "--project-id",
    "orders",
    "--role",
    "developer",
    "--subject",
    alias,
    "--stack",
    stack,
  ]);
  change("issue");
  const login = async () => {
    await page.goto(url);
    await page
      .locator('input[aria-label="Файл доступа"]')
      .setInputFiles(join(dir, "api_" + alias + ".header"));
  };
  await login();
  await page.locator("#localPatch").waitFor({ state: "attached" });
  assert.equal(await page.locator(".project-choice").count(), 0);
  change("suspend");
  await page.reload();
  await login();
  await page.getByText("Нет доступных проектов").waitFor();
  assert.equal(
    await page.locator(".switch-project,.project-choice,#localPatch").count(),
    0,
  );
  change("restore");
  await page.getByRole("button", { name: "Обновить" }).click();
  const option = page.locator(".project-choice").filter({ hasText: "Orders" });
  await Promise.race([
    option.waitFor(),
    page.locator("#localPatch").waitFor({ state: "attached" }),
  ]);
  if (await option.count()) await option.click();
  await page.locator("#localPatch").waitFor({ state: "attached" });
  console.log("One project, no projects, restored membership OK");
} finally {
  await browser.close();
  change("suspend");
  change("revoke");
}
