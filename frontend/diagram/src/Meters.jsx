import { useId, useState } from "react";
import { Icon, meterLabel, TYPES } from "./presentation.jsx";
import {
  addNode, INLINE_METER_TYPES, METER_TYPES, moveMeter, removeFeed, removeNode, setParent, SOURCE_ONLY_TYPES,
} from "./topology.js";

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

export function MeterAdd({ diagram, sources, t, commit, nodeId, parentId = "", onFeed = false }) {
  const [entity, setEntity] = useState("");
  const [point, setPoint] = useState("");
  const [feedParent, setFeedParent] = useState("");
  const [error, setError] = useState("");
  const listId = useId();
  const pointFeeds = diagram.feeds.filter(feed => feed.child === point);
  const isFeed = nodeId ? onFeed : Boolean(feedParent && pointFeeds.some(feed => feed.parent === feedParent));
  const resolvedParent = nodeId ? (onFeed ? parentId : "") : (isFeed ? feedParent : "");
  const available = sources.filter(item => !diagram.meters.some(meter => meter.entity_id === item.id));
  const options = available.some(item => item.id === entity) ? available : [{ id: entity }, ...available];
  return <form className="meter-add" onSubmit={event => {
    event.preventDefault();
    const id = entity.trim();
    if (!/^[a-z0-9_]+\.[a-z0-9_]+$/.test(id)) return setError(t.missingEntity);
    if (diagram.meters.some(meter => meter.entity_id === id)) return setError(t.duplicateMeter);
    const source = sources.find(item => item.id === id);
    const block = diagram.nodes.find(item => item.id === (nodeId || point));
    const kind = isFeed
      ? (source?.kind && source.kind !== "smart_plug" ? source.kind : "meter_generic")
      : (source?.kind ?? (METER_TYPES.has(block?.type) ? block.type : "inline_meter"));
    const name = source?.name ?? id;
    let target = nodeId || point;
    let draft = diagram;
    if (!target) {
      [draft, target] = addNode(diagram, kind === "smart_plug" ? "smart_plug" : "inline_meter", name);
    }
    const mounting = isFeed
      ? "clamp"
      : source?.mounting && source.mounting !== "unknown"
        ? source.mounting
        : (INLINE_METER_TYPES.has(block?.type) || !point && !nodeId ? "inline" : "unknown");
    commit({ ...draft, meters: [...draft.meters, {
      entity_id: id, node_id: target, on_feed: isFeed, parent_id: resolvedParent,
      kind, name,
      technology: source?.technology ?? "unknown",
      mounting,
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
        <select value={point} onChange={event => { setPoint(event.target.value); setFeedParent(""); }}>
          <option value="">{t.meterBlockOption}</option>
          {diagram.nodes.map(node => <option key={node.id} value={node.id}>{node.name}</option>)}
        </select>
      </Field>
      {pointFeeds.length === 1 && <label className="toggle">
        <input type="checkbox" checked={feedParent === pointFeeds[0].parent}
          onChange={event => setFeedParent(event.target.checked ? pointFeeds[0].parent : "")} />
        {t.feed}
      </label>}
      {pointFeeds.length > 1 && <Field label={t.feed}>
        <select value={feedParent} onChange={event => setFeedParent(event.target.value)}>
          <option value="">{t.block}</option>
          {pointFeeds.map(feed => {
            const parentName = diagram.nodes.find(item => item.id === feed.parent)?.name ?? feed.parent;
            return <option key={feed.parent} value={feed.parent}>{parentName} →</option>;
          })}
        </select>
      </Field>}
    </>}
    {error && <p role="alert">{error}</p>}
    <button type="submit">{nodeId ? t.addMeter : t.addSelectedMeter}</button>
  </form>;
}

export function MeterEditor({ meter, diagram, sources, t, commit }) {
  const node = diagram.nodes.find(item => item.id === meter.node_id);
  const incoming = diagram.feeds.filter(feed => feed.child === node.id);
  const currentParent = meter.on_feed ? (meter.parent_id || incoming[0]?.parent || "") : "";
  const isBlock = METER_TYPES.has(node.type) && !meter.on_feed;
  const [error, setError] = useState("");
  const patch = updates => commit({
    ...diagram,
    meters: diagram.meters.map(item => item === meter ? { ...meter, ...updates } : item),
  });
  const availableKinds = [...METER_TYPES].filter(kind =>
    (TYPES[kind]?.[2] ?? true) || kind === meter.kind);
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
      patch(source ? {
        entity_id, name: source.name, technology: source.technology, kind: source.kind,
        ...(meter.on_feed ? {} : { mounting: source.mounting ?? "unknown" }),
      } : { entity_id });
      setError("");
    }} />
    {error && <p role="alert">{error}</p>}
    <Field label={t.technology}>
      <select value={meter.technology} onChange={event => patch({ technology: event.target.value })}>
        <option value="unknown">{t.unknown}</option>
        <option value="zigbee">Zigbee</option>
        <option value="wifi">Wi-Fi</option>
      </select>
    </Field>
    <Field label={t.mounting}>
      <select value={meter.on_feed ? "clamp" : (meter.mounting || "unknown")} disabled={meter.on_feed}
        onChange={event => patch({ mounting: event.target.value })}>
        <option value="unknown">{t.mountingUnknown}</option>
        <option value="clamp">{t.mountingClamp}</option>
        <option value="inline">{t.mountingInline}</option>
      </select>
    </Field>
    <Field label={t.meterKind}>
      <select value={meter.kind} onChange={event => patch({ kind: event.target.value })}>
        {availableKinds.map(kind => <option key={kind} value={kind}>{t.types[kind][0]}</option>)}
      </select>
    </Field>
    <Field label={t.pin}>
      <select value={JSON.stringify([meter.node_id, meter.on_feed, currentParent])} onChange={event => {
        const [target, onFeed, nextParent] = JSON.parse(event.target.value);
        let next = moveMeter(diagram, meter.entity_id, target, onFeed, nextParent);
        if (isBlock && target !== node.id && !next.meters.some(item => item.node_id === node.id)) {
          next = removeNode(next, node.id);
        }
        commit(next);
      }}>
        {diagram.nodes.map(item => <optgroup key={item.id} label={item.name}>
          <option value={JSON.stringify([item.id, false, ""])}>{t.block} · {item.name}</option>
          {diagram.feeds.filter(feed => feed.child === item.id).map(feed => {
            const parentName = diagram.nodes.find(entry => entry.id === feed.parent)?.name ?? feed.parent;
            return <option key={feed.parent} value={JSON.stringify([item.id, true, feed.parent])}>
              {t.feed} · {parentName} → {item.name}
            </option>;
          })}
        </optgroup>)}
      </select>
    </Field>
    {!isBlock && !SOURCE_ONLY_TYPES.has(node.type) && <button type="button" onClick={() => {
      const feedParent = currentParent || incoming[0]?.parent || "";
      const blockType = meter.kind === "smart_plug" ? "smart_plug" : "inline_meter";
      const [next, id] = addNode(diagram, blockType, meterLabel(meter), feedParent);
      let updated = {
        ...next,
        meters: next.meters.map(item => item === meter
          ? { ...item, node_id: id, on_feed: false, parent_id: "", mounting: "inline" }
          : item),
      };
      if (feedParent) updated = removeFeed(updated, feedParent, node.id);
      updated = setParent(updated, node.id, id);
      commit(updated);
    }}>{t.moveToBlock}</button>}
    <button type="button" className="danger" onClick={() => commit({
      ...diagram, meters: diagram.meters.filter(item => item !== meter),
    })}>{t.delete} · {t.meter}</button>
  </details>;
}

export function MeterList({ diagram, sources, t, commit, nodeId, parentId = "", onFeed = false }) {
  const meters = diagram.meters.filter(meter => !nodeId ||
    (meter.node_id === nodeId && meter.on_feed === onFeed &&
      (!onFeed || !parentId || (meter.parent_id ||
        diagram.feeds.find(feed => feed.child === meter.node_id)?.parent) === parentId)));
  return <section className="meter-list">
    <h3>{onFeed ? t.clampMeters : t.meters}</h3>
    {meters.map(meter => <MeterEditor key={meter.entity_id} {...{ meter, diagram, sources, t, commit }} />)}
    <MeterAdd key={`${nodeId ?? "inventory"}/${parentId}`} {...{ diagram, sources, t, commit, nodeId, parentId, onFeed }} />
  </section>;
}
