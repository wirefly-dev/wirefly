<script lang="ts">
  // Two versions of a text (a node's code), the lines that differ marked.
  import { onMount } from 'svelte';
  import { ui } from '../stores/ui.svelte';
  import { languageFor, type CodeFormat } from './codefield';
  import { loadMonaco } from './monaco';

  let { before, after, format }: { before: string; after: string; format: CodeFormat } = $props();
  let host: HTMLDivElement;

  onMount(() => {
    let stop: (() => void) | null = null;
    let gone = false;
    void loadMonaco().then((m) => {
      if (gone) return;
      const [original, modified] = [before, after].map((v) => m.editor.createModel(v, languageFor(format, v)));
      const editor = m.editor.createDiffEditor(host, {
        theme: ui.theme === 'dark' ? 'bn-dark' : 'bn-light',
        fontFamily: "'JetBrains Mono Variable', monospace",
        fontSize: 12,
        readOnly: true,
        renderSideBySide: false,
        minimap: { enabled: false },
        scrollBeyondLastLine: false,
        automaticLayout: true,
        lineNumbersMinChars: 3,
        renderOverviewRuler: false,
        hideUnchangedRegions: { enabled: true },
      });
      editor.setModel({ original, modified });
      stop = () => (editor.dispose(), original.dispose(), modified.dispose());
    });
    return () => {
      gone = true;
      stop?.();
    };
  });
</script>

<div class="diff" bind:this={host}></div>

<style>
  .diff { height: 300px; border: 1px solid var(--border); border-radius: var(--radius-sm); overflow: hidden; }
</style>
