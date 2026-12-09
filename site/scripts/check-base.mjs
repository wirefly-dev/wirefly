// After `astro build`: no root-relative href/src in dist/ may still point under a former base of the site.
// It was served under /BlueNode/, then /wirefly/ (on GitHub Pages); since wirefly.dev it is at the root,
// and a link left under an old base 404s.
import { readdir, readFile } from 'node:fs/promises';
import { join } from 'node:path';

const OLD_BASES = ['/wirefly/', '/BlueNode/'];
const DIST = new URL('../dist/', import.meta.url).pathname;
const ATTR = /\s(?:href|src|srcset|poster|action)=["']([^"']+)["']/g;

async function* htmlFiles(dir) {
	for (const entry of await readdir(dir, { withFileTypes: true })) {
		const path = join(dir, entry.name);
		if (entry.isDirectory()) yield* htmlFiles(path);
		else if (entry.name.endsWith('.html')) yield path;
	}
}

const problems = [];
for await (const file of htmlFiles(DIST)) {
	const html = await readFile(file, 'utf8');
	for (const [, value] of html.matchAll(ATTR)) {
		for (const url of value.split(',').map((part) => part.trim().split(/\s+/)[0])) {
			if (OLD_BASES.some((base) => url.startsWith(base) || url === base.slice(0, -1))) {
				problems.push(`${file.slice(DIST.length)}: ${url}`);
			}
		}
	}
}

if (problems.length) {
	console.error(`check-base: ${problems.length} link(s) under a former base (${OLD_BASES.join(', ')}):\n  ${problems.join('\n  ')}`);
	process.exit(1);
}
console.log('check-base: no link under a former base of the site');
