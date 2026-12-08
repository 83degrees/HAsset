(() => {
  function formFields(form, names) {
    const data = new FormData();
    for (const field of form.elements) {
      if (names.includes(field.name) || field.name.startsWith("value_")) data.set(field.name, field.value);
    }
    return data;
  }

  document.querySelectorAll("form[data-live-preview]").forEach(form => {
    const output = form.querySelector("[data-editor-preview]");
    const classField = form.elements.namedItem("device_class_id");
    const fields = form.querySelector("[data-model-fields]");
    const sequence = form.elements.namedItem("sequence");
    const cached = new Map();
    let activeClass = classField?.value;
    let automaticSequence = null;
    let request = null;
    let schemaRequest = null;
    let timer;
    let fieldsReady = true;
    const identityInputs = ["manufacturer_id", "device_class_id", "model_number", "model_id", "sequence"];

    function schedule() {
      request?.abort();
      clearTimeout(timer);
      if (!fieldsReady) return;
      output.textContent = "Calculating identifier…";
      timer = setTimeout(async () => {
        const current = new AbortController();
        request = current;
        const body = formFields(form, ["_csrf", "event", "asset_id", "revision", ...identityInputs]);
        try {
          const response = await fetch(form.dataset.livePreview, {
            method: "POST", body, credentials: "same-origin", cache: "no-store", signal: current.signal
          });
          const result = await response.json();
          if (current.signal.aborted || request !== current) return;
          if (response.ok && result.identifier) {
            if (sequence && result.sequence && !sequence.value) {
              sequence.value = result.sequence;
              automaticSequence = result.sequence;
            }
            output.textContent = "Proposed identifier " + result.identifier;
          } else output.textContent = result.message || "Identifier preview unavailable.";
        } catch {
          if (!current.signal.aborted) output.textContent = "Identifier preview unavailable.";
        }
      }, 180);
    }

    async function switchClass() {
      if (!fields || !classField) return;
      const selected = classField.value;
      const currentFields = [...fields.querySelectorAll("[name^='value_']")];
      if (activeClass !== null) cached.set(activeClass, new Map(currentFields.map(field => [field.name, field.value])));
      activeClass = null;
      fieldsReady = false;
      request?.abort();
      clearTimeout(timer);
      schemaRequest?.abort();
      fields.hidden = true;
      currentFields.forEach(field => { field.disabled = true; });
      const current = new AbortController();
      schemaRequest = current;
      const url = new URL(form.dataset.modelSchema, location.href);
      url.searchParams.set("device_class_id", selected);
      output.textContent = "Loading class attributes…";
      try {
        const result = await fetch(url, {credentials: "same-origin", cache: "no-store", signal: current.signal});
        if (!result.ok) throw new Error("Unavailable");
        const data = await result.json();
        if (current.signal.aborted || classField.value !== selected) return;
        fields.innerHTML = data.fields;
        fields.hidden = false;
        activeClass = selected;
        const values = cached.get(selected);
        if (values) fields.querySelectorAll("[name^='value_']").forEach(field => {
          if (values.has(field.name)) field.value = values.get(field.name);
        });
        fieldsReady = true;
        schedule();
      } catch {
        if (!current.signal.aborted) output.textContent = "Class attributes unavailable. Use Load fields to try again.";
      }
    }

    form.addEventListener("change", event => {
      if (event.target === classField) switchClass();
      else if (event.target.name === "model_id") {
        if (sequence?.value === automaticSequence) sequence.value = "";
        schedule();
      } else if (identityInputs.includes(event.target.name) || event.target.name.startsWith("value_")) schedule();
    });
    form.addEventListener("input", event => {
      if (event.target === classField || event.target instanceof HTMLSelectElement) return;
      if (event.target === sequence) automaticSequence = null;
      if (identityInputs.includes(event.target.name) || event.target.name.startsWith("value_")) schedule();
    });
    schedule();
  });

  document.querySelectorAll("select[data-record-picker]").forEach((select, index) => {
    const choices = [...select.options].filter(option => option.value && !option.disabled && !option.hidden);
    if (!choices.length) return;
    const disclosure = document.createElement("details");
    disclosure.className = "surface-disclosure record-picker";
    disclosure.dataset.overlay = "";
    const summary = document.createElement("summary");
    const label = select.labels?.[0]?.childNodes[0]?.textContent.trim()
      || document.getElementById(select.getAttribute("aria-labelledby"))?.textContent.trim()
      || "record";
    summary.textContent = "Find " + label.toLowerCase();
    const panel = document.createElement("div");
    panel.className = "surface-panel";
    const input = document.createElement("input");
    input.type = "search";
    input.maxLength = 128;
    input.setAttribute("aria-label", "Search " + label.toLowerCase());
    input.setAttribute("aria-controls", "record-options-" + index);
    const options = document.createElement("div");
    options.id = "record-options-" + index;
    options.className = "picker-options";
    const status = document.createElement("p");
    status.setAttribute("role", "status");
    const selectionNotice = document.createElement("span");
    selectionNotice.className = "visually-hidden";
    selectionNotice.setAttribute("role", "status");
    let buttons = [];
    function choose(value) {
      select.value = value;
      select.dispatchEvent(new Event("change", {bubbles: true}));
      disclosure.open = false;
      summary.focus();
      const selected = select.value && select.selectedOptions[0]?.textContent.trim();
      selectionNotice.textContent = selected ? "Selected " + selected : "Selection cleared.";
    }
    function search() {
      const term = input.value.trim().toLocaleLowerCase();
      const matches = choices.filter(option => option.textContent.toLocaleLowerCase().includes(term));
      buttons = matches.slice(0, 30).map(option => {
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = option.textContent.trim();
        button.addEventListener("click", () => choose(option.value));
        return button;
      });
      options.replaceChildren(...buttons);
      status.textContent = matches.length > 30 ? "Showing 30 of " + matches.length + " matches." : matches.length + " matches.";
    }
    options.addEventListener("keydown", event => {
      const current = buttons.indexOf(event.target);
      if (!["ArrowDown", "ArrowUp"].includes(event.key) || current < 0) return;
      event.preventDefault();
      buttons[(current + (event.key === "ArrowDown" ? 1 : buttons.length - 1)) % buttons.length]?.focus();
    });
    input.addEventListener("input", search);
    input.addEventListener("keydown", event => {
      if (!["ArrowDown", "Enter"].includes(event.key)) return;
      event.preventDefault();
      if (event.key === "Enter") buttons[0]?.click();
      else buttons[0]?.focus();
    });
    panel.append(input, options, status);
    if (!select.required && [...select.options].some(option => !option.value)) {
      const clear = document.createElement("button");
      clear.type = "button";
      clear.textContent = "Clear selection";
      clear.addEventListener("click", () => choose(""));
      panel.append(clear);
    }
    disclosure.append(summary, panel);
    const labelControl = select.closest("label") || select;
    if (labelControl.parentElement.matches(".editor, .editor-fields, [data-model-fields]")) {
      const field = document.createElement("div");
      field.className = "editor-field";
      labelControl.before(field);
      field.append(labelControl, disclosure, selectionNotice);
    } else {
      labelControl.after(disclosure, selectionNotice);
    }
    disclosure.addEventListener("toggle", () => {
      if (disclosure.open) { search(); input.focus(); }
    });
  });

  document.querySelectorAll("[data-membership-count]").forEach(status => {
    const form = status.closest("form");
    form.addEventListener("change", event => {
      if (event.target.name === "members") {
        status.textContent = form.querySelectorAll("[name=members]:checked").length + " members selected.";
      }
    });
  });

  document.querySelectorAll(".editor button:not(.danger)").forEach(button => {
    if (button.textContent.trim().match(/^(Save|Review|Confirm)/)) button.classList.add("primary");
  });
})();
