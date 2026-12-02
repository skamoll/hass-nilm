import { useMemo, useRef, useState } from "react";
import {
  Background, BaseEdge, EdgeLabelRenderer, getSmoothStepPath, Handle, MiniMap,
  Position, ReactFlow, useReactFlow,
} from "@xyflow/react";
import { Icon, meterLabel, powerLabel, TYPES } from "./presentation.jsx";
import {
  addNode, canConnect, CARD, descendants, dropParent, indexTopology, LATERAL_TYPES, LOADS,
  moveBlock, setParent, SOURCE_ONLY_TYPES, updateNode,
} from "./topology.js";

function MeterBadge({ meter, states, number, t }) {
  return <span className="meter-badge" title={meterLabel(meter)}>
    <Icon type={meter.kind} />
    {powerLabel(states, meter.entity_id, number, t)}
  </span>;
}

function Block({ data }) {
  const { node, meters, linked, states, number, t, children, toggle, activeDrop } = data;
  const status = states[node.state_entity]?.state;
  const profileStates = linked.map(profile => states[profile.running_entity]?.state);
  const running = profileStates.includes("on") || status === "on";
  const idle = profileStates.includes("off") || status === "off";
  const rates = linked.flatMap(profile => {
    const state = states[profile.reference_entity];
    const value = state ? Number(state.state) : profile.confirmation;
    return value != null && Number.isFinite(value) ? [{ name: profile.name, value }] : [];
  });
  const confirmation = rates.length > 0 ? Math.min(...rates.map(rate => rate.value)) : null;
  const badgeLabel = confirmation == null ? "" : `${number.format(confirmation)}%`;
  return <div className={`electrical-block ${activeDrop ? "drop-target" : ""}`}
    data-color={node.color} data-category={TYPES[node.type][0]}>
    {!SOURCE_ONLY_TYPES.has(node.type) &&
      <Handle type="target" id="top" position={Position.Top} aria-label={t.input} />}
    {LATERAL_TYPES.has(node.type) &&
      <Handle type="target" id="left" position={Position.Left} aria-label={t.lateralInput} title={t.lateralInput} />}
    <div className="block-main">
      <div className="block-icon"><Icon type={node.type} override={node.icon} /></div>
      <div className="block-label">
        <strong title={node.name}>{node.name}</strong>
        <span>{t.types[node.type][0]}</span>
      </div>
      {children > 0 && <button type="button" className="branch-size nodrag nopan"
        title={node.collapsed ? t.expand : t.collapse} aria-expanded={!node.collapsed}
        aria-label={node.collapsed ? t.expand : t.collapse} onClick={toggle}>
        {node.collapsed ? "+" : "−"}{children}
      </button>}
    </div>
    <div className="badges">
      {meters.map(meter => <MeterBadge key={meter.entity_id} {...{ meter, states, number, t }} />)}
      {LOADS.has(node.type) && (linked.length > 0 || node.state_entity) &&
        <span className={`state-badge ${running ? "running" : ""}`}>
          {running ? t.running : idle ? t.idle : t.unavailable}
        </span>}
      {badgeLabel && <span className="state-badge" title={`${t.reference} · ${rates.map(rate =>
        `${rate.name} ${number.format(rate.value)}%`).join(", ")}`}>{badgeLabel}</span>}
    </div>
    {LATERAL_TYPES.has(node.type) &&
      <Handle type="source" id="right" position={Position.Right} aria-label={t.lateralOutput} title={t.lateralOutput} />}
    {node.type === "inverter" ? <>
      <Handle type="source" id="export" position={Position.Bottom} style={{ left: "30%" }}
        aria-label={t.inverterExport} title={t.inverterExport} />
      <Handle type="source" id="battery" position={Position.Bottom} style={{ left: "70%" }}
        aria-label={t.inverterBattery} title={t.inverterBattery} />
    </> : <Handle type="source" id="bottom" position={Position.Bottom} aria-label={t.output} />}
  </div>;
}

