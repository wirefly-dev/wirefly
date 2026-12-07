// Screenshots of the Wirefly app for the site, in light and dark.
//
// Two throwaway copies of the example projects, an MQTT broker so that MQTT nodes show "connected":
//   cp -r examples/home /tmp/bn-home && cp site/src/snippets/thermostat.py /tmp/bn-home/nodes/
//   (and drop `desktop` from /tmp/bn-home/wirefly.yaml: its nodes only run in the desktop app)
//   cp -r examples/tests /tmp/bn-tests
//   any MQTT broker on localhost:1884 (mosquitto -p 1884, or the test suite's MiniBroker)
//   cd backend && MQTT_BROKER=localhost:1884 uv run wirefly run --port 1891 /tmp/bn-home
//   cd backend && MQTT_BROKER=localhost:1884 uv run wirefly run --port 1892 /tmp/bn-tests
// The `mcp` scene expects the "Bedroom heating" tab, created through the MCP server (see the AI guide).
// Then, from site/:  node scripts/captures.mjs [scene ...]
//
// Needs a Chromium (CHROMIUM, default /usr/bin/chromium). Writes src/assets/captures/<name>-<theme>.webp.
// With no argument, every scene is taken; name scenes to retake only those.

import { mkdir, readFile } from 'node:fs/promises';
import sharp from 'sharp';
import { chromium } from 'playwright-core';

const APP = process.env.WIREFLY_URL ?? 'http://localhost:1891';
const TESTS = process.env.WIREFLY_TESTS_URL ?? 'http://localhost:1892';

/** The chart cards of the tests project's Charts page shown on the site: card title → file name. */
const CHARTS = {
	Area: 'area',
	Candlesticks: 'candlesticks',
	Sankey: 'sankey',
	Treemap: 'treemap',
	Donut: 'donut',
	Heatmap: 'heatmap',
	Radar: 'radar',
	Calendar: 'calendar',
	Funnel: 'funnel',
	Bubbles: 'bubbles',
	'Stacked bars': 'stacked-bars',
};
const OUT = new URL('../src/assets/captures/', import.meta.url).pathname;
const VIEWPORT = { width: 1440, height: 900 };

const settle = (page, ms = 1200) => page.waitForTimeout(ms);

async function openTab(page, name) {
	await page.locator('.tab', { hasText: name }).first().click();
	await settle(page, 600);
}

/** Run a command of the command palette (Ctrl+K). */
async function command(page, label) {
	await page.keyboard.press('Control+K');
	await page.keyboard.type(label);
	await settle(page, 300);
	await page.keyboard.press('Enter');
	await settle(page, 700);
}

const fitView = (page) => command(page, 'Fit view');

/** Wheel over the canvas: negative zooms in. */
async function zoom(page, delta) {
	const box = await page.locator('.svelte-flow').first().boundingBox();
	await page.mouse.move(box.x + box.width * 0.45, box.y + box.height * 0.5);
	await page.mouse.wheel(0, delta);
	await settle(page, 600);
}

