import dagre from "@dagrejs/dagre";

export const EMPTY = { version: 1, nodes: [], feeds: [], meters: [] };
export const CARD = { width: 202, height: 108 };
export const LOADS = new Set([
  "ev_charger", "hair_dryer", "air_conditioner", "washing_machine", "dryer",
  "dishwasher", "water_heater", "tv", "combi_fridge", "fridge", "freezer", "oven",
  "induction_hob", "microwave", "air_fryer", "lighting", "network_rack", "computer",
  "water_treatment", "load",
]);
export const METER_TYPES = new Set(["meter_zigbee", "meter_wifi", "meter_generic", "smart_plug"]);
export const MULTI_INPUT_TYPES = new Set(["surge_protector", "inverter", "junction"]);
export const SOURCE_ONLY_TYPES = new Set(["grid", "solar_panels"]);
export const LATERAL_TYPES = new Set(["rcd", "breaker"]);
export const COLORS = ["blue", "green", "amber", "red", "purple", "slate"];

export function indexTopology(diagram) {
  const nodes = new Map(diagram.nodes.map(node => [node.id, node]));
  const parentSets = new Map(diagram.nodes.map(node => [node.id, []]));
  const children = new Map(diagram.nodes.map(node => [node.id, []]));
  for (const feed of diagram.feeds) {
    parentSets.get(feed.child).push(feed.parent);
    children.get(feed.parent).push(feed.child);
  }
  const parents = new Map([...parentSets].flatMap(([id, values]) =>
    values.length ? [[id, values[0]]] : []));
  return { nodes, parents, parentSets, children };
}

export function layout(diagram, { includeCollapsed = false } = {}) {
  const { nodes, parents, parentSets, children } = indexTopology(diagram);
  const graph = new dagre.graphlib.Graph().setDefaultEdgeLabel(() => ({}));
  graph.setGraph({ rankdir: "TB", nodesep: 36, ranksep: 76 });
  const stack = diagram.nodes.filter(node => !parentSets.get(node.id).length)
    .map(node => node.id).reverse();
  const order = [];
  const visited = new Set();
  while (stack.length) {
    const id = stack.pop();
    if (visited.has(id)) continue;
    visited.add(id);
    graph.setNode(id, { ...CARD });
    order.push(id);
    if (includeCollapsed || !nodes.get(id).collapsed) stack.push(...children.get(id).slice().reverse());
  }
  for (const { parent, child } of diagram.feeds) {
    if (graph.hasNode(parent) && graph.hasNode(child)) graph.setEdge(parent, child);
  }
  dagre.layout(graph);
  const positions = new Map();
  const offsets = new Map();
  for (const id of order) {
    const node = nodes.get(id);
    const point = graph.node(id);
    const x = point.x - CARD.width / 2;
    const y = point.y - CARD.height / 2;
    const inherited = offsets.get(parents.get(id)) ?? { x: 0, y: 0 };
    const offset = node.free ? { x: node.x - x, y: node.y - y } : inherited;
    positions.set(id, { x: x + offset.x, y: y + offset.y });
    offsets.set(id, offset);
  }
  return positions;
}

export function withPositions(diagram) {
  const visible = layout(diagram);
  const hidden = visible.size < diagram.nodes.length ? layout(diagram, { includeCollapsed: true }) : visible;
  return {
    ...diagram,
    nodes: diagram.nodes.map(node => {
      const { x, y } = visible.get(node.id) ?? hidden.get(node.id);
      return { ...node, x: Math.round(x), y: Math.round(y) };
    }),
  };
}

export function descendants(children, id) {
  const result = new Set();
  const pending = [...children.get(id)];
  while (pending.length) {
    const child = pending.pop();
    if (result.has(child)) continue;
    result.add(child);
    pending.push(...children.get(child));
  }
  return result;
}

export function validParent(parentSets, child, parent) {
  const pending = [parent];
  const visited = new Set();
  while (pending.length) {
    const ancestor = pending.pop();
    if (!ancestor) continue;
    if (ancestor === child) return false;
    if (visited.has(ancestor)) continue;
    visited.add(ancestor);
    const parents = parentSets.get(ancestor);
    if (Array.isArray(parents)) pending.push(...parents);
    else if (parentSets.has(ancestor)) pending.push(parents);
  }
  return true;
}

export function canConnect(parentSets, nodes, child, parent) {
  const existing = parentSets.get(child) ?? [];
  const childType = nodes.get(child)?.type;
  return !SOURCE_ONLY_TYPES.has(childType) && validParent(parentSets, child, parent) &&
    (MULTI_INPUT_TYPES.has(childType) || !existing.length || existing.includes(parent));
}

