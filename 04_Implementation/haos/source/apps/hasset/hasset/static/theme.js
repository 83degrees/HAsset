(() => {
  const key = "hasset.theme";
  const settings = ["system", "light", "dark"];
  let theme = "system";

  try {
    const saved = localStorage.getItem(key);
    if (settings.includes(saved)) theme = saved;
  } catch {
    // The operating system preference still works when storage is blocked.
  }

  document.documentElement.dataset.theme = theme;

  document.addEventListener("DOMContentLoaded", () => {
    const select = document.querySelector("#theme");
    if (!select) return;
    select.value = theme;
    select.closest("label").hidden = false;
    select.addEventListener("change", () => {
      document.documentElement.dataset.theme = select.value;
      try {
        localStorage.setItem(key, select.value);
      } catch {
        // Keep the selection active for this page.
      }
    });
  });
})();
