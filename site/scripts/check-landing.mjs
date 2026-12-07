// Browser checks of the built landing page. Needs `npx astro preview` running (SITE_URL, default
// http://localhost:4321/wirefly/) and a Chromium (CHROMIUM, default /usr/bin/chromium). From site/:
//   node scripts/check-landing.mjs
import { chromium } from 'playwright-core';

const URL = process.env.SITE_URL ?? 'http://localhost:4321/wirefly/';
const browser = await chromium.launch({ executablePath: process.env.CHROMIUM ?? '/usr/bin/chromium' });
const failures = [];
const check = (ok, what) => (ok ? console.log(`  ok  ${what}`) : (failures.push(what), console.log(`  FAIL ${what}`)));

async function open(options = {}, init) {
	const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, ...options });
	if (init) await page.addInitScript(init);
	await page.goto(URL, { waitUntil: 'networkidle' });
	await page.waitForTimeout(800);
	return page;
}
const videos = (page) =>
	page.evaluate(() => [...document.querySelectorAll('.hero-window video')].map((v) => ({ shown: getComputedStyle(v).display !== 'none', playing: !v.paused })));

// storage blocked (Firefox with cookies off, some privacy modes): one theme still applies
{
	const page = await open({}, () => {
		Object.defineProperty(window, 'localStorage', { get() { throw new DOMException('blocked', 'SecurityError'); } });
	});
	const v = await videos(page);
	check(v.filter((x) => x.shown).length === 1, 'storage blocked: exactly one hero video shown');
	check(['dark', 'light'].includes(await page.evaluate(() => document.documentElement.dataset.theme)), 'storage blocked: a theme is set');
	await page.close();
}

// reduced motion: the hero video does not play
{
	const page = await open({ reducedMotion: 'reduce' });
	const v = await videos(page);
	check(v.every((x) => !x.playing), 'reduced motion: hero video paused');
	await page.close();
}

// default: the video of the current theme plays, the other does not
{
	const page = await open();
	const v = await videos(page);
	check(v.filter((x) => x.shown && x.playing).length === 1 && v.filter((x) => !x.shown && x.playing).length === 0, 'default: only the shown video plays');
	await page.close();
}

await browser.close();
if (failures.length) {
	console.error(`check-landing: ${failures.length} failure(s)`);
	process.exit(1);
}