function FeedEdge({ id, sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition, data }) {
  const [path, x, y] = getSmoothStepPath({
    sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition, borderRadius: 16,
  });
  const { meters, states, number, t, select } = data;
  const label = meters.length ? t.editClampMeters : t.assignClampMeter;
  return <>
    <BaseEdge id={id} path={path} />
    <EdgeLabelRenderer>
      <button type="button"
        className={`edge-clamp-trigger nodrag nopan ${meters.length ? "has-meters" : ""}`}
        aria-label={label} title={label}
        style={{ transform: `translate(-50%, -50%) translate(${x}px, ${y}px)` }}
        onClick={select}>
        <span className="edge-clamp-dot" aria-hidden="true" />
        {meters.map(meter => <MeterBadge key={meter.entity_id} {...{ meter, states, number, t }} />)}
      </button>
    </EdgeLabelRenderer>
  </>;
}

const NODE_TYPES = { electrical: Block };
const EDGE_TYPES = { feed: FeedEdge };
const DROP_GAP = 32;
const HANDLE_SIZE = 12;
const CENTER_X = (CARD.width - HANDLE_SIZE) / 2;
const CENTER_Y = (CARD.height - HANDLE_SIZE) / 2;

function handlesFor(type) {
  const handles = [];
  if (!SOURCE_ONLY_TYPES.has(type)) {
    handles.push({ id: "top", type: "target", position: Position.Top, x: CENTER_X, y: -HANDLE_SIZE / 2 });
  }
  if (LATERAL_TYPES.has(type)) {
    handles.push(
      { id: "left", type: "target", position: Position.Left, x: -HANDLE_SIZE / 2, y: CENTER_Y },
      { id: "right", type: "source", position: Position.Right, x: CARD.width - HANDLE_SIZE / 2, y: CENTER_Y },
    );
  }
  if (type === "inverter") {
    handles.push(
      { id: "export", type: "source", position: Position.Bottom, x: Math.round(CARD.width * 0.3 - HANDLE_SIZE / 2), y: CARD.height - HANDLE_SIZE / 2 },
      { id: "battery", type: "source", position: Position.Bottom, x: Math.round(CARD.width * 0.7 - HANDLE_SIZE / 2), y: CARD.height - HANDLE_SIZE / 2 },
    );
  } else {
    handles.push({ id: "bottom", type: "source", position: Position.Bottom, x: CENTER_X, y: CARD.height - HANDLE_SIZE / 2 });
  }
  return handles.map(handle => ({ ...handle, width: HANDLE_SIZE, height: HANDLE_SIZE }));
}

function Palette({ t, start, move, end, cancel, add }) {
  const [search, setSearch] = useState("");
  const query = search.trim().toLocaleLowerCase();
  const groups = new Map();
  const pointer = useRef(null);
  for (const [type, [category, , palette = true]] of Object.entries(TYPES)) {
    if (!palette) continue;
    if (!t.types[type].some(text => text.toLocaleLowerCase().includes(query))) continue;
    if (!groups.has(category)) groups.set(category, []);
    groups.get(category).push(type);
  }
  return <aside className="palette" aria-label={t.palette}>
    <h2>{t.palette}</h2>
    <input type="search" aria-label={t.search} placeholder={t.search} value={search}
      onChange={event => setSearch(event.target.value)} />
    <p className="muted palette-help">{t.hint}</p>
    <div className="palette-groups">
      {groups.size === 0 && <p>{t.noBlocks}</p>}
      {[...groups].map(([category, types]) => <section key={category}>
        <h3>{t[category]}</h3>
        {types.map(type => <button type="button" className="palette-block" key={type}
          onPointerDown={event => {
            if (event.button !== 0 || pointer.current) return;
            event.currentTarget.setPointerCapture(event.pointerId);
            pointer.current = { id: event.pointerId, x: event.clientX, y: event.clientY, moved: false };
          }}
          onPointerMove={event => {
            const drag = pointer.current;
            if (!drag || drag.id !== event.pointerId) return;
            if (!drag.moved && Math.hypot(event.clientX - drag.x, event.clientY - drag.y) > 6) {
              drag.moved = true;
              start(type, event);
            } else if (drag.moved) move(type, event);
          }}
          onPointerUp={event => {
            const drag = pointer.current;
            if (!drag || drag.id !== event.pointerId) return;
            pointer.current = null;
            if (drag.moved) end(type, event);
            else add(type);
          }}
          onPointerCancel={() => { pointer.current = null; cancel(); }}
          onLostPointerCapture={() => { pointer.current = null; cancel(); }}
          onClick={event => { if (event.detail === 0) add(type); }}>
          <Icon {...{ type }} />
          <span><strong>{t.types[type][0]}</strong><small>{t.types[type][1]}</small></span>
        </button>)}
      </section>)}
    </div>
  </aside>;
}

