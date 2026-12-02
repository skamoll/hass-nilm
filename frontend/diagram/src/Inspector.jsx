import { Icon, interpolate, meterLabel, TYPES } from "./presentation.jsx";
import { Field, MeterList, TextField } from "./Meters.jsx";
import {
  COLORS, indexTopology, LOADS, MULTI_INPUT_TYPES, parseFeedKey, removeFeed, removeNode, setParent,
  SOURCE_ONLY_TYPES, updateNode, validParent,
} from "./topology.js";

export function ParentPicker({ diagram, node, t, commit }) {
  const { nodes, parentSets } = indexTopology(diagram);
  const upstream = parentSets.get(node.id) ?? [];
  if (SOURCE_ONLY_TYPES.has(node.type)) {
    return null;
  }
  if (MULTI_INPUT_TYPES.has(node.type)) {
    return <Field label={t.inputs}>
      <ul className="feed-parents">
        {upstream.map(parent => <li key={parent}>
          <span>{nodes.get(parent)?.name ?? parent}</span>
          <button type="button" className="icon-button"
            aria-label={`${t.removeInput}: ${nodes.get(parent)?.name ?? parent}`}
            onClick={() => commit(removeFeed(diagram, parent, node.id))}>×</button>
        </li>)}
      </ul>
      <select value="" aria-label={t.addInput} onChange={event => {
        commit(setParent(diagram, node.id, event.target.value));
      }}>
        <option value="">{t.addInput}</option>
        {diagram.nodes.filter(other => !upstream.includes(other.id) &&
          validParent(parentSets, node.id, other.id)).map(other =>
          <option key={other.id} value={other.id}>{other.name}</option>)}
      </select>
    </Field>;
  }
  return <Field label={t.upstream}>
    <select value={upstream[0] ?? ""} onChange={event => {
      commit(setParent(diagram, node.id, event.target.value));
    }}>
      <option value="">{t.root}</option>
      {diagram.nodes.filter(other => validParent(parentSets, node.id, other.id)).map(other =>
        <option key={other.id} value={other.id}>{other.name}</option>)}
    </select>
  </Field>;
}

export function BlockName({ node, t, onChange }) {
  return <TextField label={t.name} value={node.name} required onChange={value => {
    if (!value.trim()) return false;
    onChange(value.trim());
  }} />;
}

function ProfilePicker({ node, lines, t, patch }) {
  const id = (line_id, appliance_id) => JSON.stringify([line_id, appliance_id]);
  const linked = node.profiles.map(item => id(item.line_id, item.appliance_id));
  const choices = lines.flatMap(line => line.profiles.map(profile => ({
    id: id(line.id, profile.id), name: `${profile.name} (${line.name})`,
  })));
  const unused = choices.filter(item => !linked.includes(item.id));
  return <>
    <h3>{t.profiles}</h3>
    {linked.length > 0 && <ul className="profiles">
      {linked.map(key => <li key={key}>
        {choices.find(item => item.id === key)?.name ?? `${t.unknownLink} (${JSON.parse(key).join(" / ")})`}
        <button type="button" aria-label={t.delete} onClick={() => patch({
          profiles: node.profiles.filter(item => id(item.line_id, item.appliance_id) !== key),
        })}>×</button>
      </li>)}
    </ul>}
    {unused.length > 0 && <Field label={t.addProfile}>
      <select value="" onChange={event => {
        const [line_id, appliance_id] = JSON.parse(event.target.value);
        patch({ profiles: [...node.profiles, { line_id, appliance_id }] });
      }}>
        <option value="">{t.none}</option>
        {unused.map(option => <option key={option.id} value={option.id}>{option.name}</option>)}
      </select>
    </Field>}
  </>;
}

export function Advice({ advice, t }) {
  const placement = advice.placement;
  const name = advice.dedicated ? meterLabel(advice.dedicated) : placement?.name;
  return <div className="advice">
    {advice.triggers && <ul className="triggers">
      {advice.triggers.map(trigger => <li key={trigger}>{t[trigger]}</li>)}
    </ul>}
    <p>{interpolate(t[advice.reason], { name })}</p>
    {placement?.parent_name && <p className="muted">
      {interpolate(t.from, { name: placement.parent_name })}
    </p>}
    {placement?.other_loads.length > 0 &&
      <p className="muted">{placement.other_loads.join(", ")}</p>}
    {placement && <p className="muted">{t.clampIf}</p>}
    <h3>{t.existingMeters}</h3>
    {advice.existing.length ? <ul>
      {advice.existing.map(meter => <li key={meter.entity_id}>
        <strong>{meterLabel(meter)}</strong> <span className="muted">({meter.point_name})</span>
        <div>{meter.other_loads.length ? <>
          {interpolate(t.sharedWith, { number: meter.other_loads.length })} · {meter.other_loads.join(", ")}
        </> : t.individual}</div>
      </li>)}
    </ul> : <p>{t.noKnownMeters}</p>}
  </div>;
}

