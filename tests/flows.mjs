import { chromium } from "playwright-core";
import assert from "node:assert/strict";
import { mkdir, mkdtemp, rm, writeFile } from "node:fs/promises";
import { spawn } from "node:child_process";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { once } from "node:events";
import { setTimeout as delay } from "node:timers/promises";
import { randomBytes } from "node:crypto";

const folder = await mkdtemp(join(tmpdir(), "vault-flow-"));
const fixtureDir = join(folder, "fixtures");
const projectDir = join(fixtureDir, "vision_demo");
await mkdir(projectDir, { recursive: true });
await writeFile(
  join(projectDir, "README.md"),
  "# Vision Threshold Demo\n\nInspect edge density with OpenCV.",
);
await writeFile(
  join(projectDir, "demo.py"),
  "import cv2\n\ndef demo(threshold=80):\n    return f'Threshold: {threshold}'\n",
);
await writeFile(
  join(projectDir, "helper.py"),
  "def scale(v):\n    return v * 2\n",
);

const notebookPath = join(fixtureDir, "clusters.ipynb");
await writeFile(
  notebookPath,
  JSON.stringify({
    nbformat: 4,
    nbformat_minor: 5,
    cells: [
      {
        cell_type: "markdown",
        source: [
          "# Customer Segmentation\n\n",
          "Group synthetic shoppers using K-means clustering.",
        ],
      },
      {
        cell_type: "code",
        source: [
          "from sklearn.cluster import KMeans\n",
          "import numpy as np\n",
          "n_clusters = 3\n",
          "pts = np.array([[1,2],[1,4],[2,3],[8,8],[9,7],[8,9],[1,9],[2,8],[9,1],[8,2]])\n",
          "model = KMeans(n_clusters=n_clusters, random_state=0, n_init='auto').fit(pts)\n",
          "print(f'Groups found: {len(set(model.labels_))}')\n",
        ],
        outputs: [{ output_type: "stream", text: ["Groups found: 3\n"] }],
      },
    ],
  }),
);

