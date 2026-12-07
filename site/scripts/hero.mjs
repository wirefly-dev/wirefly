// The landing page's hero video: a short tour of the app (flows running → dashboard → Node Studio).
// Same setup as captures.mjs (the home copy on :1891). Needs ffmpeg. From site/:  node scripts/hero.mjs [dark|light]
// Writes src/assets/captures/hero-<theme>.{webm,mp4} and hero-<theme>-poster.webp.

import { execFileSync } from 'node:child_process';
import { mkdtemp, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import sharp from 'sharp';
import { chromium } from 'playwright-core';

const APP = process.env.WIREFLY_URL ?? 'http://localhost:1891';
const OUT = new URL('../src/assets/captures/', import.meta.url).pathname;
const SIZE = { width: 1440, height: 900 };
const theme = process.argv[2] ?? 'dark';

const dir = await mkdtemp(join(tmpdir(), 'bn-hero-'));
const browser = await chromium.launch({ executablePath: process.env.CHROMIUM ?? '/usr/bin/chromium' });
const context = await browser.newContext({ viewport: SIZE, colorScheme: theme });
await context.addInitScript((t) => localStorage.setItem('bn-theme', t), theme);
const page = await context.newPage();
const wait = (ms) => page.waitForTimeout(ms);

// set the scene off-camera (page load, zoom)
await page.goto(`${APP}/#/`, { waitUntil: 'networkidle' });
await page.locator('.tab', { hasText: 'Living room' }).first().click();
await page.keyboard.press('Control+K');
await page.keyboard.type('Fit view');
await page.keyboard.press('Enter');
await wait(900);
const box = await page.locator('.svelte-flow').first().boundingBox();
await page.mouse.move(box.x + box.width * 0.45, box.y + box.height * 0.5);
await page.mouse.wheel(0, -160);
await wait(800);

// record with Chromium's screencast: a frame each time the page paints, with its timestamp
const frames = [];
const cdp = await context.newCDPSession(page);
cdp.on('Page.screencastFrame', ({ data, metadata, sessionId }) => {
	frames.push({ data, t: metadata.timestamp });
	cdp.send('Page.screencastFrameAck', { sessionId }).catch(() => {});
});
await cdp.send('Page.startScreencast', { format: 'png', maxWidth: SIZE.width, maxHeight: SIZE.height });

await wait(3500); // flows running, console filling
await page.getByRole('button', { name: 'Dashboard' }).first().click();
await wait(4500); // gauge and chart moving
await page.getByRole('button', { name: 'Studio' }).first().click();
await wait(900);
await page.getByText('thermostat.py', { exact: true }).first().click();
await wait(1200);
await page.locator('textarea.input.mono').first().fill('{\n  "payload": 18.4,\n  "topic": "living"\n}');
await page.getByRole('button', { name: 'Run', exact: true }).click();
await wait(2600);
await page.getByRole('button', { name: 'Flows' }).first().click();
await wait(1500);
await cdp.send('Page.stopScreencast');
const end = Date.now() / 1000;
await context.close();
await browser.close();

// frames → an ffconcat list where each frame lasts until the next one
const lines = ['ffconcat version 1.0'];
for (const [i, f] of frames.entries()) {
	const name = `f${String(i).padStart(5, '0')}.png`;
	await writeFile(join(dir, name), Buffer.from(f.data, 'base64'));
	const next = frames[i + 1]?.t ?? end;
	lines.push(`file ${name}`, `duration ${Math.max(0.001, next - f.t).toFixed(4)}`);
}
lines.push(`file f${String(frames.length - 1).padStart(5, '0')}.png`);
await writeFile(join(dir, 'list.txt'), lines.join('\n'));
const length = end - frames[0].t;

const base = `${OUT}hero-${theme}`;
const trim = ['-f', 'concat', '-i', join(dir, 'list.txt'), '-an', '-vf', 'fps=30,scale=1440:-2'];
execFileSync('ffmpeg', ['-y', ...trim, '-c:v', 'libvpx-vp9', '-b:v', '0', '-crf', '40', '-row-mt', '1', `${base}.webm`], { stdio: 'ignore' });
execFileSync('ffmpeg', ['-y', ...trim, '-c:v', 'libx264', '-crf', '28', '-preset', 'slow', '-pix_fmt', 'yuv420p', '-movflags', '+faststart', `${base}.mp4`], { stdio: 'ignore' });
const poster = execFileSync('ffmpeg', ['-ss', '1', '-i', `${base}.mp4`, '-frames:v', '1', '-f', 'image2pipe', '-vcodec', 'png', '-'], { stdio: ['ignore', 'pipe', 'ignore'] });
await sharp(poster).webp({ quality: 85 }).toFile(`${base}-poster.webp`);
await rm(dir, { recursive: true });
console.log(`hero-${theme}: ${length.toFixed(1)} s, ${frames.length} frames`);
