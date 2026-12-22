(() => {
  const surface = "details[data-overlay]";
  function fieldText(field) {
    const label = field.labels?.[0]?.cloneNode(true);
    if (!label) return field.name;
    label.querySelectorAll("input,select,textarea,datalist,button,output").forEach(control => control.remove());
    return label.textContent.trim().replace(/\s+/g, " ");
  }

  function close(disclosure, restoreFocus = false) {
    if (!disclosure.open) return;
    const panel = disclosure.querySelector(":scope > .surface-panel");
    const stranded = panel?.contains(document.activeElement);
    disclosure.open = false;
    if (restoreFocus || stranded) disclosure.querySelector("summary").focus({preventScroll: true});
  }

  function position(disclosure) {
    const summary = disclosure.querySelector("summary");
    const trigger = summary.getBoundingClientRect();
    const panel = disclosure.querySelector(":scope > .surface-panel");
    if (!panel) return;
    const catalogue = disclosure.classList.contains("catalogue-actions");
    const clip = catalogue && disclosure.closest(".catalogue-navigation, .table-wrap")?.getBoundingClientRect();
    if (catalogue && (!summary.getClientRects().length || trigger.bottom <= 0 || trigger.top >= window.innerHeight ||
        (clip && (trigger.bottom <= clip.top || trigger.top >= clip.bottom || trigger.right <= clip.left || trigger.left >= clip.right)))) {
      close(disclosure);
      return;
    }
    const width = Math.min(panel.offsetWidth, window.innerWidth - 16);
    const below = window.innerHeight - trigger.bottom - 12;
    const above = trigger.top - 12;
    const flip = below < Math.min(panel.scrollHeight, 200) && above > below;
    const room = Math.max(48, flip ? above : below);
    panel.style.maxHeight = room + "px";
    const left = catalogue ? trigger.right - width : trigger.left;
    panel.style.left = Math.max(8, Math.min(left, window.innerWidth - width - 8)) + "px";
    panel.style.top = (flip ? Math.max(8, trigger.top - Math.min(panel.offsetHeight, room) - 4) : trigger.bottom + 4) + "px";
  }

  document.addEventListener("toggle", event => {
    const disclosure = event.target;
    if (!disclosure.matches?.(surface)) return;
    const topLayer = disclosure.querySelector(":scope > [popover]");
    if (!disclosure.open) {
      topLayer?.hidePopover?.();
      return;
    }
    topLayer?.showPopover?.();
    document.querySelectorAll(surface + "[open]").forEach(other => {
      if (other !== disclosure && !other.contains(disclosure) && !disclosure.contains(other)) close(other);
    });
    position(disclosure);
  }, true);
  document.addEventListener("click", event => {
    document.querySelectorAll(surface + "[open]").forEach(disclosure => {
      if (!disclosure.contains(event.target)) close(disclosure);
      else if (event.target.closest(".contextual-actions a[href]")) {
        setTimeout(() => close(disclosure), 0);
      }
    });
  });
  document.addEventListener("keydown", event => {
    if (event.key !== "Escape" || event.defaultPrevented) return;
    const open = [...document.querySelectorAll(surface + "[open]")].at(-1);
    if (open) {
      event.preventDefault();
      event.stopPropagation();
      close(open, true);
    }
  }, true);
  function reposition(event) {
    document.querySelectorAll(surface + "[open]").forEach(disclosure => {
      if (!disclosure.contains(event.target)) position(disclosure);
    });
  }
  window.addEventListener("resize", reposition);
  window.addEventListener("scroll", reposition, true);

  function load(key) {
    try { return JSON.parse(localStorage.getItem(key)); } catch { return null; }
  }
  function store(key, value) {
    try {
      if (value === null) localStorage.removeItem(key);
      else localStorage.setItem(key, JSON.stringify(value));
    } catch {
      // The current page works when preferences cannot be saved.
    }
  }

  function register(form) {
    const name = form.dataset.registerForm;
    const table = document.querySelector('table[data-register-table="' + CSS.escape(name) + '"]');
    const params = new URLSearchParams(window.location.search);
    const criteria = document.createElement("p");
    criteria.className = "applied-criteria";
    const labels = [...form.elements].flatMap(field => {
      if (field.type === "hidden" || ["q", "sort", "direction"].includes(field.name)) return [];
      const submitted = params.get(field.name)?.trim();
      if (!submitted || submitted === field.dataset.filterDefault) return [];
      const value = field instanceof HTMLSelectElement
        ? [...field.options].find(option => option.value === submitted)?.textContent
        : submitted;
      return value ? [fieldText(field) + ": " + value.trim()] : [];
    });
    if (labels.length || form.dataset.defaultView) {
      criteria.textContent = labels.length ? "Applied filters: " + labels.join(" · ")
        : "Default view: " + form.dataset.defaultView;
      form.after(criteria);
    }

    if (!table) return;
    const headings = [...table.tHead.rows[0].cells];
    const sortKeys = headings.flatMap(th => th.querySelector("[data-sort-key]")?.dataset.sortKey || []);
    const sortKey = "hasset.sort." + name;
    const columnsKey = "hasset.columns." + name;
    const explicit = params.get("sort");
    const direction = params.get("direction");
    if (sortKeys.includes(explicit) && (!direction || ["asc", "desc"].includes(direction))) {
      store(sortKey, [explicit, direction || "asc"]);
    } else if (!params.has("sort") && !params.has("direction") && !document.querySelector("[data-command-notice]")) {
      const saved = load(sortKey);
      if (Array.isArray(saved) && sortKeys.includes(saved[0]) && ["asc", "desc"].includes(saved[1])) {
        params.set("sort", saved[0]);
        params.set("direction", saved[1]);
        const url = new URL(location.href);
        url.search = params;
        location.replace(url);
        return;
      }
    }

    const optional = headings.flatMap((th, index) => th.hasAttribute("data-essential") ? [] : [index]);
    if (!optional.length && !sortKeys.length) return;
    const panel = document.createElement("details");
    panel.className = "surface-disclosure column-preferences";
    panel.dataset.overlay = "";
    const summary = document.createElement("summary");
    summary.textContent = "Display options";
    const body = document.createElement("div");
    body.className = "surface-panel column-options";
    panel.append(summary, body);
    (criteria.isConnected ? criteria : form).after(panel);

    const savedCols = load(columnsKey);
    const hidden = new Set(Array.isArray(savedCols) ? savedCols.filter(index => optional.includes(index)) : []);
    function paint() {
      headings.forEach((th, index) => {
        th.hidden = hidden.has(index);
        [...table.tBodies].forEach(group => [...group.rows].forEach(row => {
          if (row.cells.length === headings.length) row.cells[index].hidden = hidden.has(index);
        }));
      });
    }
    const toggles = optional.map(index => {
      const label = document.createElement("label");
      const input = document.createElement("input");
      input.type = "checkbox";
      input.checked = !hidden.has(index);
      input.addEventListener("change", () => {
        if (input.checked) hidden.delete(index);
        else hidden.add(index);
        store(columnsKey, hidden.size ? [...hidden] : null);
        paint();
      });
      label.append(input, " " + headings[index].textContent.replace(/[↑↓]/g, "").trim());
      body.append(label);
      return input;
    });
    const reset = document.createElement("button");
    reset.type = "button";
    reset.textContent = "Reset display options";
    reset.addEventListener("click", () => {
      hidden.clear();
      store(columnsKey, null);
      store(sortKey, null);
      toggles.forEach(input => { input.checked = true; });
      if (params.has("sort") || params.has("direction")) {
        params.delete("sort");
        params.delete("direction");
        params.delete("page");
        const url = new URL(location.href);
        url.search = params;
        location.replace(url);
      } else paint();
    });
    body.append(reset);
    paint();
  }
  document.querySelectorAll("[data-register-form]").forEach(register);

  document.querySelectorAll("[data-record-tabs]").forEach((record, index) => {
    const panels = [...record.querySelectorAll(":scope > [data-record-panel]")];
    if (panels.length < 2) return;
    const list = document.createElement("div");
    list.className = "record-tabs";
    list.setAttribute("role", "tablist");
    list.setAttribute("aria-label", "Record view");
    function activate(button, focus = false) {
      buttons.forEach((tab, i) => {
        const active = button === tab;
        tab.setAttribute("aria-selected", active);
        tab.tabIndex = active ? 0 : -1;
        panels[i].hidden = !active;
      });
      const edit = record.closest("main").querySelector("[data-integration-edit]");
      if (edit) {
        edit.hidden = !["Details", "Model Information", "Integrations"].includes(button.textContent);
        edit.href = button.textContent === "Integrations" ? edit.dataset.integrationEdit : edit.dataset.detailsEdit;
      }
      if (focus) button.focus();
    }
    const buttons = panels.map((panel, i) => {
      const button = document.createElement("button");
      button.type = "button";
      button.id = "record-tab-" + index + "-" + i;
      button.textContent = panel.dataset.recordPanel;
      button.setAttribute("role", "tab");
      panel.id = "record-panel-" + index + "-" + i;
      panel.setAttribute("role", "tabpanel");
      panel.setAttribute("aria-labelledby", button.id);
      button.setAttribute("aria-controls", panel.id);
      button.addEventListener("click", () => activate(button));
      button.addEventListener("keydown", event => {
        const offset = {ArrowLeft: -1, ArrowRight: 1, Home: -i, End: buttons.length - i - 1}[event.key];
        if (offset === undefined) return;
        event.preventDefault();
        activate(buttons[(i + offset + buttons.length) % buttons.length], true);
      });
      list.append(button);
      return button;
    });
    record.prepend(list);
    const requestedPanel = panels.findIndex(panel => panel.dataset.recordPanel === record.dataset.recordDefault);
    activate(buttons[Math.max(0, requestedPanel)]);
  });
  const error = document.querySelector("main [role=alert].error, main [role=alert].errors");
  if (error) {
    error.tabIndex = -1;
    error.focus();
    const target = error.querySelector("a[href^='#']");
    const invalid = target && document.getElementById(target.hash.slice(1));
    const input = invalid?.matches("input, select, textarea") ? invalid : invalid?.querySelector("input, select, textarea");
    if (input) {
      input.setAttribute("aria-invalid", "true");
      if (!error.id) error.id = "form-error-summary";
      input.setAttribute("aria-describedby", error.id);
      target.addEventListener("click", event => { event.preventDefault(); input.focus(); });
    }
  } else {
    document.querySelector("main [data-focus-on-load]")?.focus();
  }
})();