/** Scenes: (page) => what to capture: null (the viewport), a locator, { clip }, or { shots: { name: target } }. */
export const SCENES = {
	async editor(page) {
		await page.goto(`${APP}/#/`, { waitUntil: 'networkidle' });
		await openTab(page, 'Living room');
		await fitView(page);
		await zoom(page, -160);
		await settle(page, 3000); // let the console fill
		return null;
	},
	async dashboard(page) {
		await page.goto(`${APP}/#/dashboard`, { waitUntil: 'networkidle' });
		await settle(page, 6000); // a few chart points
		return { clip: { x: 0, y: 0, width: VIEWPORT.width, height: 640 } }; // the widgets, not the flow view below
	},
	async studio(page) {
		await page.goto(`${APP}/#/studio`, { waitUntil: 'networkidle' });
		await page.getByText('thermostat.py', { exact: true }).first().click();
		await settle(page);
		const first = page.locator('textarea.input.mono').first();
		await first.fill('{\n  "payload": 18.4,\n  "topic": "living"\n}');
		await page.getByRole('button', { name: 'Message' }).last().click();
		await page.locator('textarea.input.mono').last().fill('{\n  "payload": 21.2,\n  "topic": "living"\n}');
		await page.getByRole('button', { name: 'Run', exact: true }).click();
		await settle(page, 4000);
		return null;
	},
	async form(page) {
		await page.goto(`${APP}/#/studio`, { waitUntil: 'networkidle' });
		await page.getByText('thermostat.py', { exact: true }).first().click();
		await settle(page);
		// scroll the preview so that its Configuration section (the generated form) is at the top
		await page.evaluate(() => {
			const aside = document.querySelector('aside.preview');
			const header = [...aside.querySelectorAll('h3')].find((el) => el.textContent.trim().startsWith('Configuration'));
			let box = header.parentElement;
			while (box && box.scrollHeight <= box.clientHeight) box = box.parentElement;
			box.scrollTop += header.getBoundingClientRect().top - box.getBoundingClientRect().top - 16;
		});
		await settle(page, 400);
		const clip = await page.evaluate(() => {
			const aside = document.querySelector('aside.preview').getBoundingClientRect();
			const header = [...document.querySelectorAll('aside.preview h3')].find((el) => el.textContent.trim().startsWith('Configuration'));
			const top = header.getBoundingClientRect().top - 20;
			return { x: aside.left, y: top, width: aside.width, height: aside.bottom - top };
		});
		return { clip };
	},
	async charts(page) {
		await page.goto(`${TESTS}/#/dashboard?page=Charts`, { waitUntil: 'networkidle' });
		await settle(page, 4000);
		const shots = {};
		for (const [title, name] of Object.entries(CHARTS)) {
			const card = page.locator('.card').filter({ has: page.getByText(title, { exact: true }) }).first();
			await card.scrollIntoViewIfNeeded();
			shots[`chart-${name}`] = card;
		}
		return { shots };
	},
	async 'charts-page'(page) {
		await page.goto(`${TESTS}/#/dashboard?page=Charts`, { waitUntil: 'networkidle' });
		await settle(page, 4000);
		return null;
	},
	async mcp(page) {
		await page.goto(`${APP}/#/`, { waitUntil: 'networkidle' });
		await openTab(page, 'Bedroom heating');
		await fitView(page);
		await zoom(page, -120);
		await settle(page, 1500);
		return null;
	},
	async import(page) {
		await page.goto(`${APP}/#/`, { waitUntil: 'networkidle' });
		await command(page, 'Import Node-RED');
		await settle(page, 500);
		const flows = await readFile(new URL('../../backend/tests/importers/fixtures/home.json', import.meta.url), 'utf8');
		const dialog = page.getByRole('dialog', { name: 'Import Node-RED flows' });
		await dialog.locator('textarea').fill(flows);
		await dialog.getByRole('button', { name: 'Convert' }).click();
		await settle(page, 1500);
		return null;
	},
};

async function capture(browser, scene, theme) {
	const page = await browser.newPage({ viewport: VIEWPORT, deviceScaleFactor: 2, colorScheme: theme });
	await page.addInitScript((t) => localStorage.setItem('bn-theme', t), theme);
	try {
		const target = await SCENES[scene](page);
		const shots = target?.shots ?? { [scene]: target };
		for (const [name, shot] of Object.entries(shots)) {
			if (shot?.scrollIntoViewIfNeeded) {
				await shot.scrollIntoViewIfNeeded();
				await settle(page, 500);
			}
			const png = !shot ? await page.screenshot() : shot.clip ? await page.screenshot({ clip: shot.clip }) : await shot.screenshot();
			await sharp(png).webp({ quality: 88 }).toFile(`${OUT}${name}-${theme}.webp`);
			console.log(`  ${name}-${theme}.webp`);
		}
	} finally {
		await page.close();
	}
}

const wanted = process.argv.slice(2);
const scenes = wanted.length ? wanted : Object.keys(SCENES);
for (const s of scenes) if (!SCENES[s]) throw new Error(`unknown scene ${s}: ${Object.keys(SCENES).join(', ')}`);

await mkdir(OUT, { recursive: true });
const browser = await chromium.launch({ executablePath: process.env.CHROMIUM ?? '/usr/bin/chromium' });
try {
	for (const scene of scenes) for (const theme of ['dark', 'light']) await capture(browser, scene, theme);
} finally {
	await browser.close();
}
