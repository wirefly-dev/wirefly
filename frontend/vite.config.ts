import { defineConfig } from 'vite';
import { svelte } from '@sveltejs/vite-plugin-svelte';

// `npm run dev`: the UI on :5173, the API and WebSocket proxied to a runtime on :1890
// (WIREFLY_URL to point elsewhere).
const runtime = process.env.WIREFLY_URL ?? 'http://localhost:1890';

export default defineConfig({
  plugins: [svelte()],
  server: {
    proxy: {
      '/api': { target: runtime, ws: true },
    },
  },
});
