/**
 * Script do Painel Operacional Zero-Terminal (Itens 29, 30 e 31)
 * - Toggle de Tema Dark (Abyssal #1B2632) / Light (Palladian #EEE9DF) com persistência em localStorage
 * - Toggle da Sidebar responsiva no mobile
 * - Contador em tempo real de caracteres do título (limite de 60 caracteres no Mercado Livre)
 * - Consulta sob demanda ao Autosuggest público do Mercado Livre e aplicação de chips no título
 * - Simulador de Vitrine Comprador (Mobile 390px & Desktop) com preview reativo em tempo real
 * - Seleção em lote (Master checkbox + barra flutuante .bulk-bar na Fila e no Catálogo)
 * - Atalhos de teclado seguros na revisão de propostas (S, A, R, J/→, K/←, ?, Esc)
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

  // 5. Seleção Múltipla em Lote (Fila de Revisão e Catálogo — Item 31)
  const bulkMasters = document.querySelectorAll("[data-bulk-master]");
  bulkMasters.forEach(function (masterCb) {
    const scope = masterCb.getAttribute("data-bulk-master");
    const itemCbs = document.querySelectorAll('[data-bulk-item="' + scope + '"]');
    const bulkBar = document.querySelector('[data-bulk-bar="' + scope + '"]');
    const countBadge = document.querySelector('[data-bulk-count="' + scope + '"]');

    function refreshBulkState() {
      let checkedCount = 0;
      itemCbs.forEach(function (cb) {
        if (cb.checked) {
          checkedCount += 1;
        }
      });
      if (countBadge) {
        countBadge.textContent = checkedCount + " selecionado(s)";
      }
      if (bulkBar) {
        if (checkedCount > 0) {
          bulkBar.classList.add("bulk-bar--visible");
        } else {
          bulkBar.classList.remove("bulk-bar--visible");
        }
      }
      if (itemCbs.length > 0) {
        masterCb.checked = checkedCount === itemCbs.length;
        masterCb.indeterminate = checkedCount > 0 && checkedCount < itemCbs.length;
      }
    }

    masterCb.addEventListener("change", function () {
      itemCbs.forEach(function (cb) {
        cb.checked = masterCb.checked;
      });
      refreshBulkState();
    });

    itemCbs.forEach(function (cb) {
      cb.addEventListener("change", refreshBulkState);
    });

    refreshBulkState();
  });

  // 6. Modal e Atalhos de Teclado na Revisão de Propostas (Item 31)
  const shortcutsModal = document.getElementById("id-shortcuts-modal");
  const shortcutsBtn = document.getElementById("id-shortcuts-modal-btn");
  const shortcutsCloseBtn = document.getElementById("id-shortcuts-modal-close");

  function toggleShortcutsModal(forceState) {
    if (!shortcutsModal) {
      return;
    }
    const isCurrentlyOpen = shortcutsModal.style.display !== "none";
    const shouldOpen = typeof forceState === "boolean" ? forceState : !isCurrentlyOpen;
    shortcutsModal.style.display = shouldOpen ? "flex" : "none";
  }

  if (shortcutsBtn) {
    shortcutsBtn.addEventListener("click", function () {
      toggleShortcutsModal();
    });
  }
  if (shortcutsCloseBtn) {
    shortcutsCloseBtn.addEventListener("click", function () {
      toggleShortcutsModal(false);
    });
  }
  if (shortcutsModal) {
    shortcutsModal.addEventListener("click", function (event) {
      if (event.target === shortcutsModal) {
        toggleShortcutsModal(false);
      }
    });
  }

  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && shortcutsModal && shortcutsModal.style.display !== "none") {
      event.preventDefault();
      toggleShortcutsModal(false);
      return;
    }

    if (event.ctrlKey || event.metaKey || event.altKey) {
      return;
    }

    const active = document.activeElement;
    if (active) {
      const tag = (active.tagName || "").toUpperCase();
      if (
        tag === "INPUT" ||
        tag === "TEXTAREA" ||
        tag === "SELECT" ||
        active.isContentEditable
      ) {
        return;
      }
    }

    // Só dispara atalhos de revisão se estivermos na tela de proposta
    const saveDraftBtn = document.getElementById("id-btn-save-draft");
    const saveApproveBtn = document.getElementById("id-btn-save-approve");
    const rejectBtn = document.getElementById("id-btn-reject");
    const nextLink = document.getElementById("id-next-proposal-link");
    const prevLink = document.getElementById("id-prev-proposal-link");

    if (!saveDraftBtn && !saveApproveBtn && !shortcutsModal) {
      return;
    }

    if (event.key === "?") {
      event.preventDefault();
      toggleShortcutsModal();
    } else if ((event.key === "s" || event.key === "S") && saveDraftBtn) {
      event.preventDefault();
      saveDraftBtn.click();
    } else if ((event.key === "a" || event.key === "A") && saveApproveBtn) {
      event.preventDefault();
      saveApproveBtn.click();
    } else if ((event.key === "r" || event.key === "R") && rejectBtn) {
      event.preventDefault();
      rejectBtn.click();
    } else if (
      (event.key === "j" || event.key === "J" || event.key === "ArrowRight") &&
      nextLink &&
      nextLink.href
    ) {
      event.preventDefault();
      window.location.href = nextLink.href;
    } else if (
      (event.key === "k" || event.key === "K" || event.key === "ArrowLeft") &&
      prevLink &&
      prevLink.href
    ) {
      event.preventDefault();
      window.location.href = prevLink.href;
    }
  });

  // 7. Confirmação em botões com atributo data-confirm
  const confirmButtons = document.querySelectorAll("[data-confirm]");
  confirmButtons.forEach(function (button) {
    button.addEventListener("click", function (event) {
      const message = button.getAttribute("data-confirm");
      if (message && !window.confirm(message)) {
        event.preventDefault();
      }
    });
  });

  // 8. Feedback visual de carregamento ("Processando...") sem perder name/value do botão submit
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

  // 9. Toggle do bloco de JSON Dry-Run
  const toggleDryRunBtn = document.getElementById("id-toggle-dryrun");
  const dryRunPanel = document.getElementById("id-dryrun-panel");
  if (toggleDryRunBtn && dryRunPanel) {
    toggleDryRunBtn.addEventListener("click", function () {
      const isHidden = dryRunPanel.style.display === "none";
      dryRunPanel.style.display = isHidden ? "block" : "none";
    });
  }

  // 10. Toggle genérico para caixas inline ([data-toggle-target])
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

  // 11. Aplicar Preset de Estúdio em 1 clique (Item 32)
  const presetSelect = document.getElementById("id-studio-preset-select");
  const applyPresetBtn = document.getElementById("id-apply-preset-btn");
  if (presetSelect && applyPresetBtn) {
    applyPresetBtn.addEventListener("click", function () {
      const selectedOpt = presetSelect.options[presetSelect.selectedIndex];
      if (!selectedOpt || !selectedOpt.value) {
        return;
      }
      const themeEl = document.getElementById("id-card-theme");
      const modelEl = document.getElementById("id-rembg-model");
      const shadowEl = document.getElementById("id-add-contact-shadow");
      const voiceEl = document.getElementById("id-tts-voice");
      const rateEl = document.getElementById("id-tts-rate");
      const motionEl = document.getElementById("id-motion-style");
      const bgmTrackEl = document.getElementById("id-bgm-track-select");
      const bgmVolEl = document.getElementById("id-bgm-volume");

      if (themeEl && selectedOpt.dataset.cardTheme) {
        themeEl.value = selectedOpt.dataset.cardTheme;
      }
      if (modelEl && selectedOpt.dataset.rembgModel) {
        modelEl.value = selectedOpt.dataset.rembgModel;
      }
      if (shadowEl && typeof selectedOpt.dataset.shadow !== "undefined") {
        shadowEl.checked = selectedOpt.dataset.shadow === "1";
      }
      if (voiceEl && selectedOpt.dataset.voice) {
        voiceEl.value = selectedOpt.dataset.voice;
      }
      if (rateEl && selectedOpt.dataset.rate) {
        rateEl.value = selectedOpt.dataset.rate;
      }
      if (motionEl && selectedOpt.dataset.motion) {
        motionEl.value = selectedOpt.dataset.motion;
      }
      if (bgmTrackEl && typeof selectedOpt.dataset.bgmTrackId !== "undefined") {
        bgmTrackEl.value = selectedOpt.dataset.bgmTrackId;
      }
      if (bgmVolEl && selectedOpt.dataset.bgmVolume) {
        bgmVolEl.value = selectedOpt.dataset.bgmVolume;
      }
    });
  }
});
