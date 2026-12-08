(() => {
  const toggle = document.querySelector(".nav-toggle");
  const nav = document.getElementById(toggle.getAttribute("aria-controls"));
  const sections = [...nav.querySelectorAll("details")];
  const narrow = window.matchMedia("(max-width: 42rem)");

  function closeSection(section, restoreFocus = false) {
    if (!section.open) return;
    section.open = false;
    if (restoreFocus) section.querySelector("summary").focus();
  }

  function closeNavigation(restoreFocus = false) {
    sections.forEach(section => closeSection(section));
    toggle.setAttribute("aria-expanded", "false");
    if (restoreFocus && narrow.matches) toggle.focus();
  }

  function adaptNavigation() {
    const focused = document.activeElement;
    const section = sections.find(item => item.contains(focused));
    if (narrow.matches) {
      if (nav.contains(focused) && toggle.getAttribute("aria-expanded") === "false") toggle.focus();
      return;
    }
    closeNavigation();
    if (focused === toggle) nav.querySelector("a").focus();
    else if (section && focused !== section.querySelector("summary")) {
      section.querySelector("summary").focus();
    }
  }

  sections.forEach(section => {
    section.querySelector("summary").addEventListener("click", () => {
      sections.filter(other => other !== section).forEach(other => closeSection(other));
    });
  });

  toggle.addEventListener("click", () => {
    if (toggle.getAttribute("aria-expanded") === "true") closeNavigation();
    else toggle.setAttribute("aria-expanded", "true");
  });

  document.addEventListener("click", event => {
    if (toggle.contains(event.target)) return;
    if (!nav.contains(event.target)) {
      closeNavigation(nav.contains(document.activeElement) && narrow.matches);
    } else if (event.target.closest("a[href]")) {
      // Keep the activated link visible until the browser has processed its default action.
      setTimeout(() => closeNavigation(nav.contains(document.activeElement) && narrow.matches), 0);
    } else {
      sections.forEach(section => {
        if (!section.contains(event.target)) {
          closeSection(section, section.contains(document.activeElement));
        }
      });
    }
  });

  document.addEventListener("keydown", event => {
    if (event.key !== "Escape") return;
    const open = sections.find(section => section.open);
    if (open) closeSection(open, true);
    else if (toggle.getAttribute("aria-expanded") === "true") closeNavigation(true);
  });

  narrow.addEventListener("change", adaptNavigation);
  toggle.hidden = false;
})();
