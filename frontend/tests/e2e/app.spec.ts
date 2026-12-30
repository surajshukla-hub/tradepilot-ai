import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import path from "node:path";

const password = process.env.TP_E2E_PASSWORD ?? "", files = path.resolve(import.meta.dirname, "../../../demo-files"), shots = process.env.TP_E2E_SHOTS;
const problems: string[] = [];
let page: Page;

async function signIn(p: Page, who: string) {
  await p.goto("/");
  await p.getByLabel("Email").fill(`${who}@demo.example.invalid`);
  await p.getByLabel("Password").fill(password);
  await p.getByRole("button", { name: "Sign in" }).click();
  await expect(p.getByRole("heading", { name: "Overview" })).toBeVisible();
}
const go = async (name: string) => { await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name, exact: false }).first().click(); };
const shot = async (name: string) => { if (shots) await page.screenshot({ path: `${shots}/${name}.png`, fullPage: true }); };
const dialog = () => page.getByRole("dialog");
const company = async (name: string) => { await page.goto(`/companies?q=${encodeURIComponent(name)}`); await page.getByRole("table", { name: "Companies" }).getByRole("link", { name }).first().click(); await expect(page.getByRole("heading", { level: 1, name })).toBeVisible(); };

test.describe.configure({ mode: "serial" });
test.beforeAll(async ({ browser }) => {
  page = await (await browser.newContext()).newPage();
  page.on("console", (m) => { if (m.type() === "error" && !/status of (4\d\d)/.test(m.text())) problems.push(m.text()); });
  page.on("pageerror", (e) => problems.push(String(e)));
  page.on("request", (r) => { if (!r.url().startsWith(test.info().project.use.baseURL!) && !/^(data|blob):/.test(r.url())) problems.push(`external request ${r.url()}`); });
  await signIn(page, "owner");
});
test.afterAll(async () => { expect(problems, "no script error and no request to another host").toEqual([]); });

test("demo mode is unmistakable", async () => {
  await expect(page.getByText("never leave this computer")).toBeVisible();
  await expect(page.getByText("All records here are synthetic")).toBeVisible();
});

test("buyer-first research: plan, approve, run, inspect sources", async () => {
  await go("Research projects");
  await page.getByRole("link", { name: "Home-textile buyers in Hungary and Austria" }).click();
  await page.getByRole("tab", { name: "Plan" }).click();
  await page.getByRole("button", { name: "Propose a plan" }).click();
  await page.getByRole("button", { name: "Approve plan" }).click();
  await page.getByRole("button", { name: "Start run" }).click();
  await page.getByRole("tab", { name: /^Runs/ }).click();
  await expect(page.getByText("Completed").first()).toBeVisible({ timeout: 60_000 });
  await expect(page.getByText("robots.txt does not permit").first()).toBeVisible();
  await shot("run");
  await page.getByRole("tab", { name: "Companies" }).click();
  await expect(page.getByRole("link", { name: "Bright Loom Trading Kft" })).toBeVisible();
  await shot("project");
  await page.getByLabel("State").selectOption("excluded");
  await expect(page.getByText("sells to consumers only")).toBeVisible();
  await page.getByLabel("State").selectOption("");
  await page.getByLabel("Select Bright Loom Trading Kft").or(page.getByRole("row", { name: /Bright Loom/ }).getByRole("checkbox")).check();
  await page.getByRole("row", { name: /Alpen/ }).getByRole("checkbox").check();
  await page.getByRole("button", { name: "Compare" }).click();
  await expect(page.getByRole("table", { name: "Comparison" })).toContainText("Wholesaler".toLowerCase());
  await shot("compare");
  await company("Bright Loom Trading Kft");
  await expect(page.locator(".cite q").first()).toBeVisible();
  await shot("company");
});

test("duplicate is merged only after review and can be undone", async () => {
  await page.goto("/companies/duplicates");
  const panel = page.locator(".panel", { hasText: "Similar name" });
  await panel.getByRole("button", { name: /Merge into Danube Home Textiles Kft/ }).click();
  await dialog().getByLabel("Reason").fill("Same address");
  await dialog().getByRole("button", { name: /Merge into/ }).click();
  await expect(panel).toHaveCount(0);
  await company("Danube Home Textiles Kft");
  await expect(page.getByRole("button", { name: "Undo merge" })).toBeVisible();
});

