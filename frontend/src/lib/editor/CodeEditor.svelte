<script lang="ts">
  import { onMount } from 'svelte';
  import { ui } from '../stores/ui.svelte';
  import { live } from '../stores/live.svelte';
  import { loadMonaco } from './monaco';
  import type * as Monaco from 'monaco-editor';
  import { languageFor, type CodeFormat } from './codefield';

  interface Marker {
    line: number;
    column?: number | null;
    message: string;
    severity?: 'error' | 'warning';
  }

  let {
    value,
    onchange,
    height = 280,
    markers = [],
    onsave,
    reveal,
    format = 'code',
    compact = false,
    readonly = false,
    ondropfile,
  }: {
    value: string;
    onchange: (v: string) => void;
    /** px, or a CSS size such as '100%' */
    height?: number | string;
    markers?: Marker[];
    onsave?: () => void;
    /** set to { line, n } (change n each time) to jump to a line */
    reveal?: { line: number; n: number } | null;
    /** what the text is: Python code (default), a JSON-or-text value, a {{ template }}, a shell command */
    format?: CodeFormat;
    /** a small field of a node's settings: no line numbers, height following the text (1 to 8 lines) */
    compact?: boolean;
    /** a preview: the text can be read and selected, not changed */
    readonly?: boolean;
    /** files dropped on the editor: the text to insert at the cursor (an error is shown as a toast) */
    ondropfile?: (file: File) => Promise<string>;
  } = $props();

  async function drop(e: DragEvent) {
    if (!ondropfile || !editor || readonly || !e.dataTransfer?.files.length) return;
    e.preventDefault();
    e.stopPropagation();
    const ed = editor;
    for (const file of e.dataTransfer.files) {
      try {
        const text = await ondropfile(file);
        const sel = ed.getSelection();
        if (sel) ed.executeEdits('drop', [{ range: sel, text, forceMoveMarkers: true }]);
      } catch (err) {
        live.toast(err instanceof Error ? err.message : String(err), 'error');
      }
    }
    ed.focus();
  }

  const LINE = 19;
  const PAD = 6;
  let contentHeight = $state(LINE + 2 * PAD);
  const boxHeight = $derived(
    compact ? `${Math.min(Math.max(contentHeight, LINE + 2 * PAD), 8 * LINE + 2 * PAD) + 2}px` : typeof height === 'number' ? `${height}px` : height,
  );

  let host: HTMLDivElement;
  let editor: Monaco.editor.IStandaloneCodeEditor | undefined;
  let monaco = $state.raw<typeof Monaco>();
  let ready = $state(false);

  const theme = $derived(ui.theme === 'dark' ? 'bn-dark' : 'bn-light');

  onMount(() => {
    let disposed = false;
    loadMonaco().then((m) => {
      if (disposed) return;
      monaco = m;
      editor = m.editor.create(host, {
        value,
        language: languageFor(format, value),
        theme,
        fontFamily: "'JetBrains Mono Variable', monospace",
        fontSize: 12.5,
        lineHeight: compact ? LINE : 20,
        minimap: { enabled: false },
        scrollBeyondLastLine: false,
        automaticLayout: true,
        padding: compact ? { top: PAD, bottom: PAD } : { top: 10, bottom: 10 },
        renderLineHighlight: compact ? 'none' : 'line',
        tabSize: compact ? 2 : 4,
        readOnly: readonly,
        lineNumbersMinChars: 3,
        overviewRulerLanes: 0,
        scrollbar: { verticalScrollbarSize: 8, horizontalScrollbarSize: 8 },
        ...(compact
          ? {
              lineNumbers: 'off' as const,
              folding: false,
              glyphMargin: false,
              lineDecorationsWidth: 8,
              wordWrap: 'on' as const,
              overviewRulerBorder: false,
              hideCursorInOverviewRuler: true,
              quickSuggestions: false,
              suggestOnTriggerCharacters: false,
              scrollbar: { vertical: 'auto' as const, horizontal: 'hidden' as const, verticalScrollbarSize: 6 },
            }
          : {}),
      });
      editor.onDidChangeModelContent(() => {
        const text = editor!.getValue();
        // a value is coloured as JSON only while it is JSON
        const model = editor!.getModel();
        const lang = languageFor(format, text);
        if (model && model.getLanguageId() !== lang) m.editor.setModelLanguage(model, lang);
        onchange(text);
      });
      if (compact) {
        contentHeight = editor.getContentHeight();
        editor.onDidContentSizeChange((e) => (contentHeight = e.contentHeight));
      }
      editor.addCommand(m.KeyMod.CtrlCmd | m.KeyCode.KeyS, () => onsave?.());
      ready = true;
    });
    return () => {
      disposed = true;
      editor?.dispose();
    };
  });

  $effect(() => {
    monaco?.editor.setTheme(theme);
  });

  $effect(() => {
    if (ready && editor) editor.updateOptions({ readOnly: readonly });
  });

  // external value changes (e.g. revert) — a no-op while the user types, since values match
  $effect(() => {
    if (ready && editor && value !== editor.getValue()) editor.setValue(value);
  });

  $effect(() => {
    const model = ready ? editor?.getModel() : null;
    if (!monaco || !model) return;
    const m = monaco;
    m.editor.setModelMarkers(
      model,
      'wirefly',
      markers.map((mk) => {
        const line = Math.min(Math.max(mk.line, 1), model.getLineCount());
        return {
          startLineNumber: line,
          endLineNumber: line,
          startColumn: mk.column ?? 1,
          endColumn: mk.column ? mk.column + 1 : model.getLineMaxColumn(line),
          message: mk.message,
          severity: mk.severity === 'warning' ? m.MarkerSeverity.Warning : m.MarkerSeverity.Error,
        };
      }),
    );
  });

  $effect(() => {
    if (!reveal || !ready || !editor) return;
    editor.revealLineInCenter(reveal.line);
    editor.setPosition({ lineNumber: reveal.line, column: 1 });
    editor.focus();
  });
