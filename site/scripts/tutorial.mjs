// Plays the "Your first flow" tutorial in a real Wirefly and captures each step, dark and light.
// Start Wirefly on an EMPTY folder:  cd backend && uv run wirefly run --port 1893 /tmp/my-first-flow (its name shows in the captures)
// then, from site/:  node scripts/tutorial.mjs
// Writes src/assets/captures/first-flow-<n>-{dark,light}.webp. Fails loudly if a step does not do what the
// tutorial says, so a UI change that breaks the tutorial shows up here.

import sharp from 'sharp';
import { chromium } from 'playwright-core';

const APP = process.env.WIREFLY_URL ?? 'http://localhost:1893';
const OUT = new URL('../src/assets/captures/', import.meta.url).pathname;

export const FUNCTION_CODE = `import random


def on_message(msg, send):
    # a pretend sensor: a temperature between 18 and 24 °C
    msg["payload"] = round(random.uniform(18, 24), 1)
    msg["topic"] = "living/temperature"
    return msg
`;

const browser = await chromium.launch({ executablePath: process.env.CHROMIUM ?? '/usr/bin/chromium' });
const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 2, permissions: ['clipboard-read', 'clipboard-write'] });
const page = await context.newPage();
await page.addInitScript(() => localStorage.getItem('bn-theme') || localStorage.setItem('bn-theme', 'dark'));
const wait = (ms) => page.waitForTimeout(ms);
const expect = async (ok, what) => {
	if (ok) return;
	await page.screenshot({ path: 'tutorial-failure.png' });
	throw new Error(`tutorial step failed: ${what} (see tutorial-failure.png)`);
};

async function command(label) {
	await page.keyboard.press('Control+K');
	await page.keyboard.type(label);
	await wait(300);
	await page.keyboard.press('Enter');
	await wait(600);
}

/** Capture the viewport (or a clip) in both themes. */
async function shot(n, clip) {
	for (const theme of ['dark', 'light']) {
		const current = await page.evaluate(() => document.documentElement.dataset.theme);
		if (current !== theme) await page.getByRole('button', { name: 'Toggle theme' }).click();
		await wait(400);
		const png = await page.screenshot(clip ? { clip } : {});
		await sharp(png).webp({ quality: 88 }).toFile(`${OUT}first-flow-${n}-${theme}.webp`);
	}
	await page.getByRole('button', { name: 'Toggle theme' }).click(); // back to dark
	console.log(`  first-flow-${n}`);
}

const canvas = page.locator('.svelte-flow').first();
/** Steps 2 to 5: the canvas and the Inspector, without the palette (seen in step 1), so the docs can show them larger. */
const EDITOR = { x: 232, y: 52, width: 1208, height: 700 };
const nodes = page.locator('.svelte-flow__node');
const node = (label) => nodes.filter({ hasText: label }).first();

async function drop(label, x, y) {
	await page.locator('input[placeholder="Filter nodes"]').fill(label);
	await page.locator('.item').filter({ has: page.locator('.name').getByText(label, { exact: true }) }).first().dragTo(canvas, { targetPosition: { x, y } });
	await page.locator('input[placeholder="Filter nodes"]').fill('');
	await wait(400);
}

async function wire(from, to) {
	const s = await node(from).locator('.svelte-flow__handle.source').first().boundingBox();
	const d = await node(to).locator('.svelte-flow__handle.target').first().boundingBox();
	await page.mouse.move(s.x + s.width / 2, s.y + s.height / 2);
	await page.mouse.down();
	await page.mouse.move(d.x + d.width / 2, d.y + d.height / 2, { steps: 12 });
	await page.mouse.up();
	await wait(300);
}

const input = (key) => page.locator(`#f-${key}`);
/** An enum of up to 4 values is a row of buttons. */
const choose = (key, value) =>
	page.locator('.field').filter({ has: page.locator(`label[for="f-${key}"]`) }).getByRole('button', { name: value, exact: true }).click();

await page.goto(`${APP}/#/`, { waitUntil: 'networkidle' });
await expect((await nodes.count()) === 0, 'the project must be empty (restart Wirefly on an empty folder)');

// 1. three nodes, wired
await drop('Inject', 200, 260);
await drop('Function', 460, 260);
await drop('Debug', 720, 260);
await wire('Inject', 'Function');
await wire('Function', 'Debug');
await expect((await page.locator('.svelte-flow__edge').count()) === 2, 'two wires');
await command('Auto-arrange current flow');
await command('Fit view');
const cbox = await canvas.boundingBox();
await page.mouse.click(cbox.x + 40, cbox.y + cbox.height - 120); // empty canvas: nothing selected
await wait(300);
await shot(1);

// 2. the Inject node repeats every 5 s
await node('Inject').click();
await wait(400);
await choose('repeat', 'interval');
await wait(300);
await input('interval').fill('5');
await wait(400);
await shot(2, EDITOR);

// 3. the Function node's code
await node('Function').click();
await wait(600);
const monaco = page.locator('.monaco-editor').first();
await monaco.click();
await page.keyboard.press('Control+A');
await page.keyboard.press('Delete');
// paste, as a reader would: typing would let the editor re-indent each line
await page.evaluate((code) => navigator.clipboard.writeText(code), FUNCTION_CODE);
await page.keyboard.press('Control+V');
await wait(600);
await shot(3, EDITOR);

// 4. deploy, messages in the console
await page.getByRole('button', { name: /^Deploy/ }).click();
await wait(800);
await page.getByRole('button', { name: 'Console' }).first().click();
await wait(11000); // two injections
await expect((await page.getByText('living/temperature').count()) >= 1, 'messages in the console');
await shot(4, EDITOR);

// 5. a gauge on the dashboard
await drop('Gauge', 720, 420);
await wire('Function', 'Gauge');
await command('Auto-arrange current flow');
await node('Gauge').click();
await wait(400);
await input('min').fill('15');
await input('max').fill('30');
await page.getByRole('button', { name: /^Deploy/ }).click();
await wait(800);
await command('Fit view');
await shot(5, EDITOR);

// 6. place the gauge on the dashboard page
await page.getByRole('button', { name: 'Dashboard' }).first().click();
await wait(1200);
await page.getByRole('button', { name: 'Edit layout' }).click();
await wait(600);
await page.getByRole('button', { name: /Temperature/ }).first().click();
await wait(800);
await shot(6, { x: 0, y: 0, width: 1440, height: 520 });

// 7. done: the gauge, live
await page.getByRole('button', { name: 'Done' }).click();
await wait(6000);
await expect((await page.locator('.card').count()) === 1, 'the gauge on the dashboard');
await shot(7, { x: 0, y: 0, width: 1440, height: 520 });

await browser.close();
