(() => {
  const page = document.querySelector("[data-catalogue]");
  if (!page) return;
  const nav = page.querySelector(".catalogue-navigation");
  const detail = page.querySelector("[data-catalogue-detail]");
  const tree = nav.querySelector("nav > ul");
  const search = nav.querySelector("[data-catalogue-search]");
  const empty = nav.querySelector("[data-catalogue-empty]");
  const rows = Array.from(tree.querySelectorAll("[data-node]"));
  const selected = tree.querySelector("[aria-current='page']");
  const key = location.pathname.split(/\/(?:models|assets|catalogue|settings)(?:\/|$)/)[0] + "/hasset/catalogue";
  let saved = {};
  try {
    saved = JSON.parse(sessionStorage.getItem(key)) || {};
  } catch {
    // The tree remains usable when storage is unavailable.
  }

  const expanded = new Set(Array.isArray(saved.expanded) ? saved.expanded : []);
  for (let item = selected?.closest("[data-node]"); item; item = item.parentElement.closest("[data-node]")) {
    expanded.add(item.dataset.node);
  }
  if (!search.value && typeof saved.query === "string") search.value = saved.query;

  function persist() {
    try {
      sessionStorage.setItem(key, JSON.stringify({
        expanded: [...expanded], query: search.value, selected: selected?.closest("[data-node]").dataset.node || saved.selected,
        scroll: nav.scrollTop
      }));
    } catch {
      // Current page state does not depend on storage.
    }
  }

  function showBranch(row, visible) {
    for (let item = row; item; item = item.parentElement.closest("[data-node]")) visible.add(item);
  }

  function render() {
    const term = search.value.trim().toLocaleLowerCase();
    const visible = new Set();
    if (term) {
      for (const row of rows) {
        if (!row.dataset.search.toLocaleLowerCase().includes(term)) continue;
        showBranch(row, visible);
      }
      if (selected) showBranch(selected.closest("[data-node]"), visible);
    }
    for (const row of rows) {
      row.hidden = Boolean(term && !visible.has(row));
      const toggle = row.querySelector(":scope > .catalogue-row > [data-disclosure]");
      const children = row.querySelector(":scope > [data-children]");
      if (!toggle || !children) continue;
      const open = term ? Array.from(children.firstElementChild.children).some(child => visible.has(child))
        : expanded.has(row.dataset.node);
      toggle.disabled = Boolean(term);
      toggle.setAttribute("aria-expanded", String(open));
      children.hidden = !open;
    }
    empty.hidden = term ? visible.size > 0 : rows.length > 0;
  }

  search.addEventListener("input", () => { render(); persist(); });
  tree.addEventListener("click", event => {
    const button = event.target.closest("[data-disclosure]");
    if (!button) return;
    const node = button.closest("[data-node]").dataset.node;
    if (expanded.has(node)) expanded.delete(node);
    else expanded.add(node);
    render();
    persist();
  });

  document.querySelectorAll("[data-applicability]").forEach(form => {
    const options = [...form.querySelectorAll('input[name="applicable"]')];
    const columns = form.querySelectorAll("[data-integration-column]");
    function syncColumns() {
      const selected = new Set(options.filter(input => input.checked).map(input => input.value));
      for (const cell of columns) {
        cell.hidden = !selected.has(cell.dataset.integrationColumn);
        const checkbox = cell.querySelector("input");
        if (checkbox) checkbox.disabled = cell.hidden;
      }
    }
    for (const input of options) input.addEventListener("change", syncColumns);
    syncColumns();
  });

  let dirty = false;
  detail.querySelector("[data-discard-edit]")?.addEventListener("click", () => { dirty = false; });
  detail.addEventListener("input", event => {
    if (event.target.closest("form")?.method === "post") dirty = true;
  });
  detail.addEventListener("change", event => {
    if (event.target.closest("form")?.method === "post") dirty = true;
  });
  document.addEventListener("submit", event => {
    const form = event.target;
    if (!detail.contains(form) || form.method !== "post") return;
    const marker = document.createElement("input");
    marker.type = "hidden";
    marker.name = "catalogue_node";
    marker.value = selected?.closest("[data-node]").dataset.node || "";
    form.append(marker);
    dirty = false;
    persist();
  });
  window.addEventListener("beforeunload", event => {
    if (!dirty) return;
    event.preventDefault();
    event.returnValue = "";
  });
  window.addEventListener("pagehide", persist);

  page.querySelector("[data-catalogue-back]").addEventListener("click", event => {
    const portrait = matchMedia("(orientation: portrait), (max-width: 52rem)").matches;
    if (!portrait || dirty || !selected) return;
    event.preventDefault();
    page.classList.remove("catalogue-show-detail");
    if (!selected.closest("[data-node]").hidden) selected.focus();
    else search.focus();
  });

  render();
  search.disabled = false;
  nav.scrollTop = Number(saved.scroll) || 0;
  if (selected && nav.clientHeight) {
    const bounds = nav.getBoundingClientRect();
    const row = selected.getBoundingClientRect();
    if (row.bottom > bounds.bottom) nav.scrollTop += row.bottom - bounds.bottom + 12;
    if (row.top < bounds.top) nav.scrollTop -= bounds.top - row.top + 12;
  }
})();