</script>

<div class="code" class:compact style="height: {boxHeight}">
  <div
    class="host"
    bind:this={host}
    role="presentation"
    ondragovercapture={(e) => ondropfile && e.dataTransfer?.types.includes('Files') && e.preventDefault()}
    ondropcapture={drop}
  ></div>
  {#if !ready}
    <!-- Read-only preview while Monaco loads: same font & metrics, so no blank frame. -->
    {#if compact}
      <pre class="fallback compact">{value}</pre>
    {:else}
      <pre class="fallback">{#each value.split('\n') as line, i}<span class="ln">{i + 1}</span>{line}
{/each}</pre>
    {/if}
  {/if}
</div>

<style>
  .code {
    position: relative;
    border: 1px solid var(--border);
    border-radius: var(--radius-md);
    overflow: hidden;
    background: var(--surface-2);
  }
  :global([data-theme='dark']) .code {
    background: #10141e;
  }
  .host {
    position: absolute;
    inset: 0;
  }
  .fallback {
    position: absolute;
    inset: 0;
    margin: 0;
    padding: 10px 12px 10px 0;
    overflow: hidden;
    font-family: var(--font-mono);
    font-size: 12.5px;
    line-height: 20px;
    color: var(--text-2);
    white-space: pre;
  }
  .fallback.compact {
    padding: 6px 10px;
    line-height: 19px;
    white-space: pre-wrap;
  }
  .code.compact {
    border-radius: 8px;
    background: var(--field-bg, var(--surface-2));
    transition: border-color var(--dur-fast) var(--ease), box-shadow var(--dur-fast) var(--ease);
  }
  .code.compact:hover {
    border-color: var(--border-strong);
  }
  .code.compact:focus-within {
    border-color: var(--accent);
    box-shadow: 0 0 0 3px var(--accent-soft);
  }
  .ln {
    display: inline-block;
    width: 44px;
    padding-right: 18px;
    text-align: right;
    color: var(--text-3);
    opacity: 0.6;
  }
</style>
