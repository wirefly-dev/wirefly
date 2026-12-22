// Node catalog, loaded once from the runtime (GET /api/node-types) before the
// app mounts. Each entry is a Python Node class: metadata + the JSON Schema of
// its Pydantic Config model, from which the Inspector builds its form.
import type { Component } from 'svelte';
import { categoriesFor, type Category } from './categories';
import {
  Box,
  Zap,
  BadgeCheck,
  Bug,
  Code,
  MessageSquareText,
  ShieldAlert,
  Activity,
  GitFork,
  Replace,
  Ruler,
  FileText,
  Timer,
  Hourglass,
  Filter,
  Radio,
  Send,
  Globe,
  Reply,
  ArrowDownUp,
  Cable,
  MousePointerClick,
  ToggleRight,
  SlidersHorizontal,
  Type,
  Gauge,
  LayoutTemplate,
  Clock,
  AlarmClock,
  CalendarDays,
  BellRing,
  ChartLine,
  Bell,
  FileInput,
  FileUp,
  FileOutput,
  Keyboard,
  Clipboard,
  ClipboardList,
  Terminal,
  Eye,
  MessageCircleQuestionMark,
  Lock,
  ExternalLink,
  Coffee,
  AppWindow,
  Moon,
  BatteryMedium,
  CirclePlay,
  Music,
  Workflow,
  Braces,
  LogIn,
  LogOut,
  PhoneOutgoing,
  CircleCheck,
  FileCode,
  Table,
  CodeXml,
  Split,
  Merge,
  ArrowDownWideNarrow,
  Layers,
} from '@lucide/svelte';
import { api } from './api';

export type { BuiltinCategory, Category } from './categories';

/** The subset of JSON Schema that Pydantic emits for our configs. */
export interface JsonSchemaProp {
  type?: 'string' | 'number' | 'integer' | 'boolean' | 'array' | 'object';
  title?: string;
  description?: string;
  default?: unknown;
  enum?: (string | number)[];
  examples?: unknown[];
  minimum?: number;
  maximum?: number;
  exclusiveMinimum?: number;
  exclusiveMaximum?: number;
  minLength?: number;
  maxLength?: number;
  /** a str field's regular expression (ASCII, dot-all on both sides) */
  pattern?: string;
  /** one pattern per rule when a field has several: the shortcuts, then the regex */
  allOf?: { pattern?: string }[];
  /** the shortcut checks of the field, by name (`check=`) */
  'x-check'?: string[];
  /** the author's regex (`regex=`), as written */
  'x-regex'?: string;
  /** the author's `hint=`, or the shortcut phrases when there is none */
  'x-hint'?: string;
  format?: 'code' | 'value' | 'template' | 'shell' | 'password' | 'textarea' | 'color' | 'dashboard-page' | 'flow-tab' | 'server-ref' | 'node-list' | 'link-channel' | 'env-vars' | 'flow-tab-list' | 'html-widget';
  /** labels shown for the `enum` options, same order */
  enumLabels?: string[];
  /** Show the field only when other fields have these values (a list = any of them). */
  'x-show-if'?: Record<string, unknown> | Record<string, unknown>[];
  items?: { type?: string };
}

export interface JsonSchema {
  title?: string;
  properties: Record<string, JsonSchemaProp>;
  required?: string[];
}

/** A config error the backend found. `field` is the dotted location ("" for the node as a whole). */
export interface FieldError {
  field: string;
  message: string;
  /** deployed inside subflow instances: the instance ids (the first segment of the deployed id) */
  instances?: string[];
}

export interface NodeType {
  type: string;
  label: string;
  category: Category;
  icon: Component;
  inputs: number;
  outputs: number;
  outputLabels?: string[] | null;
  widget?: string | null;
  /** service ports: slot -> kind of server it takes (e.g. {broker: 'mqtt'}) */
  uses?: Record<string, string> | null;
  /** for a server node: the kind of service it provides ('*' for a shortcut) */
  provides?: string | null;
  description: string;
  config: JsonSchema;
  source?: 'builtin' | 'plugin' | 'project' | 'subflow' | 'pack';
  /** the pack a pack node comes from (source 'pack') */
  pack?: string;
  /** markdown help (the node class docstring) */
  help?: string;
}

interface NodeTypeDto extends Omit<NodeType, 'icon'> {
  icon: string;
}