const key = randomBytes(32).toString("hex");
const server = spawn(
  ".venv/bin/python",
  [
    "-c",
    `from app import app
from werkzeug.serving import make_server
srv=make_server("127.0.0.1",0,app)
print(srv.server_port,flush=True)
srv.serve_forever()`,
  ],
  {
    env: {
      ...process.env,
      VAULT_DATA: join(folder, "data"),
      VAULT_ADMIN_KEY: key,
      GEMINI_API_KEY: "",
    },
  },
);
let browser, page;
const errors = [];
try {
  server.stderr.on("data", (chunk) => {
    if (process.env.DEBUG) console.log(String(chunk));
  });
  const [port] = await Promise.race([
    once(server.stdout, "data"),
    once(server, "exit").then(() => {
      throw Error("Server exited");
    }),
  ]);
  const url = "http://127.0.0.1:" + String(port).trim();
  browser = await chromium.launch({
    executablePath: process.env.CHROME || "/usr/bin/google-chrome",
    args: ["--no-sandbox"],
  });
  page = await browser.newPage();
  page.setDefaultTimeout(6000);
  page.on("pageerror", (e) => errors.push(e.message));
  const role = (kind, name) => page.getByRole(kind, { name, exact: true });
  const click = (name) => role("button", name).click();
  const link = (name) => role("link", name).click();

  // Clean empty state on fresh install
  await page.goto(url);
  await role("heading", "No published projects yet").waitFor();

  // Sign in to Admin
  await link("Admin");
  await page.getByLabel("Admin key").fill(key);
  await click("Sign in");

  // Import a multi-file folder
  await click("Import project");
  await page.locator("input[webkitdirectory]").setInputFiles(projectDir);
  await role("button", "Publish project").waitFor();
  assert.equal(await page.locator(".files code").count(), 3);
  await page.getByLabel("Title").fill("My project");
  await click("Preview");
  await role("heading", "My project").waitFor();
  await click("View code");
  await page.getByRole("button", { name: /helper\.py/ }).click();
  await page.locator(".code").waitFor();
  await click("Back to editor");
  await click("Publish project");
  await role("button", "Try it").waitFor();
  assert.equal(await page.getByText("Copy link").count(), 0);
  const published = page.url();

  // Verify public visitor on mobile viewport
  const visitor = await browser.newPage({
    viewport: { width: 375, height: 812 },
  });
  await visitor.goto(published);
  await visitor
    .getByRole("heading", { name: "My project" })
    .waitFor({ timeout: 5000 });
  assert.ok(
    await visitor.evaluate(() => document.body.scrollWidth <= innerWidth),
  );

  // Unpublish revokes public access
  await link("Edit");
  await click("Unpublish");
  await page.getByText("Private draft", { exact: false }).first().waitFor();
  assert.equal(
    (
      await visitor.request.get(
        published.replace("/project/", "/api/projects/"),
      )
    ).status(),
    404,
  );

  // Delete project
  await role("button", "Edit").first().click();
  await page.getByTitle("Delete project").click();
  await page.locator("dialog .danger").click();

  // Import notebook & execute live demo with modified slider
  await click("Import project");
  await page.locator("input[type=file]").first().setInputFiles(notebookPath);
  await click("Preview");
  await page
    .getByRole("slider", { name: "Number of groups" })
    .press("ArrowRight");
  await click("Run demo");
  await page
    .getByText("Your result", { exact: true })
    .waitFor({ timeout: 24000 });
  assert.equal(await page.locator(".readouts strong").first().innerText(), "4");
  await click("View code");
  await page.locator(".outputs pre").waitFor();
  assert.ok(await page.locator(".token.keyword").count());
  await click("View outputs");
  assert.equal(await page.locator(".code").count(), 0);
  await click("Full notebook");
  await click("Back to editor");
  await click("Publish project");

  // Drag-and-drop single Python script
  await link("Admin");
  await click("Import project");
  await page.locator(".drop").evaluate((el) => {
    const d = new DataTransfer();
    d.items.add(
      new File(
        ["def demo(amount=2):\n    return amount * 3"],
        "train_model.py",
        { type: "text/plain" },
      ),
    );
    el.dispatchEvent(
      new DragEvent("drop", {
        bubbles: true,
        cancelable: true,
        dataTransfer: d,
      }),
    );
  });
  await role("button", "Publish project").waitFor();
  await click("Publish project");
  await role("heading", "Train Model").waitFor();
  await page.locator(".control input").fill("7");
  await click("Run demo");
  await page.getByText("21", { exact: true }).waitFor();

  // Sign out and verify public library browsing, search, filters, view toggle, theme, responsive widths
  await link("Admin");
  await click("Sign out");
  await role("heading", /Project library/).waitFor();
  await page.reload();
  await page.locator("article").first().waitFor();
  assert.equal(await page.locator("article").count(), 2);
  await click("Machine Learning");
  assert.equal(await page.locator("article").count(), 1);
  await click("List view");
  await click("All projects");
  await click("Grid view");
  await page.keyboard.press("/");
  await page.keyboard.type("Customer");
  await page.locator("article").nth(1).waitFor({ state: "detached" });
  await click("Change theme");
  for (const width of [320, 390, 768, 1024, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    await delay(80);
    assert.ok(
      await page.evaluate(() => document.body.scrollWidth <= innerWidth),
      "Overflow at " + width,
    );
  }
  assert.deepEqual(errors, []);
  console.log(
    "Empty state, mobile, demo execution, reader, folder, notebook, drop, review, publishing and access checks passed.",
  );
} catch (e) {
  console.error(errors, await page?.locator("body").innerText());
  throw e;
} finally {
  await browser?.close();
  server.kill();
  await rm(folder, { recursive: true, force: true });
}
