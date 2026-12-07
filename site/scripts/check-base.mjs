// After `astro build`: every root-relative href/src in dist/ must start with the site's base,
// or the link 404s on GitHub Pages (served under /wirefly/).
import { readdir, readFile } from 'node:fs/promises';
import { join } from 'node:path';

const BASE = '/wirefly/';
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
			if (url.startsWith('/') && !url.startsWith('//') && !url.startsWith(BASE) && url !== BASE.slice(0, -1)) {
				problems.push(`${file.slice(DIST.length)}: ${url}`);
			}
		}
	}
}

if (problems.length) {
	console.error(`check-base: ${problems.length} link(s) outside ${BASE}:\n  ${problems.join('\n  ')}`);
	process.exit(1);
}
console.log(`check-base: every link stays under ${BASE}`);