// Icons of the built-in nodes. Unknown names (plugins) fall back to a box.
const icons: Record<string, Component> = {
  zap: Zap,
  'badge-check': BadgeCheck,
  bug: Bug,
  code: Code,
  'message-square-text': MessageSquareText,
  'shield-alert': ShieldAlert,
  activity: Activity,
  'git-fork': GitFork,
  replace: Replace,
  ruler: Ruler,
  'file-text': FileText,
  timer: Timer,
  hourglass: Hourglass,
  filter: Filter,
  radio: Radio,
  send: Send,
  globe: Globe,
  reply: Reply,
  'arrow-down-up': ArrowDownUp,
  cable: Cable,
  'mouse-pointer-click': MousePointerClick,
  'toggle-right': ToggleRight,
  'sliders-horizontal': SlidersHorizontal,
  type: Type,
  gauge: Gauge,
  'layout-template': LayoutTemplate,
  clock: Clock,
  'alarm-clock': AlarmClock,
  'calendar-days': CalendarDays,
  'bell-ring': BellRing,
  'chart-line': ChartLine,
  bell: Bell,
  'file-input': FileInput,
  'file-up': FileUp,
  'file-output': FileOutput,
  keyboard: Keyboard,
  clipboard: Clipboard,
  'clipboard-list': ClipboardList,
  terminal: Terminal,
  eye: Eye,
  'message-circle-question-mark': MessageCircleQuestionMark,
  lock: Lock,
  'external-link': ExternalLink,
  coffee: Coffee,
  'app-window': AppWindow,
  moon: Moon,
  'battery-medium': BatteryMedium,
  'circle-play': CirclePlay,
  music: Music,
  workflow: Workflow,
  braces: Braces,
  'log-in': LogIn,
  'log-out': LogOut,
  'phone-outgoing': PhoneOutgoing,
  'circle-check': CircleCheck,
  'file-code': FileCode,
  table: Table,
  'code-xml': CodeXml,
  split: Split,
  merge: Merge,
  'arrow-down-wide-narrow': ArrowDownWideNarrow,
  layers: Layers,
};


/** The palette's categories, built-in then those of the packs (see categories.ts). Reactive. */
export function allCategories(): { id: Category; label: string }[] {
  return categoriesFor(allTypes());
}

export const nodeTypes: NodeType[] = [];
export const nodeTypeMap: Record<string, NodeType> = {};

/** Bumped whenever the catalog changes (a node saved in the Studio…) — read it to react. */
export const catalog = $state({ rev: 0 });

const pascal = (kebab: string) =>
  kebab
    .split('-')
    .map((w) => w.charAt(0).toUpperCase() + w.slice(1))
    .join('');

let allIcons: Promise<Record<string, Component>> | null = null;

/** Any lucide icon by name. The full set is one lazy chunk, loaded only when needed. */
export async function resolveIcon(name: string): Promise<Component> {
  if (icons[name]) return icons[name];
  allIcons ??= import('./all-icons').then((m) => m as unknown as Record<string, Component>);
  const found = (await allIcons)[pascal(name)];
  if (found) icons[name] = found;
  return found ?? Box;
}

export async function loadCatalog(): Promise<void> {
  const list = await api.get<NodeTypeDto[]>('/api/node-types');
  nodeTypes.length = 0;
  for (const key of Object.keys(nodeTypeMap)) delete nodeTypeMap[key];
  const pending: Promise<void>[] = [];
  for (const dto of list) {
    const t: NodeType = {
      ...dto,
      icon: icons[dto.icon] ?? Box,
      config: { ...dto.config, properties: dto.config?.properties ?? {} },
    };
    // A new object once the icon is in: a `$derived(typeOf(...))` must see a change to redraw
    if (!icons[dto.icon])
      pending.push(
        resolveIcon(dto.icon).then((icon) => {
          if (nodeTypeMap[t.type] !== t) return; // the catalog was loaded again since
          const withIcon = { ...t, icon };
          nodeTypes[nodeTypes.indexOf(t)] = withIcon;
          nodeTypeMap[t.type] = withIcon;
        }),
      );
    nodeTypes.push(t);
    nodeTypeMap[t.type] = t;
  }
  catalog.rev++;
  if (pending.length) Promise.all(pending).then(() => catalog.rev++);
}

// Subflow types are computed by the editor from the subflows being edited (so a new
// subflow is usable before it is deployed); they replace the runtime's `subflow:*` types.
let localTypes: () => NodeType[] = () => [];
export function setLocalTypes(fn: () => NodeType[]) {
  localTypes = fn;
}
export const isSubflowType = (type: string) => type.startsWith('subflow:');

/** All node types (reactive: re-reads when the catalog or a subflow changes). */
export function allTypes(): NodeType[] {
  catalog.rev;
  return [...nodeTypes.filter((t) => !isSubflowType(t.type)), ...localTypes()];
}

/** A known node type, or undefined. */
export function findType(type: string): NodeType | undefined {
  catalog.rev;
  if (isSubflowType(type)) return localTypes().find((t) => t.type === type);
  return nodeTypeMap[type];
}

/** Number of outputs of a node: fixed by its type, or set by an `outputs` config field. */

export function outputCount(t: NodeType, config: Record<string, unknown>): number {
  if (t.config.properties.outputs?.type === 'integer' && typeof config.outputs === 'number') {
    return Math.max(t.outputs, config.outputs);
  }
  return t.outputs;
}

/** Fallback for types the runtime doesn't know (e.g. a plugin was uninstalled). */
export function typeOf(type: string): NodeType {
  catalog.rev; // reactive dependency for callers inside $derived / templates
  return (
    findType(type) ?? {
      type,
      label: type,
      category: 'common',
      icon: Box,
      inputs: 1,
      outputs: 1,
      description: `Unknown node type "${type}"`,
      config: { properties: {} },
    }
  );
}

export function defaultConfig(t: NodeType): Record<string, unknown> {
  return Object.fromEntries(
    Object.entries(t.config.properties).map(([k, p]) => [k, p.default ?? (p.type === 'boolean' ? false : '')]),
  );
}
