import { useId, useState } from "react";
import { Icon, meterLabel } from "./presentation.jsx";
import { addNode, METER_TYPES, moveMeter, removeNode, setParent } from "./topology.js";

export function Field({ label, children }) {
  return <label className="field"><span>{label}</span>{children}</label>;
}

export function TextField({ label, value, onChange, multiline = false, ...props }) {
  const Control = multiline ? "textarea" : "input";
  return <Field label={label}>
    <Control key={value} defaultValue={value} onBlur={event => {
      if (event.target.value !== value && onChange(event.target.value) === false) {
        event.target.value = value;
      }
    }} {...props} />
  </Field>;
}

export function MeterAdd({ diagram, sources, t, commit, nodeId, onFeed = false }) {
  const [entity, setEntity] = useState("");
  const [point, setPoint] = useState("");
  const [attachFeed, setAttachFeed] = useState(false);
  const [error, setError] = useState("");
  const listId = useId();
  const isFeed = nodeId ? onFeed : attachFeed && diagram.feeds.some(feed => feed.child === point);
  const available = sources.filter(item => !diagram.meters.some(meter => meter.entity_id === item.id));
  const options = available.some(item => item.id === entity) ? available : [{ id: entity }, ...available];
  return <form className="meter-add" onSubmit={event => {
    event.preventDefault();
    const id = entity.trim();
    if (!/^[a-z0-9_]+\.[a-z0-9_]+$/.test(id)) return setError(t.missingEntity);
    if (diagram.meters.some(meter => meter.entity_id === id)) return setError(t.duplicateMeter);
    const source = sources.find(item => item.id === id);
    const block = diagram.nodes.find(item => item.id === nodeId);
    const kind = source?.kind ?? (METER_TYPES.has(block?.type) ? block.type : "meter_generic");
    const name = source?.name ?? id;
    let target = nodeId || point;
    let draft = diagram;
    if (!target) [draft, target] = addNode(diagram, kind, name);
    commit({ ...draft, meters: [...draft.meters, {
      entity_id: id, node_id: target, on_feed: isFeed, kind, name,
      technology: source?.technology ?? (kind === "meter_wifi" ? "wifi" :
        kind === "meter_zigbee" ? "zigbee" : "unknown"),
    }] });
    setEntity("");
    setError("");
  }}>
    <Field label={t.entity}>
      <input value={entity} onChange={event => setEntity(event.target.value)}
        list={listId} placeholder="sensor.…" />
      <datalist id={listId}>{options.filter(item => item.id).map(item =>
        <option key={item.id} value={item.id} label={item.name} />)}</datalist>
    </Field>
    {!nodeId && <>
      <Field label={t.pin}>
        <select value={point} onChange={event => { setPoint(event.target.value); setAttachFeed(false); }}>
          <option value="">{t.meterBlockOption}</option>
          {diagram.nodes.map(node => <option key={node.id} value={node.id}>{node.name}</option>)}
        </select>
      </Field>
      {diagram.feeds.some(feed => feed.child === point) && <label className="toggle">
        <input type="checkbox" checked={attachFeed} onChange={event => setAttachFeed(event.target.checked)} />
        {t.feed}
      </label>}
    </>}
    {error && <p role="alert">{error}</p>}
    <button type="submit">{nodeId ? t.addMeter : t.addSelectedMeter}</button>
  </form>;
}

export function MeterEditor({ meter, diagram, sources, t, commit }) {
  const node = diagram.nodes.find(item => item.id === meter.node_id);
  const parent = diagram.feeds.find(feed => feed.child === node.id)?.parent ?? "";
  const isBlock = METER_TYPES.has(node.type) && !meter.on_feed;
  const [error, setError] = useState("");
  const patch = updates => commit({
    ...diagram,
    meters: diagram.meters.map(item => item === meter ? { ...meter, ...updates } : item),
  });
  return <details className="meter-fields">
    <summary><Icon type={meter.kind} />{meterLabel(meter)}</summary>
    <TextField label={t.meterName} value={meter.name} onChange={name => patch({ name })} />
    <TextField label={t.entity} value={meter.entity_id} onChange={value => {
      const entity_id = value.trim();
      if (!/^[a-z0-9_]+\.[a-z0-9_]+$/.test(entity_id)) {
        setError(t.missingEntity);
        return false;
      }
      if (diagram.meters.some(item => item !== meter && item.entity_id === entity_id)) {
        setError(t.duplicateMeter);
        return false;
      }
      const source = sources.find(item => item.id === entity_id);
      patch(source ? { entity_id, name: source.name, technology: source.technology, kind: source.kind } :
        { entity_id });
      setError("");
    }} />
    {error && <p role="alert">{error}</p>}
    <Field label={t.technology}>
      <select value={meter.technology} onChange={event => {
        const technology = event.target.value;
        const kind = meter.kind === "smart_plug" ? meter.kind :
          technology === "unknown" ? "meter_generic" : `meter_${technology}`;
        patch({ technology, kind });
      }}>
        <option value="unknown">{t.unknown}</option>
        <option value="zigbee">Zigbee</option>
        <option value="wifi">Wi-Fi</option>
      </select>
    </Field>
    <Field label={t.meterKind}>
      <select value={meter.kind} onChange={event => patch({ kind: event.target.value })}>
        {[...METER_TYPES].map(kind => <option key={kind} value={kind}>{t.types[kind][0]}</option>)}
      </select>
    </Field>
    <Field label={t.pin}>
      <select value={JSON.stringify([meter.node_id, meter.on_feed])} onChange={event => {
        const [target, onFeed] = JSON.parse(event.target.value);
        let next = moveMeter(diagram, meter.entity_id, target, onFeed);
        if (isBlock && target !== node.id && !next.meters.some(item => item.node_id === node.id)) {
          next = removeNode(next, node.id);
        }
        commit(next);
      }}>
        {diagram.nodes.map(item => <optgroup key={item.id} label={item.name}>
          <option value={JSON.stringify([item.id, false])}>{t.block} · {item.name}</option>
          {diagram.feeds.some(feed => feed.child === item.id) &&
            <option value={JSON.stringify([item.id, true])}>{t.feed} · {item.name}</option>}
        </optgroup>)}
      </select>
    </Field>
    {!isBlock && <button type="button" onClick={() => {
      const [next, id] = addNode(diagram, meter.kind, meterLabel(meter), parent);
      const moved = moveMeter(next, meter.entity_id, id, false);
      commit(setParent(moved, node.id, id));
    }}>{t.moveToBlock}</button>}
    <button type="button" className="danger" onClick={() => commit({
      ...diagram, meters: diagram.meters.filter(item => item !== meter),
    })}>{t.delete} · {t.meter}</button>
  </details>;
}

export function MeterList({ diagram, sources, t, commit, nodeId, onFeed = false }) {
  const meters = diagram.meters.filter(meter => !nodeId ||
    (meter.node_id === nodeId && meter.on_feed === onFeed));
  return <section className="meter-list">
    <h3>{t.meters}</h3>
    {meters.map(meter => <MeterEditor key={meter.entity_id} {...{ meter, diagram, sources, t, commit }} />)}
    <MeterAdd key={nodeId ?? "inventory"} {...{ diagram, sources, t, commit, nodeId, onFeed }} />
  </section>;
}
