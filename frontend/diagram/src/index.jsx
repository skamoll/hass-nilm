import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { ReactFlowProvider } from "@xyflow/react";
import flowStyles from "@xyflow/react/dist/style.css";
import diagramStyles from "./style.css";
import { Canvas } from "./Canvas.jsx";
import { Advice, Inspector } from "./Inspector.jsx";
import { interpolate, translations } from "./presentation.jsx";
import { layout, removeFeed, removeNode, withPositions } from "./topology.js";
import { Wizard } from "./Wizard.jsx";

const HISTORY_LIMIT = 60;

function Editor({ hass }) {
  const t = translations(hass.locale?.language ?? "en");
  const connection = useRef(hass);
  connection.current = hass;
  const call = useCallback((action, data = {}) =>
    connection.current.callWS({ type: `hass_nilm/diagram/${action}`, ...data }), []);
  const [history, setHistory] = useState({ working: null, back: [], forward: [] });
  const diagram = history.working;
  const [saved, setSaved] = useState(null);
  const [revision, setRevision] = useState(0);
  const [lines, setLines] = useState([]);
  const [sources, setSources] = useState([]);
  const [selection, select] = useState(null);
  const [wizard, setWizard] = useState(null);
  const [error, setError] = useState("");
  const [status, setStatus] = useState("");
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [proposing, setProposing] = useState(false);
  const [advice, setAdvice] = useState(null);
  const [adviceError, setAdviceError] = useState(null);
  const [suggestions, setSuggestions] = useState(null);
  const [suggestionError, setSuggestionError] = useState(false);
  const [review, setReview] = useState(false);
  const fileInput = useRef(null);
  const positions = useMemo(() => diagram ? layout(diagram) : new Map(), [diagram]);
  const dirty = saved !== diagram;
  const active = selection?.kind === "feed" ?
    diagram?.feeds.some(feed => JSON.stringify([feed.parent, feed.child]) === selection.id) ?
      selection : null :
    diagram?.nodes.some(node => node.id === selection?.id) ? selection : null;

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const result = await call("get");
      setHistory({ working: result.diagram, back: [], forward: [] });
      setSaved(result.diagram);
      setRevision(result.revision);
      setLines(result.lines);
      setSources(result.meters);
    } catch {
      setError("loadError");
    } finally {
      setLoading(false);
    }
  }, [call]);

  useEffect(() => { load(); }, [load]);
  useEffect(() => {
    if (!diagram || (!review && diagram !== saved)) return undefined;
    let active = true;
    const refresh = async () => {
      try {
        const result = await call("recommend", diagram === saved ? {} : { diagram });
        if (active) {
          setSuggestions(result.suggestions);
          setSuggestionError(false);
        }
      } catch {
        if (active) setSuggestionError(true);
      }
    };
    const first = setTimeout(refresh, 400);
    const timer = setInterval(refresh, 60000);
    return () => { active = false; clearTimeout(first); clearInterval(timer); };
  }, [call, diagram, review, saved]);

  const commit = next => {
    if (diagram === next) return;
    setHistory(current => ({
      working: next, back: [...current.back, current.working].slice(-HISTORY_LIMIT), forward: [],
    }));
    setError("");
    setStatus("");
  };
  const undo = () => {
    if (!history.back.length) return;
    setHistory({
      working: history.back.at(-1), back: history.back.slice(0, -1),
      forward: [diagram, ...history.forward],
    });
    setError("");
    setStatus("");
  };
  const redo = () => {
    if (!history.forward.length) return;
    setHistory({
      working: history.forward[0], back: [...history.back, diagram],
      forward: history.forward.slice(1),
    });
    setError("");
    setStatus("");
  };
  const save = async () => {
    setSaving(true);
    setError("");
    setStatus("");
    try {
      const result = await call("save", { diagram: withPositions(diagram), revision });
      setSaved(diagram);
      setRevision(result.revision);
      setStatus("saved");
    } catch (failure) {
      setError(Object.hasOwn(t, failure.message) ? failure.message : "saveError");
    } finally {
      setSaving(false);
    }
  };

  const requestAdvice = async node_id => {
    setAdvice(null);
    setAdviceError(null);
    try {
      const result = await call("recommend", { node_id, diagram });
      setAdvice({ diagram, item: result.advice });
    } catch {
      setAdviceError({ diagram, node_id });
    }
  };

  const syncLines = async () => {
    setSyncing(true);
    setError("");
    try {
      await call("sync_lines", { diagram: withPositions(diagram) });
      setStatus("syncedLines");
    } catch {
      setError("saveError");
    } finally {
      setSyncing(false);
    }
  };

  const openWizard = async () => {
    if (diagram.nodes.length) {
      setWizard({ diagram, warnings: [] });
      return;
    }
    setProposing(true);
    setError("");
    try {
      setWizard(await call("propose"));
    } catch {
      setError("proposalError");
    } finally {
      setProposing(false);
    }
  };

  const exportDiagram = () => {
    const blob = new Blob([JSON.stringify(withPositions(diagram), null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const anchor = Object.assign(document.createElement("a"), {
      href: url, download: "hass-nilm-electrical-diagram.json",
    });
    anchor.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };

  const importDiagram = async event => {
    const file = event.target.files[0];
    event.target.value = "";
    if (!file) return;
    setError("");
    try {
      const candidate = JSON.parse(await file.text());
      const result = await call("save", { diagram: candidate, validate_only: true });
      commit(result.diagram);
      select(null);
      setStatus("imported");
    } catch (failure) {
      setError(Object.hasOwn(t, failure.message) ? failure.message : "importFailure");
    }
  };

  const keyboard = event => {
    if (event.target.closest("input, select, textarea, [contenteditable=true]") || wizard) return;
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "z") {
      event.preventDefault();
      if (event.shiftKey) redo();
      else undo();
    } else if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "y") {
      event.preventDefault();
      redo();
    } else if (active && (event.key === "Delete" || event.key === "Backspace")) {
      event.preventDefault();
        const feed = active.kind === "feed" ? diagram.feeds.find(item =>
          JSON.stringify([item.parent, item.child]) === active.id) : null;
        commit(active.kind === "node" ? removeNode(diagram, active.id) :
          removeFeed(diagram, feed.parent, feed.child));
      select(null);
    }
  };

  if (!diagram) return <div className="editor-status">
    {loading ? <p role="status">{t.loading}</p> : <>
      <p role="alert">{t.loadError}</p><button type="button" onClick={load}>{t.retry}</button>
    </>}
  </div>;
  return <div className="diagram-editor" onKeyDown={keyboard}>
    {wizard ? <Wizard initial={wizard.diagram} initialWarnings={wizard.warnings}
      {...{ sources, t }} propose={() => call("propose")} close={() => setWizard(null)}
      apply={next => { commit(next); select(null); setWizard(null); }} /> : <>
      <div className="toolbar">
        <button type="button" onClick={openWizard} disabled={proposing}>{t.wizard}</button>
        <div className="toolbar-group">
          <button type="button" aria-label={t.undo} title={t.undo}
            disabled={!history.back.length} onClick={undo}>↶</button>
          <button type="button" aria-label={t.redo} title={t.redo}
            disabled={!history.forward.length} onClick={redo}>↷</button>
        </div>
        <button type="button" title={t.reorderHelp}
          disabled={!diagram.nodes.some(node => node.free)}
          onClick={() => commit({ ...diagram,
            nodes: diagram.nodes.map(node => node.free ? { ...node, free: false } : node),
          })}>{t.reorder}</button>
        <button type="button" onClick={() => setReview(!review)} aria-expanded={review}>
          {t.diagnostics}{suggestions?.length > 0 && ` (${suggestions.length})`}
        </button>
        <div className="toolbar-group files">
          <button type="button" onClick={exportDiagram}>{t.export}</button>
          <button type="button" onClick={() => fileInput.current.click()}>{t.import}</button>
          <input type="file" accept=".json,application/json" ref={fileInput} hidden onChange={importDiagram} />
        </div>
        <button type="button" onClick={syncLines} disabled={syncing} title={t.syncLinesHelp}>
          {syncing ? t.syncingLines : t.syncLines}
        </button>
        <button type="button" className="primary save" disabled={saving || !dirty} onClick={save}>
          {saving ? t.saving : t.save}
        </button>
      </div>
      <div className="feedback">
        <span className="muted">{interpolate(t.count, { nodes: diagram.nodes.length,
          feeds: diagram.feeds.length, meters: diagram.meters.length })}</span>
        <span className="muted" role="status">{status ? t[status] : dirty ? t.unsaved : ""}</span>
        {error && <span role="alert">{t[error] ?? error}</span>}
      </div>
      {review && <section className="review-panel" aria-label={t.diagnostics}>
        <h2>{t.diagnostics}</h2>
        {suggestionError && <p role="alert">{t.adviceError}</p>}
        {!suggestionError && suggestions?.length === 0 && <p>{t.noSuggestions}</p>}
        {suggestions?.map(item => <details key={item.node_id}>
          <summary>{item.name}</summary><Advice advice={item} t={t} />
        </details>)}
      </section>}
      <ReactFlowProvider>
        <Canvas {...{ diagram, positions, commit, selection: active, select, hass, lines, t, setError }}
          inspector={<Inspector key={active ? `${active.kind}/${active.id}` : "empty"}
            {...{ diagram, selection: active, select, lines, sources, t, commit, positions, requestAdvice }}
            advice={advice?.diagram === diagram && advice.item.node_id === active?.id ? advice.item : null}
            error={adviceError?.diagram === diagram && adviceError.node_id === active?.id ? t.adviceError : ""} />} />
      </ReactFlowProvider>
    </>}
  </div>;
}

class HassNilmElectricalDiagram extends HTMLElement {
  #hass;
  #react;
  #mount;

  constructor() {
    super();
    const shadow = this.attachShadow({ mode: "open" });
    const style = document.createElement("style");
    style.textContent = `${flowStyles}\n${diagramStyles}`;
    this.#mount = document.createElement("div");
    shadow.append(style, this.#mount);
  }

  set hass(value) {
    this.#hass = value;
    if (this.#react && value) this.#react.render(<Editor hass={value} />);
  }

  connectedCallback() {
    this.#react = createRoot(this.#mount);
    if (this.#hass) this.#react.render(<Editor hass={this.#hass} />);
  }

  disconnectedCallback() {
    this.#react.unmount();
    this.#react = null;
  }
}

if (!customElements.get("hass-nilm-electrical-diagram")) {
  customElements.define("hass-nilm-electrical-diagram", HassNilmElectricalDiagram);
}
