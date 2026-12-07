// Monaco is big (~700 kB gzip): load it once, lazily, and preload it in the
// background as soon as the app is idle so opening a Function node is instant.
import type * as Monaco from 'monaco-editor';

let promise: Promise<typeof Monaco> | null = null;

function defineThemes(m: typeof Monaco) {
  m.editor.defineTheme('bn-dark', {
    base: 'vs-dark',
    inherit: true,
    rules: [
      { token: 'comment', foreground: '6c7790', fontStyle: 'italic' },
      { token: 'keyword', foreground: 'c792ea' },
      { token: 'string', foreground: '9ece6a' },
      { token: 'number', foreground: 'ff9e64' },
    ],
    colors: {
      'editor.background': '#00000000', // the box around the editor paints it (a field or a code panel)
      'editor.lineHighlightBackground': '#181e2b',
      'editorLineNumber.foreground': '#3a4459',
      'editorGutter.background': '#00000000',
    },
  });
  m.editor.defineTheme('bn-light', {
    base: 'vs',
    inherit: true,
    rules: [{ token: 'comment', foreground: '8a93a8', fontStyle: 'italic' }],
    colors: {
      'editor.background': '#00000000',
      'editor.lineHighlightBackground': '#eef0f6',
      'editorLineNumber.foreground': '#b5bccb',
    },
  });
}

// --------------------------------------------------------------------------
// Completions for the Wirefly Node API (Monaco has no Python language server).

interface Completion {
  label: string;
  insert: string;
  doc: string;
  kind: 'method' | 'property' | 'snippet' | 'class' | 'function';
}

const SELF: Completion[] = [
  { label: 'status', insert: 'status("${1|green,blue,yellow,red,grey|}", "${2:text}")', doc: 'Show a status under the node in the editor.', kind: 'method' },
  { label: 'clear_status', insert: 'clear_status()', doc: 'Remove the status shown under the node.', kind: 'method' },
  { label: 'send', insert: 'send(${1:msg})', doc: 'await self.send(msg[, output]) — send a message (from timers / tasks).', kind: 'method' },
  { label: 'new_message', insert: 'new_message(${1:payload}, topic="${2}")', doc: 'Build a new message {_msgid, payload, topic}.', kind: 'method' },
  { label: 'create_task', insert: 'create_task(${1:self.loop()})', doc: 'Start a background task, cancelled automatically when the node stops.', kind: 'method' },
  { label: 'config', insert: 'config.${1}', doc: 'The validated Config of this node.', kind: 'property' },
  { label: 'context', insert: 'context.${1|get,set|}(${2})', doc: 'Key/value store private to this node.', kind: 'property' },
  { label: 'flow', insert: 'flow.${1|get,set|}(${2})', doc: 'Key/value store shared by the nodes of this flow.', kind: 'property' },
  { label: 'global_', insert: 'global_.${1|get,set|}(${2})', doc: 'Key/value store shared by every node.', kind: 'property' },
  { label: 'ui', insert: 'ui.${1|set,append,toast|}(${2})', doc: "Drive the node's dashboard widget.", kind: 'property' },
  { label: 'log', insert: 'log.${1|info,warning,error,debug|}("${2}")', doc: 'Logger of this node (shown in the Studio test results).', kind: 'property' },
  { label: 'name', insert: 'name', doc: 'Display name (config name or label).', kind: 'property' },
  { label: 'id', insert: 'id', doc: 'Node id in the flow.', kind: 'property' },
];

