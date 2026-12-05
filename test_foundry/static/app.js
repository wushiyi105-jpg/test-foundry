(() => {
  const tabs = Array.from(document.querySelectorAll("[data-tab]"));
  tabs.forEach((button) => {
    button.addEventListener("click", () => {
      const group = button.closest("[data-tabs]");
      if (!group) return;
      group.querySelectorAll("[data-tab]").forEach((item) => {
        item.setAttribute("aria-selected", String(item === button));
      });
      group.querySelectorAll("[data-panel]").forEach((panel) => {
        panel.classList.toggle("active", panel.dataset.panel === button.dataset.tab);
      });
    });
  });

  document.querySelectorAll("form").forEach((form) => {
    form.addEventListener("submit", () => {
      const button = form.querySelector('button[type="submit"]');
      if (button) {
        button.dataset.original = button.textContent || "";
        button.textContent = button.dataset.pending || "处理中…";
        button.disabled = true;
      }
      form.setAttribute("aria-busy", "true");
    });
  });

  const projectSelect = document.querySelector("[data-project-select]");
  const behaviorSelect = document.querySelector("[data-behavior-select]");
  if (projectSelect && behaviorSelect) {
    const filter = () => {
      const project = projectSelect.value;
      Array.from(behaviorSelect.options).forEach((option) => {
        const matches = !option.dataset.project || option.dataset.project === project;
        option.hidden = !matches;
        option.disabled = !matches;
      });
      const selected = behaviorSelect.selectedOptions[0];
      if (selected && selected.disabled) {
        const first = Array.from(behaviorSelect.options).find((option) => !option.disabled);
        if (first) behaviorSelect.value = first.value;
      }
    };
    projectSelect.addEventListener("change", filter);
    filter();
  }
})();
