/**
 * Script do Painel Operacional Zero-Terminal (Itens 29 e 30 — Tactile UI, Autosuggest ML & Simulador de Vitrine)
 * - Toggle de Tema Dark (Abyssal #1B2632) / Light (Palladian #EEE9DF) com persistência em localStorage
 * - Toggle da Sidebar responsiva no mobile
 * - Contador em tempo real de caracteres do título (limite de 60 caracteres no Mercado Livre)
 * - Consulta sob demanda ao Autosuggest público do Mercado Livre e aplicação de chips no título
 * - Simulador de Vitrine Comprador (Mobile 390px & Desktop) com preview reativo em tempo real
 * - Confirmação de ações críticas e feedback visual de carregamento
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

  // 2. Contador de caracteres do título + Sincronização em Tempo Real com Simulador de Vitrine
  const titleInput = document.getElementById("id-proposed-title");
  const titleCounter = document.getElementById("id-title-counter");
  const descInput = document.getElementById("id-proposed-description");
  const highlightInputs = document.querySelectorAll('input[name="card_highlight"]');

  const storefrontTitle = document.getElementById("id-storefront-title");
  const storefrontTitleAlert = document.getElementById("id-storefront-title-alert");
  const storefrontHighlights = document.getElementById("id-storefront-highlights");
  const storefrontDesc = document.getElementById("id-storefront-description");
  const storefrontViewport = document.getElementById("id-storefront-viewport");

  const maxTitleLength = 60;

  function syncStorefrontPreview() {
    if (titleInput && storefrontTitle) {
      const rawTitle = titleInput.value.trim() || "(Título vazio)";
      storefrontTitle.textContent = rawTitle;

      if (storefrontTitleAlert) {
        const isMobile =
          storefrontViewport &&
          storefrontViewport.classList.contains("storefront-sim__viewport--mobile");
        if (rawTitle.length > maxTitleLength) {
          storefrontTitleAlert.style.display = "block";
          storefrontTitleAlert.textContent =
            "Atenção: Título com " +
            rawTitle.length +
            "/60 caracteres (ultrapassa o limite do Mercado Livre).";
        } else if (isMobile && rawTitle.length > 52) {
          storefrontTitleAlert.style.display = "block";
          storefrontTitleAlert.textContent =
            "Mobile Preview: Título longo (" +
            rawTitle.length +
            " chars) ocupa 2+ linhas na tela de 390px.";
        } else {
          storefrontTitleAlert.style.display = "none";
          storefrontTitleAlert.textContent = "";
        }
      }
    }

    if (descInput && storefrontDesc) {
      storefrontDesc.textContent = descInput.value.trim() || "(Sem descrição)";
    }

    if (storefrontHighlights && highlightInputs.length > 0) {
      storefrontHighlights.innerHTML = "";
      let addedCount = 0;
      highlightInputs.forEach(function (inp) {
        const val = (inp.value || "").trim();
        if (val) {
          const li = document.createElement("li");
          li.textContent = val;
          storefrontHighlights.appendChild(li);
          addedCount += 1;
        }
      });
      if (addedCount === 0) {
        const emptyLi = document.createElement("li");
        emptyLi.textContent = "Preencha os 4 destaques dos cards acima para visualizar aqui.";
        storefrontHighlights.appendChild(emptyLi);
      }
    }
  }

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
    syncStorefrontPreview();
  }

  if (titleInput) {
    titleInput.addEventListener("input", updateTitleCounter);
    updateTitleCounter();
  }
  if (descInput) {
    descInput.addEventListener("input", syncStorefrontPreview);
  }
  highlightInputs.forEach(function (inp) {
    inp.addEventListener("input", syncStorefrontPreview);
  });

  // 3. Autosuggest Público do Mercado Livre (Consulta via fetch + Clique nos Chips)
  const autosuggestInput = document.getElementById("id-ml-autosuggest-input");
  const autosuggestBtn = document.getElementById("id-ml-autosuggest-btn");
  const autosuggestChipsBox = document.getElementById("id-ml-autosuggest-chips");

  function applyAutosuggestTermToTitle(term) {
    if (!titleInput || !term) {
      return;
    }
    const cleanTerm = term.trim();
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(cleanTerm).catch(function () {});
    }

    const currentTitle = titleInput.value.trim();
    const currentLower = currentTitle.toLowerCase();
    const wordsToAdd = cleanTerm.split(/\s+/).filter(function (w) {
      return w.length > 1 && !currentLower.includes(w.toLowerCase());
    });

    if (wordsToAdd.length > 0) {
      const candidate = (currentTitle + " " + wordsToAdd.join(" ")).trim();
      titleInput.value = candidate;
    } else if (!currentTitle) {
      titleInput.value = cleanTerm;
    }
    titleInput.focus();
    updateTitleCounter();
  }

  function bindAutosuggestChipButtons() {
    if (!autosuggestChipsBox) {
      return;
    }
    const chipButtons = autosuggestChipsBox.querySelectorAll("[data-autosuggest-term]");
    chipButtons.forEach(function (chipBtn) {
      chipBtn.addEventListener("click", function () {
        const term = chipBtn.getAttribute("data-autosuggest-term");
        applyAutosuggestTermToTitle(term);
      });
    });
  }

  bindAutosuggestChipButtons();

  if (autosuggestBtn && autosuggestInput && autosuggestChipsBox) {
    autosuggestBtn.addEventListener("click", function () {
      const endpoint = autosuggestBtn.getAttribute("data-endpoint");
      const query = autosuggestInput.value.trim();
      if (!endpoint) {
        return;
      }
      const originalBtnText = autosuggestBtn.textContent;
      autosuggestBtn.textContent = "Consultando...";
      autosuggestBtn.disabled = true;

      const url = endpoint + "?q=" + encodeURIComponent(query);
      fetch(url, { headers: { Accept: "application/json" } })
        .then(function (resp) {
          return resp.json();
        })
        .then(function (data) {
          autosuggestChipsBox.innerHTML = "";
          const list = Array.isArray(data.suggestions) ? data.suggestions : [];
          if (list.length === 0) {
            const msg = document.createElement("span");
            msg.className = "kpi-card__sub";
            msg.textContent = "Nenhuma sugestão retornada para '" + (data.query || query) + "'.";
            autosuggestChipsBox.appendChild(msg);
            return;
          }
          list.forEach(function (item) {
            const btn = document.createElement("button");
            btn.type = "button";
            btn.className = "chip chip--selected autosuggest-panel__chip-btn";
            btn.setAttribute("data-autosuggest-term", item);
            btn.setAttribute("title", "Clique para copiar ou acrescentar ao título");
            btn.textContent = "+ " + item;
            autosuggestChipsBox.appendChild(btn);
          });
          bindAutosuggestChipButtons();
        })
        .catch(function () {
          autosuggestChipsBox.innerHTML =
            '<span class="kpi-card__sub">Não foi possível consultar o Autosuggest no momento.</span>';
        })
        .finally(function () {
          autosuggestBtn.textContent = originalBtnText;
          autosuggestBtn.disabled = false;
        });
    });
  }

  // 4. Simulador de Vitrine Comprador (Toggle Mobile 390px / Desktop + Galeria + Ver Descrição)
  const modeButtons = document.querySelectorAll("[data-storefront-mode]");
  if (storefrontViewport && modeButtons.length > 0) {
    modeButtons.forEach(function (btn) {
      btn.addEventListener("click", function () {
        const mode = btn.getAttribute("data-storefront-mode");
        modeButtons.forEach(function (b) {
          b.classList.remove("tabs-pill__item--active");
        });
        btn.classList.add("tabs-pill__item--active");

        if (mode === "mobile") {
          storefrontViewport.classList.remove("storefront-sim__viewport--desktop");
          storefrontViewport.classList.add("storefront-sim__viewport--mobile");
        } else {
          storefrontViewport.classList.remove("storefront-sim__viewport--mobile");
          storefrontViewport.classList.add("storefront-sim__viewport--desktop");
        }
        syncStorefrontPreview();
      });
    });
  }

  const mainStorefrontImg = document.getElementById("id-storefront-main-img");
  const thumbButtons = document.querySelectorAll("[data-storefront-thumb-src]");
  if (mainStorefrontImg && thumbButtons.length > 0) {
    thumbButtons.forEach(function (tBtn) {
      tBtn.addEventListener("click", function () {
        const src = tBtn.getAttribute("data-storefront-thumb-src");
        if (src) {
          mainStorefrontImg.src = src;
          thumbButtons.forEach(function (b) {
            b.classList.remove("storefront-sim__thumb-btn--active");
          });
          tBtn.classList.add("storefront-sim__thumb-btn--active");
        }
      });
    });
  }

  const descToggleBtn = document.getElementById("id-storefront-desc-toggle");
  if (descToggleBtn && storefrontDesc) {
    descToggleBtn.addEventListener("click", function () {
      const isCollapsed = storefrontDesc.classList.toggle("storefront-sim__desc-body--collapsed");
      descToggleBtn.textContent = isCollapsed
        ? "Ver descrição completa"
        : "Recolher descrição";
    });
  }

  // 5. Confirmação em botões com atributo data-confirm
  const confirmButtons = document.querySelectorAll("[data-confirm]");
  confirmButtons.forEach(function (button) {
    button.addEventListener("click", function (event) {
      const message = button.getAttribute("data-confirm");
      if (message && !window.confirm(message)) {
        event.preventDefault();
      }
    });
  });

  // 6. Feedback visual de carregamento ("Processando...") sem perder name/value do botão submit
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

  // 7. Toggle do bloco de JSON Dry-Run
  const toggleDryRunBtn = document.getElementById("id-toggle-dryrun");
  const dryRunPanel = document.getElementById("id-dryrun-panel");
  if (toggleDryRunBtn && dryRunPanel) {
    toggleDryRunBtn.addEventListener("click", function () {
      const isHidden = dryRunPanel.style.display === "none";
      dryRunPanel.style.display = isHidden ? "block" : "none";
    });
  }

  // 8. Toggle genérico para caixas inline ([data-toggle-target])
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