const TOP: Completion[] = [
  {
    label: 'node',
    insert: [
      'class ${1:MyNode}(Node):',
      '    """${2:What the node does.}"""',
      '',
      '    type = "${3:my-node}"',
      '    label = "${4:My node}"',
      '    category = "${5|function,logic,network,common,storage,dashboard|}"',
      '    icon = "${6:box}"',
      '',
      '    class Config(Node.Config):',
      '        ${7:value}: ${8:float} = Field(default=${9:0}, title="${10:Value}")',
      '',
      '    async def on_message(self, msg, send):',
      '        ${0:await send(msg)}',
    ].join('\n'),
    doc: 'A complete node class.',
    kind: 'snippet',
  },
  { label: 'on_message', insert: 'async def on_message(self, msg, send):\n    ${0:await send(msg)}', doc: 'Called for every incoming message.', kind: 'snippet' },
  { label: 'on_start', insert: 'async def on_start(self):\n    ${0:pass}', doc: 'Called when the node is deployed: open connections, start timers.', kind: 'snippet' },
  { label: 'on_stop', insert: 'async def on_stop(self):\n    ${0:pass}', doc: 'Called when the node is removed or redeployed.', kind: 'snippet' },
  { label: 'on_widget', insert: 'async def on_widget(self, value, send):\n    ${0:pass}', doc: 'Called when the dashboard widget is used.', kind: 'snippet' },
  { label: 'Field', insert: 'Field(default=${1}, title="${2}")', doc: 'A config field (title shown in the form).', kind: 'function' },
  { label: 'show_if', insert: 'json_schema_extra=show_if(${1:mode}="${2:value}")', doc: 'Only show this field when another field has a value.', kind: 'function' },
  { label: 'outputs', insert: 'outputs = ${1:2}\noutput_labels = ["${2:yes}", "${3:no}"]', doc: 'Number of outputs (and their labels).', kind: 'property' },
  { label: 'inputs', insert: 'inputs = ${1|0,1|}', doc: '0 for a source node (no input).', kind: 'property' },
  { label: 'from wirefly', insert: 'from pydantic import Field\n\nfrom wirefly.node import Node${0}', doc: 'Imports for a node file.', kind: 'snippet' },
];

let registered = false;

function registerWireflyCompletions(m: typeof Monaco) {
  if (registered) return;
  registered = true;
  const K = m.languages.CompletionItemKind;
  const kinds = { method: K.Method, property: K.Property, snippet: K.Snippet, class: K.Class, function: K.Function };
  m.languages.registerCompletionItemProvider('python', {
    triggerCharacters: ['.'],
    provideCompletionItems(model, position) {
      const word = model.getWordUntilPosition(position);
      const range = {
        startLineNumber: position.lineNumber,
        endLineNumber: position.lineNumber,
        startColumn: word.startColumn,
        endColumn: word.endColumn,
      };
      const before = model.getLineContent(position.lineNumber).slice(0, word.startColumn - 1);
      const list = /\bself\.$/.test(before) ? SELF : before.endsWith('.') ? [] : TOP;
      return {
        suggestions: list.map((c) => ({
          label: c.label,
          kind: kinds[c.kind],
          insertText: c.insert,
          insertTextRules: m.languages.CompletionItemInsertTextRule.InsertAsSnippet,
          documentation: c.doc,
          detail: 'Wirefly',
          range,
        })),
      };
    },
  });
}

export function loadMonaco(): Promise<typeof Monaco> {
  promise ??= (async () => {
    const [m, { default: EditorWorker }] = await Promise.all([
      import('monaco-editor/editor/editor.api'),
      import('monaco-editor/editor/editor.worker?worker'),
      import('monaco-editor/languages/definitions/python/register'),
      // the compact fields: values coloured as JSON (with the JavaScript tokenizer: no worker), templates, commands
      import('monaco-editor/languages/definitions/javascript/register'),
      import('monaco-editor/languages/definitions/handlebars/register'),
      import('monaco-editor/languages/definitions/shell/register'),
      // HTML widgets of the Node Studio (tokenizers only: no worker)
      import('monaco-editor/languages/definitions/html/register'),
      import('monaco-editor/languages/definitions/css/register'),
    ]);
    self.MonacoEnvironment = { getWorker: () => new EditorWorker() };
    const monaco = m as unknown as typeof Monaco;
    defineThemes(monaco);
    registerWireflyCompletions(monaco);
    return monaco;
  })();
  return promise;
}

export function preloadMonaco() {
  const idle = window.requestIdleCallback ?? ((cb: () => void) => setTimeout(cb, 1500));
  idle(() => void loadMonaco(), { timeout: 3000 });
}
