import type { SyllabusReorderItem, SyllabusTopicNode } from "@/api/generated/types.gen";

/**
 * Flattened syllabus topic row for selectors, dropdowns, and coverage lookups.
 */
export interface FlattenedSyllabusTopic {
  id: string;
  parent_id: string | null;
  code: string | null;
  title: string;
  depth: number;
  pathLabel: string;
  total_chunk_count: number;
  direct_chunk_count: number;
}

/**
 * Flatten a nested syllabus tree in pre-order traversal with human-readable breadcrumb paths.
 *
 * @param {readonly SyllabusTopicNode[]} nodes - Root syllabus tree nodes returned by the API.
 * @param {string} [prefix=""] - Internal breadcrumb prefix for recursion.
 * @returns {FlattenedSyllabusTopic[]} Ordered flat list of syllabus topics.
 */
export function flattenSyllabusTree(
  nodes: readonly SyllabusTopicNode[],
  prefix = "",
): FlattenedSyllabusTopic[] {
  const result: FlattenedSyllabusTopic[] = [];
  for (const node of nodes) {
    const label = node.code ? `${node.code} ${node.title}` : node.title;
    const pathLabel = prefix ? `${prefix} › ${label}` : label;
    result.push({
      id: node.id,
      parent_id: node.parent_id,
      code: node.code,
      title: node.title,
      depth: node.depth,
      pathLabel,
      total_chunk_count: node.total_chunk_count,
      direct_chunk_count: node.direct_chunk_count,
    });
    if (node.children && node.children.length > 0) {
      result.push(...flattenSyllabusTree(node.children, pathLabel));
    }
  }
  return result;
}

/**
 * Collect ``node.id`` and every descendant topic UUID inside its subtree.
 *
 * Used to disable invalid cyclic parent selections when editing an existing topic.
 *
 * @param {SyllabusTopicNode} node - Subtree root node.
 * @returns {Set<string>} Set containing ``node.id`` and all descendant UUIDs.
 */
export function collectSubtreeIds(node: SyllabusTopicNode): Set<string> {
  const ids = new Set<string>([node.id]);
  for (const child of node.children ?? []) {
    for (const descId of collectSubtreeIds(child)) {
      ids.add(descId);
    }
  }
  return ids;
}

/**
 * Build a transactional batch reorder payload swapping one sibling up or down.
 *
 * @param {readonly SyllabusTopicNode[]} siblings - Ordered list of sibling nodes sharing a parent.
 * @param {number} index - Zero-based index of the node to move.
 * @param {"up" | "down"} direction - Direction to shift the sibling.
 * @returns {SyllabusReorderItem[] | null} Reorder payload, or ``null`` if move is out of bounds.
 */
export function buildSiblingSwapPayload(
  siblings: readonly SyllabusTopicNode[],
  index: number,
  direction: "up" | "down",
): SyllabusReorderItem[] | null {
  const targetIndex = direction === "up" ? index - 1 : index + 1;
  if (index < 0 || targetIndex < 0 || index >= siblings.length || targetIndex >= siblings.length) {
    return null;
  }
  const reordered = [...siblings];
  const current = reordered[index];
  const neighbor = reordered[targetIndex];
  if (!current || !neighbor) {
    return null;
  }
  reordered[index] = neighbor;
  reordered[targetIndex] = current;

  return reordered.map((item, idx) => ({
    topic_id: item.id,
    parent_id: item.parent_id,
    order_index: idx,
  }));
}
