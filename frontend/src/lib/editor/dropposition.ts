/** A node's size on the canvas before it is measured (Wirefly.svelte: min-width 170px, 48px tall). */
export const NODE_SIZE = { width: 170, height: 48 };

/**
 * Where to put a new node's top-left corner so that its center lands on `center`, a point in
 * FLOW units (convert the mouse position first: an offset in screen pixels is only right at zoom
 * 100%). The corner snaps to the canvas grid.
 */
export function nodeCornerAt(center: { x: number; y: number }, grid: number): { x: number; y: number } {
  const snap = (v: number) => Math.round(v / grid) * grid;
  return { x: snap(center.x - NODE_SIZE.width / 2), y: snap(center.y - NODE_SIZE.height / 2) };
}
