/* Reusable searchable select & combobox with full Chinese IME support and viewport positioning. */
(function (root) {
  "use strict";
  const E = (root.EvolvMemV2 = root.EvolvMemV2 || {});
  const esc = function (v) { return typeof E.esc === "function" ? E.esc(v) : String(v == null ? "" : v); };

  const POPOVER_ID = "ss-popover";
  const registry = Object.create(null);
  const handlers = Object.create(null);
  const state = {
    open: false,
    id: "",
    mode: "select",
    anchorEl: null,
    query: "",
    activeIndex: 0,
    composing: false,
    showAllOnOpen: false,
  };

  function normalise(value) {
    return String(value || "").normalize("NFKC").toLowerCase().replace(/[\s_\-/\\]+/g, "");
  }

  function subsequence(text, term) {
    let pos = 0;
    for (let i = 0; i < text.length; i++) {
      if (text[i] === term[pos]) pos++;
      if (pos === term.length) return true;
    }
    return false;
  }

  function filterOptions(options, query) {
    const list = Array.isArray(options) ? options : [];
    const terms = String(query || "").normalize("NFKC").trim().split(/\s+/).map(normalise).filter(Boolean);
    if (!terms.length) return list.slice();
    const joined = terms.join("");
    const scored = [];
    for (let i = 0; i < list.length; i++) {
      const opt = list[i];
      const lbl = normalise(opt.label);
      const val = normalise(opt.value);
      const extra = normalise([opt.sub || "", opt.keywords || "", opt.meta || "", opt.group || ""].join(" "));
      const hay = lbl + " " + val + " " + extra;
      if (!terms.every(function (t) { return hay.indexOf(t) >= 0 || subsequence(hay, t); })) continue;
      const rank = (lbl === joined || val === joined)
        ? 0
        : (lbl.indexOf(joined) === 0 || val.indexOf(joined) === 0)
          ? 1
          : terms.every(function (t) { return hay.indexOf(t) >= 0; })
            ? 2
            : 3;
      scored.push({ opt: opt, rank: rank, order: i });
    }
    scored.sort(function (a, b) { return a.rank - b.rank || a.order - b.order; });
    return scored.map(function (x) { return x.opt; });
  }

  function findOption(cfg, val) {
    const v = String(val == null ? "" : val);
    return (cfg && Array.isArray(cfg.options) ? cfg.options : []).find(function (o) {
      return String(o.value == null ? "" : o.value) === v;
    }) || null;
  }

  function currentSelectedValue(cfg, doc) {
    if (!cfg) return "";
    if (doc) {
      const el = doc.getElementById(cfg.id);
      if (el && typeof el.value === "string") return el.value;
    }
    return String(cfg.value == null ? "" : cfg.value);
  }

  function getFiltered(cfg) {
    if (!cfg) return [];
    const q = (state.mode === "combobox" && state.showAllOnOpen) ? "" : state.query;
    return filterOptions(cfg.options, q);
  }

  function renderListInner(cfg, doc) {
    const rows = getFiltered(cfg);
    const total = (cfg && cfg.options ? cfg.options.length : 0);
    const countEl = doc && doc.getElementById("ss-count");
    if (countEl) {
      countEl.textContent = state.query && !(state.mode === "combobox" && state.showAllOnOpen)
        ? "匹配 " + rows.length + " / 共 " + total + " 项"
        : "共 " + total + " 项（支持搜索）";
    }
    if (!rows.length) {
      const emptyMsg = (cfg && cfg.emptyText) || "没有找到匹配项，换个关键词试试。";
      return '<div class="ss-empty" role="status">' + esc(emptyMsg) + "</div>";
    }
    if (state.activeIndex >= rows.length) state.activeIndex = 0;
    if (state.activeIndex < 0) state.activeIndex = 0;
    const curVal = currentSelectedValue(cfg, doc);
    let lastGroup = null;
    let html = "";
    for (let i = 0; i < rows.length; i++) {
      const opt = rows[i];
      const grp = opt.group || "";
      if (grp && grp !== lastGroup) {
        html += '<div class="ss-group-lbl">' + esc(grp) + "</div>";
        lastGroup = grp;
      } else if (!grp && lastGroup) {
        lastGroup = "";
      }
      const valStr = String(opt.value == null ? "" : opt.value);
      const isSel = valStr === curVal;
      const isAct = i === state.activeIndex;
      html += '<button type="button" role="option" id="ss-opt-' + i + '" tabindex="-1" class="ss-opt' +
        (isSel ? " is-selected" : "") + (isAct ? " is-active" : "") +
        '" aria-selected="' + (isSel ? "true" : "false") + '" data-ss-opt-idx="' + i + '">' +
        '<span class="ss-opt-main"><span class="ss-opt-lbl">' + esc(opt.label) + "</span>" +
        (opt.sub ? '<small class="ss-opt-sub">' + esc(opt.sub) + "</small>" : "") + "</span>" +
        (opt.meta ? '<span class="ss-opt-meta">' + esc(opt.meta) + "</span>" : "") +
        "</button>";
    }
    return html;
  }

  function syncActiveDescendant(doc, hasRows) {
    if (!doc) return;
    const ctrl = state.mode === "combobox" ? doc.getElementById(state.id) : doc.getElementById("ss-search");
    if (!ctrl || typeof ctrl.setAttribute !== "function") return;
    if (state.open && hasRows && state.activeIndex >= 0) {
      ctrl.setAttribute("aria-activedescendant", "ss-opt-" + state.activeIndex);
    } else if (typeof ctrl.removeAttribute === "function") {
      ctrl.removeAttribute("aria-activedescendant");
    }
  }

  function refreshListDom(doc) {
    if (!doc || !state.open) return;
    const cfg = registry[state.id];
    const listEl = doc.getElementById("ss-list");
    if (!cfg || !listEl) return;
    const rows = getFiltered(cfg);
    listEl.innerHTML = renderListInner(cfg, doc);
    syncActiveDescendant(doc, rows.length > 0);
    const active = listEl.querySelector && listEl.querySelector(".ss-opt.is-active");
    if (active && typeof active.scrollIntoView === "function") {
      try { active.scrollIntoView({ block: "nearest" }); } catch (_) {}
    }
  }

  function positionPopover(pop, anchorEl) {
    if (!pop || !anchorEl || typeof anchorEl.getBoundingClientRect !== "function") return;
    const rect = anchorEl.getBoundingClientRect();
    const vw = root.innerWidth || 1280;
    const vh = root.innerHeight || 800;
    const popW = Math.min(Math.max(rect.width, 280), Math.min(540, vw - 24));
    const popMaxH = 360;
    let left = rect.left;
    if (left + popW > vw - 12) left = Math.max(12, vw - popW - 12);
    const spaceBelow = vh - rect.bottom - 12;
    const spaceAbove = rect.top - 12;
    pop.style.width = popW + "px";
    pop.style.left = left + "px";
    if (spaceBelow < 220 && spaceAbove > spaceBelow) {
      pop.style.top = "";
      pop.style.bottom = (vh - rect.top + 4) + "px";
      pop.style.maxHeight = Math.min(popMaxH, Math.max(160, spaceAbove - 4)) + "px";
    } else {
      pop.style.bottom = "";
      pop.style.top = (rect.bottom + 4) + "px";
      pop.style.maxHeight = Math.min(popMaxH, Math.max(160, spaceBelow - 4)) + "px";
    }
  }

  function closePopover(restoreFocus) {
    const doc = root.document;
    const prevId = state.id;
    const prevAnchor = state.anchorEl;
    const prevMode = state.mode;
    const wasOpen = state.open;
    state.open = false;
    state.id = "";
    state.anchorEl = null;
    state.composing = false;
    state.showAllOnOpen = false;
    if (prevAnchor && typeof prevAnchor.setAttribute === "function") {
      prevAnchor.setAttribute("aria-expanded", "false");
    }
    if (doc && prevMode === "combobox" && prevId) {
      const inp = doc.getElementById(prevId);
      if (inp && typeof inp.setAttribute === "function") {
        inp.setAttribute("aria-expanded", "false");
        if (typeof inp.removeAttribute === "function") inp.removeAttribute("aria-activedescendant");
      }
    }
    if (doc) {
      const pop = doc.getElementById(POPOVER_ID);
      if (pop && typeof pop.remove === "function") pop.remove();
    }
    if (wasOpen && restoreFocus && prevAnchor && prevMode === "select" && typeof prevAnchor.focus === "function") {
      try { prevAnchor.focus({ preventScroll: true }); } catch (_) {}
    }
  }

  function openPopover(id, anchorEl, opts) {
    const doc = root.document;
    const cfg = registry[id];
    if (!doc || !cfg || !anchorEl || anchorEl.disabled) return;
    const isCombo = cfg.mode === "combobox";
    if (state.open && state.id === id && !(opts && opts.keepOpen)) {
      if (isCombo && opts && opts.showAll && !state.showAllOnOpen && state.query) {
        state.showAllOnOpen = true;
        state.activeIndex = 0;
        refreshListDom(doc);
        return;
      }
      closePopover(true);
      return;
    }
    closePopover(false);
    state.open = true;
    state.id = id;
    state.mode = isCombo ? "combobox" : "select";
    state.anchorEl = anchorEl;
    state.composing = false;
    state.showAllOnOpen = !!(isCombo && opts && opts.showAll);
    state.query = isCombo ? String(currentSelectedValue(cfg, doc) || "") : "";
    const curVal = currentSelectedValue(cfg, doc);
    const rows = getFiltered(cfg);
    const curIdx = rows.findIndex(function (o) { return String(o.value == null ? "" : o.value) === curVal; });
    state.activeIndex = curIdx >= 0 ? curIdx : 0;

    if (typeof anchorEl.setAttribute === "function") anchorEl.setAttribute("aria-expanded", "true");
    if (isCombo) {
      const comboInp = doc.getElementById(id);
      if (comboInp && typeof comboInp.setAttribute === "function") comboInp.setAttribute("aria-expanded", "true");
    }

    const pop = doc.createElement("div");
    pop.id = POPOVER_ID;
    pop.className = "ss-popover";
    pop.setAttribute("role", "dialog");
    pop.setAttribute("aria-label", cfg.ariaLabel || "搜索并选择");
    const searchRow = isCombo
      ? ""
      : '<div class="ss-search-wrap">' +
          '<input type="search" id="ss-search" class="ss-search" role="combobox" aria-autocomplete="list" aria-controls="ss-list" aria-expanded="true" autocomplete="off" placeholder="' +
            esc(cfg.searchPlaceholder || "输入关键词搜索…") + '" aria-label="' + esc(cfg.searchPlaceholder || "搜索选项") + '" />' +
          '<button type="button" id="ss-clear" class="btn btn-sm ss-clear-btn">清空</button>' +
        "</div>";
    pop.innerHTML = searchRow +
      '<div id="ss-count" class="ss-count" role="status" aria-live="polite"></div>' +
      '<div id="ss-list" class="ss-list" role="listbox"></div>';
    doc.body.appendChild(pop);
    refreshListDom(doc);
    positionPopover(pop, anchorEl);

    if (!isCombo) {
      const inp = doc.getElementById("ss-search");
      if (inp && typeof inp.focus === "function") {
        try { inp.focus({ preventScroll: true }); } catch (_) {}
      }
    }
  }

  function applySelection(optIndex) {
    const doc = root.document;
    const cfg = registry[state.id];
    if (!cfg) return;
    const rows = getFiltered(cfg);
    const chosen = rows[optIndex];
    if (!chosen) return;
    const val = String(chosen.value == null ? "" : chosen.value);
    const id = cfg.id;
    const mode = cfg.mode;
    cfg.value = val;
    closePopover(false);

    if (doc) {
      const inputEl = doc.getElementById(id);
      if (inputEl) inputEl.value = val;
      if (mode === "select") {
        const trig = doc.getElementById(id + "-trigger");
        if (trig) {
          trig.setAttribute("data-ss-val", val);
          trig.setAttribute("title", chosen.label || val);
          const lbl = trig.querySelector && trig.querySelector(".ss-trigger-label");
          if (lbl) lbl.textContent = chosen.label || val;
        }
      } else if (inputEl && typeof inputEl.focus === "function") {
        try { inputEl.focus({ preventScroll: true }); } catch (_) {}
      }
      if (cfg.onChangeAction && typeof handlers[cfg.onChangeAction] === "function") {
        handlers[cfg.onChangeAction](val, chosen, id);
      } else if (inputEl && typeof root.Event === "function" && typeof inputEl.dispatchEvent === "function") {
        inputEl.dispatchEvent(new root.Event("change", { bubbles: true }));
      }
    } else if (cfg.onChangeAction && typeof handlers[cfg.onChangeAction] === "function") {
      handlers[cfg.onChangeAction](val, chosen, id);
    }
  }

  function renderDataAttrs(dataAttrs) {
    if (!dataAttrs || typeof dataAttrs !== "object") return "";
    return Object.keys(dataAttrs).map(function (k) {
      return " data-" + esc(k) + '="' + esc(dataAttrs[k]) + '"';
    }).join("");
  }

  function renderSelect(opts) {
    const o = opts || {};
    const id = String(o.id || "").trim();
    if (!id) return "";
    const options = Array.isArray(o.options) ? o.options : [];
    const val = String(o.value == null ? "" : o.value);
    const cfg = {
      id: id,
      mode: "select",
      value: val,
      options: options,
      placeholder: o.placeholder || "请选择…",
      searchPlaceholder: o.searchPlaceholder || "输入项目名、Key 或关键词搜索…",
      emptyText: o.emptyText || "没有找到匹配项，换个关键词试试。",
      ariaLabel: o.ariaLabel || "选择选项（支持搜索）",
      onChangeAction: o.onChangeAction || "",
    };
    registry[id] = cfg;
    const found = findOption(cfg, val);
    const label = found ? found.label : (val || cfg.placeholder);
    const cls = o.className ? " " + esc(o.className) : "";
    const dis = o.disabled ? " disabled" : "";
    const styleAttr = o.style ? ' style="' + esc(o.style) + '"' : "";
    return '<span class="ss-wrap' + cls + '" data-ss-wrap="' + esc(id) + '"' + styleAttr + ">" +
      '<input type="hidden" id="' + esc(id) + '" value="' + esc(val) + '"' + renderDataAttrs(o.dataAttrs) + " />" +
      '<button type="button" id="' + esc(id) + '-trigger" class="ss-trigger' + cls + '" data-ss-trigger="' + esc(id) +
        '" data-ss-val="' + esc(val) + '" aria-label="' + esc(cfg.ariaLabel) +
        '" aria-haspopup="listbox" aria-expanded="false" title="' + esc(label) + '"' + dis + ">" +
        '<span class="ss-trigger-label">' + esc(label) + "</span>" +
        '<span class="ss-trigger-caret" aria-hidden="true">▾</span>' +
      "</button></span>";
  }

  function renderCombobox(opts) {
    const o = opts || {};
    const id = String(o.id || "").trim();
    if (!id) return "";
    const options = Array.isArray(o.options) ? o.options : [];
    const val = String(o.value == null ? "" : o.value);
    const cfg = {
      id: id,
      mode: "combobox",
      value: val,
      options: options,
      placeholder: o.placeholder || "输入搜索或直接填写项目名（留空表示全局通用）",
      emptyText: o.emptyText || "没有匹配已有项目，可直接保留你输入的名称。",
      ariaLabel: o.ariaLabel || "适用项目（支持搜索）",
      onChangeAction: o.onChangeAction || "",
    };
    registry[id] = cfg;
    const cls = o.className ? " " + esc(o.className) : "";
    const dis = o.disabled ? " disabled" : "";
    const maxLen = o.maxLength ? ' maxlength="' + esc(o.maxLength) + '"' : "";
    return '<span class="ss-combo-wrap' + cls + '" data-ss-combo-wrap="' + esc(id) + '">' +
      '<input type="text" id="' + esc(id) + '" class="ss-combo-input" data-ss-combo-input="' + esc(id) +
        '" role="combobox" aria-autocomplete="list" aria-controls="ss-list" aria-expanded="false" autocomplete="off" value="' +
        esc(val) + '" placeholder="' + esc(cfg.placeholder) + '"' + maxLen + dis + " />" +
      '<button type="button" id="' + esc(id) + '-toggle" class="ss-combo-toggle" data-ss-combo-toggle="' + esc(id) +
        '" aria-label="展开或收起可选项目列表" title="查看全部可选项目"' + dis + ">▾</button>" +
    "</span>";
  }

  let eventsBound = false;
  function bindEvents(doc) {
    if (eventsBound || !doc) return;
    eventsBound = true;

    const stopEv = function (ev, alsoStop) {
      if (ev && typeof ev.preventDefault === "function") ev.preventDefault();
      if (alsoStop && ev && typeof ev.stopPropagation === "function") ev.stopPropagation();
    };

    doc.addEventListener("click", function (ev) {
      const target = ev && ev.target;
      if (!target || typeof target.closest !== "function") return;

      if (state.open) {
        const optBtn = target.closest("#" + POPOVER_ID + " [data-ss-opt-idx]");
        const rawIdx = optBtn && typeof optBtn.getAttribute === "function" ? optBtn.getAttribute("data-ss-opt-idx") : null;
        if (optBtn && rawIdx !== null && rawIdx !== "" && !Number.isNaN(Number(rawIdx))) {
          stopEv(ev, true);
          applySelection(Number(rawIdx));
          return;
        }
        const clearBtn = target.closest("#ss-clear");
        if (clearBtn && clearBtn.id === "ss-clear") {
          stopEv(ev, true);
          state.query = "";
          state.activeIndex = 0;
          const inp = doc.getElementById("ss-search");
          if (inp) { inp.value = ""; inp.focus({ preventScroll: true }); }
          refreshListDom(doc);
          return;
        }
      }
      const trig = target.closest("[data-ss-trigger]");
      const trigId = trig && typeof trig.getAttribute === "function" ? trig.getAttribute("data-ss-trigger") : null;
      if (trig && trigId && registry[trigId]) {
        stopEv(ev, true);
        openPopover(trigId, trig);
        return;
      }
      const comboTog = target.closest("[data-ss-combo-toggle]");
      const comboTogId = comboTog && typeof comboTog.getAttribute === "function" ? comboTog.getAttribute("data-ss-combo-toggle") : null;
      if (comboTog && comboTogId && registry[comboTogId]) {
        stopEv(ev, true);
        const wrap = comboTog.closest("[data-ss-combo-wrap]") || comboTog;
        openPopover(comboTogId, wrap, { showAll: true });
        const inp = doc.getElementById(comboTogId);
        if (inp && typeof inp.focus === "function") inp.focus({ preventScroll: true });
        return;
      }
      const comboInp = target.closest("[data-ss-combo-input]");
      const comboInpId = comboInp && typeof comboInp.getAttribute === "function" ? comboInp.getAttribute("data-ss-combo-input") : null;
      if (comboInp && comboInpId && registry[comboInpId]) {
        const wrap = comboInp.closest("[data-ss-combo-wrap]") || comboInp;
        if (!state.open || state.id !== comboInpId) {
          openPopover(comboInpId, wrap, { keepOpen: true, showAll: !comboInp.value });
        }
        return;
      }
      if (state.open) {
        const pop = doc.getElementById(POPOVER_ID);
        if (!pop || (typeof pop.contains === "function" && !pop.contains(target))) {
          closePopover(false);
          if (target.id === "modal-backdrop" || target.id === "drawer-backdrop" || target.id === "pm-session-overlay") {
            if (typeof ev.stopPropagation === "function") ev.stopPropagation();
          }
        }
      }
    }, true);

    doc.addEventListener("compositionstart", function (ev) {
      const t = ev.target;
      if (!t) return;
      if (t.id === "ss-search" || (t.getAttribute && t.getAttribute("data-ss-combo-input"))) {
        state.composing = true;
      }
    });

    doc.addEventListener("compositionend", function (ev) {
      const t = ev.target;
      if (!t) return;
      if (t.id === "ss-search") {
        state.composing = false;
        state.query = t.value;
        state.activeIndex = 0;
        refreshListDom(doc);
      } else if (t.getAttribute && t.getAttribute("data-ss-combo-input")) {
        const cid = t.getAttribute("data-ss-combo-input");
        state.composing = false;
        if (registry[cid]) registry[cid].value = t.value;
        const wrap = t.closest ? (t.closest("[data-ss-combo-wrap]") || t) : t;
        if (!state.open || state.id !== cid) openPopover(cid, wrap, { keepOpen: true });
        state.showAllOnOpen = false;
        state.query = t.value;
        state.activeIndex = 0;
        refreshListDom(doc);
      }
    });

    doc.addEventListener("input", function (ev) {
      const t = ev.target;
      if (!t) return;
      if (t.id === "ss-search") {
        if (ev.isComposing || state.composing) return;
        state.query = t.value;
        state.activeIndex = 0;
        refreshListDom(doc);
      } else if (t.getAttribute && t.getAttribute("data-ss-combo-input")) {
        const cid = t.getAttribute("data-ss-combo-input");
        if (registry[cid]) registry[cid].value = t.value;
        if (ev.isComposing || state.composing) return;
        const wrap = t.closest ? (t.closest("[data-ss-combo-wrap]") || t) : t;
        if (!state.open || state.id !== cid) openPopover(cid, wrap, { keepOpen: true });
        state.showAllOnOpen = false;
        state.query = t.value;
        state.activeIndex = 0;
        refreshListDom(doc);
      }
    });

    function handleOpenKey(ev, t) {
      if (ev.key !== "ArrowDown" && ev.key !== "ArrowUp") return false;
      if (!t || typeof t.getAttribute !== "function") return false;
      const trigId = t.getAttribute("data-ss-trigger");
      if (trigId && registry[trigId]) {
        stopEv(ev, false);
        openPopover(trigId, t);
        return true;
      }
      const comboId = t.getAttribute("data-ss-combo-input");
      if (comboId && registry[comboId]) {
        stopEv(ev, false);
        const wrap = t.closest ? (t.closest("[data-ss-combo-wrap]") || t) : t;
        openPopover(comboId, wrap, { keepOpen: true, showAll: !t.value });
        return true;
      }
      return false;
    }

    function handleDismissKey(ev) {
      if (ev.key === "Escape") {
        stopEv(ev, true);
        closePopover(true);
        return true;
      }
      if (ev.key === "Tab") {
        closePopover(false);
        return true;
      }
      return false;
    }

    function handleMoveKey(ev, rows) {
      if (ev.key !== "ArrowDown" && ev.key !== "ArrowUp" && ev.key !== "Home" && ev.key !== "End") return false;
      stopEv(ev, false);
      if (!rows.length) return true;
      if (ev.key === "ArrowDown") state.activeIndex = (state.activeIndex + 1) % rows.length;
      else if (ev.key === "ArrowUp") state.activeIndex = (state.activeIndex - 1 + rows.length) % rows.length;
      else if (ev.key === "Home") state.activeIndex = 0;
      else if (ev.key === "End") state.activeIndex = rows.length - 1;
      refreshListDom(doc);
      return true;
    }

    function handleConfirmKey(ev, rows) {
      if (ev.key !== "Enter") return false;
      if (state.mode === "combobox" && !rows.length) {
        closePopover(false);
        return true;
      }
      if (rows.length) {
        stopEv(ev, false);
        applySelection(state.activeIndex);
      }
      return true;
    }

    doc.addEventListener("keydown", function (ev) {
      const t = ev.target;
      if (!state.open) {
        if (!ev.isComposing && !state.composing) handleOpenKey(ev, t);
        return;
      }
      if (handleDismissKey(ev)) return;
      const activeInput = t && (t.id === "ss-search" || (t.getAttribute && t.getAttribute("data-ss-combo-input") === state.id));
      if (!activeInput) return;
      if (ev.isComposing || state.composing) return;
      const cfg = registry[state.id];
      const rows = getFiltered(cfg);
      if (handleMoveKey(ev, rows)) return;
      handleConfirmKey(ev, rows);
    }, true);

    if (typeof root.addEventListener === "function") {
      root.addEventListener("resize", function () { if (state.open) closePopover(false); });
    }
  }

  /** Collect deduplicated, ranked project options across experience library & history attribution state. */
  E.collectKnownProjects = function (opts) {
    const s = E.state || {};
    const o = opts || {};
    const byLow = Object.create(null);
    const ordered = [];

    function upsert(key, info) {
      const k = String(key || "").trim();
      if (!k) return;
      const low = k.toLowerCase();
      if (!byLow[low]) {
        byLow[low] = {
          project: k,
          displayName: info.displayName || k,
          managed: !!info.managed,
          expCount: Number(info.expCount || 0),
          blockCount: Number(info.blockCount || 0),
          aliases: Array.isArray(info.aliases) ? info.aliases.slice() : [],
          status: info.status || "active",
        };
        ordered.push(byLow[low]);
      } else {
        const rec = byLow[low];
        if (info.managed && !rec.managed) {
          rec.managed = true;
          rec.project = k;
        }
        if (info.displayName && info.displayName !== k && (rec.displayName === rec.project || info.managed)) {
          rec.displayName = info.displayName;
        }
        if (info.expCount) rec.expCount = Math.max(rec.expCount, Number(info.expCount));
        if (info.blockCount) rec.blockCount = Math.max(rec.blockCount, Number(info.blockCount));
        if (Array.isArray(info.aliases)) {
          info.aliases.forEach(function (a) {
            if (a && rec.aliases.indexOf(a) < 0) rec.aliases.push(a);
          });
        }
      }
    }

    (s.expProjectCatalog || []).forEach(function (p) {
      upsert(p.project, { displayName: p.display_name, managed: p.managed, status: p.status });
    });
    ((s.histAttributionRules && s.histAttributionRules.all_projects) || []).forEach(function (p) {
      upsert(p.project, {
        displayName: p.display_name,
        managed: p.managed,
        blockCount: p.block_count,
        aliases: p.aliases,
        status: p.lifecycle || p.status,
      });
    });
    (s.expProjects || []).forEach(function (p) {
      upsert(p.project, { displayName: p.display_name, expCount: p.count });
    });
    (s.historyProjects || []).forEach(function (p) {
      if (!p.deleted) upsert(p.key, { displayName: p.title, blockCount: p.blocks, aliases: p.aliases });
    });
    ((s.liveEvolution && s.liveEvolution.handbook_targets && s.liveEvolution.handbook_targets.projects) || []).forEach(function (p) {
      upsert(p.project, { displayName: p.project });
    });
    (s.experiences || []).forEach(function (n) {
      const sc = n && n.scope;
      const p = sc && (sc.project || sc.repo);
      if (p) upsert(p, { expCount: 1 });
    });

    const formal = ordered.filter(function (p) { return p.managed; }).sort(function (a, b) {
      return (b.expCount - a.expCount) || (b.blockCount - a.blockCount) || a.project.localeCompare(b.project);
    });
    const others = ordered.filter(function (p) { return !p.managed; }).sort(function (a, b) {
      return (b.expCount - a.expCount) || (b.blockCount - a.blockCount) || a.project.localeCompare(b.project);
    });

    const toItem = function (p, group) {
      const label = p.displayName && p.displayName !== p.project ? p.displayName + " (" + p.project + ")" : p.project;
      const metaParts = [];
      if (p.expCount > 0) metaParts.push(p.expCount + " 条经验");
      if (p.blockCount > 0) metaParts.push(p.blockCount + " 会话");
      return {
        value: p.project,
        label: label,
        meta: metaParts.join(" · "),
        keywords: [p.project, p.displayName, ...(p.aliases || [])].join(" "),
        group: group,
      };
    };

    const result = [];
    if (o.includeGlobalOption) {
      result.push({
        value: "",
        label: o.globalLabel || "（全局通用 — 不限项目）",
        meta: "跨项目生效",
        keywords: "全局通用 不限项目 留空 global",
      });
    }
    formal.forEach(function (p) { result.push(toItem(p, "★ 正式项目")); });
    others.forEach(function (p) { result.push(toItem(p, formal.length ? "其他 / 历史项目" : "已有项目")); });
    return result;
  };

  E.searchableSelect = {
    render: renderSelect,
    renderCombobox: renderCombobox,
    filter: filterOptions,
    close: function () { closePopover(false); },
    isOpen: function () { return !!state.open; },
    registerHandler: function (name, fn) {
      if (name && typeof fn === "function") handlers[name] = fn;
    },
    bindEvents: function () { bindEvents(root.document); },
    _getRegistry: function (id) { return registry[id] || null; },
    _selectForTest: function (id, value) {
      const cfg = registry[id];
      if (!cfg) return false;
      const idx = (cfg.options || []).findIndex(function (o) { return String(o.value == null ? "" : o.value) === String(value == null ? "" : value); });
      if (idx < 0) return false;
      state.open = true;
      state.id = id;
      state.mode = cfg.mode;
      state.query = "";
      state.showAllOnOpen = false;
      applySelection(idx);
      return true;
    },
  };

  if (root.document) bindEvents(root.document);
})(typeof window !== "undefined" ? window : globalThis);
