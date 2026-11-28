const assert = require("node:assert/strict");
const path = require("node:path");
const fs = require("node:fs");
const { firefox } = require(path.resolve(process.env.MORROW_BROWSER_TOOLS || ".venv/assets/node_modules", "playwright-core"));

const origin = process.env.MORROW_TEST_URL || "http://127.0.0.1:5000";
const widths = [320, 375, 768, 1024, 1440, 1920];

async function verifyWidth(page, width, routes) {
    await page.setViewportSize({ width, height: 900 });
    for (const route of routes) {
        const response = await page.goto(origin + route);
        assert.equal(response.status(), 200, route);
        await page.locator("main h1").waitFor();
        assert.equal(await page.evaluate(() => innerWidth), width);
        const overflow = await page.evaluate(() => {
            if (document.documentElement.scrollWidth <= innerWidth + 1) return [];
            const offenders = Array.from(document.querySelectorAll("main *")).filter((element) =>
                element.getBoundingClientRect().right > innerWidth + 1 && getComputedStyle(element).position !== "absolute"
            ).slice(0, 5).map((element) => element.tagName + "." + element.className);
            return ["Document width " + document.documentElement.scrollWidth, ...offenders];
        });
        assert.deepEqual(overflow, [], route + " overflows at " + width);
    }
}

async function signIn(page, email) {
    await page.goto(origin + "/auth/login");
    await page.getByLabel("Email address").fill(email);
    await page.getByLabel("Password").fill("MorrowDemo2026!");
    await page.getByRole("button", { name: "Sign in" }).press("Enter");
    await page.waitForURL("**/account/");
}

async function run() {
    const browser = await firefox.launch();
    const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, colorScheme: "light" });
    const page = await context.newPage();
    const errors = [];
    const accessibility = process.env.MORROW_RUN_AXE === "1";
    if (accessibility) await page.addInitScript({ path: path.resolve(process.env.MORROW_BROWSER_TOOLS || ".venv/assets/node_modules", "axe-core/axe.min.js") });
    const checkAccessibility = async (name) => {
        if (!accessibility) return;
        const result = await page.evaluate(() => axe.run({ runOnly: { type: "tag", values: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"] } }));
        const defects = result.violations.map(({ id, nodes }) => ({ id, selectors: nodes.map((node) => node.target) }));
        assert.deepEqual(defects, [], name + " accessibility violations");
    };
    page.on("pageerror", (error) => errors.push(error.message));
    try {
        await page.goto(origin);
        await checkAccessibility("Landing");
        await page.keyboard.press("Tab");
        assert.equal(await page.evaluate(() => document.activeElement.textContent.trim()), "Skip to content");
        await page.keyboard.press("Enter");
        assert.equal(await page.evaluate(() => location.hash), "#main");

        for (const width of widths) {
            await verifyWidth(page, width, ["/", "/discover", "/business/juniper-studio", "/business/juniper-studio/book", "/auth/login"]);
        }
        await page.setViewportSize({ width: 375, height: 900 });
        await page.goto(origin + "/discover");
        await page.getByRole("button", { name: "Toggle navigation" }).press("Enter");
        assert.equal(await page.getByRole("button", { name: "Toggle navigation" }).getAttribute("aria-expanded"), "true");
        await page.keyboard.press("Escape");
        assert.equal(await page.getByRole("button", { name: "Toggle navigation" }).getAttribute("aria-expanded"), "false");

        console.log("Public pages passed the viewport and navigation checks.");
        await signIn(page, "customer@morrow.example");
        assert.equal((await page.goto(origin + "/business/juniper-studio/book")).status(), 200);
        await page.getByRole("combobox", { name: "Service", exact: true }).selectOption({ label: "Brow shaping · 25 min" });
        let found = false;
        for (let offset = 1; offset <= 7 && !found; offset++) {
            const date = new Date(Date.now() + offset * 86400000).toISOString().slice(0, 10);
            const loaded = page.waitForResponse((response) => response.url().includes("/api/availability?") && response.url().includes("day=" + date));
            const picker = page.getByLabel("Date", { exact: true });
            await picker.evaluate((input, value) => {
                input.value = value;
                input.dispatchEvent(new Event("change", { bubbles: true }));
            }, date);
            const availability = await (await loaded).json();
            found = Boolean(availability.data.length);
        }
        assert.equal(found, true, "A demo service should have a bookable slot");
        const slot = page.getByRole("radio").first();
        await slot.focus();
        await page.keyboard.press("Space");
        assert.equal(await slot.isChecked(), true);
        assert.equal(await page.getByRole("button", { name: "Confirm appointment" }).isEnabled(), true);
        await context.clearCookies();
        console.log("The keyboard booking flow selected an available time.");

        await signIn(page, "owner@morrow.example");
        for (const width of widths) {
            await verifyWidth(page, width, ["/workspace/juniper-studio", "/workspace/juniper-studio/calendar", "/workspace/juniper-studio/availability"]);
            await page.goto(origin + "/workspace/juniper-studio/calendar");
            await page.locator(".fc-header-toolbar").waitFor();
        }
        await page.setViewportSize({ width: 1440, height: 900 });
        const calendarResponse = page.waitForResponse((response) =>
            response.url().includes("/api/calendar/events?") && response.status() === 200);
        await page.goto(origin + "/workspace/juniper-studio/calendar");
        assert.ok(Array.isArray((await (await calendarResponse).json()).data), "Calendar loads live event data");
        for (const [label, marker] of [["Month", ".fc-dayGridMonth-view"], ["Day", ".fc-timeGridDay-view"], ["Agenda", ".fc-listWeek-view"], ["Week", ".fc-timeGridWeek-view"]]) {
            await page.getByRole("button", { name: label, exact: true }).click();
            await page.locator(marker).waitFor();
        }
        console.log("Workspace pages and all four calendar views loaded.");
        await page.goto(origin + "/workspace/juniper-studio/analytics");
        await page.locator("canvas").first().waitFor();
        await checkAccessibility("Analytics");
        await page.emulateMedia({ colorScheme: "dark", reducedMotion: "reduce" });
        assert.equal(await page.evaluate(() => getComputedStyle(document.documentElement).colorScheme), "dark");
        await page.emulateMedia({ colorScheme: "light" });
        assert.deepEqual(errors, []);
        if (process.env.MORROW_QA_SCREENSHOTS) {
            fs.mkdirSync(process.env.MORROW_QA_SCREENSHOTS, { recursive: true });
            for (const [name, route] of [["landing", "/"], ["workspace", "/workspace/juniper-studio"], ["calendar", "/workspace/juniper-studio/calendar"]]) {
                await page.goto(origin + route);
                if (name === "calendar") await page.locator(".fc-header-toolbar").waitFor();
                await page.screenshot({ path: path.join(process.env.MORROW_QA_SCREENSHOTS, name + ".png"), fullPage: name !== "calendar" });
            }
        }
        console.log("Firefox smoke checks passed at " + widths.join(", ") + " px.");
        if (accessibility) console.log("Axe reported no WCAG-tagged violations on Landing and Analytics.");
    } finally {
        await browser.close();
    }
}

run().catch((error) => { console.error(error); process.exitCode = 1; });