test("catalogue upload, review and a supplier-first project", async () => {
  await page.goto("/companies");
  await page.getByRole("button", { name: "Add company" }).click();
  await dialog().getByLabel("Name").fill("Ganga Weave Exports Pvt Ltd");
  await dialog().getByLabel(/^Website/).fill("https://gangaweave.example.invalid");
  await dialog().getByLabel(/^Country/).fill("India");
  await dialog().getByLabel("Role").selectOption("supplier");
  await dialog().getByRole("button", { name: "Add company" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Ganga Weave" })).toBeVisible();
  await page.goto("/catalogue");
  await page.getByRole("button", { name: "Upload" }).click();
  await dialog().getByLabel("File").setInputFiles(path.join(files, "ganga-weave-catalogue.pdf"));
  await dialog().getByLabel(/^Supplier/).selectOption({ label: "Ganga Weave Exports Pvt Ltd" });
  await dialog().getByRole("checkbox").check();
  await dialog().getByRole("button", { name: "Upload" }).click();
  await expect(page.getByText("Products found (3 to review)")).toBeVisible({ timeout: 30_000 });
  await shot("catalogue");
  await page.locator("li.claim", { hasText: "Cotton kitchen towel" }).getByRole("button", { name: "Approve", exact: true }).click();
  await expect(page.getByText("Products found (2 to review)")).toBeVisible();
  await page.goto("/projects");
  await page.getByRole("button", { name: "New project" }).click();
  await dialog().getByLabel("Title").fill("Buyers for the Ganga catalogue");
  await dialog().getByLabel("Way of working").selectOption("supplier-first");
  await dialog().getByLabel(/^Catalogue/).selectOption({ label: "ganga-weave-catalogue.pdf" });
  await dialog().getByLabel("Home textiles").check();
  await dialog().getByLabel(/^Target countries/).fill("Hungary, Austria, Romania");
  await dialog().getByRole("button", { name: "Create project" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Buyers for the Ganga catalogue" })).toBeVisible();
  await page.getByRole("button", { name: "Assess known companies" }).click();
  await expect(page.getByRole("link", { name: "Bright Loom Trading Kft" })).toBeVisible();
});

test("opportunity on the board with a rule-checked move", async () => {
  await page.goto("/crm");
  await page.getByRole("button", { name: "New opportunity" }).click();
  await dialog().getByLabel("Title").fill("Bright Loom towels");
  await dialog().getByLabel("Company").selectOption({ label: "Bright Loom Trading Kft" });
  await dialog().getByLabel("They are the").selectOption("buyer");
  await dialog().getByRole("button", { name: "Create opportunity" }).click();
  await page.getByRole("button", { name: "Move to another stage" }).click();
  await expect(dialog().getByLabel("New stage").locator("option[value=won]")).toHaveCount(0);
  await dialog().getByLabel("New stage").selectOption("qualified");
  await dialog().getByRole("button", { name: "Move" }).click();
  await expect(page.locator(".sub").getByText("Qualified")).toBeVisible();
  await page.goto("/crm?view=board");
  await page.locator(".card", { hasText: "Bright Loom towels" }).dragTo(page.getByRole("region", { name: "Outreach planned" }));
  await expect(page.getByRole("region", { name: "Outreach planned" }).getByText("Bright Loom towels")).toBeVisible();
  await shot("board");
});

test("draft, approval, blocked recipient, documented permission and one simulated message", async () => {
  await company("Bright Loom Trading Kft");
  await page.getByRole("button", { name: "Write a draft" }).click();
  await dialog().getByLabel("Language").selectOption("en");
  await dialog().getByRole("button", { name: "Write draft" }).click();
  await expect(page.getByText("Your published information describes home textiles")).toBeVisible();
  await expect(page.locator(".panel", { hasText: "Permission to contact" }).getByText("Research only")).toBeVisible();
  await page.getByRole("button", { name: "Approve this text" }).click();
  await dialog().getByRole("checkbox").check();
  await dialog().getByRole("button", { name: "Approve this text" }).click();
  await expect(page.locator(".sub").getByText("Approved")).toBeVisible();
  const draft = page.url();
  // Editing removes the approval.
  await page.getByRole("button", { name: "Edit text" }).click();
  await page.getByLabel("Subject").fill("A question about your home-textile range");
  await page.getByRole("button", { name: "Save new version" }).click();
  await expect(page.locator(".sub").getByText("Drafted")).toBeVisible();
  await page.getByRole("button", { name: "Approve this text" }).click();
  await dialog().getByRole("checkbox").check();
  await dialog().getByRole("button", { name: "Approve this text" }).click();
  await expect(page.locator(".sub").getByText("Approved")).toBeVisible();
  await shot("draft");
  await page.goto("/outreach/campaigns");
  await page.getByRole("button", { name: "New campaign" }).click();
  await dialog().getByLabel("Name").fill("Hungarian textile buyers");
  await dialog().getByLabel("Send from").fill("00:00");
  await dialog().getByLabel("Send until").fill("23:59");
  await dialog().getByLabel("Sat").check();
  await dialog().getByLabel("Sun").check();
  await dialog().getByRole("button", { name: "Create campaign" }).click();
  await page.getByRole("button", { name: "Add", exact: true }).click();
  await expect(page.getByText("No one has approved contacting this address for this purpose")).toBeVisible();
  await page.getByRole("button", { name: "Submit for review" }).click();
  await expect(page.getByRole("row", { name: /Bright Loom/ }).getByRole("checkbox")).toBeDisabled();
  await shot("campaign-blocked");
  const campaign = page.url();
  await page.goto(draft);
  await page.getByRole("button", { name: "Review permission" }).click();
  await dialog().getByLabel("Documented basis").selectOption("consent");
  await dialog().getByLabel("Valid until").fill(new Date(Date.now() + 60 * 86400_000).toISOString().slice(0, 10));
  await dialog().getByLabel("Evidence").fill("Synthetic consent form, 21 December 2026, demo folder");
  await dialog().getByRole("button", { name: "Save decision" }).click();
  await expect(page.getByText("Documented consent, valid until")).toBeVisible();
  await page.goto(campaign);
  await page.getByRole("row", { name: /Bright Loom/ }).getByRole("checkbox").check();
  await page.getByLabel(/I checked the recipient/).check();
  await page.getByRole("button", { name: "Authorize 1 message" }).click();
  await page.getByRole("button", { name: "Start simulated sending" }).click();
  await expect(page.locator(".sub").getByText("Completed")).toBeVisible({ timeout: 30_000 });
  await expect(page.getByRole("row", { name: /Bright Loom/ }).getByText("Accepted")).toBeVisible();
  await shot("campaign");
});

async function answer(kind: string) {
  await page.goto("/outreach/messages");
  await page.getByRole("link", { name: "A question about your home-textile range" }).click();
  await page.getByRole("button", { name: "Simulate an answer" }).click();
  await dialog().getByLabel("Kind").selectOption(kind);
  await dialog().getByRole("button", { name: "Put into the demo inbox" }).click();
  await expect(dialog()).toHaveCount(0);
}
test("reply creates work, opt-out blocks the address", async () => {
  await answer("interested");
  await page.goto("/inbox");
  await page.getByRole("link", { name: "Re: your message" }).click({ timeout: 30_000 });
  await expect(page.getByText("Could you share your minimum order quantity").first()).toBeVisible();
  await shot("thread");
  await page.goto("/crm");
  await page.getByRole("link", { name: "Bright Loom towels" }).click();
  await expect(page.getByText("Something new happened here")).toBeVisible();
  await answer("opt-out");
  await expect(async () => { await page.goto("/settings/suppression"); await expect(page.getByRole("cell", { name: "procurement@brightloom.example.invalid" })).toBeVisible({ timeout: 1500 }); }).toPass({ timeout: 30_000 });
  await expect(page.getByRole("row", { name: /procurement@brightloom/ }).getByRole("button", { name: "Lift" })).toHaveCount(0);
  await company("Bright Loom Trading Kft");
  await page.getByRole("tab", { name: /^Contact/ }).click();
  await expect(page.getByText("Suppressed (opt-out)").first()).toBeVisible();
});

test("requirement, RFQ, extracted and entered quote, comparison", async () => {
  await page.goto("/rfqs");
  await page.getByRole("button", { name: "New buyer requirement" }).click();
  await dialog().getByLabel("Title").fill("Cotton kitchen towels");
  await dialog().getByLabel("Product category").selectOption({ label: "Home textiles" });
  await dialog().getByLabel("Specifications").first().fill("Material: Cotton\nSize: 50 x 70 cm\nWeave:");
  await dialog().getByLabel(/^Quantity/).first().fill("2000");
  await dialog().getByLabel(/^Target price/).first().fill("secret 1.50");
  await dialog().getByRole("button", { name: "Save requirement" }).click();
  await page.getByRole("button", { name: "Confirm with buyer's data" }).click();
  await page.getByRole("button", { name: "Create RFQ" }).click();
  await dialog().getByRole("button", { name: "Create RFQ" }).click();
  await expect(page.getByText("Weave: open, please propose")).toBeVisible();
  await expect(page.locator("main")).not.toContainText("secret 1.50");
  await page.getByRole("row", { name: /Ganga Weave/ }).getByRole("checkbox").check();
  await page.getByRole("button", { name: "Add 1 to RFQ" }).click();
  await expect(page.getByRole("table", { name: "Suppliers asked" }).getByText("Ganga Weave")).toBeVisible();
  await page.getByRole("button", { name: "Read from a document" }).click();
  await dialog().getByLabel("File").setInputFiles(path.join(files, "ganga-quote.pdf"));
  await dialog().getByLabel(/^Supplier/).selectOption({ label: "Ganga Weave Exports Pvt Ltd" });
  await dialog().getByRole("checkbox").check();
  await dialog().getByRole("button", { name: "Upload" }).click();
  await expect(page.getByText("1.6 USD per piece")).toBeVisible({ timeout: 30_000 });
  await page.getByRole("button", { name: "Confirm terms" }).click();
  await page.getByRole("button", { name: "Enter a quote" }).click();
  await dialog().getByLabel("Supplier").selectOption({ label: "Ganga Weave Exports Pvt Ltd" });
  await dialog().getByLabel(/^Unit price/).fill("18");
  await dialog().getByLabel(/^Currency/).selectOption("EUR");
  await dialog().getByLabel(/^Unit \(|^Unit$/).selectOption("dozen");
  await dialog().getByLabel(/^Incoterm/).selectOption("FOB");
  await dialog().getByLabel(/^MOQ/).fill("50");
  await dialog().getByRole("button", { name: "Save quote" }).click();
  await page.getByRole("button", { name: "Confirm terms" }).click();
  await expect(page.getByRole("button", { name: "Confirm terms" })).toHaveCount(0);
  await page.getByLabel("Currency").last().selectOption("EUR");
  await page.getByRole("button", { name: "Compare", exact: true }).click();
  await expect(page.getByText("Ranked by normalized unit price only")).toBeVisible();
  await expect(page.getByRole("table", { name: "Comparison" })).toContainText("1.44");
  await shot("rfq");
});

test("cost scenario: exact fixture, missing input, what if", async () => {
  await page.goto("/economics");
  await page.getByRole("link", { name: "Synthetic landed-cost example" }).click();
  const steps = page.getByRole("table", { name: "Calculation steps" });
  for (const [line, value] of [["Cash outlay", "1,500.00 EUR"], ["Economic landed cost", "1,250.00 EUR"], ["Landed cost per salable unit", "12.50 EUR"], ["Gross margin", "37.50 %"], ["Markup", "60.00 %"]]) await expect(steps.getByRole("row", { name: line }).first()).toContainText(value);
  await page.getByLabel("Change").selectOption("freight");
  await page.getByLabel("To these values").fill("100, 200");
  await page.getByRole("button", { name: "Calculate", exact: true }).click();
  await expect(page.getByRole("table", { name: "What if" })).toContainText("1,350.00");
  await shot("scenario");
  await page.getByLabel(/^Duty: rate in %/).fill("");
  await page.getByRole("button", { name: "Save and calculate" }).click();
  await expect(page.getByText("Missing, so totals are not shown")).toBeVisible();
  await expect(steps.getByRole("row", { name: "Cash outlay merchandise" })).toContainText("Unknown");
  await page.getByLabel(/^Duty: rate in %/).fill("10");
  await page.getByRole("button", { name: "Save and calculate" }).click();
  await expect(steps.getByRole("row", { name: "Cash outlay merchandise" })).toContainText("1,500.00 EUR");
});

test("cited answer, abstention, search and export", async () => {
  await page.goto("/knowledge?tab=ask");
  await page.getByLabel("Question").fill("Which suppliers have a documented MOQ under 1000?");
  await page.getByRole("button", { name: "Ask", exact: true }).click();
  await expect(page.getByText("MOQ 500").first()).toBeVisible();
  await shot("ask");
  await page.getByLabel("Question").fill("What is the import tariff for aluminium windows in Peru?");
  await page.getByRole("button", { name: "Ask", exact: true }).click();
  await expect(page.getByRole("heading", { name: "The sources do not answer this" })).toBeVisible();
  await page.goto("/knowledge?q=towels");
  await expect(page.locator("mark").first()).toBeVisible();
  await page.goto("/reports");
  await expect(page.getByText("100% (1 of 1)")).toBeVisible();
  await shot("reports");
  await page.getByRole("button", { name: "Create export" }).click();
  const link = page.getByRole("link", { name: /tradepilot-companies.*xlsx/ });
  await expect(link).toBeVisible({ timeout: 30_000 });
  const [file] = await Promise.all([page.waitForEvent("download"), link.click()]);
  expect(file.suggestedFilename()).toMatch(/\.xlsx$/);
});

test("list import with a dry run", async () => {
  await page.goto("/catalogue?kind=company_list");
  await page.getByRole("button", { name: "Upload" }).click();
  await dialog().getByLabel("File").setInputFiles(path.join(files, "existing-network.csv"));
  await dialog().getByRole("checkbox").check();
  await dialog().getByRole("button", { name: "Upload" }).click();
  await page.getByRole("button", { name: "Check the rows" }).click({ timeout: 30_000 });
  await expect(page.getByText("Nothing has been changed yet")).toBeVisible();
  await page.getByRole("button", { name: /^Import \d rows/ }).click();
  await expect(page.getByText(/3 companies created, 2 linked/)).toBeVisible();
});

test("emergency stop is visible everywhere", async () => {
  await page.getByRole("button", { name: "Stop all sending" }).click();
  await dialog().getByLabel("Reason").fill("Exercise");
  await dialog().getByRole("button", { name: "Stop all sending" }).click();
  await expect(page.getByText("EMERGENCY STOP is active")).toBeVisible();
  await page.getByRole("button", { name: "Release the stop" }).click();
  await dialog().getByLabel("Reason").fill("Exercise over");
  await dialog().getByRole("button", { name: "Release the stop" }).click();
  await expect(page.getByText("EMERGENCY STOP is active")).toHaveCount(0);
});

const ROUTES = ["/", "/projects", "/companies", "/companies/duplicates", "/products", "/catalogue", "/matches", "/crm", "/crm?view=board", "/tasks", "/outreach", "/outreach/campaigns", "/outreach/messages", "/inbox", "/rfqs", "/rfqs?tab=requirements", "/economics", "/knowledge", "/knowledge?tab=ask", "/knowledge?tab=sources", "/knowledge?tab=market", "/reports", "/jobs",
  ...["organization", "claims", "identities", "policy", "suppression", "integrations", "scoring", "limits", "people", "privacy", "audit"].map((t) => `/settings/${t}`)];
test("every screen loads, fits and passes automated accessibility checks", async () => {
  test.setTimeout(300_000);
  const bad: string[] = [];
  for (const size of [{ width: 1280, height: 850 }, { width: 820, height: 1100 }]) {
    await page.setViewportSize(size);
    for (const r of ROUTES) {
      await page.goto(r);
      await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
      await expect(page.locator("[aria-busy=true]")).toHaveCount(0);
      if (await page.getByRole("alert").count()) bad.push(`${r}: ${await page.getByRole("alert").first().innerText()}`);
      const over = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
      if (over > 1) bad.push(`${r} at ${size.width}px is ${over}px too wide`);
      if (size.width === 1280) { const a = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa"]).analyze(); for (const v of a.violations) bad.push(`${r}: ${v.id} (${v.nodes[0].target})`); await shot("route" + r.replace(/\W+/g, "-")); }
    }
  }
  await page.setViewportSize({ width: 1280, height: 850 });
  expect(bad).toEqual([]);
});

test("a viewer sees records but no controls that change them", async ({ browser }) => {
  const p = await browser.newPage();
  await signIn(p, "viewer");
  await p.goto("/companies");
  await expect(p.getByRole("link", { name: "Bright Loom Trading Kft" })).toBeVisible();
  await expect(p.getByRole("button", { name: "Add company" })).toHaveCount(0);
  await p.goto("/settings/organization");
  await expect(p.getByRole("link", { name: "People" })).toHaveCount(0);
  await expect(p.getByRole("button", { name: "Save profile" })).toHaveCount(0);
  await p.close();
});
