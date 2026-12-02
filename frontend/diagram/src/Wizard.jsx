import { useState } from "react";
import { BlockName, ParentPicker } from "./Inspector.jsx";
import { Field, MeterList } from "./Meters.jsx";
import { Icon, interpolate, TYPES } from "./presentation.jsx";
import { addNode, indexTopology, LOADS, removeNode, updateNode } from "./topology.js";

const STEPS = [
  ["grid", ["grid", "main_switch", "surge_protector"]],
  ["solar", ["inverter", "solar_panels", "battery"]],
  ["ev", ["ev_charger"]],
  ["protection", ["rcd", "breaker"]],
  ["distribution", ["subpanel", "junction"]],
  ["loads", [...LOADS].filter(type => type !== "ev_charger")],
  ["meters", []],
  ["review", []],
];

const DEFAULT_FEED = {
  main_switch: ["grid"],
  surge_protector: ["main_switch", "grid"],
  solar_panels: ["inverter"],
  battery: ["inverter"],
  rcd: ["surge_protector", "main_switch", "grid"],
  breaker: ["rcd", "subpanel"],
};

function defaultParent(diagram, type) {
  for (const upstreamType of DEFAULT_FEED[type] ?? []) {
    const parents = diagram.nodes.filter(node => node.type === upstreamType);
    if (parents.length === 1) return parents[0].id;
    if (parents.length > 1) break;
  }
  return "";
}

function EquipmentStep({ types, draft, setDraft, t }) {
  const [type, setType] = useState(types[0]);
  return <>
    <div className="wizard-rows">
      {draft.nodes.filter(node => types.includes(node.type)).map(node =>
        <div className="wizard-row" key={node.id}>
          <div className="wizard-equipment"><Icon type={node.type} />{t.types[node.type][0]}</div>
          <BlockName {...{ node, t }} onChange={name => setDraft(updateNode(draft, node.id, { name }))} />
          <ParentPicker diagram={draft} {...{ node, t }} commit={setDraft} />
          <button type="button" className="danger icon-button" aria-label={`${t.deleteBlock} · ${node.name}`}
            onClick={() => setDraft(removeNode(draft, node.id))}>×</button>
        </div>)}
    </div>
    <div className="wizard-add">
      <Field label={t.type}>
        <select value={type} onChange={event => setType(event.target.value)}>
          {types.map(kind => <option key={kind} value={kind}>{t.types[kind][0]}</option>)}
        </select>
      </Field>
      <button type="button" onClick={() => {
        const [next] = addNode(draft, type, t.types[type][0], defaultParent(draft, type));
        setDraft(next);
      }}>+ {t.types[type][0]}</button>
    </div>
  </>;
}

export function Wizard({ initial, initialWarnings, sources, t, propose, apply, close }) {
  const [draft, setDraft] = useState(initial);
  const [warnings, setWarnings] = useState(initialWarnings);
  const [step, setStep] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [key, types] = STEPS[step];
  const atEnd = step === STEPS.length - 1;
  const { nodes, parentSets } = indexTopology(draft);
  return <section className="wizard" aria-label={t.wizard}>
    <div className="wizard-top">
      <div>
        <h2>{t.wizard}</h2>
        <p>{t.wizardIntro}</p>
      </div>
      <button type="button" disabled={busy} onClick={async () => {
        setBusy(true);
        setError("");
        try {
          const result = await propose();
          setDraft(result.diagram);
          setWarnings(result.warnings);
          setStep(0);
        } catch {
          setError(t.proposalError);
        } finally {
          setBusy(false);
        }
      }}>{t.proposal}</button>
    </div>
    {error && <p role="alert">{error}</p>}
    {warnings.length > 0 && <p role="status" className="warning">
      {t.proposalWarnings} {warnings.join(", ")}
    </p>}
    <div className="step-count">{interpolate(t.step, { current: step + 1, total: STEPS.length })}</div>
    <progress max={STEPS.length} value={step + 1} aria-label={t.step.split(" {")[0]} />
    <div className="step-body">
      <h3>{t[`${key}Question`]}</h3>
      <p>{t[`${key}Help`]}</p>
      {!!types.length && <EquipmentStep key={key} {...{ types, draft, setDraft, t }} />}
      {key === "meters" && <MeterList diagram={draft} {...{ sources, t }} commit={setDraft} />}
      {atEnd && <>
        <p>{interpolate(t.count, { nodes: draft.nodes.length, feeds: draft.feeds.length,
          meters: draft.meters.length })}</p>
        <ul className="review-list">
          {draft.nodes.map(node => <li key={node.id}>
            <Icon type={node.type} override={node.icon} />
            <strong>{node.name}</strong>
            <span>{parentSets.get(node.id).map(parent => nodes.get(parent)?.name)
              .filter(Boolean).join(", ") || t.root}</span>
          </li>)}
        </ul>
      </>}
    </div>
    <div className="wizard-actions">
      <button type="button" onClick={close}>{t.cancelled}</button>
      {step > 0 && <button type="button" onClick={() => setStep(step - 1)}>{t.back}</button>}
      <button type="button" className="primary" disabled={busy}
        onClick={() => atEnd ? apply(draft) : setStep(step + 1)}>{atEnd ? t.apply : t.next}</button>
    </div>
  </section>;
}