export function Canvas({
  diagram, positions, commit, selection, select, hass, lines, t, setError, inspector,
}) {
  const flow = useReactFlow();
  const surface = useRef(null);
  const [ghost, setGhost] = useState(null);
  const [snap, setSnap] = useState("");
  const [dragged, setDragged] = useState(null);
  const { nodes, children, parents, parentSets } = useMemo(() => indexTopology(diagram), [diagram]);
  const number = useMemo(() => new Intl.NumberFormat(hass.locale?.language ?? "en",
    { maximumFractionDigits: 1 }), [hass.locale?.language]);
  const states = hass.states ?? {};
  const choose = (kind, id) => select({ kind, id });
  const metersAt = id => diagram.meters.filter(meter => meter.node_id === id && !meter.on_feed);
  const metersOnFeed = (parent, child) => diagram.meters.filter(meter =>
    meter.on_feed && meter.node_id === child && (meter.parent_id || parents.get(child)) === parent);
  const flowNodes = [...positions].map(([id, position]) => {
    const node = nodes.get(id);
    let display = position;
    if (dragged?.id === id) display = dragged.position;
    if (dragged?.branch.has(id)) display = {
      x: position.x + dragged.position.x - positions.get(dragged.id).x,
      y: position.y + dragged.position.y - positions.get(dragged.id).y,
    };
    return {
      id, type: "electrical", position: display,
      width: CARD.width, height: CARD.height, measured: CARD, handles: handlesFor(node.type), ariaLabel: node.name,
      selected: selection?.kind === "node" && selection.id === id,
      data: {
        node, meters: metersAt(id), states, number, t, children: children.get(id).length,
        linked: node.profiles.flatMap(link => {
          const profile = lines.find(line => line.id === link.line_id)?.profiles.find(
            item => item.id === link.appliance_id);
          return profile ? [profile] : [];
        }),
        toggle: () => commit(updateNode(diagram, id, { collapsed: !node.collapsed })),
        activeDrop: snap === id,
      },
    };
  });
  const flowEdges = diagram.feeds.filter(feed => positions.has(feed.child) && positions.has(feed.parent))
    .map(feed => {
      const { parent, child } = feed;
      const defaultSource = nodes.get(parent)?.type === "inverter"
        ? (nodes.get(child)?.type === "battery" ? "battery" : "export")
        : "bottom";
      return {
        id: JSON.stringify([parent, child]), source: parent, target: child, type: "feed",
        sourceHandle: feed.source_handle || defaultSource,
        targetHandle: feed.target_handle || "top",
        selected: selection?.kind === "feed" && selection.id === JSON.stringify([parent, child]),
        ariaLabel: `${nodes.get(parent).name} → ${nodes.get(child).name}`,
        data: { meters: metersOnFeed(parent, child),
          states, number, t, select: () => choose("feed", JSON.stringify([parent, child])) },
      };
    });
  const resetPointer = () => { setGhost(null); setSnap(""); };
  const point = event => flow.screenToFlowPosition({ x: event.clientX, y: event.clientY });
  const inside = event => {
    const bounds = surface.current.getBoundingClientRect();
    return event.clientX >= bounds.left && event.clientX <= bounds.right &&
      event.clientY >= bounds.top && event.clientY <= bounds.bottom;
  };
  const add = (type, parent = "", position) => {
    let [next, id] = addNode(diagram, type, t.types[type][0], parent, position);
    if (nodes.get(parent)?.collapsed) next = updateNode(next, parent, { collapsed: false });
    commit(next);
    choose("node", id);
    if (diagram.nodes.length === 0 && !position) {
      requestAnimationFrame(() => flow.fitView({ padding: 0.3, maxZoom: 1 }));
    }
  };
  const showDrag = (type, event) => {
    setGhost({ type, x: event.clientX + 10, y: event.clientY + 10 });
    setSnap(inside(event) ? dropParent(diagram, positions, point(event)) : "");
  };
  const connect = (child, parent, handles) => {
    if (!canConnect(parentSets, nodes, child, parent)) {
      setError(t.invalidParent);
      return;
    }
    let next = setParent(diagram, child, parent, handles);
    if (nodes.get(parent)?.collapsed) next = updateNode(next, parent, { collapsed: false });
    commit(next);
  };
  return <div className="workbench">
    <Palette {...{ t }} start={showDrag} move={showDrag} cancel={resetPointer}
      add={type => add(type, selection?.kind === "node" ? selection.id : "")}
      end={(type, event) => {
        if (inside(event)) {
          const at = point(event);
          const parent = dropParent(diagram, positions, at);
          add(type, parent, parent ? undefined : { x: at.x - CARD.width / 2, y: at.y - DROP_GAP });
        }
        resetPointer();
      }} />
    <div className="canvas" ref={surface}>
      <ReactFlow aria-label={t.canvas} nodes={flowNodes} edges={flowEdges} fitView
        fitViewOptions={{ padding: 0.16, maxZoom: 1 }} minZoom={0.04} maxZoom={2}
        nodeTypes={NODE_TYPES} edgeTypes={EDGE_TYPES} deleteKeyCode={null}
        multiSelectionKeyCode={null} nodesFocusable edgesFocusable panOnDrag zoomOnPinch
        onPaneClick={() => select(null)} onNodeClick={(_, node) => choose("node", node.id)}
        onEdgeClick={(_, edge) => choose("feed", edge.id)}
        onNodeDrag={(_, node) => {
          setDragged({ id: node.id, position: node.position, branch: descendants(children, node.id) });
        }}
        onNodeDragStop={(_, node) => {
          commit(moveBlock(diagram, node.id, "", node.position, positions.get(node.id)));
          setDragged(null);
          setSnap("");
          choose("node", node.id);
        }}
        onNodesChange={changes => {
          for (const change of changes) {
            if (change.type === "select" && change.selected) choose("node", change.id);
            if (change.type === "position" && change.dragging === undefined && change.position) {
              commit(updateNode(diagram, change.id, { free: true,
                x: Math.round(change.position.x), y: Math.round(change.position.y) }));
            }
          }
        }}
        onEdgesChange={changes => {
          for (const change of changes) {
            if (change.type === "select" && change.selected) choose("feed", change.id);
          }
        }}
        isValidConnection={({ source, target }) => canConnect(parentSets, nodes, target, source)}
        onConnect={({ source, sourceHandle, target, targetHandle }) =>
          connect(target, source, { sourceHandle, targetHandle })}
        proOptions={{ hideAttribution: true }}>
        <Background gap={20} size={1.4} />
        {positions.size > 0 && <MiniMap pannable zoomable ariaLabel={t.minimap} />}
      </ReactFlow>
      <div className="canvas-controls">
        <button type="button" aria-label={t.zoomIn} title={t.zoomIn} onClick={() => flow.zoomIn()}>+</button>
        <button type="button" aria-label={t.zoomOut} title={t.zoomOut} onClick={() => flow.zoomOut()}>−</button>
        <button type="button" aria-label={t.fit} title={t.fit}
          onClick={() => flow.fitView({ padding: 0.16, maxZoom: 1, duration: 200 })}>⊡</button>
      </div>
      {positions.size === 0 && <p className="canvas-empty">{t.empty}</p>}
    </div>
    {inspector}
    {ghost && <div className="drag-ghost" style={{ left: ghost.x, top: ghost.y }}>
      <Icon type={ghost.type} /> {t.types[ghost.type][0]}
    </div>}
  </div>;
}
