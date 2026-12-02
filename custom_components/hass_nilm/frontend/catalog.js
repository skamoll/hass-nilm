const copy = {
  en: {
    title: "Appliances", search: "Search appliances", scope: "Source line",
    diagram: "Electrical diagram", views: "Hass-NILM views",
    diagramRetry: "The diagram editor could not be loaded. Reload the panel to try again.",
    all: "All lines", refresh: "Refresh", loading: "Loading appliances…",
    retry: "The catalog could not be loaded. Try refreshing.", empty: "No appliances match.",
    setup: "Add a source line or name a discovered pattern to see appliances here.",
    observed: "Observed fingerprint", configured: "Configured range",
    power: "Power", duration: "Duration", energy: "Estimated energy per cycle",
    cycles: "Observed cycles", settings: "Open profile settings",
    pending: "Patterns to identify", repairs: "Open Repairs", unknown: "Unidentified pattern",
    running: "Running", idle: "Idle", unavailable: "Unavailable", last: "Last cycle",
    legend: "The band spans P10 to P90. The marker shows the median.",
    noDuration: "Duration not learned", parent: "Upstream", children: "Downstream",
    none: "None", count: "Appliances shown",
  },
  es: {
    title: "Electrodomésticos", search: "Buscar electrodomésticos", scope: "Línea de medida",
    diagram: "Esquema eléctrico", views: "Vistas de Hass-NILM",
    diagramRetry: "No se pudo cargar el editor del esquema. Vuelve a cargar el panel.",
    all: "Todas las líneas", refresh: "Actualizar", loading: "Cargando electrodomésticos…",
    retry: "No se pudo cargar el catálogo. Vuelve a pulsar Actualizar.",
    empty: "No hay electrodomésticos que coincidan.",
    setup: "Añade una línea de medida o identifica un patrón detectado para ver sus fichas.",
    observed: "Huella observada", configured: "Rango configurado",
    power: "Potencia", duration: "Duración", energy: "Energía estimada por ciclo",
    cycles: "Ciclos observados", settings: "Abrir configuración del perfil",
    pending: "Patrones por identificar", repairs: "Abrir Reparaciones", unknown: "Patrón sin identificar",
    running: "En marcha", idle: "En reposo", unavailable: "No disponible", last: "Último ciclo",
    legend: "La banda va de P10 a P90. La marca indica la mediana.",
    noDuration: "Duración sin estimar", parent: "Aguas arriba", children: "Aguas abajo",
    none: "Ninguno", count: "Electrodomésticos mostrados",
  },
};

function element(tag, attributes = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value);
  node.append(...children);
  return node;
}

class HassNilmCatalog extends HTMLElement {
  #root = this.attachShadow({ mode: "open" });
  #hass;
  #lines;
  #loading = false;
  #failed = false;
  #filter = "";
  #query = "";
  #statusRows = [];
  #menu;
  #list;
  #count;
  #lineFilter;
  #refresh;
  #narrow = false;
  #view = "catalog";
  #headline;
  #tabs;
  #catalogView;
  #diagramView;
  #diagram;