export function setParent(diagram, child, parent, handles = {}) {
  const { nodes, parentSets } = indexTopology(diagram);
  if (!parent) {
    if (!parentSets.get(child)?.length) return diagram;
    return {
      ...diagram,
      feeds: diagram.feeds.filter(feed => feed.child !== child),
      meters: diagram.meters.map(meter => meter.node_id === child ?
        { ...meter, on_feed: false } : meter),
    };
  }
  const childType = nodes.get(child)?.type;
  if (SOURCE_ONLY_TYPES.has(childType) || !validParent(parentSets, child, parent)) {
    return diagram;
  }
  const sourceHandle = handles.sourceHandle ?? "";
  const targetHandle = handles.targetHandle ?? "";
  if (parentSets.get(child)?.includes(parent)) {
    if (!sourceHandle && !targetHandle) return diagram;
    return {
      ...diagram,
      feeds: diagram.feeds.map(feed =>
        feed.parent === parent && feed.child === child
          ? { ...feed, source_handle: sourceHandle, target_handle: targetHandle }
          : feed,
      ),
    };
  }
  const multipleInputs = MULTI_INPUT_TYPES.has(childType);
  const newFeed = {
    parent,
    child,
    ...(sourceHandle ? { source_handle: sourceHandle } : {}),
    ...(targetHandle ? { target_handle: targetHandle } : {}),
  };
  return {
    ...diagram,
    feeds: [
      ...diagram.feeds.filter(feed => multipleInputs || feed.child !== child),
      newFeed,
    ],
    meters: diagram.meters,
  };
}

export function removeFeed(diagram, parent, child) {
  const feeds = diagram.feeds.filter(feed => feed.parent !== parent || feed.child !== child);
  if (feeds.length === diagram.feeds.length) return diagram;
  const stillConnected = feeds.some(feed => feed.child === child);
  return {
    ...diagram,
    feeds,
    meters: stillConnected ? diagram.meters :
      diagram.meters.map(meter => meter.node_id === child ? { ...meter, on_feed: false } : meter),
  };
}

export function addNode(diagram, type, name, parent = "", position) {
  const bytes = globalThis.crypto.getRandomValues(new Uint8Array(16));
  const id = [...bytes].map(value => value.toString(16).padStart(2, "0")).join("");
  const node = {
    id, type, name, line_id: "", profiles: [], state_entity: "", icon: "", color: "",
    notes: "", free: Boolean(position), x: Math.round(position?.x ?? 0),
    y: Math.round(position?.y ?? 0), collapsed: false, clamp_access: "unknown",
  };
  return [setParent({ ...diagram, nodes: [...diagram.nodes, node] }, id, parent), id];
}

export function updateNode(diagram, id, patch) {
  return { ...diagram, nodes: diagram.nodes.map(node => node.id === id ? { ...node, ...patch } : node) };
}

export function removeNode(diagram, id) {
  const { nodes, parentSets, children } = indexTopology(diagram);
  const ancestors = parentSets.get(id) ?? [];
  let next = {
    ...diagram,
    nodes: diagram.nodes.filter(node => node.id !== id),
    feeds: diagram.feeds.filter(feed => feed.parent !== id && feed.child !== id),
    meters: diagram.meters.filter(meter => meter.node_id !== id),
  };
  for (const child of children.get(id)) {
    const destinations = MULTI_INPUT_TYPES.has(nodes.get(child)?.type)
      ? ancestors
      : ancestors.slice(0, 1);
    for (const parent of destinations) next = setParent(next, child, parent);
  }
  return next;
}

export function moveMeter(diagram, entity, node, onFeed) {
  return {
    ...diagram,
    meters: diagram.meters.map(meter => meter.entity_id === entity ?
      { ...meter, node_id: node, on_feed: onFeed } : meter),
  };
}

export function dropParent(diagram, positions, point, child = "") {
  const { parentSets } = indexTopology(diagram);
  let candidate = "";
  let distance = Infinity;
  for (const [id, position] of positions) {
    if (!validParent(parentSets, child, id)) continue;
    const dx = Math.abs(point.x - position.x - CARD.width / 2);
    const dy = point.y - position.y;
    if (dx > CARD.width / 2 + 20 || dy < 10 || dy > CARD.height + 75) continue;
    const score = Math.hypot(dx, dy - CARD.height * 0.7);
    if (score < distance) {
      candidate = id;
      distance = score;
    }
  }
  return candidate;
}

export function moveBlock(diagram, id, parent, position, previous) {
  let next = parent ? setParent(diagram, id, parent) : diagram;
  next = updateNode(next, id, parent ? { free: false } : {
    free: true, x: Math.round(position.x), y: Math.round(position.y),
  });
  const { nodes, children } = indexTopology(next);
  if (nodes.get(parent)?.collapsed) next = updateNode(next, parent, { collapsed: false });
  const current = parent ? layout(next).get(id) : position;
  const dx = Math.round(current.x - previous.x);
  const dy = Math.round(current.y - previous.y);
  const branch = descendants(children, id);
  return {
    ...next,
    nodes: next.nodes.map(node => node.free && branch.has(node.id) ?
      { ...node, x: node.x + dx, y: node.y + dy } : node),
  };
}