export function Inspector({
  diagram, selection, select, lines, sources, t, commit, positions, requestAdvice, advice, error,
}) {
  const edgePair = selection?.kind === "feed" ? parseFeedKey(selection.id) : null;
  const edge = edgePair && diagram.feeds.find(feed =>
    feed.parent === edgePair[0] && feed.child === edgePair[1]);
  const node = diagram.nodes.find(item => item.id === (edge ? edge.child : selection?.id));
  const edgeParent = edge && diagram.nodes.find(item => item.id === edge.parent);
  const { parentSets } = indexTopology(diagram);
  const patch = updates => commit(updateNode(diagram, node.id, updates));
  const meters = props => <MeterList {...{ diagram, sources, t, commit, ...props }} />;
  const availableTypes = Object.entries(TYPES)
    .filter(([type, [, , palette = true]]) => palette || type === node?.type)
    .map(([type]) => type);
  return <aside className={node ? "inspector has-selection" : "inspector"} aria-label={t.properties}>
    <div className="aside-heading">
      <h2>{t.properties}</h2>
      {node && <button type="button" className="icon-button" aria-label={t.close}
        onClick={() => select(null)}>×</button>}
    </div>
    {!node ? <p className="muted">{t.selectBlock}</p> : edge ? <>
      <h3>{edgeParent?.name} → {node.name}</h3>
      {meters({ nodeId: node.id, parentId: edge.parent, onFeed: true })}
      <button type="button" className="danger" onClick={() => {
        commit(removeFeed(diagram, edge.parent, edge.child));
        select(null);
      }}>{t.deleteFeed}</button>
    </> : <>
      <div className="selection-title"><Icon type={node.type} override={node.icon} /><strong>{node.name}</strong></div>
      <BlockName {...{ node, t }} onChange={name => patch({ name })} />
      <Field label={t.type}>
        <select value={node.type} onChange={event => {
          const type = event.target.value;
          let next = updateNode(diagram, node.id, {
            type, profiles: LOADS.has(type) ? node.profiles : [],
          });
          const incoming = parentSets.get(node.id) ?? [];
          const removed = SOURCE_ONLY_TYPES.has(type) ? incoming :
            MULTI_INPUT_TYPES.has(type) ? [] : incoming.slice(1);
          for (const parent of removed) next = removeFeed(next, parent, node.id);
          commit(next);
        }}>
          {availableTypes.map(type => <option key={type} value={type}>{t.types[type][0]}</option>)}
        </select>
      </Field>
      <ParentPicker {...{ diagram, node, t, commit }} />
      <Field label={t.line}>
        <select value={node.line_id} onChange={event => patch({ line_id: event.target.value })}>
          <option value="">{t.none}</option>
          {node.line_id && !lines.some(line => line.id === node.line_id) &&
            <option value={node.line_id}>{t.unknownLink} ({node.line_id})</option>}
          {lines.map(line => <option key={line.id} value={line.id}>{line.name}</option>)}
        </select>
      </Field>
      {LOADS.has(node.type) && <>
        <ProfilePicker {...{ node, lines, t, patch }} />
        <TextField label={t.stateEntity} value={node.state_entity}
          pattern="[a-z0-9_]+\.[a-z0-9_]+" onChange={value => {
            const state_entity = value.trim();
            if (state_entity && !/^[a-z0-9_]+\.[a-z0-9_]+$/.test(state_entity)) return false;
            patch({ state_entity });
          }} />
        <section>
          <h3>{t.estimate}</h3>
          <button type="button" onClick={() => requestAdvice(node.id)}>{t.findAdvice}</button>
          {error && <p role="alert">{error}</p>}
          {advice && <Advice {...{ advice, t }} />}
        </section>
      </>}
      {meters({ nodeId: node.id })}
      <TextField label={t.icon} value={node.icon} placeholder="mdi:flash" onChange={value => {
        const icon = value.trim();
        if (icon && !/^mdi:[a-z0-9-]+$/.test(icon)) return false;
        patch({ icon });
      }} />
      <Field label={t.color}>
        <select value={node.color} onChange={event => patch({ color: event.target.value })}>
          <option value="">{t.none}</option>
          {COLORS.map(color => <option key={color} value={color}>{t[color]}</option>)}
        </select>
      </Field>
      <TextField label={t.note} value={node.notes} multiline rows={3}
        onChange={notes => patch({ notes })} />
      <Field label={t.clampAccess}>
        <select value={node.clamp_access} onChange={event => patch({ clamp_access: event.target.value })}>
          <option value="unknown">{t.accessUnknown}</option>
          <option value="available">{t.accessYes}</option>
          <option value="unavailable">{t.accessNo}</option>
        </select>
      </Field>
      <label className="toggle">
        <input type="checkbox" checked={node.free} onChange={event => {
          const point = positions.get(node.id) ?? node;
          patch({ free: event.target.checked, x: Math.round(point.x), y: Math.round(point.y) });
        }} />
        {t.free}
      </label>
      {diagram.feeds.some(feed => feed.parent === node.id) && <button type="button"
        onClick={() => patch({ collapsed: !node.collapsed })}>{node.collapsed ? t.expand : t.collapse}</button>}
      <button type="button" className="danger" onClick={() => {
        commit(removeNode(diagram, node.id));
        select(null);
      }}>{t.deleteBlock}</button>
    </>}
  </aside>;
}
