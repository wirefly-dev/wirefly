import type { Edge, Node } from '@xyflow/svelte';

export interface BNData extends Record<string, unknown> {
  type: string;
  config: Record<string, unknown>;
  /** kept in the flow, not started: a message sent to it stops there */
  disabled?: boolean;
}
export type BNNode = Node<BNData, 'bn'>;
export type BNEdge = Edge<Record<string, unknown>, 'pulse' | 'service'>;

/** Wire format of the runtime API (see backend server.py). */
export interface ApiNode {
  id: string;
  type: string;
  x: number;
  y: number;
  config: Record<string, unknown>;
  disabled?: boolean;
}
export interface ApiEdge {
  source: string;
  output: number;
  target: string;
  /** a service wire: from a server node to the target's service port of that name (e.g. "broker") */
  service?: string;
  /** a message wire kept but cut: nothing is sent on it (only said when true) */
  disabled?: boolean;
}
export interface ApiTab {
  id: string;
  label: string;
  /** 'ai': a tab an AI client made through /mcp (it may only change those) */
  owner?: '' | 'ai';
  /** a flow tab none of whose nodes start */
  disabled?: boolean;
  nodes: ApiNode[];
  edges: ApiEdge[];
  /** titled frames around some nodes (a flow tab; for the eye only) */
  groups?: ApiGroup[];
}

/** A titled frame around some nodes of a flow tab. */
export interface ApiGroup {
  id: string;
  label: string;
  /** "#rrggbb", or "" for the default */
  color: string;
  nodes: string[];
}

export interface ApiParam {
  name: string;
  label: string;
  type: 'str' | 'num' | 'bool';
  default: string | number | boolean;
}
export interface ApiSubflow extends ApiTab {
  description: string;
  icon: string;
  params: ApiParam[];
}

export const edgeId = (source: string, output: number, target: string) => `${source}:${output}->${target}`;

/** Handle ids of service wires: the server's port, and a node's port for a slot. */
export const SERVICE_OUT = 'svc';
export const serviceIn = (slot: string) => `svc-${slot}`;
export const slotOf = (handle: string | null | undefined) =>
  handle?.startsWith('svc-') ? handle.slice(4) : null;
export const isServiceEdge = (e: { sourceHandle?: string | null }) => e.sourceHandle === SERVICE_OUT;

export function edgeFromApi(e: ApiEdge): BNEdge {
  if (e.service) {
    return {
      id: `${e.source}=>${e.target}.${e.service}`,
      source: e.source,
      target: e.target,
      sourceHandle: SERVICE_OUT,
      targetHandle: serviceIn(e.service),
      type: 'service',
    };
  }
  return {
    id: edgeId(e.source, e.output, e.target),
    source: e.source,
    target: e.target,
    sourceHandle: `out-${e.output}`,
    targetHandle: 'in',
    type: 'pulse',
    ...(e.disabled ? { data: { disabled: true } } : {}),
  };
}

export function edgeToApi(e: BNEdge): ApiEdge {
  const slot = slotOf(e.targetHandle);
  if (isServiceEdge(e) && slot) return { source: e.source, output: 0, target: e.target, service: slot };
  return {
    source: e.source,
    output: Number(String(e.sourceHandle ?? 'out-0').replace('out-', '')) || 0,
    target: e.target,
    ...(e.data?.disabled ? { disabled: true } : {}),
  };
}
