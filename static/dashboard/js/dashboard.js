/**
 * Script do Painel Operacional Zero-Terminal (Item 29 — Tactile UI & Dual Theme MP072)
 * - Toggle de Tema Dark (Abyssal #1B2632) / Light (Palladian #EEE9DF) com persistência em localStorage
 * - Toggle da Sidebar responsiva no mobile
 * - Contador em tempo real de caracteres do título (limite de 60 caracteres no Mercado Livre)
 * - Confirmação de ações críticas (Rejeitar, Rollback, Publicar)
 * - Feedback visual de carregamento ("Processando...") bloqueando cliques duplicados
 * - Toggle de visualização do painel Dry-Run JSON e seções inline
 */
document.addEventListener("DOMContentLoaded", function () {
  // 0. Dual Theme Toggle (Dark Abyssal <-> Light Palladian)
  const THEME_STORAGE_KEY = "otimizador-theme";
  const themeToggleButtons = document.querySelectorAll("[data-theme-toggle]");

  function getActiveTheme() {
    const saved = localStorage.getItem(THEME_STORAGE_KEY);
    if (saved === "light" || saved === "dark") {
      return saved;
    }
    return document.documentElement.getAttribute("data-theme") === "light" ? "light" : "dark";
  }

  function applyTheme(theme) {
    const normalized = theme === "light" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", normalized);
    localStorage.setItem(THEME_STORAGE_KEY, normalized);

    themeToggleButtons.forEach(function (btn) {
      const labelEl = btn.querySelector("[data-theme-label]");
      const iconEl = btn.querySelector("[data-theme-icon]");
      if (normalized === "light") {
        if (labelEl) {
          labelEl.textContent = "Tema: Claro (Palladian)";
        }
        if (iconEl) {
          iconEl.textContent = "☀";
        }
        btn.setAttribute("title", "Alternar para Modo Escuro (Abyssal)");
      } else {
        if (labelEl) {
          labelEl.textContent = "Tema: Escuro (Abyssal)";
        }
        if (iconEl) {
          iconEl.textContent = "☾";
        }
        btn.setAttribute("title", "Alternar para Modo Claro (Palladian)");
      }
    });
  }

  applyTheme(getActiveTheme());

  themeToggleButtons.forEach(function (btn) {
    btn.addEventListener("click", function () {
      const current = getActiveTheme();
      applyTheme(current === "dark" ? "light" : "dark");
    });
  });

  // 1. Toggle da Sidebar no mobile
  const sidebarToggle = document.getElementById("id-sidebar-toggle");
  const sidebarBody = document.getElementById("id-sidebar-body");
  if (sidebarToggle && sidebarBody) {
    sidebarToggle.addEventListener("click", function () {
      sidebarBody.classList.toggle("sidebar__body--open");
    });
  }

  // 2. Contador de caracteres do título em tempo real
  const titleInput = document.getElementById("id-proposed-title");
  const titleCounter = document.getElementById("id-title-counter");
  const maxTitleLength = 60;

  function updateTitleCounter() {
    if (!titleInput || !titleCounter) {
      return;
    }
    const len = titleInput.value.length;
    titleCounter.textContent = len + "/" + maxTitleLength + " caracteres";
    if (len > maxTitleLength) {
      titleCounter.classList.add("diff-field__counter--over");
      titleInput.classList.add("form-control--warning");
    } else {
      titleCounter.classList.remove("diff-field__counter--over");
      titleInput.classList.remove("form-control--warning");
    }
  }

  if (titleInput) {
    titleInput.addEventListener("input", updateTitleCounter);
    updateTitleCounter();
  }

  // 3. Confirmação em botões com atributo data-confirm
  const confirmButtons = document.querySelectorAll("[data-confirm]");
  confirmButtons.forEach(function (button) {
    button.addEventListener("click", function (event) {
      const message = button.getAttribute("data-confirm");
      if (message && !window.confirm(message)) {
        event.preventDefault();
      }
    });
  });

  // 4. Feedback visual de carregamento ("Processando...") sem perder name/value do botão submit
  const loadingButtons = document.querySelectorAll("button[data-loading-text]");
  loadingButtons.forEach(function (button) {
    button.addEventListener("click", function () {
      const form = button.closest("form");
      if (!form) {
        return;
      }
      form.addEventListener(
        "submit",
        function () {
          const loadingText = button.getAttribute("data-loading-text") || "Processando...";
          button.textContent = loadingText;
          button.classList.add("btn--disabled");
          setTimeout(function () {
            button.disabled = true;
          }, 0);
        },
        { once: true }
      );
    });
  });

  // 5. Toggle do bloco de JSON Dry-Run
  const toggleDryRunBtn = document.getElementById("id-toggle-dryrun");
  const dryRunPanel = document.getElementById("id-dryrun-panel");
  if (toggleDryRunBtn && dryRunPanel) {
    toggleDryRunBtn.addEventListener("click", function () {
      const isHidden = dryRunPanel.style.display === "none";
      dryRunPanel.style.display = isHidden ? "block" : "none";
    });
  }

  // 6. Toggle genérico para caixas inline ([data-toggle-target])
  const toggleButtons = document.querySelectorAll("[data-toggle-target]");
  toggleButtons.forEach(function (btn) {
    btn.addEventListener("click", function () {
      const targetId = btn.getAttribute("data-toggle-target");
      const targetEl = targetId ? document.getElementById(targetId) : null;
      if (targetEl) {
        const isHidden = targetEl.style.display === "none";
        targetEl.style.display = isHidden ? "block" : "none";
      }
    });
  });
});