  set hass(value) {
    const changed = this.#hass?.connection !== value?.connection;
    this.#hass = value;
    if (this.isConnected && value && !this.#list) {
      this.#build();
      this.#load();
      return;
    }
    if (this.#menu) this.#menu.hass = value;
    if (this.#diagram && this.#view === "diagram") this.#diagram.hass = value;
    if (this.isConnected && changed && !this.#loading) this.#load();
    else this.#updateStates();
  }

  set narrow(value) {
    this.#narrow = value;
    if (this.#menu) this.#menu.narrow = value;
  }

  connectedCallback() {
    if (!this.#hass) return;
    if (!this.#list) this.#build();
    if (!this.#loading) this.#load();
  }

  get #locale() {
    return this.#hass?.locale?.language || "en";
  }

  get #t() {
    return copy[this.#locale.split("-")[0]] || copy.en;
  }

  #format(value) {
    return new Intl.NumberFormat(this.#locale, { maximumFractionDigits: 1 }).format(value);
  }

  #build() {
    const t = this.#t;
    this.#root.append(element("link", {
      rel: "stylesheet", href: new URL("catalog.css", import.meta.url).href,
    }));
    this.#menu = element("ha-menu-button");
    this.#menu.hass = this.#hass;
    this.#menu.narrow = this.#narrow;
    this.#headline = element("h1", {}, t.title);
    const title = element("header", {}, this.#menu, this.#headline);
    this.#tabs = {
      catalog: element("button", { type: "button", "aria-pressed": "true" }, t.title),
      diagram: element("button", { type: "button", "aria-pressed": "false" }, t.diagram),
    };
    for (const [view, button] of Object.entries(this.#tabs)) {
      button.addEventListener("click", () => this.#showView(view));
    }
    const nav = element("nav", { class: "views", "aria-label": t.views },
      this.#tabs.catalog, this.#tabs.diagram);
    const search = element("input", {
      type: "search", placeholder: t.search, "aria-label": t.search,
    });
    search.addEventListener("input", () => {
      this.#query = search.value.trim().toLocaleLowerCase(this.#locale);
      this.#render();
    });
    this.#lineFilter = element("select", { "aria-label": t.scope });
    this.#lineFilter.addEventListener("change", () => {
      this.#filter = this.#lineFilter.value;
      this.#render();
    });
    this.#refresh = element("button", { type: "button" }, t.refresh);
    this.#refresh.addEventListener("click", () => this.#load());
    this.#count = element("span", { class: "count", "aria-live": "polite" });
    const filters = element("div", { class: "filters" }, search, this.#lineFilter, this.#refresh);
    this.#list = element("div", { class: "results" });
    this.#catalogView = element("div", {}, filters, this.#count, this.#list);
    this.#diagramView = element("div", { hidden: "" });
    this.#root.append(element("main", {}, title, nav, this.#catalogView, this.#diagramView));
    this.#setLineOptions();
    this.#render();
  }

  async #showView(view) {
    this.#view = view;
    const active = view === "diagram";
    this.#headline.textContent = active ? this.#t.diagram : this.#t.title;
    this.#catalogView.hidden = active;
    this.#diagramView.hidden = !active;
    this.#headline.closest("main").classList.toggle("diagram-view", active);
    for (const [key, button] of Object.entries(this.#tabs)) {
      button.setAttribute("aria-pressed", String(key === view));
    }
    if (!active) return;
    try {
      if (!this.#diagram) {
        await import("./diagram.js");
        if (!this.#diagram) {
          this.#diagram = element("hass-nilm-electrical-diagram");
          this.#diagramView.replaceChildren(this.#diagram);
        }
      }
      this.#diagram.hass = this.#hass;
    } catch {
      this.#diagramView.replaceChildren(element("p", { role: "alert" }, this.#t.diagramRetry));
    }
  }

  #setLineOptions() {
    const lines = this.#lines ?? [];
    if (!lines.some(line => line.id === this.#filter)) this.#filter = "";
    this.#lineFilter.replaceChildren(
      element("option", { value: "" }, this.#t.all),
      ...lines.map(line => element("option", { value: line.id }, line.name)),
    );
    this.#lineFilter.value = this.#filter;
  }

  async #load() {
    if (!this.#hass || !this.#list || this.#loading) return;
    this.#loading = true;
    this.#failed = false;
    this.#refresh.disabled = true;
    if (!this.#lines) this.#render();
    try {
      const { lines } = await this.#hass.callWS({ type: "hass_nilm/catalog" });
      this.#lines = lines.toSorted((a, b) => a.name.localeCompare(b.name, this.#locale, {
        numeric: true,
      }));
      this.#setLineOptions();
    } catch {
      this.#failed = true;
    } finally {
      this.#loading = false;
      this.#refresh.disabled = false;
      this.#render();
    }
  }

  #scale() {
    let power = 1;
    let duration = 1;
    for (const line of this.#lines) {
      for (const item of [...line.profiles, ...line.pending]) {
        power = Math.max(power, Number(item.observed?.power[2] ?? item.range_w[1]));
        if (item.observed) duration = Math.max(duration, Number(item.observed.duration[2]));
      }
    }
    const ceiling = max => {
      const step = 10 ** Math.floor(Math.log10(max));
      return Math.ceil(max / step) * step;
    };
    return { power: ceiling(power), duration: ceiling(duration) };
  }

  #render() {
    this.#statusRows = [];
    this.#count.textContent = "";
    this.#list.replaceChildren();
    if (this.#failed) this.#list.append(element("p", { role: "alert" }, this.#t.retry));
    if (!this.#lines) {
      if (!this.#failed) this.#list.append(element("p", { role: "status" }, this.#t.loading));
      return;
    }

    const t = this.#t;
    const scale = this.#scale();
    const groups = [];
    let count = 0;
    for (const line of this.#lines) {
      if (this.#filter && line.id !== this.#filter) continue;
      const matches = text => text.toLocaleLowerCase(this.#locale).includes(this.#query);
      const profiles = line.profiles.filter(profile => matches(`${profile.name} ${line.name}`));
      const pending = line.pending.filter(() => matches(`${t.pending} ${line.name}`));
      if (!profiles.length && !pending.length) continue;
      count += profiles.length;
      groups.push(this.#group(line, profiles, pending, scale));
    }
    this.#count.textContent = `${t.count}: ${count}`;
    if (groups.length) {
      this.#list.append(element("p", { class: "legend" }, t.legend), ...groups);
    } else {
      this.#list.append(element("p", { class: "empty" }, this.#query || this.#filter ? t.empty : t.setup));
    }
    this.#updateStates();
  }

  #group(line, profiles, pending, scale) {
    const t = this.#t;
    const source = element("details", { class: "source" },
      element("summary", {}, line.name),
      element("dl", {},
        element("dt", {}, t.parent), element("dd", {}, line.parent || t.none),
        element("dt", {}, t.children), element("dd", {}, line.children.join(", ") || t.none),
      ),
    );
    const section = element("section", { class: "line", "aria-label": line.name }, source);
    for (const profile of profiles.toSorted((a, b) => a.name.localeCompare(b.name, this.#locale))) {
      section.append(this.#profile(profile, scale));
    }
    if (pending.length) {
      const patterns = element("details", { class: "pending" },
        element("summary", {}, `${t.pending} (${pending.length})`),
        element("a", { href: "/config/repairs" }, t.repairs),
      );
      for (const [index, item] of pending.entries()) {
        patterns.append(element("article", { class: "profile" },
          element("div", {}, element("h3", {}, `${t.unknown} ${index + 1}`)),
          this.#fingerprint(item, scale),
        ));
      }
      section.append(patterns);
    }
    return section;
  }

  #profile(profile, scale) {
    const t = this.#t;
    const status = element("span", { class: "status" });
    const last = element("p", { class: "last" });
    this.#statusRows.push({ profile, status, last });
    const info = element("div", { class: "identity" }, element("h3", {}, profile.name), status, last);
    if (profile.power_entity) {
      const button = element("button", { type: "button", class: "manage" }, t.settings);
      button.addEventListener("click", () => this.dispatchEvent(new CustomEvent("hass-more-info", {
        bubbles: true, composed: true, detail: { entityId: profile.power_entity, view: "settings" },
      })));
      info.append(button);
    }
    return element("article", { class: "profile" }, info, this.#fingerprint(profile, scale));
  }

  #fingerprint(item, scale) {
    const t = this.#t;
    const observed = item.observed;
    const panel = element("div", { class: "fingerprint" });
    panel.append(element("div", { class: "kind" }, observed ? t.observed : t.configured));
    const graphs = element("div", { class: "bands" },
      this.#band(t.power, "W", scale.power, observed?.power ?? item.range_w),
      observed ? this.#band(t.duration, "min", scale.duration, observed.duration) :
        element("p", { class: "missing" }, t.noDuration),
    );
    panel.append(graphs);
    if (observed) {
      const summary = element("dl", { class: "facts" });
      if (observed.energy_wh != null) {
        summary.append(element("dt", {}, t.energy), element("dd", {}, `${this.#format(observed.energy_wh)} Wh`));
      }
      if (observed.events != null) {
        summary.append(element("dt", {}, t.cycles), element("dd", {}, this.#format(observed.events)));
      }
      panel.append(summary);
    }
    return panel;
  }

  #band(label, unit, maximum, points) {
    const observed = points.length === 3;
    const values = points.map(Number);
    const fraction = value => `${Math.min(100, Math.max(0, 100 * value / maximum))}%`;
    const min = values[0];
    const max = values.at(-1);
    const marker = element("span", { class: "mark" });
    const band = element("span", { class: observed ? "interval" : "interval configured" });
    band.style.left = fraction(min);
    band.style.right = `${100 - parseFloat(fraction(max))}%`;
    marker.style.left = fraction(values[1]);
    const bar = element("div", { class: "track", "aria-hidden": "true" }, band);
    if (observed) bar.append(marker);
    return element("div", { class: "band" },
      element("strong", {}, label),
      element("span", { class: "values" },
        `${values.map(value => this.#format(value)).join(observed ? " / " : "–")} ${unit}`),
      bar,
      element("div", { class: "axis", "aria-hidden": "true" },
        element("span", {}, "0"), element("span", {}, `${this.#format(maximum)} ${unit}`)),
    );
  }

  #updateStates() {
    const states = this.#hass?.states;
    if (!states) return;
    const t = this.#t;
    for (const { profile, status, last } of this.#statusRows) {
      const state = states[profile.running_entity]?.state;
      const power = Number(states[profile.power_entity]?.state);
      const active = state === "on";
      const text = active ? `${t.running}${Number.isFinite(power) ? ` · ${this.#format(power)} W` : ""}` :
        state === "off" ? t.idle : t.unavailable;
      if (text !== status.textContent) status.textContent = text;
      status.classList.toggle("running", active);
      const cycle = states[profile.last_cycle_entity]?.attributes;
      const energy = Number(cycle?.energy_kwh);
      const duration = Number(cycle?.duration_min);
      const summary = Number.isFinite(energy) && Number.isFinite(duration) ?
        `${t.last}: ${this.#format(energy * 1000)} Wh · ${this.#format(duration)} min` : "";
      if (summary !== last.textContent) last.textContent = summary;
      last.hidden = !summary;
    }
  }
}

if (!customElements.get("hass-nilm-catalog")) {
  customElements.define("hass-nilm-catalog", HassNilmCatalog);
}
