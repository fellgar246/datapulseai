/**
 * Query parameters for `GET /api/v1/lineage/graph`.
 *
 * The API rejects a depth without a root (a hop limit only makes sense around a
 * node), so without a root the whole graph is requested and the depth is left out.
 */
export function buildLineageGraphParams(root: string | null, depth: number): URLSearchParams {
  const params = new URLSearchParams();
  if (root) {
    params.set("root", root);
    params.set("depth", String(depth));
  }
  return params;
}
