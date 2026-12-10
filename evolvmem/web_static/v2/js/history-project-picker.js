/* Filter the authorised project or workspace directory; never rename raw records silently. */
(function (root) {
  const E = root.EvolvMemV2, esc = E.esc;
  function normalise(value) { return String(value || '').normalize('NFKC').toLowerCase().replace(/[\s_\-/\\]+/g, ''); }
  function subsequence(text, term) {
    let pos = 0;
    for (const char of text) { if (char === term[pos]) pos++; if (pos === term.length) return true; }
    return false;
  }
  function groupLabel() {
    if (!E.isProduction()) return '项目';
    return (E.state.histGrouping || 'project') === 'workspace' ? '文件夹' : '业务项目';
  }
  E.filterHistoryProjects = function (projects, query) {
    const terms = String(query || '').normalize('NFKC').trim().split(/\s+/).map(normalise).filter(Boolean);
    return (projects || []).filter(p => !p.deleted).map(function (p, order) {
      const title = normalise(p.title), key = normalise(p.key);
      const extra = [
        p.workspacePath || '',
        ...(p.aliases || []),
        ...(p.originFolders || []),
        ...(p.boundWorkspaces || []).map(w => (w.name || '') + ' ' + (w.workspace_path || '')),
      ].join(' ');
      const text = title + key + normalise(extra);
      if (!terms.every(term => text.includes(term) || subsequence(text, term))) return null;
      const joined = terms.join('');
      const rank = !joined ? 0 : title === joined || key === joined ? 0 : title.startsWith(joined) ? 1 : terms.every(term => text.includes(term)) ? 2 : 3;
      return { project: p, rank: rank, order: order };
    }).filter(Boolean).sort((a, b) => a.rank - b.rank || a.order - b.order).map(x => x.project);
  };
  function countLabel(p) { return E.state.histDateFrom || E.state.histDateTo ? '匹配 ' + (p.matchedBlocks ?? 0) + ' / 全部 ' + (p.blocks ?? '未知') : String(p.blocks ?? '未知'); }
  function matches() { return E.filterHistoryProjects(E.state.historyProjects, E.state.histProjectQuery); }
  function optionSub(p) {
    if ((E.state.histGrouping || 'project') === 'workspace') {
      return p.workspacePath ? '<small class="muted" style="display:block;overflow-wrap:anywhere">' + esc(p.workspacePath) + '</small>' : '';
    }
    const parts = [];
    if ((p.originFolders || []).length) parts.push('来源: ' + p.originFolders.slice(0, 3).join(' · ') + (p.originFolders.length > 3 ? ' +' + (p.originFolders.length - 3) : ''));
    if (p.memoryCount > 0) parts.push(p.memoryCount + ' 条记忆');
    return parts.length ? '<small class="muted" style="display:block;overflow-wrap:anywhere">' + esc(parts.join(' · ')) + '</small>' : '';
  }
  function optionsHTML() {
    const rows = matches(), s = E.state, lbl = groupLabel();
    if (!rows.length) return '<div class="project-picker-empty" role="status">没有找到' + lbl + '，换个关键词试试。</div>';
    return rows.map(function (p, i) {
      return '<button type="button" role="option" tabindex="-1" id="hist-proj-option-' + i + '" aria-selected="' + (p.key === s.selectedProjectKey) + '" class="project-picker-option ' + (i === s.histProjectActiveIndex ? 'keyboard-active' : '') + '" data-project-picker-key="' + esc(p.key) + '"><span>' + esc(p.title) + optionSub(p) + '</span><span class="muted">' + esc(countLabel(p)) + ' 片段</span></button>';
    }).join('');
  }
  E.renderHistoryProjectPicker = function () {
    const s = E.state, current = (s.historyProjects || []).find(p => !p.deleted && p.key === s.selectedProjectKey), label = groupLabel();
    const isCrossSearch = !!(s.histQuery || '').trim() && s.histScope === 'projects' && s.histSearchRange === 'all' && !s.histSearchProjectFilter;
    const matchedProjCnt = Array.isArray(s.histGlobalSearchProjects) ? s.histGlobalSearchProjects.length : 0;
    const toggleText = isCrossSearch
      ? (matchedProjCnt ? '命中 ' + matchedProjCnt + ' 个' + label : '全部' + label)
      : (current ? current.title + ' (' + countLabel(current) + ')' : '选择' + label);
    return '<div id="hist-project-picker" class="history-project-picker">' +
      '<button type="button" id="hist-proj-toggle" class="project-picker-toggle" title="' + esc(isCrossSearch ? ('跨全部' + label + '检索结果') : (current?.workspacePath || current?.title || '')) + '" aria-label="选择' + label + '，可输入查找" aria-haspopup="listbox" aria-controls="hist-proj-options" aria-expanded="' + !!s.histProjectOpen + '"><span>' + esc(toggleText) + '</span><span aria-hidden="true">▾</span></button>' +
      '<div id="hist-proj-popover" class="project-picker-popover" ' + (s.histProjectOpen ? '' : 'hidden') + '><div class="project-picker-search"><input type="search" id="hist-proj-search" role="combobox" aria-label="查找' + label + '" aria-autocomplete="list" aria-controls="hist-proj-options" aria-expanded="' + !!s.histProjectOpen + '" autocomplete="off" value="' + esc(s.histProjectQuery || '') + '" placeholder="输入' + label + '名、别名或路径…" /><button type="button" id="hist-proj-clear" class="btn btn-sm">清空</button></div>' +
      '<div id="hist-proj-match-count" class="project-picker-count" role="status" aria-live="polite">找到 ' + matches().length + ' 个' + label + '</div>' +
      '<div id="hist-proj-options" class="project-picker-options" role="listbox" aria-label="' + label + '匹配结果">' + optionsHTML() + '</div></div></div>';
  };
  const doc = root.document;
  if (!doc) return;
  let pickerComposing = false;
  function sync() {
    const s = E.state, open = !!s.histProjectOpen, lbl = groupLabel();
    const popover = doc.getElementById('hist-proj-popover'), toggle = doc.getElementById('hist-proj-toggle');
    const input = doc.getElementById('hist-proj-search'), options = doc.getElementById('hist-proj-options');
    if (!popover || !toggle || !input || !options) return;
    popover.hidden = !open; toggle.setAttribute('aria-expanded', String(open)); input.setAttribute('aria-expanded', String(open));
    if (!pickerComposing && input.value !== (s.histProjectQuery || '')) input.value = s.histProjectQuery || '';
    options.innerHTML = optionsHTML();
    doc.getElementById('hist-proj-match-count').textContent = '找到 ' + matches().length + ' 个' + lbl;
    options.querySelector('.keyboard-active')?.scrollIntoView({ block: 'nearest' });
  }
  function openPicker() {
    const s = E.state, rows = matches();
    s.histProjectOpen = true;
    s.histProjectActiveIndex = Math.max(0, rows.findIndex(p => p.key === s.selectedProjectKey));
    sync();
    doc.getElementById('hist-proj-search')?.focus({ preventScroll: true });
  }
  function closePicker(restoreFocus) {
    const s = E.state;
    if (!s.histProjectOpen) return;
    s.histProjectOpen = false;
    s.histProjectActiveIndex = -1;
    sync();
    if (restoreFocus) doc.getElementById('hist-proj-toggle')?.focus({ preventScroll: true });
  }
  function pick(key) {
    if (!key) return;
    E.state.histProjectOpen = false;
    E.state.histProjectActiveIndex = -1;
    if (E.applyAction('hist-pick-proj', { key: key })) E.renderAll();
  }
  doc.addEventListener('click', function (ev) {
    const t = ev.target;
    if (t.closest('#hist-proj-toggle')) { E.state.histProjectOpen ? closePicker(true) : openPicker(); return; }
    if (t.closest('#hist-proj-clear')) { E.state.histProjectQuery = ''; E.state.histProjectActiveIndex = 0; sync(); doc.getElementById('hist-proj-search')?.focus({ preventScroll: true }); return; }
    const opt = t.closest('[data-project-picker-key]');
    if (opt) { pick(opt.getAttribute('data-project-picker-key')); return; }
    if (E.state.histProjectOpen && !t.closest('#hist-project-picker')) closePicker(false);
  });
  doc.addEventListener('compositionstart', function (ev) {
    if (ev.target?.id === 'hist-proj-search') pickerComposing = true;
  });
  doc.addEventListener('compositionend', function (ev) {
    if (ev.target?.id !== 'hist-proj-search') return;
    pickerComposing = false;
    E.state.histProjectQuery = ev.target.value;
    E.state.histProjectActiveIndex = matches().length ? 0 : -1;
    sync();
  });
  doc.addEventListener('input', function (ev) {
    if (ev.target?.id !== 'hist-proj-search') return;
    if (ev.isComposing || pickerComposing) return;
    E.state.histProjectQuery = ev.target.value;
    E.state.histProjectActiveIndex = matches().length ? 0 : -1;
    sync();
  });
  doc.addEventListener('keydown', function (ev) {
    if (!E.state.histProjectOpen) return;
    const inside = ev.target.closest('#hist-project-picker');
    if (ev.key === 'Escape') { ev.preventDefault(); closePicker(true); return; }
    if (!inside) return;
    const rows = matches();
    if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') {
      ev.preventDefault();
      if (!rows.length) return;
      const cur = E.state.histProjectActiveIndex;
      E.state.histProjectActiveIndex = ev.key === 'ArrowDown' ? (cur + 1) % rows.length : (cur <= 0 ? rows.length - 1 : cur - 1);
      sync();
    } else if (ev.key === 'Enter' && ev.target.id === 'hist-proj-search' && !ev.isComposing) {
      ev.preventDefault();
      const chosen = rows[E.state.histProjectActiveIndex] || rows[0];
      if (chosen) pick(chosen.key);
    }
  });
})(typeof window !== 'undefined' ? window : globalThis);
