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
const byok = randomBytes(24).toString("hex");
const loginToken = randomBytes(40).toString("hex");
const server = spawn(
  ".venv/bin/python",
  [
    "-c",
    `from app import app
import auth, designer, os
def verify(token, request, audience):
    assert token == os.environ["FLOW_TOKEN"] and audience == "demo-vault"
    return {"sub":"studio-creator","email":"maker@example.org","name":"Maker","firebase":{"sign_in_provider":"password"}}
auth.id_token.verify_firebase_token = verify
def design(token,files,meta,spec,hint=""):
    assert token == os.environ["FLOW_BYOK"]
    return {"suggested":{"title":"Studio project"},"layout":{"tag":"page","children":[{"tag":"run"},{"tag":"results"}]},"model":"Fixture","entry":spec["entry"]}
designer.generate = design
def cover(token, prompt, photo=False):
    import io
    from PIL import Image
    assert token == os.environ["FLOW_BYOK"]
    result=io.BytesIO()
    Image.new("RGB",(32,32)).save(result,"PNG")
    return result.getvalue()
designer.generate_image = cover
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
      VAULT_LANDING_URL: "https://vault.sumedhnavuda.com",
      GEMINI_API_KEY: "",
      FIREBASE_WEB_CONFIG: JSON.stringify({
        apiKey: randomBytes(20).toString("hex"),
        projectId: "demo-vault",
        authDomain: "demo-vault.firebaseapp.com",
        appId: "fixture",
      }),
      FLOW_TOKEN: loginToken,
      FLOW_BYOK: byok,
      VAULT_USE_FIRESTORE: "0",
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
  await link("Create your Vault");
  await page.locator("summary").click();
  await page.getByLabel("Admin key").fill(key);
  await click("Sign in with admin key");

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

  await role("heading", "Customer Segmentation").waitFor();
  const notebookUrl = page.url();

  // Drag-and-drop single Python script
  await link("Studio");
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
  await link("Studio");
  await click("Sign out");
  await role("heading", /Explore projects/).waitFor();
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
  // Local Firebase network fixtures exercise the actual SDK without creating an account.
  const authCalls = [];
  const firebaseUser = {
    localId: "studio-creator",
    email: "maker@example.org",
    displayName: "Maker",
    emailVerified: false,
  };
  await page.route("https://identitytoolkit.googleapis.com/**", (route) => {
    const endpoint = new URL(route.request().url()).pathname.split(":").pop();
    authCalls.push(endpoint);
    if (endpoint === "update")
      assert.equal(route.request().postDataJSON().displayName, "Maker");
    return route.fulfill({
      json:
        endpoint === "lookup"
          ? { users: [firebaseUser] }
          : {
              ...firebaseUser,
              idToken: loginToken,
              refreshToken: "fixture",
              expiresIn: "3600",
            },
    });
  });
  await page.route("https://securetoken.googleapis.com/**", (route) =>
    route.fulfill({
      json: {
        access_token: loginToken,
        expires_in: "3600",
        refresh_token: "fixture",
      },
    }),
  );
  await page.route("https://apis.google.com/**", (route) => route.abort());
  const usedOn = [];
  page.on("request", (request) => {
    if (request.headers()["x-gemini-key"])
      usedOn.push(new URL(request.url()).pathname);
  });
  await page.goto(url + "/studio");
  await role("button", "Continue with Google").waitFor();
  await click("New to Vault? Create account");
  await page.getByLabel("Display name").fill("Maker");
  const password = randomBytes(12).toString("hex");
  async function credentials() {
    await page.getByLabel("Email", { exact: true }).fill(firebaseUser.email);
    await page.getByLabel("Password", { exact: true }).fill(password);
  }
  await credentials();
  await click("Create account");
  await page.getByText("Free · 0/3 projects", { exact: true }).waitFor();
  assert.ok(authCalls.includes("signUp") && authCalls.includes("update"));
  assert.ok(authCalls.includes("sendOobCode"));
  await page.getByText(/verify your email and sign in again/i).waitFor();
  await click("Import project");
  await page
    .locator("dialog")
    .getByText(/verify your email/i)
    .waitFor();
  assert.equal(await page.locator("dialog input[type=checkbox]").count(), 0);
  await click("Close dialog");
  assert.equal(await page.locator(".item").count(), 0);
  await click("Edit profile");
  await page.getByLabel("Handle", { exact: true }).fill("maker-lab");
  await page.getByLabel("Display name").fill("Maker Lab");
  await click("Save profile");
  await role("link", "@maker-lab").waitFor();
  await page.context().grantPermissions(["clipboard-read", "clipboard-write"]);
  await click("Copy Vault link");
  await page.getByText("Link copied").waitFor();
  assert.equal(
    await page.evaluate(() => navigator.clipboard.readText()),
    url + "/@maker-lab",
  );
  await page.setViewportSize({ width: 320, height: 860 });
  assert.ok(
    await page.evaluate(() => document.body.scrollWidth <= innerWidth),
    "Studio overflow",
  );
  await page.getByLabel("Gemini API key").fill(byok);
  await click("Use key");
  await page.reload();
  await page.getByText("Active in this tab").waitFor();
  assert.equal(
    await page.evaluate((k) => JSON.stringify(localStorage).includes(k), byok),
    false,
  );
  await click("Import project");
  await page
    .locator("input[type=file]")
    .first()
    .setInputFiles({
      name: "studio.py",
      mimeType: "text/plain",
      buffer: Buffer.from("print(2)"),
    });
  await role("button", "Publish project").waitFor();
  assert.equal(
    await page.getByLabel("Title", { exact: true }).inputValue(),
    "Studio project",
  );
  await click("Redesign with Gemini");
  await role("button", "Redesign with Gemini").waitFor();
  await click("Generate with AI");
  await role("button", "Image 1").waitFor();
  await click("Publish project");
  await role("heading", "Studio project").waitFor();
  const projectPath = new URL(page.url()).pathname.replace(
    "/project/",
    "/api/projects/",
  );
  await link("Studio");
  await page.getByText("Free · 1/3 projects", { exact: true }).waitFor();
  assert.equal(await role("link", "Platform Admin").count(), 0);
  await click("Remove key");
  for (const i of [2, 3]) {
    await click("Import project");
    await page
      .locator("input[type=file]")
      .first()
      .setInputFiles({
        name: "experiment_" + i + ".py",
        mimeType: "text/plain",
        buffer: Buffer.from("print(" + i + ")"),
      });
    await page.getByLabel("Title", { exact: true }).fill("Experiment " + i);
    await click("Save draft");
    await page
      .getByText("Free · " + i + "/3 projects", { exact: true })
      .waitFor();
  }
  assert.equal(await page.locator(".item").count(), 3);
  const fourth = await page.request.post(url + "/api/import", {
    headers: { "X-Vault": "1" },
    multipart: {
      files: {
        name: "fourth.py",
        mimeType: "text/plain",
        buffer: Buffer.from("print(4)"),
      },
    },
  });
  assert.equal(fourth.status(), 402);
  assert.equal((await fourth.json()).code, "PLAN_LIMIT");
  await click("Import project");
  await role("dialog", "Upgrade to Pro (Coming soon)").waitFor();
  await click("Back to projects");
  await click("Sign out");
  await role("heading", /Explore projects/).waitFor();
  assert.deepEqual(usedOn, [
    "/api/import",
    projectPath + "/design",
    projectPath + "/cover",
  ]);
  assert.equal(
    await page.evaluate(
      (k) => JSON.stringify(sessionStorage).includes(k),
      byok,
    ),
    false,
  );
  await link("@maker-lab");
  await role("heading", "Maker Lab").waitFor();
  assert.equal(await role("link", "Studio").count(), 0);
  assert.equal(await role("link", "Explore").count(), 0);
  assert.equal(await role("button", "Copy Vault link").count(), 0);
  assert.equal(await page.locator("article").count(), 1);
  assert.ok(
    await page.evaluate(() => document.body.scrollWidth <= innerWidth),
    "Vault overflow",
  );
  await link("Studio project");
  await role("heading", "Studio project").waitFor();
  assert.equal(await role("link", "Edit").count(), 0);
  assert.equal(await role("link", "Studio").count(), 0);
  await link("@maker-lab");
  await role("heading", "Maker Lab").waitFor();
  await page.goto(url + "/admin");
  await credentials();
  await click("Sign in");
  await role("heading", "Maker Lab").waitFor();
  assert.equal(await role("link", "Studio").count(), 0);
  assert.ok(authCalls.includes("signInWithPassword"));
  await page.goto(url + "/owner");
  await role("heading", "Restricted access").waitFor();
  assert.equal(await page.locator("table").count(), 0);
  await link("Back to Studio");
  await click("Sign out");
  await role("heading", /Explore projects/).waitFor();
  await page.goto(url + "/owner");
  await role("heading", "Restricted access").waitFor();
  await link("Back to Studio");
  await page.locator("summary").click();
  await page.getByLabel("Admin key").fill(key);
  await click("Sign in with admin key");
  await link("Platform Admin");
  await role("heading", "Platform Admin").waitFor();
  assert.equal(new URL(page.url()).pathname, "/owner");
  const goal = (name) =>
    page
      .getByRole("progressbar", { name, exact: true })
      .evaluate((el) => [el.value, el.max]);
  assert.deepEqual(await goal("Users"), [2, 1000]);
  assert.deepEqual(await goal("Projects"), [5, 3000]);
  assert.equal(await page.locator(".metric").count(), 6);
  await role("heading", "Traffic & Cost Guard").waitFor();
  const [compUsed, compCap] = await goal("Compute");
  assert.ok(compUsed >= 0 && compCap === 180000);
  assert.deepEqual(await goal("AI setups"), [0, 500]);
  const notice = "Thanks for your patience while we add capacity.";
  await page.getByLabel("Banner message").fill(notice);
  await click("Save");
  const toggleGuard = async (name, checked) => {
    const button = role("switch", name);
    await button.click();
    await page.getByRole("switch", { name, checked }).waitFor();
  };
  // Browser WASM projects keep running locally on the visitor's device even when Cloud Run compute is paused.
  await visitor.goto(notebookUrl);
  const runDemo = visitor.getByRole("button", { name: "Run demo" });
  await runDemo.waitFor();
  await toggleGuard("Pause live runs (Compute)", true);
  await visitor.reload();
  await visitor.getByText(notice).waitFor();
  await visitor.getByText(/Runs in your browser \(WASM\)/).waitFor();
  await runDemo.waitFor();
  await runDemo.click();
  await visitor.getByText(/Live · Your Browser \(WASM\)/).waitFor({ timeout: 30000 });
  await visitor.getByRole("button", { name: "View code" }).click();
  await visitor.locator(".code").waitFor();
  // Switching a project to server engine respects the Cloud Run compute pause.
  const nbId = new URL(notebookUrl).pathname.split("/").pop();
  const patchEngine = async (engine_mode) => {
    const res = await page.request.patch(url + "/api/projects/" + nbId, {
      headers: { "X-Vault": "1" },
      data: { engine_mode },
    });
    assert.equal(res.status(), 200);
  };
  await patchEngine("server");
  await visitor.reload();
  await visitor.getByText(notice).waitFor();
  await visitor
    .getByText(/Live runs and model downloads are temporarily paused/)
    .waitFor();
  await patchEngine("auto");
  await toggleGuard("Pause new signups", true);
  await toggleGuard("Pause free AI (AI access)", true);
  await visitor.goto(url + "/@maker-lab");
  await visitor.getByText(notice).waitFor();
  await visitor.getByRole("link", { name: "Studio project" }).waitFor();
  assert.equal(await visitor.getByText("Try demo").count(), 0);
  await visitor.goto(url + "/studio");
  await visitor.getByText(/Existing members can still sign in/).waitFor();
  assert.ok(
    await visitor
      .getByRole("button", { name: "Sign in", exact: true })
      .isEnabled(),
  );
  assert.ok(
    await visitor.getByRole("button", { name: /New to Vault/ }).isDisabled(),
  );
  const authResponse = await visitor.request.post(url + "/api/auth/firebase", {
    headers: { "X-Vault": "1" },
    data: { idToken: loginToken },
  });
  assert.equal(authResponse.status(), 200);
  await visitor.reload();
  await visitor.getByText(/Free AI setup is temporarily paused/).waitFor();
  await page.reload();
  await role("heading", "Traffic & Cost Guard").waitFor();
  assert.equal(await page.getByLabel("Banner message").inputValue(), notice);
  await toggleGuard("Pause new signups", false);
  await toggleGuard("Pause live runs (Compute)", false);
  await toggleGuard("Pause free AI (AI access)", false);
  await visitor.goto(notebookUrl);
  await runDemo.waitFor();
  assert.equal(await visitor.getByText(notice).count(), 0);
  async function checkConsoleWidths() {
    for (const width of [320, 390, 768, 1024, 1440]) {
      await page.setViewportSize({ width, height: 900 });
      assert.ok(
        await page.evaluate(
          () => document.documentElement.scrollWidth <= innerWidth,
        ),
        "Owner overflow at " + width,
      );
      if (width === 320)
        assert.ok(
          await page
            .locator(".owner-table")
            .evaluate((el) => el.scrollWidth > el.clientWidth),
        );
    }
  }
  await checkConsoleWidths();
  await page.getByLabel("Search users").fill("maker@");
  assert.equal(await page.locator("tbody tr").count(), 1);
  await click("Free");
  const maker = page
    .locator("tbody tr")
    .filter({ hasText: "maker@example.org" });
  await maker.getByText("90d left").waitFor();
  assert.equal(
    await maker.locator(".owner-url").getAttribute("href"),
    "https://vault.sumedhnavuda.com/@maker-lab",
  );
  await click("+90d");
  await maker.getByText("180d left").waitFor();
  await click("Promote Pro");
  await page.getByText("No matching users.").waitFor();
  await click("Pro");
  await role("button", "Set Free").waitFor();
  await click("Filter projects");
  assert.equal(await page.locator("tbody tr").count(), 3);
  await checkConsoleWidths();
  await click("Draft");
  assert.equal(await page.locator("tbody tr").count(), 2);
  await page.getByLabel("Search projects").fill("Experiment 3");
  await click("Publish");
  await page.getByText("No matching projects.").waitFor();
  await click("Published");
  await click("Unpublish");
  await page.getByText("No matching projects.").waitFor();
  await click("All");
  await click("Delete");
  await role("dialog", "Delete project?").waitFor();
  await click("Cancel");
  await click("Delete");
  await click("Delete project");
  await page.getByText("No matching projects.").waitFor();
  await click("All Projects");
  assert.equal(await page.locator("tbody tr").count(), 4);
  await page.getByLabel("Search projects").fill("Experiment 2");
  await link("Edit");
  await role("heading", "Review draft").waitFor();
  assert.equal(
    await page.getByLabel("Title", { exact: true }).inputValue(),
    "Experiment 2",
  );
  await page.goto(url + "/studio");
  await click("Sign out");
  await role("heading", /Explore projects/).waitFor();
  await page.goto(url + "/studio");
  await credentials();
  await click("Sign in");
  await page.getByText("Pro · Unlimited").waitFor();
  assert.equal(await role("link", "Platform Admin").count(), 0);
  await page.goto(url + "/owner");
  await role("heading", "Restricted access").waitFor();
  assert.deepEqual(errors, []);
  console.log(
    "Studio registration, email verification request, public profiles, Free limits, guard switches, owner dashboard, moderation, BYOK, mobile, live demos, imports, publishing and access checks passed.",
  );
} catch (e) {
  console.error(errors, await page?.locator("body").innerText());
  throw e;
} finally {
  await browser?.close();
  server.kill();
  await rm(folder, { recursive: true, force: true });
}
