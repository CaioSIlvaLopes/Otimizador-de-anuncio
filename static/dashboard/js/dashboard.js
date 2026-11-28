/**
 * Script do Painel Operacional Zero-Terminal
 * - Toggle da Sidebar responsiva no mobile
 * - Contador em tempo real de caracteres do título (limite de 60 caracteres no Mercado Livre)
 * - Confirmação de ações críticas (Rejeitar, Rollback, Publicar)
 * - Feedback visual de carregamento ("Processando...") bloqueando cliques duplicados
 * - Toggle de visualização do painel Dry-Run JSON
 */
document.addEventListener("DOMContentLoaded", function () {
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
