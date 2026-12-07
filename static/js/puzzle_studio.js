(function () {
    'use strict';

    /**
     * @typedef {Object} StudioPrototype
     * @property {number} id
     * @property {string} code
     * @property {string} name
     * @property {string} fill_type
     * @property {string} fill_color
     * @property {string} pattern_svg
     * @property {string} pattern_id
     * @property {string} svg_content
     * @property {string} border_color
     * @property {number} border_width
     * @property {string} border_dasharray
     * @property {number} opacity
     * @property {string} default_text_color
     * @property {number} default_font_size
     */

    /**
     * @typedef {Object} StudioBomUsage
     * @property {string} slot_key
     * @property {string} slot_label
     * @property {string} product_name
     */

    /**
     * @typedef {Object} StudioBomSlot
     * @property {string} key
     * @property {string} label
     */

    /**
     * @typedef {Object} StudioPreset
     * @property {number} id
     * @property {string} name
     * @property {string} description
     * @property {{face: Array<Object>, sandwich: Array<Object>}} blocks_config
     * @property {Array<number>} customizer_ids
     * @property {Array<StudioBomUsage>} bom_usages
     * @property {Array<StudioBomSlot>} bom_slots
     * @property {string} usage_kind
     */

    /**
     * @typedef {Object} StudioCustomizer
     * @property {number} id
     * @property {string} code
     * @property {string} name
     * @property {Array<{key: string, label: string, default: string}>} params
     */

    /**
     * @typedef {Object} StudioBootstrap
     * @property {number|null} initial_preset_id
     * @property {Array<StudioPrototype>} prototypes
     * @property {Array<StudioPreset>} presets
     * @property {Array<StudioCustomizer>} customizers
     * @property {Array<StudioBomSlot>} bom_slots_meta
     */

    const SVG_NS = 'http://www.w3.org/2000/svg';
    const root = document.getElementById('puzzle-studio-root');
    const bootstrapEl = document.getElementById('puzzle-studio-bootstrap');
    if (!root || !bootstrapEl) return;

    /** @type {StudioBootstrap} */
    const BOOT = JSON.parse(bootstrapEl.textContent);
    const SAVE_PRESET_URL = root.dataset.savePresetUrl;
    const DELETE_PRESET_URL_TPL = root.dataset.deletePresetUrlTemplate;
    const SAVE_PROTO_URL = root.dataset.saveProtoUrl;
    const CSRF_TOKEN = root.querySelector('input[name="csrfmiddlewaretoken"]')?.value || '';

    let localPatternSeq = 0;

    const THUMB_PARAMS = {
        W: 80,
        H: 210,
        thickness: 4,
        p1: 20, p2: 10, p3: 10, p4: 10, p5: 10,
        customFlags: {p1: false, p2: false, p3: false, p4: false, p5: false},
    };

    const state = {
        /** @type {Array<StudioPrototype>} */
        prototypes: BOOT.prototypes || [],
        /** @type {Array<StudioPreset>} */
        presets: BOOT.presets || [],
        /** @type {Array<StudioCustomizer>} */
        customizers: BOOT.customizers || [],
        /** @type {Array<StudioBomSlot>} */
        bomSlotsMeta: BOOT.bom_slots_meta || [],

        currentPresetId: null, // null = новый пустой пресет
        name: '',
        description: '',
        blocks: {face: [], sandwich: []},
        customizerIds: [],

        overlayPresetIds: new Set(),
        overlaySearch: '',
        protoSearch: '',
        activeView: 'face',
        activeSideTab: 'props', // 'props' | 'layers' | 'json'
        selectedIndex: null,
        tool: 'select', // 'select' | 'draw'
        activeProtoCode: (BOOT.prototypes && BOOT.prototypes[0]) ? BOOT.prototypes[0].code : '',
        gridSnap: 2,
        dirty: false,
        history: [],

        // Фильтры модального окна "Открыть пресет"
        openFilterKind: 'all', // 'all' | 'bom' | 'customizer' | 'unlinked'
        openFilterBomSlot: 'all',
        openSearch: '',

        // Режим модального окна "Сохранить"
        saveModalMode: 'save', // 'save' | 'save-as' | 'edit-meta'
        saveDraftCustomizerIds: [],
        saveCmzSearch: '',

        lastFormulaInput: null,
        testParams: {
            W: 80,
            H: 210,
            thickness: 4,
            p1: 20, p2: 10, p3: 10, p4: 10, p5: 10,
            customFlags: {p1: false, p2: false, p3: false, p4: false, p5: false},
        },
        drag: null,
    };

    // ---------- DOM & Bootstrap Modal Helpers ----------
    const byId = (id) => document.getElementById(id);
    const svgMap = {
        face: byId('ps-svg-face'),
        sandwich: byId('ps-svg-sandwich'),
    };

    function getBootstrapModal(modalEl) {
        if (!modalEl) return null;
        const bs = window['bootstrap'];
        if (!bs || !bs.Modal) return null;
        return bs.Modal.getOrCreateInstance(modalEl);
    }

    function showModalById(id) {
        const inst = getBootstrapModal(byId(id));
        if (inst) {
            inst.show();
            return true;
        }
        setStatus('שגיאה: Bootstrap Modal לא נטען בדף.', true);
        return false;
    }

    function hideModalById(id) {
        const inst = getBootstrapModal(byId(id));
        if (inst) inst.hide();
    }

    // ---------- SVG Pattern Helpers ----------
    function getGlobalDefs() {
        let defs = document.querySelector('svg[aria-hidden="true"] defs');
        if (!defs) {
            const holder = svgEl('svg', {
                width: 0,
                height: 0,
                style: 'position: absolute; pointer-events: none',
                'aria-hidden': 'true',
            });
            defs = svgEl('defs');
            holder.appendChild(defs);
            document.body.prepend(holder);
        }
        return defs;
    }

    function normalizePatternSvg(rawSvg, targetId) {
        const raw = String(rawSvg || '').trim();
        if (!raw) return '';
        if (raw.startsWith('<pattern')) {
            if (/\bid\s*=\s*["'][^"']*["']/.test(raw)) {
                return raw.replace(/\bid\s*=\s*["'][^"']*["']/, `id="${targetId}"`);
            }
            return raw.replace('<pattern', `<pattern id="${targetId}"`);
        }
        return `<pattern id="${targetId}" width="20" height="20" patternUnits="userSpaceOnUse">${raw}</pattern>`;
    }

    function parseSvgPatternNode(patternMarkup) {
        if (!patternMarkup) return null;
        try {
            const parser = new DOMParser();
            const doc = parser.parseFromString(
                `<svg xmlns="${SVG_NS}">${patternMarkup}</svg>`,
                'image/svg+xml'
            );
            if (doc.getElementsByTagName('parsererror').length > 0) return null;
            const pat = doc.documentElement.firstElementChild;
            return pat ? document.importNode(pat, true) : null;
        } catch {
            return null;
        }
    }

    function upsertGlobalPatternDef(patternId, svgContent) {
        if (!patternId) return;
        const defs = getGlobalDefs();
        const existing = defs.querySelector(`#${CSS.escape(patternId)}`);
        if (existing) existing.remove();

        if (!svgContent) return;
        const node = parseSvgPatternNode(svgContent);
        if (node) defs.appendChild(node);
    }

    // ---------- Helpers ----------
    /** @returns {StudioPrototype|null} */
    function getProto(code) {
        return state.prototypes.find((p) => p.code === code) || null;
    }

    /** @returns {StudioPreset|null} */
    function getCurrentPresetObj() {
        return state.currentPresetId !== null
            ? (state.presets.find((p) => p.id === state.currentPresetId) || null)
            : null;
    }

    function getCustomizerName(cid) {
        const c = state.customizers.find((x) => x.id === cid);
        return c ? c.name : '';
    }

    function deepClone(obj) {
        return JSON.parse(JSON.stringify(obj));
    }

    function escapeHtml(s) {
        return String(s).replace(/[&<>"']/g, (c) => ({
            '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
        }[c]));
    }

    function isFormula(val) {
        if (typeof val !== 'string') return false;
        const s = val.trim();
        return s !== '' && isNaN(Number(s));
    }

    function evalFormula(expr, params) {
        if (expr === null || expr === undefined || expr === '') return 0;
        if (typeof expr === 'number') return Number.isFinite(expr) ? expr : 0;
        const s = String(expr).trim();
        if (!s) return 0;
        if (!isNaN(Number(s))) return Number(s);

        const replaced = s.replace(/\b(thickness|H|W|p[1-5])\b/g, (match) => {
            const v = params[match];
            return Number.isFinite(Number(v)) ? String(Number(v)) : '0';
        });
        if (!/^[0-9.\s+\-*/()]+$/.test(replaced)) return 0;
        try {
            const res = Function('"use strict"; return (' + replaced + ')')();
            return Number.isFinite(res) ? res : 0;
        } catch {
            return 0;
        }
    }

    function renderBlockText(rawText, params) {
        if (!rawText) return '';
        return String(rawText).replace(/\{([^}]+)}/g, (full, expr) => {
            const val = evalFormula(expr.trim(), params);
            return Number.isInteger(val) ? String(val) : String(Math.round(val * 100) / 100);
        });
    }

    function resolveBlockVisual(block, paramsOverride = null) {
        const proto = getProto(block.component);
        const p = paramsOverride || state.testParams;
        const x = evalFormula(block.x ?? 0, p);
        const y = evalFormula(block.y ?? 0, p);
        const w = Math.max(0.5, evalFormula(block.w ?? 0, p));
        const h = Math.max(0.5, evalFormula(block.h ?? 0, p));
        const textX = (block.text_x !== undefined && block.text_x !== null && block.text_x !== '')
            ? evalFormula(block.text_x, p)
            : Math.round((x + w / 2) * 100) / 100;
        const textY = (block.text_y !== undefined && block.text_y !== null && block.text_y !== '')
            ? evalFormula(block.text_y, p)
            : Math.round((y + h / 2) * 100) / 100;

        const rawText = block.text || '';
        const text = renderBlockText(rawText, p);

        let textParamKey = block.text_param || '';
        if (!textParamKey && rawText) {
            for (const k of ['p1', 'p2', 'p3', 'p4', 'p5']) {
                if (rawText.includes('{' + k)) {
                    textParamKey = k;
                    break;
                }
            }
        }
        const flags = p.customFlags || {};
        const isCustom = textParamKey ? Boolean(flags[textParamKey]) : false;
        const defaultTextColor = (proto && proto.default_text_color) || '#000000';
        const textColor = isCustom ? '#dc3545' : (block.text_color || defaultTextColor);

        return {
            x, y, w, h, textX, textY, text, textColor,
            fillType: (proto && proto.fill_type) || 'SOLID',
            fillColor: block.fill_color || (proto && proto.fill_color) || '#cccccc',
            patternId: (proto && proto.pattern_id) || '',
            borderColor: block.border_color || (proto && proto.border_color) || '#000000',
            borderWidth: block.border_width !== undefined && block.border_width !== ''
                ? Number(block.border_width)
                : ((proto && proto.border_width !== undefined) ? proto.border_width : 1),
            borderDasharray: (proto && proto.border_dasharray) || '',
            opacity: block.opacity !== undefined && block.opacity !== ''
                ? Number(block.opacity)
                : ((proto && proto.opacity !== undefined) ? proto.opacity : 1),
            fontSize: block.font_size || (proto && proto.default_font_size) || 11,
            order: Number(block.order ?? 10),
        };
    }

    function snap(val) {
        const g = state.gridSnap;
        if (!g || g <= 0) return Math.round(val * 10) / 10;
        return Math.round(val / g) * g;
    }

    function svgEl(tag, attrs = {}) {
        const el = document.createElementNS(SVG_NS, tag);
        for (const [k, v] of Object.entries(attrs)) {
            if (v !== undefined && v !== null && v !== '') {
                el.setAttribute(k, String(v));
            }
        }
        return el;
    }

    function clientToSvg(svg, clientX, clientY) {
        const pt = svg.createSVGPoint();
        pt.x = clientX;
        pt.y = clientY;
        const ctm = svg.getScreenCTM();
        if (!ctm) return {x: 0, y: 0};
        const res = pt.matrixTransform(ctm.inverse());
        return {x: res.x, y: res.y};
    }

    function setStatus(msg, isError = false) {
        const el = byId('ps-status-msg');
        el.textContent = msg;
        el.className = 'small ' + (isError ? 'text-danger fw-semibold' : 'text-success fw-semibold');
        if (msg) {
            clearTimeout(setStatus._timer);
            setStatus._timer = setTimeout(() => {
                el.textContent = '';
                el.className = 'small text-muted';
            }, 3500);
        }
    }

    function setDirty(flag) {
        state.dirty = flag;
        byId('ps-dirty-dot').classList.toggle('d-none', !flag);
    }

    function pushHistory() {
        state.history.push(deepClone(state.blocks));
        if (state.history.length > 40) state.history.shift();
        byId('ps-btn-undo').disabled = state.history.length === 0;
    }

    function undo() {
        if (!state.history.length) return;
        state.blocks = state.history.pop();
        state.selectedIndex = null;
        byId('ps-btn-undo').disabled = state.history.length === 0;
        setDirty(true);
        renderAll();
    }

    function confirmDiscardIfDirty() {
        if (!state.dirty) return true;
        return window.confirm('יש שינויים שלא נשמרו בפריסט הנוכחי. להמשיך בלי לשמור?');
    }

    // ---------- Preset Loading ----------
    function loadPresetById(id) {
        const preset = state.presets.find((p) => p.id === id);
        if (!preset) {
            startNewPreset();
            return;
        }
        state.currentPresetId = preset.id;
        state.name = preset.name;
        state.description = preset.description || '';
        state.blocks = deepClone(preset.blocks_config || {face: [], sandwich: []});
        if (!Array.isArray(state.blocks.face)) state.blocks.face = [];
        if (!Array.isArray(state.blocks.sandwich)) state.blocks.sandwich = [];
        state.customizerIds = [...(preset.customizer_ids || [])];
        state.selectedIndex = null;
        state.history = [];
        byId('ps-btn-undo').disabled = true;
        setDirty(false);

        syncTestParamsFromLinkedCustomizer();
        renderAll();
    }

    function startNewPreset() {
        state.currentPresetId = null;
        state.name = '';
        state.description = '';
        state.blocks = {face: [], sandwich: []};
        state.customizerIds = [];
        state.selectedIndex = null;
        state.history = [];
        byId('ps-btn-undo').disabled = true;
        setDirty(false);
        renderAll();
    }

    function syncTestParamsFromLinkedCustomizer() {
        const linked = state.customizers.find((c) => state.customizerIds.includes(c.id));
        if (linked && linked.params) {
            for (const prm of linked.params) {
                const num = parseFloat(prm.default);
                if (Number.isFinite(num)) {
                    state.testParams[prm.key] = num;
                }
            }
        }
    }

    // ---------- Rendering Document Header & Overlays ----------
    function renderDocumentHeader() {
        const preset = getCurrentPresetObj();
        const titleEl = byId('ps-doc-title');
        const badgesEl = byId('ps-doc-badges');

        titleEl.textContent = state.name ? state.name : 'פריסט חדש (ללא שם)';
        byId('ps-btn-delete-preset').disabled = state.currentPresetId === null;
        byId('ps-dirty-dot').classList.toggle('d-none', !state.dirty);

        badgesEl.innerHTML = '';
        if (preset && preset.bom_slots && preset.bom_slots.length) {
            const slotLabels = preset.bom_slots.map((s) => s.label).join(', ');
            const b = document.createElement('span');
            b.className = 'badge text-bg-info bg-opacity-25 text-dark border';
            b.textContent = `BOM: ${slotLabels}`;
            badgesEl.appendChild(b);
        }
        if (state.customizerIds.length) {
            const b = document.createElement('span');
            b.className = 'badge text-bg-primary bg-opacity-10 text-primary border';
            b.textContent = `קסטומייזרים: ${state.customizerIds.length}`;
            badgesEl.appendChild(b);
        }
    }

    function renderOverlayMenu() {
        const menu = byId('ps-overlay-menu');
        const q = state.overlaySearch.trim().toLowerCase();
        menu.innerHTML = '';

        let visibleCount = 0;
        for (const p of state.presets) {
            if (p.id === state.currentPresetId) continue;
            if (q && !p.name.toLowerCase().includes(q)) continue;
            visibleCount++;

            const label = document.createElement('label');
            label.className = 'dropdown-item d-flex align-items-center gap-2 rounded small py-1';
            label.style.cursor = 'pointer';
            const cb = document.createElement('input');
            cb.type = 'checkbox';
            cb.className = 'form-check-input m-0';
            cb.checked = state.overlayPresetIds.has(p.id);
            cb.addEventListener('change', () => {
                if (cb.checked) state.overlayPresetIds.add(p.id);
                else state.overlayPresetIds.delete(p.id);
                byId('ps-overlay-count').textContent = String(state.overlayPresetIds.size);
                renderCanvases();
            });
            const span = document.createElement('span');
            span.className = 'text-truncate';
            span.textContent = p.name;
            label.append(cb, span);
            menu.appendChild(label);
        }

        if (!visibleCount) {
            menu.innerHTML = '<div class="text-muted small text-center py-2">לא נמצאו פריסטים</div>';
        }
        byId('ps-overlay-count').textContent = String(state.overlayPresetIds.size);
    }

    // ---------- Prototypes, Layers (Face + Sandwich) & JSON Tabs ----------
    function createSwatchSvg(proto, width = 34, height = 22) {
        const svg = svgEl('svg', {
            viewBox: `0 0 ${width} ${height}`,
            width,
            height,
            class: 'flex-shrink-0 rounded border',
        });
        if (proto.fill_type === 'PATTERN' && proto.pattern_id) {
            svg.appendChild(svgEl('rect', {x: 0, y: 0, width, height, fill: proto.fill_color, opacity: proto.opacity}));
            svg.appendChild(svgEl('rect', {
                x: 0, y: 0, width, height,
                fill: `url(#${proto.pattern_id})`,
                stroke: proto.border_color,
                'stroke-width': proto.border_width,
            }));
        } else {
            svg.appendChild(svgEl('rect', {
                x: 0, y: 0, width, height,
                fill: proto.fill_color,
                stroke: proto.border_color,
                'stroke-width': proto.border_width,
                opacity: proto.opacity,
            }));
        }
        return svg;
    }

    function renderPrototypesList() {
        const list = byId('ps-proto-list');
        const sel = byId('ps-f-component');
        const countEl = byId('ps-proto-count');
        list.innerHTML = '';
        sel.innerHTML = '';

        // В select инспектора всегда загружаем все прототипы
        for (const p of state.prototypes) {
            const opt = document.createElement('option');
            opt.value = p.code;
            opt.textContent = `${p.name} [${p.code}]`;
            sel.appendChild(opt);
        }

        const q = state.protoSearch.trim().toLowerCase();
        const filtered = q
            ? state.prototypes.filter((p) =>
                p.name.toLowerCase().includes(q) || p.code.toLowerCase().includes(q)
            )
            : state.prototypes;

        if (countEl) {
            countEl.textContent = q
                ? `${filtered.length}/${state.prototypes.length}`
                : String(state.prototypes.length);
        }

        if (!filtered.length) {
            list.innerHTML = '<div class="text-muted small text-center py-3">לא נמצאו חומרים תואמים</div>';
        } else {
            for (const p of filtered) {
                const isDrawingThis = state.tool === 'draw' && p.code === state.activeProtoCode;
                const item = document.createElement('div');
                item.className = 'ps-proto-item' + (isDrawingThis ? ' active' : '');
                item.appendChild(createSwatchSvg(p));

                const info = document.createElement('div');
                info.className = 'flex-grow-1 overflow-hidden';
                info.innerHTML = `<div class="small fw-semibold text-truncate">${escapeHtml(p.name)}</div>
                                  <div class="text-muted font-monospace text-truncate" style="font-size:0.7rem;" dir="ltr">${escapeHtml(p.code)}</div>`;

                const editBtn = document.createElement('button');
                editBtn.type = 'button';
                editBtn.className = 'btn btn-sm btn-link text-secondary p-0 px-1';
                editBtn.title = 'ערוך חומר';
                editBtn.innerHTML = '<i class="bi bi-pencil-square"></i>';
                editBtn.addEventListener('click', (e) => {
                    e.stopPropagation();
                    openProtoModal(p);
                });

                item.append(info, editBtn);
                item.addEventListener('click', () => {
                    if (state.tool === 'draw' && state.activeProtoCode === p.code) {
                        setTool('select');
                        return;
                    }
                    state.activeProtoCode = p.code;
                    setTool('draw');
                });
                list.appendChild(item);
            }
        }

        const activeBlocks = state.blocks[state.activeView] || [];
        if (state.selectedIndex !== null && activeBlocks[state.selectedIndex]) {
            sel.value = activeBlocks[state.selectedIndex].component || '';
        }
    }

    function renderLayerSection(view, listEl, countEl, hdrEl) {
        const blocks = state.blocks[view] || [];
        countEl.textContent = String(blocks.length);
        hdrEl.classList.toggle('active-group', state.activeView === view);
        listEl.innerHTML = '';

        const indexed = blocks.map((b, idx) => ({b, idx}))
            .sort((a, b) => Number(b.b.order ?? 10) - Number(a.b.order ?? 10));

        if (!indexed.length) {
            listEl.innerHTML = '<div class="text-muted small text-center py-1" style="font-size:0.75rem;">ריק</div>';
            return;
        }

        for (const {b, idx} of indexed) {
            const proto = getProto(b.component);
            const isSelected = state.activeView === view && state.selectedIndex === idx;
            const row = document.createElement('div');
            row.className = 'ps-layer-item' + (isSelected ? ' active' : '');

            const left = document.createElement('div');
            left.className = 'd-flex align-items-center gap-2 overflow-hidden';
            if (proto) left.appendChild(createSwatchSvg(proto, 20, 14));
            const title = document.createElement('span');
            title.className = 'text-truncate';
            title.textContent = b.text
                ? `${proto ? proto.name : b.component} (${b.text})`
                : (proto ? proto.name : b.component);
            left.appendChild(title);

            const right = document.createElement('span');
            right.className = 'text-muted font-monospace flex-shrink-0';
            right.style.fontSize = '0.72rem';
            right.textContent = `z:${b.order ?? 10}`;

            row.append(left, right);
            row.addEventListener('click', () => {
                state.activeView = view;
                state.selectedIndex = idx;
                setTool('select');
                renderAll();
            });
            listEl.appendChild(row);
        }
    }

    function renderLayersList() {
        const faceCount = (state.blocks.face || []).length;
        const sandCount = (state.blocks.sandwich || []).length;
        byId('ps-layers-total-count').textContent = String(faceCount + sandCount);

        renderLayerSection('face', byId('ps-layers-face-list'), byId('ps-layers-face-count'), byId('ps-layers-face-hdr'));
        renderLayerSection('sandwich', byId('ps-layers-sandwich-list'), byId('ps-layers-sandwich-count'), byId('ps-layers-sandwich-hdr'));
    }

    function setSideTab(tabName) {
        state.activeSideTab = tabName;
        const tabs = [
            ['props', 'ps-tab-btn-props', 'ps-tab-pane-props'],
            ['layers', 'ps-tab-btn-layers', 'ps-tab-pane-layers'],
            ['json', 'ps-tab-btn-json', 'ps-tab-pane-json'],
        ];
        for (const [key, btnId, paneId] of tabs) {
            const active = key === tabName;
            const btn = byId(btnId);
            const pane = byId(paneId);
            if (btn) {
                btn.classList.toggle('active', active);
                btn.setAttribute('aria-selected', String(active));
            }
            if (pane) pane.classList.toggle('d-none', !active);
        }

        const copyBtn = byId('ps-btn-copy-json');
        if (copyBtn) copyBtn.classList.toggle('d-none', tabName !== 'json');

        const blocks = state.blocks[state.activeView] || [];
        const hasSel = state.selectedIndex !== null && Boolean(blocks[state.selectedIndex]);
        const actionsEl = byId('ps-block-actions');
        if (actionsEl) actionsEl.classList.toggle('d-none', !(tabName === 'props' && hasSel));
    }

    // ---------- Parameters Table ----------
    function renderTestParamsTable() {
        const linked = state.customizers.find((c) => state.customizerIds.includes(c.id));
        const metaMap = {};
        if (linked && linked.params) {
            for (const prm of linked.params) metaMap[prm.key] = prm.label;
        }

        const inpH = byId('ps-test-H');
        const inpW = byId('ps-test-W');
        if (inpH && document.activeElement !== inpH) inpH.value = String(state.testParams.H);
        if (inpW && document.activeElement !== inpW) inpW.value = String(state.testParams.W);

        for (const key of ['p1', 'p2', 'p3', 'p4', 'p5']) {
            const th = byId(`ps-th-${key}`);
            if (th) {
                const label = metaMap[key] || '';
                th.title = label ? `${key}: ${label}` : key;
                th.innerHTML = label
                    ? `${key}<div class="text-muted fw-normal text-truncate" style="font-size:0.65rem;" dir="rtl">${escapeHtml(label)}</div>`
                    : key;
            }
            const inp = byId(`ps-test-${key}`);
            if (inp && document.activeElement !== inp) {
                inp.value = String(state.testParams[key]);
            }
        }
    }

    // ---------- SVG Canvas Rendering ----------
    function appendSvgBlock(parent, block, opts = {}) {
        const v = resolveBlockVisual(block, opts.paramsOverride || null);
        const g = svgEl('g', {
            class: opts.interactive ? 'ps-svg-block' : '',
            'data-block-idx': opts.interactive ? opts.idx : null,
            opacity: opts.overlayOpacity || null,
            'pointer-events': opts.interactive ? null : 'none',
        });

        let fillRef = v.fillColor;
        if (v.fillType === 'PATTERN' && v.patternId) {
            const srcPat = getGlobalDefs().querySelector(`#${CSS.escape(v.patternId)}`);
            if (srcPat) {
                const localPat = /** @type {SVGPatternElement} */ (srcPat.cloneNode(true));
                const localId = `${v.patternId}_u${++localPatternSeq}`;
                localPat.setAttribute('id', localId);
                if (localPat.getAttribute('patternUnits') === 'userSpaceOnUse') {
                    localPat.setAttribute('patternTransform', `translate(${v.x}, ${v.y})`);
                }
                const localDefs = svgEl('defs');
                localDefs.appendChild(localPat);
                g.appendChild(localDefs);
                fillRef = `url(#${localId})`;
            }
        }

        if (v.fillType === 'PATTERN' && fillRef !== v.fillColor) {
            g.appendChild(svgEl('rect', {
                x: v.x, y: v.y, width: v.w, height: v.h,
                fill: v.fillColor, opacity: v.opacity,
            }));
            g.appendChild(svgEl('rect', {
                x: v.x, y: v.y, width: v.w, height: v.h,
                fill: fillRef,
                stroke: v.borderColor,
                'stroke-width': v.borderWidth,
                'stroke-dasharray': v.borderDasharray || null,
                opacity: v.opacity,
            }));
        } else {
            g.appendChild(svgEl('rect', {
                x: v.x, y: v.y, width: v.w, height: v.h,
                fill: v.fillColor,
                stroke: v.borderColor,
                'stroke-width': v.borderWidth,
                'stroke-dasharray': v.borderDasharray || null,
                opacity: v.opacity,
            }));
        }

        if (v.text) {
            const t = svgEl('text', {
                x: v.textX,
                y: v.textY,
                'font-size': v.fontSize,
                fill: v.textColor,
                'text-anchor': 'middle',
                'font-weight': 'bold',
                'pointer-events': 'none',
            });
            t.textContent = v.text;
            g.appendChild(t);
        }

        parent.appendChild(g);
        return v;
    }

    function renderGuides(svg, view) {
        const g = svgEl('g', {'pointer-events': 'none'});
        if (view === 'face') {
            for (let x = 10; x < 100; x += 10) {
                g.appendChild(svgEl('line', {x1: x, y1: 0, x2: x, y2: 200, stroke: '#eef2f1', 'stroke-width': 0.4}));
            }
            for (let y = 10; y < 200; y += 10) {
                g.appendChild(svgEl('line', {x1: 0, y1: y, x2: 100, y2: y, stroke: '#eef2f1', 'stroke-width': 0.4}));
            }
            g.appendChild(svgEl('rect', {
                x: 0, y: 0, width: 80, height: 200,
                fill: 'none', stroke: '#94a3b8', 'stroke-width': 0.6, 'stroke-dasharray': '3,2',
            }));
        } else {
            for (let x = 20; x < 450; x += 20) {
                g.appendChild(svgEl('line', {x1: x, y1: 0, x2: x, y2: 80, stroke: '#eef2f1', 'stroke-width': 0.5}));
            }
            for (let y = 10; y < 80; y += 10) {
                g.appendChild(svgEl('line', {x1: 0, y1: y, x2: 450, y2: y, stroke: '#eef2f1', 'stroke-width': 0.5}));
            }
            g.appendChild(svgEl('rect', {
                x: 68, y: 10, width: 330, height: 60,
                fill: 'none', stroke: '#94a3b8', 'stroke-width': 0.7, 'stroke-dasharray': '4,3',
            }));
        }
        svg.appendChild(g);
    }

    function renderSelectionOverlay(svg, view, block) {
        const v = resolveBlockVisual(block);
        const g = svgEl('g', {});
        const handleR = view === 'face' ? 2.1 : 3.2;

        g.appendChild(svgEl('rect', {
            x: v.x, y: v.y, width: v.w, height: v.h,
            fill: 'none', stroke: '#157485', 'stroke-width': view === 'face' ? 0.9 : 1.4,
            'stroke-dasharray': '3,2', 'pointer-events': 'none',
        }));

        const handles = [
            ['nw', v.x, v.y, 'nwse-resize'],
            ['n', v.x + v.w / 2, v.y, 'ns-resize'],
            ['ne', v.x + v.w, v.y, 'nesw-resize'],
            ['e', v.x + v.w, v.y + v.h / 2, 'ew-resize'],
            ['se', v.x + v.w, v.y + v.h, 'nwse-resize'],
            ['s', v.x + v.w / 2, v.y + v.h, 'ns-resize'],
            ['sw', v.x, v.y + v.h, 'nesw-resize'],
            ['w', v.x, v.y + v.h / 2, 'ew-resize'],
        ];
        for (const [pos, hx, hy, cursor] of handles) {
            const hRect = svgEl('rect', {
                x: hx - handleR,
                y: hy - handleR,
                width: handleR * 2,
                height: handleR * 2,
                class: 'ps-handle',
                'data-handle': pos,
            });
            hRect.style.cursor = cursor;
            g.appendChild(hRect);
        }

        if (block.text) {
            const tr = view === 'face' ? 2.6 : 4;
            g.appendChild(svgEl('circle', {
                cx: v.textX,
                cy: v.textY,
                r: tr,
                class: 'ps-text-handle',
                'data-text-handle': '1',
                title: 'גרור להזזת מיקום הטקסט',
            }));
        }

        svg.appendChild(g);
    }

    function renderCanvases() {
        for (const view of ['face', 'sandwich']) {
            const svg = svgMap[view];
            svg.innerHTML = '';
            svg.classList.toggle('active-view', state.activeView === view);
            svg.classList.toggle('mode-draw', state.tool === 'draw');

            renderGuides(svg, view);

            // 1. Фоновая подложка
            const overlayBlocks = [];
            for (const oid of state.overlayPresetIds) {
                const op = state.presets.find((p) => p.id === oid);
                if (!op || !op.blocks_config) continue;
                for (const ob of (op.blocks_config[view] || [])) {
                    overlayBlocks.push(ob);
                }
            }
            overlayBlocks.sort((a, b) => Number(a.order ?? 10) - Number(b.order ?? 10));
            for (const ob of overlayBlocks) {
                appendSvgBlock(svg, ob, {interactive: false, overlayOpacity: 0.32});
            }

            // 2. Блоки активного пресета
            const blocks = state.blocks[view] || [];
            const sorted = blocks.map((b, idx) => ({b, idx}))
                .sort((a, b) => Number(a.b.order ?? 10) - Number(b.b.order ?? 10));

            for (const {b, idx} of sorted) {
                appendSvgBlock(svg, b, {interactive: true, idx});
            }

            // 3. Рамка выделения
            if (state.activeView === view && state.selectedIndex !== null && blocks[state.selectedIndex]) {
                renderSelectionOverlay(svg, view, blocks[state.selectedIndex]);
            }

            // 4. Черновик прямоугольника при рисовании
            if (state.drag && state.drag.type === 'draw' && state.drag.view === view) {
                const {x, y, w, h} = state.drag.previewRect;
                svg.appendChild(svgEl('rect', {
                    x, y, width: w, height: h,
                    fill: 'rgba(21, 116, 133, 0.2)',
                    stroke: '#157485',
                    'stroke-width': 1,
                    'stroke-dasharray': '3,2',
                    'pointer-events': 'none',
                }));
            }
        }

        byId('ps-json-preview').textContent = JSON.stringify(state.blocks, null, 2);
    }

    // ---------- Inspector ----------
    function renderInspector() {
        const blocks = state.blocks[state.activeView] || [];
        const b = state.selectedIndex !== null ? blocks[state.selectedIndex] : null;
        const hasSel = Boolean(b);

        byId('ps-inspector-empty').classList.toggle('d-none', hasSel);
        byId('ps-inspector-form').classList.toggle('d-none', !hasSel);
        byId('ps-block-actions').classList.toggle('d-none', !(hasSel && state.activeSideTab === 'props'));

        const dupMenuBtn = byId('ps-menu-dup-block');
        const delMenuBtn = byId('ps-menu-del-block');
        if (dupMenuBtn) dupMenuBtn.disabled = !hasSel;
        if (delMenuBtn) delMenuBtn.disabled = !hasSel;

        if (!b) return;

        byId('ps-f-component').value = b.component || '';
        byId('ps-f-x').value = b.x ?? 0;
        byId('ps-f-y').value = b.y ?? 0;
        byId('ps-f-w').value = b.w ?? 0;
        byId('ps-f-h').value = b.h ?? 0;
        byId('ps-f-order').value = b.order ?? 10;
        byId('ps-f-font-size').value = b.font_size ?? '';
        byId('ps-f-text').value = b.text || '';
        byId('ps-f-text-x').value = b.text_x ?? '';
        byId('ps-f-text-y').value = b.text_y ?? '';
        byId('ps-f-fill-color').value = b.fill_color || '';
        byId('ps-f-text-color').value = b.text_color || '';
        byId('ps-f-border-color').value = b.border_color || '';
        byId('ps-f-border-width').value = b.border_width ?? '';
        byId('ps-f-opacity').value = b.opacity ?? '';

        for (const field of ['x', 'y', 'w', 'h']) {
            const badge = document.querySelector(`[data-fx-for="${field}"]`);
            if (badge) badge.classList.toggle('d-none', !isFormula(b[field]));
        }
    }

    function setTool(tool) {
        state.tool = tool;
        const badge = byId('ps-draw-mode-badge');
        const label = byId('ps-draw-mode-label');
        if (badge && label) {
            const isDraw = tool === 'draw';
            badge.classList.toggle('d-none', !isDraw);
            if (isDraw) {
                const proto = getProto(state.activeProtoCode);
                label.textContent = `ציור: ${proto ? proto.name : state.activeProtoCode}`;
            }
        }
        renderPrototypesList();
        renderCanvases();
    }

    function renderGridSnapMenu() {
        const snapLabel = byId('ps-settings-snap-label');
        if (snapLabel) {
            snapLabel.textContent = state.gridSnap > 0 ? String(state.gridSnap) : 'חופשי';
        }
        document.querySelectorAll('[data-snap-check]').forEach((icon) => {
            const val = Number(icon.dataset.snapCheck);
            icon.classList.toggle('d-none', val !== state.gridSnap);
        });
    }

    function renderAll() {
        renderDocumentHeader();
        renderOverlayMenu();
        renderPrototypesList();
        renderLayersList();
        renderTestParamsTable();
        renderCanvases();
        renderInspector();
    }

    // ---------- Open Preset Library Modal ----------
    function createPresetThumbSvg(blocks, view) {
        const isFace = view === 'face';
        const svg = svgEl('svg', {
            viewBox: isFace ? '0 0 100 200' : '0 0 450 80',
            width: isFace ? 28 : 112,
            height: isFace ? 56 : 20,
            class: 'ps-thumb-svg flex-shrink-0',
        });

        if (isFace) {
            svg.appendChild(svgEl('rect', {
                x: 0, y: 0, width: 80, height: 200,
                fill: 'none', stroke: '#cbd5e1', 'stroke-width': 1.4, 'stroke-dasharray': '4,3',
            }));
        } else {
            svg.appendChild(svgEl('rect', {
                x: 68, y: 10, width: 330, height: 60,
                fill: 'none', stroke: '#cbd5e1', 'stroke-width': 1.8, 'stroke-dasharray': '5,4',
            }));
        }

        const sorted = [...(blocks || [])].sort((a, b) => Number(a.order ?? 10) - Number(b.order ?? 10));
        for (const b of sorted) {
            appendSvgBlock(svg, b, {interactive: false, paramsOverride: THUMB_PARAMS});
        }
        return svg;
    }

    /**
     * @param {StudioPreset} p
     * @param {string} kind
     */
    function matchesPresetKind(p, kind) {
        const hasBom = Boolean(p.bom_usages && p.bom_usages.length);
        const hasCmz = Boolean(p.customizer_ids && p.customizer_ids.length);
        if (kind === 'all') return true;
        if (kind === 'bom') return hasBom;
        if (kind === 'customizer') return hasCmz;
        if (kind === 'unlinked') return !hasBom && !hasCmz;
        return true;
    }

    function renderOpenPresetModal() {
        for (const kind of ['all', 'bom', 'customizer', 'unlinked']) {
            const cnt = state.presets.filter((p) => matchesPresetKind(p, kind)).length;
            const badge = document.querySelector(`[data-count-kind="${kind}"]`);
            if (badge) badge.textContent = String(cnt);
        }

        document.querySelectorAll('#ps-open-tabs [data-filter-kind]').forEach((btn) => {
            btn.classList.toggle('active', btn.dataset.filterKind === state.openFilterKind);
        });

        const slotsBar = byId('ps-open-bom-slots');
        if (state.openFilterKind === 'bom') {
            slotsBar.classList.remove('d-none');
            slotsBar.innerHTML = '<span class="small text-muted fw-semibold me-1">רכיב במפרט:</span>';
            const slotOptions = [{key: 'all', label: 'הכל'}, ...state.bomSlotsMeta];
            for (const sl of slotOptions) {
                const btn = document.createElement('button');
                btn.type = 'button';
                btn.className = 'btn btn-sm py-0 px-2 ' + (
                    state.openFilterBomSlot === sl.key ? 'btn-primary' : 'btn-outline-secondary'
                );
                btn.textContent = sl.label;
                btn.addEventListener('click', () => {
                    state.openFilterBomSlot = sl.key;
                    renderOpenPresetModal();
                });
                slotsBar.appendChild(btn);
            }
        } else {
            slotsBar.classList.add('d-none');
        }

        const q = state.openSearch.trim().toLowerCase();
        const filtered = state.presets.filter((p) => {
            if (!matchesPresetKind(p, state.openFilterKind)) return false;
            if (state.openFilterKind === 'bom' && state.openFilterBomSlot !== 'all') {
                const hasSlot = (p.bom_slots || []).some((s) => s.key === state.openFilterBomSlot);
                if (!hasSlot) return false;
            }
            if (q) {
                const cmzNames = (p.customizer_ids || []).map(getCustomizerName).join(' ');
                const bomNames = (p.bom_usages || []).map((u) => `${u.product_name} ${u.slot_label}`).join(' ');
                const haystack = `${p.name} ${p.description || ''} ${cmzNames} ${bomNames}`.toLowerCase();
                if (!haystack.includes(q)) return false;
            }
            return true;
        });

        const grid = byId('ps-open-grid');
        const emptyEl = byId('ps-open-empty');
        grid.innerHTML = '';
        emptyEl.classList.toggle('d-none', filtered.length > 0);

        for (const p of filtered) {
            const col = document.createElement('div');
            col.className = 'col-12 col-sm-6 col-lg-4';

            const card = document.createElement('div');
            card.className = 'ps-preset-card' + (p.id === state.currentPresetId ? ' current' : '');

            const faceBlocks = (p.blocks_config && p.blocks_config.face) || [];
            const sandBlocks = (p.blocks_config && p.blocks_config.sandwich) || [];

            // עמודה 1 (ימין ב-RTL): טקסט, תגיות ותצוגה אופקית מתחת
            const mainCol = document.createElement('div');
            mainCol.className = 'ps-preset-main';

            const header = document.createElement('div');
            header.className = 'd-flex align-items-center justify-content-between gap-2';
            header.innerHTML = `
                <div class="fw-bold small text-truncate" title="${escapeHtml(p.name)}">${escapeHtml(p.name)}</div>
                ${p.id === state.currentPresetId
                ? '<span class="badge text-bg-primary flex-shrink-0">פתוח</span>'
                : `<span class="badge text-bg-light border text-muted flex-shrink-0 ps-preset-count">${faceBlocks.length + sandBlocks.length} בלוקים</span>`}
            `;

            const badges = document.createElement('div');
            badges.className = 'd-flex flex-wrap gap-1';

            if (p.bom_slots && p.bom_slots.length) {
                const uniqueProducts = [...new Set((p.bom_usages || []).map((u) => u.product_name))];
                const b = document.createElement('span');
                b.className = 'badge text-bg-info bg-opacity-25 text-dark border fw-normal ps-preset-badge';
                b.title = uniqueProducts.join(', ');
                b.textContent = `BOM: ${p.bom_slots.map((s) => s.label).join(', ')} (${uniqueProducts.length})`;
                badges.appendChild(b);
            }
            if (p.customizer_ids && p.customizer_ids.length) {
                const names = p.customizer_ids.map(getCustomizerName).filter(Boolean);
                const b = document.createElement('span');
                b.className = 'badge text-bg-primary bg-opacity-10 text-primary border fw-normal text-truncate ps-preset-badge';
                b.style.maxWidth = '100%';
                b.title = names.join(', ');
                b.textContent = `קסטומייזר: ${names.slice(0, 2).join(', ')}${names.length > 2 ? ` +${names.length - 2}` : ''}`;
                badges.appendChild(b);
            }
            if ((!p.bom_slots || !p.bom_slots.length) && (!p.customizer_ids || !p.customizer_ids.length)) {
                const b = document.createElement('span');
                b.className = 'badge text-bg-light text-muted border fw-normal ps-preset-badge';
                b.textContent = 'ללא שיוך';
                badges.appendChild(b);
            }

            mainCol.appendChild(header);
            if (p.description) {
                const desc = document.createElement('div');
                desc.className = 'text-muted text-truncate ps-preset-desc';
                desc.title = p.description;
                desc.textContent = p.description;
                mainCol.appendChild(desc);
            }
            mainCol.appendChild(badges);

            const horizWrap = document.createElement('div');
            horizWrap.className = 'ps-preset-thumb-h';
            horizWrap.setAttribute('dir', 'ltr');
            horizWrap.appendChild(createPresetThumbSvg(sandBlocks, 'sandwich'));
            mainCol.appendChild(horizWrap);

            // עמודה 2 (שמאל ב-RTL): תצוגה אנכית
            const sideCol = document.createElement('div');
            sideCol.className = 'ps-preset-thumb-v';
            sideCol.setAttribute('dir', 'ltr');
            sideCol.appendChild(createPresetThumbSvg(faceBlocks, 'face'));

            card.append(mainCol, sideCol);

            
            card.addEventListener('click', () => {
                if (p.id !== state.currentPresetId && !confirmDiscardIfDirty()) return;
                loadPresetById(p.id);
                hideModalById('psOpenPresetModal');
                setStatus(`נטען פריסט "${p.name}".`);
            });

            col.appendChild(card);
            grid.appendChild(col);
        }
    }

    function openPresetLibraryModal() {
        renderOpenPresetModal();
        if (showModalById('psOpenPresetModal')) {
            setTimeout(() => byId('ps-open-search')?.focus(), 180);
        }
    }

    function initOpenPresetModal() {
        document.querySelectorAll('#ps-open-tabs [data-filter-kind]').forEach((btn) => {
            btn.addEventListener('click', () => {
                state.openFilterKind = btn.dataset.filterKind;
                state.openFilterBomSlot = 'all';
                renderOpenPresetModal();
            });
        });

        byId('ps-open-search').addEventListener('input', (e) => {
            state.openSearch = e.target.value;
            renderOpenPresetModal();
        });

        byId('ps-open-btn-new').addEventListener('click', () => {
            if (!confirmDiscardIfDirty()) return;
            startNewPreset();
            hideModalById('psOpenPresetModal');
        });
    }

    // ---------- Save / Save As / Properties Modal ----------
    function renderSaveCustomizerList() {
        const list = byId('ps-s-cmz-list');
        const q = state.saveCmzSearch.trim().toLowerCase();
        list.innerHTML = '';

        const ownerByCmz = {};
        const effectiveId = state.saveModalMode === 'save-as' ? null : state.currentPresetId;
        for (const pr of state.presets) {
            if (pr.id === effectiveId) continue;
            for (const cid of (pr.customizer_ids || [])) {
                ownerByCmz[cid] = pr.name;
            }
        }

        let visible = 0;
        for (const c of state.customizers) {
            if (q && !c.name.toLowerCase().includes(q) && !String(c.code || '').toLowerCase().includes(q)) {
                continue;
            }
            visible++;
            const checked = state.saveDraftCustomizerIds.includes(c.id);
            const otherOwner = ownerByCmz[c.id];

            const label = document.createElement('label');
            label.className = 'd-flex align-items-center justify-content-between gap-2 px-2 py-1 rounded small';
            label.style.cursor = 'pointer';
            if (checked) label.style.background = '#eef6f7';

            const left = document.createElement('div');
            left.className = 'd-flex align-items-center gap-2 overflow-hidden';
            const cb = document.createElement('input');
            cb.type = 'checkbox';
            cb.className = 'form-check-input m-0 flex-shrink-0';
            cb.checked = checked;
            cb.addEventListener('change', () => {
                if (cb.checked) {
                    if (!state.saveDraftCustomizerIds.includes(c.id)) state.saveDraftCustomizerIds.push(c.id);
                } else {
                    state.saveDraftCustomizerIds = state.saveDraftCustomizerIds.filter((id) => id !== c.id);
                }
                byId('ps-s-cmz-count').textContent = String(state.saveDraftCustomizerIds.length);
                label.style.background = cb.checked ? '#eef6f7' : '';
            });
            const nameSpan = document.createElement('span');
            nameSpan.className = 'text-truncate';
            nameSpan.textContent = c.name;
            left.append(cb, nameSpan);

            label.appendChild(left);
            if (otherOwner) {
                const tag = document.createElement('span');
                tag.className = 'badge text-bg-light border text-muted fw-normal flex-shrink-0';
                tag.style.fontSize = '0.68rem';
                tag.title = `כרגע משויך לפריסט: ${otherOwner}`;
                tag.textContent = otherOwner;
                label.appendChild(tag);
            }
            list.appendChild(label);
        }

        if (!visible) {
            list.innerHTML = '<div class="text-muted small text-center py-2">לא נמצאו קסטומייזרים</div>';
        }
        byId('ps-s-cmz-count').textContent = String(state.saveDraftCustomizerIds.length);
    }

    function openSaveModal(mode = 'save') {
        state.saveModalMode = mode; // 'save' | 'save-as' | 'edit-meta'
        state.saveCmzSearch = '';
        byId('ps-s-cmz-search').value = '';
        byId('ps-s-error').classList.add('d-none');

        const hintEl = byId('ps-save-mode-hint');
        const bomSection = byId('ps-s-bom-section');
        const bomList = byId('ps-s-bom-list');
        const currentObj = getCurrentPresetObj();

        if (mode === 'save-as') {
            byId('psSavePresetModalTitle').textContent = 'שמור פריסט בשם חדש';
            byId('ps-s-name').value = state.name ? `${state.name} (עותק)` : '';
            byId('ps-s-desc').value = state.description || '';
            state.saveDraftCustomizerIds = [];
            hintEl.textContent = 'יישמר כפריסט חדש ונפרד. הפריסט המקורי לא ישתנה.';
            hintEl.classList.remove('d-none');
            bomSection.classList.add('d-none');
        } else {
            byId('psSavePresetModalTitle').textContent = state.currentPresetId !== null
                ? 'מאפייני פריסט ושיוכים'
                : 'שמירת פריסט חדש';
            byId('ps-s-name').value = state.name || '';
            byId('ps-s-desc').value = state.description || '';
            state.saveDraftCustomizerIds = [...state.customizerIds];
            hintEl.classList.add('d-none');

            if (currentObj && currentObj.bom_usages && currentObj.bom_usages.length) {
                bomSection.classList.remove('d-none');
                bomList.innerHTML = '';
                for (const u of currentObj.bom_usages) {
                    const badge = document.createElement('span');
                    badge.className = 'badge text-bg-light border text-dark fw-normal';
                    badge.textContent = `${u.product_name} · ${u.slot_label}`;
                    bomList.appendChild(badge);
                }
            } else {
                bomSection.classList.add('d-none');
            }
        }

        renderSaveCustomizerList();
        if (showModalById('psSavePresetModal')) {
            setTimeout(() => {
                const inp = byId('ps-s-name');
                if (inp) {
                    inp.focus();
                    inp.select();
                }
            }, 180);
        }
    }

    async function performSavePreset({presetId, name, description, customizerIds, fromModal = false}) {
        const cleanName = String(name || '').trim();
        const errEl = byId('ps-s-error');
        if (fromModal) errEl.classList.add('d-none');

        if (!cleanName) {
            if (fromModal) {
                errEl.textContent = 'יש להזין שם לפריסט.';
                errEl.classList.remove('d-none');
                byId('ps-s-name').focus();
            } else {
                openSaveModal('save');
            }
            return false;
        }

        const payload = {
            id: presetId,
            name: cleanName,
            description: String(description || '').trim(),
            blocks_config: state.blocks,
            customizer_ids: customizerIds,
        };

        const confirmBtn = byId('ps-btn-confirm-save');
        if (fromModal && confirmBtn) confirmBtn.disabled = true;

        try {
            const resp = await fetch(SAVE_PRESET_URL, {
                method: 'POST',
                headers: {'Content-Type': 'application/json', 'X-CSRFToken': CSRF_TOKEN},
                body: JSON.stringify(payload),
            });
            /** @type {{ok: boolean, error?: string, preset?: StudioPreset}} */
            const data = await resp.json();
            if (!resp.ok || !data.ok || !data.preset) {
                const msg = data.error || 'שגיאה בשמירת הפריסט.';
                if (fromModal) {
                    errEl.textContent = msg;
                    errEl.classList.remove('d-none');
                } else {
                    setStatus(msg, true);
                }
                return false;
            }

            const saved = data.preset;
            const linkedSet = new Set(saved.customizer_ids || []);
            for (const pr of state.presets) {
                if (pr.id !== saved.id && pr.customizer_ids) {
                    pr.customizer_ids = pr.customizer_ids.filter((cid) => !linkedSet.has(cid));
                }
            }

            const idx = state.presets.findIndex((p) => p.id === saved.id);
            if (idx >= 0) state.presets[idx] = saved;
            else state.presets.push(saved);
            state.presets.sort((a, b) => a.name.localeCompare(b.name, 'he'));

            state.currentPresetId = saved.id;
            state.name = saved.name;
            state.description = saved.description || '';
            state.blocks = deepClone(saved.blocks_config || {face: [], sandwich: []});
            state.customizerIds = [...(saved.customizer_ids || [])];
            state.overlayPresetIds.delete(saved.id);
            setDirty(false);
            syncTestParamsFromLinkedCustomizer();

            if (fromModal) hideModalById('psSavePresetModal');
            renderAll();
            setStatus(`הפריסט "${saved.name}" נשמר בהצלחה.`);
            return true;
        } catch {
            const msg = 'שגיאת תקשורת עם השרת.';
            if (fromModal) {
                errEl.textContent = msg;
                errEl.classList.remove('d-none');
            } else {
                setStatus(msg, true);
            }
            return false;
        } finally {
            if (fromModal && confirmBtn) confirmBtn.disabled = false;
        }
    }

    function handleQuickSave() {
        if (state.currentPresetId !== null && state.name.trim()) {
            void performSavePreset({
                presetId: state.currentPresetId,
                name: state.name,
                description: state.description,
                customizerIds: state.customizerIds,
                fromModal: false,
            });
        } else {
            openSaveModal('save');
        }
    }

    function confirmSaveFromModal() {
        const targetId = state.saveModalMode === 'save-as' ? null : state.currentPresetId;
        void performSavePreset({
            presetId: targetId,
            name: byId('ps-s-name').value,
            description: byId('ps-s-desc').value,
            customizerIds: [...state.saveDraftCustomizerIds],
            fromModal: true,
        });
    }

    function initSavePresetModal() {
        byId('ps-s-cmz-search').addEventListener('input', (e) => {
            state.saveCmzSearch = e.target.value;
            renderSaveCustomizerList();
        });

        byId('ps-btn-confirm-save').addEventListener('click', confirmSaveFromModal);

        for (const id of ['ps-s-name', 'ps-s-desc']) {
            byId(id).addEventListener('keydown', (e) => {
                if (e.key === 'Enter') {
                    e.preventDefault();
                    confirmSaveFromModal();
                }
            });
        }
    }

    async function deleteCurrentPreset() {
        if (state.currentPresetId === null) return;
        if (!window.confirm(`למחוק לצמיתות את הפריסט "${state.name}"?`)) return;

        const deletedId = state.currentPresetId;
        const url = DELETE_PRESET_URL_TPL.replace('999999', String(deletedId));
        try {
            const resp = await fetch(url, {
                method: 'POST',
                headers: {'X-CSRFToken': CSRF_TOKEN},
            });
            /** @type {{ok: boolean}} */
            const data = await resp.json();
            if (!resp.ok || !data.ok) {
                setStatus('לא ניתן למחוק את הפריסט.', true);
                return;
            }
            state.presets = state.presets.filter((p) => p.id !== deletedId);
            state.overlayPresetIds.delete(deletedId);
            startNewPreset();
            setStatus('הפריסט נמחק.');
        } catch {
            setStatus('שגיאת תקשורת עם השרת.', true);
        }
    }

    // ---------- Canvas Pointer Interaction ----------
    function setupCanvasEvents(view) {
        const svg = svgMap[view];

        svg.addEventListener('pointerdown', (e) => {
            if (e.button !== 0) return;
            state.activeView = view;
            const pt = clientToSvg(svg, e.clientX, e.clientY);
            const blocks = state.blocks[view];

            if (e.target.dataset && e.target.dataset.textHandle && state.selectedIndex !== null) {
                e.preventDefault();
                pushHistory();
                svg.setPointerCapture(e.pointerId);
                state.drag = {
                    type: 'text',
                    view,
                    idx: state.selectedIndex,
                    pointerId: e.pointerId,
                };
                return;
            }

            if (e.target.dataset && e.target.dataset.handle && state.selectedIndex !== null) {
                e.preventDefault();
                pushHistory();
                svg.setPointerCapture(e.pointerId);
                const block = blocks[state.selectedIndex];
                const vis = resolveBlockVisual(block);
                state.drag = {
                    type: 'resize',
                    view,
                    idx: state.selectedIndex,
                    handle: e.target.dataset.handle,
                    startPt: pt,
                    orig: {x: vis.x, y: vis.y, w: vis.w, h: vis.h},
                    pointerId: e.pointerId,
                };
                return;
            }

            if (state.tool === 'draw') {
                e.preventDefault();
                if (!state.activeProtoCode) {
                    setStatus('צור או בחר חומר בפלטה לפני הציור.', true);
                    return;
                }
                svg.setPointerCapture(e.pointerId);
                const sx = snap(pt.x);
                const sy = snap(pt.y);
                state.drag = {
                    type: 'draw',
                    view,
                    startX: sx,
                    startY: sy,
                    previewRect: {x: sx, y: sy, w: 0, h: 0},
                    pointerId: e.pointerId,
                };
                renderCanvases();
                return;
            }

            const blockGroup = e.target.closest('[data-block-idx]');
            if (blockGroup) {
                e.preventDefault();
                const idx = Number(blockGroup.dataset.blockIdx);
                state.selectedIndex = idx;
                const block = blocks[idx];
                const vis = resolveBlockVisual(block);
                pushHistory();
                svg.setPointerCapture(e.pointerId);
                state.drag = {
                    type: 'move',
                    view,
                    idx,
                    startPt: pt,
                    origX: vis.x,
                    origY: vis.y,
                    moved: false,
                    pointerId: e.pointerId,
                };
                renderAll();
                setSideTab('props');
                return;
            }

            state.selectedIndex = null;
            renderLayersList();
            renderCanvases();
            renderInspector();
        });

        svg.addEventListener('pointermove', (e) => {
            const pt = clientToSvg(svg, e.clientX, e.clientY);
            byId('ps-cursor-coords').textContent = `X: ${Math.round(pt.x)} , Y: ${Math.round(pt.y)}`;

            if (!state.drag || state.drag.view !== view) return;
            const d = state.drag;
            const blocks = state.blocks[view];

            if (d.type === 'draw') {
                const cx = snap(pt.x);
                const cy = snap(pt.y);
                d.previewRect = {
                    x: Math.min(d.startX, cx),
                    y: Math.min(d.startY, cy),
                    w: Math.abs(cx - d.startX),
                    h: Math.abs(cy - d.startY),
                };
                renderCanvases();
            } else if (d.type === 'move') {
                const b = blocks[d.idx];
                const dx = pt.x - d.startPt.x;
                const dy = pt.y - d.startPt.y;
                if (Math.abs(dx) > 0.4 || Math.abs(dy) > 0.4) d.moved = true;
                if (!isFormula(b.x)) b.x = snap(d.origX + dx);
                if (!isFormula(b.y)) b.y = snap(d.origY + dy);
                setDirty(true);
                renderCanvases();
                renderInspector();
            } else if (d.type === 'resize') {
                const b = blocks[d.idx];
                const dx = pt.x - d.startPt.x;
                const dy = pt.y - d.startPt.y;
                let {x, y, w, h} = d.orig;
                const hd = d.handle;

                if (hd.includes('e')) w = Math.max(1, snap(d.orig.w + dx));
                if (hd.includes('s')) h = Math.max(1, snap(d.orig.h + dy));
                if (hd.includes('w')) {
                    const newX = snap(d.orig.x + dx);
                    const newW = (d.orig.x + d.orig.w) - newX;
                    if (newW >= 1) {
                        x = newX;
                        w = Math.round(newW * 10) / 10;
                    }
                }
                if (hd.includes('n')) {
                    const newY = snap(d.orig.y + dy);
                    const newH = (d.orig.y + d.orig.h) - newY;
                    if (newH >= 1) {
                        y = newY;
                        h = Math.round(newH * 10) / 10;
                    }
                }

                if (!isFormula(b.x)) b.x = x;
                if (!isFormula(b.y)) b.y = y;
                if (!isFormula(b.w)) b.w = w;
                if (!isFormula(b.h)) b.h = h;
                setDirty(true);
                renderCanvases();
                renderInspector();
            } else if (d.type === 'text') {
                const b = blocks[d.idx];
                b.text_x = snap(pt.x);
                b.text_y = snap(pt.y);
                setDirty(true);
                renderCanvases();
                renderInspector();
            }
        });

        svg.addEventListener('pointerup', (e) => {
            if (!state.drag || state.drag.view !== view) return;
            const d = state.drag;
            state.drag = null;
            try {
                svg.releasePointerCapture(e.pointerId);
            } catch {
            }

            if (d.type === 'draw') {
                const r = d.previewRect;
                if (r.w >= 2 && r.h >= 2) {
                    pushHistory();
                    const blocks = state.blocks[view];
                    blocks.push({
                        component: state.activeProtoCode,
                        x: r.x,
                        y: r.y,
                        w: r.w,
                        h: r.h,
                        order: 25,
                    });
                    state.selectedIndex = blocks.length - 1;
                    setDirty(true);
                    setTool('select');
                    renderAll();
                    setSideTab('props');
                } else {
                    renderCanvases();
                }
            } else if (d.type === 'move' && !d.moved) {
                state.history.pop();
                byId('ps-btn-undo').disabled = state.history.length === 0;
            }
        });
    }

    // ---------- Inspector Binding ----------
    function bindInspector() {
        const updateSelected = (mutator, refreshLayers = false) => {
            const blocks = state.blocks[state.activeView];
            if (state.selectedIndex === null || !blocks[state.selectedIndex]) return;
            mutator(blocks[state.selectedIndex]);
            setDirty(true);
            renderCanvases();
            renderInspector();
            if (refreshLayers) renderLayersList();
        };

        const parseVal = (raw) => {
            const s = String(raw).trim();
            if (!s) return 0;
            return !isNaN(Number(s)) ? Number(s) : s;
        };

        byId('ps-f-component').addEventListener('change', (e) => {
            pushHistory();
            updateSelected((b) => {
                b.component = e.target.value;
            }, true);
        });

        for (const key of ['x', 'y', 'w', 'h']) {
            const inp = byId('ps-f-' + key);
            inp.addEventListener('focus', () => {
                state.lastFormulaInput = inp;
            });
            inp.addEventListener('input', () => {
                updateSelected((b) => {
                    b[key] = parseVal(inp.value);
                });
            });
        }

        byId('ps-f-order').addEventListener('input', (e) => {
            updateSelected((b) => {
                b.order = Number(e.target.value || 10);
            }, true);
        });

        byId('ps-f-font-size').addEventListener('input', (e) => {
            updateSelected((b) => {
                if (e.target.value === '') delete b.font_size;
                else b.font_size = Number(e.target.value);
            });
        });

        byId('ps-f-text').addEventListener('input', (e) => {
            updateSelected((b) => {
                if (e.target.value) b.text = e.target.value;
                else delete b.text;
            }, true);
        });

        for (const coord of ['text_x', 'text_y']) {
            const inp = byId('ps-f-' + coord.replace('_', '-'));
            inp.addEventListener('focus', () => {
                state.lastFormulaInput = inp;
            });
            inp.addEventListener('input', () => {
                updateSelected((b) => {
                    const s = inp.value.trim();
                    if (!s) delete b[coord];
                    else b[coord] = parseVal(s);
                });
            });
        }

        byId('ps-btn-reset-text-pos').addEventListener('click', () => {
            pushHistory();
            updateSelected((b) => {
                delete b.text_x;
                delete b.text_y;
            });
        });

        const optStrMap = [
            ['ps-f-fill-color', 'fill_color'],
            ['ps-f-text-color', 'text_color'],
            ['ps-f-border-color', 'border_color'],
        ];
        for (const [id, key] of optStrMap) {
            byId(id).addEventListener('input', (e) => {
                updateSelected((b) => {
                    const v = e.target.value.trim();
                    if (v) b[key] = v;
                    else delete b[key];
                });
            });
        }

        for (const [id, key] of [['ps-f-border-width', 'border_width'], ['ps-f-opacity', 'opacity']]) {
            byId(id).addEventListener('input', (e) => {
                updateSelected((b) => {
                    if (e.target.value === '') delete b[key];
                    else b[key] = Number(e.target.value);
                });
            });
        }

        document.querySelectorAll('[data-insert-var]').forEach((btn) => {
            btn.addEventListener('click', () => {
                const target = state.lastFormulaInput || byId('ps-f-h');
                const v = btn.dataset.insertVar;
                const pos = target.selectionStart ?? target.value.length;
                target.value = target.value.slice(0, pos) + v + target.value.slice(target.selectionEnd ?? pos);
                target.focus();
                target.dispatchEvent(new Event('input'));
            });
        });

        document.querySelectorAll('[data-insert-text]').forEach((btn) => {
            btn.addEventListener('click', () => {
                const target = byId('ps-f-text');
                const v = btn.dataset.insertText;
                const pos = target.selectionStart ?? target.value.length;
                target.value = target.value.slice(0, pos) + v + target.value.slice(target.selectionEnd ?? pos);
                target.focus();
                target.dispatchEvent(new Event('input'));
            });
        });

        byId('ps-btn-dup-block').addEventListener('click', duplicateSelectedBlock);
        byId('ps-btn-del-block').addEventListener('click', deleteSelectedBlock);
        byId('ps-btn-edit-selected-proto').addEventListener('click', () => {
            const p = getProto(byId('ps-f-component').value);
            if (p) openProtoModal(p);
        });
    }

    function duplicateSelectedBlock() {
        const blocks = state.blocks[state.activeView];
        if (state.selectedIndex === null || !blocks[state.selectedIndex]) return;
        pushHistory();
        const copy = deepClone(blocks[state.selectedIndex]);
        if (!isFormula(copy.x)) copy.x = Number(copy.x || 0) + 4;
        if (!isFormula(copy.y)) copy.y = Number(copy.y || 0) + 4;
        blocks.push(copy);
        state.selectedIndex = blocks.length - 1;
        setDirty(true);
        renderAll();
    }

    function deleteSelectedBlock() {
        const blocks = state.blocks[state.activeView];
        if (state.selectedIndex === null || !blocks[state.selectedIndex]) return;
        pushHistory();
        blocks.splice(state.selectedIndex, 1);
        state.selectedIndex = null;
        setDirty(true);
        renderAll();
    }

    // ---------- Prototype Modal ----------
    function initProtoModal() {
        const previewInputs = [
            'ps-p-fill-type', 'ps-p-pattern-svg', 'ps-p-fill-color',
            'ps-p-border-color', 'ps-p-text-color', 'ps-p-border-width',
            'ps-p-opacity', 'ps-p-font-size', 'ps-p-name',
        ];
        for (const id of previewInputs) {
            const el = byId(id);
            if (!el) continue;
            el.addEventListener('input', updateProtoPreview);
            el.addEventListener('change', updateProtoPreview);
        }

        byId('ps-btn-new-proto').addEventListener('click', () => openProtoModal(null));
        byId('ps-btn-save-proto').addEventListener('click', savePrototype);
    }

    /** @param {StudioPrototype|null} proto */
    function openProtoModal(proto) {
        byId('ps-p-error').classList.add('d-none');
        byId('psProtoModalTitle').textContent = proto ? `עריכת חומר: ${proto.name}` : 'חומר (אב טיפוס) חדש';
        byId('ps-p-id').value = proto ? String(proto.id) : '';
        byId('ps-p-name').value = proto ? proto.name : '';
        byId('ps-p-code').value = proto ? proto.code : '';
        byId('ps-p-fill-type').value = proto ? proto.fill_type : 'SOLID';
        byId('ps-p-pattern-svg').value = proto ? (proto.pattern_svg || '') : '';
        byId('ps-p-fill-color').value = proto ? proto.fill_color : '#fab005';
        byId('ps-p-border-color').value = proto ? proto.border_color : '#000000';
        byId('ps-p-text-color').value = proto ? proto.default_text_color : '#000000';
        byId('ps-p-border-width').value = proto ? proto.border_width : 1;
        byId('ps-p-opacity').value = proto ? proto.opacity : 1;
        byId('ps-p-font-size').value = proto ? proto.default_font_size : 11;
        updateProtoPreview();
        showModalById('psProtoModal');
    }

    function updateProtoPreview() {
        const fillType = byId('ps-p-fill-type').value;
        const patternTextarea = byId('ps-p-pattern-svg');
        patternTextarea.disabled = fillType !== 'PATTERN';

        const svg = byId('ps-p-preview');
        svg.innerHTML = '';

        const fillColor = byId('ps-p-fill-color').value;
        const borderColor = byId('ps-p-border-color').value;
        const borderWidth = Number(byId('ps-p-border-width').value || 1);
        const opacity = Number(byId('ps-p-opacity').value || 1);
        const rawPatternSvg = patternTextarea.value.trim();
        const textColor = byId('ps-p-text-color').value;
        const fontSize = Number(byId('ps-p-font-size').value || 11);

        let renderedPattern = false;
        if (fillType === 'PATTERN' && rawPatternSvg) {
            const livePatId = 'ps_modal_live_pat';
            const markup = normalizePatternSvg(rawPatternSvg, livePatId);
            const patNode = parseSvgPatternNode(markup);
            if (patNode) {
                if (patNode.getAttribute('patternUnits') === 'userSpaceOnUse') {
                    patNode.setAttribute('patternTransform', 'translate(8, 8)');
                }
                const localDefs = svgEl('defs');
                localDefs.appendChild(patNode);
                svg.appendChild(localDefs);
                svg.appendChild(svgEl('rect', {x: 8, y: 8, width: 164, height: 40, fill: fillColor, opacity}));
                svg.appendChild(svgEl('rect', {
                    x: 8, y: 8, width: 164, height: 40,
                    fill: `url(#${livePatId})`, stroke: borderColor, 'stroke-width': borderWidth,
                }));
                renderedPattern = true;
            }
        }

        if (!renderedPattern) {
            svg.appendChild(svgEl('rect', {
                x: 8, y: 8, width: 164, height: 40,
                fill: fillColor, stroke: borderColor, 'stroke-width': borderWidth, opacity,
            }));
        }

        const t = svgEl('text', {
            x: 90, y: 32, 'font-size': fontSize, fill: textColor,
            'text-anchor': 'middle', 'font-weight': 'bold',
        });
        t.textContent = byId('ps-p-name').value || 'דוגמה';
        svg.appendChild(t);
    }

    async function savePrototype() {
        const errEl = byId('ps-p-error');
        errEl.classList.add('d-none');

        const rawId = byId('ps-p-id').value;
        const payload = {
            id: rawId ? Number(rawId) : null,
            name: byId('ps-p-name').value.trim(),
            code: byId('ps-p-code').value.trim(),
            fill_type: byId('ps-p-fill-type').value,
            pattern_svg: byId('ps-p-pattern-svg').value.trim(),
            fill_color: byId('ps-p-fill-color').value,
            border_color: byId('ps-p-border-color').value,
            border_width: byId('ps-p-border-width').value,
            opacity: byId('ps-p-opacity').value,
            default_text_color: byId('ps-p-text-color').value,
            default_font_size: byId('ps-p-font-size').value,
        };

        try {
            const resp = await fetch(SAVE_PROTO_URL, {
                method: 'POST',
                headers: {'Content-Type': 'application/json', 'X-CSRFToken': CSRF_TOKEN},
                body: JSON.stringify(payload),
            });
            /** @type {{ok: boolean, error?: string, prototype?: StudioPrototype}} */
            const data = await resp.json();
            if (!resp.ok || !data.ok || !data.prototype) {
                errEl.textContent = data.error || 'שגיאה בשמירה';
                errEl.classList.remove('d-none');
                return;
            }
            const saved = data.prototype;
            const idx = state.prototypes.findIndex((p) => p.id === saved.id);
            const prevPatternId = idx >= 0 ? state.prototypes[idx].pattern_id : '';
            if (prevPatternId && prevPatternId !== saved.pattern_id) {
                upsertGlobalPatternDef(prevPatternId, '');
            }
            if (saved.pattern_id && saved.svg_content) {
                upsertGlobalPatternDef(saved.pattern_id, saved.svg_content);
            } else if (saved.code) {
                upsertGlobalPatternDef(`pat_${saved.code}`, '');
            }

            if (idx >= 0) state.prototypes[idx] = saved;
            else state.prototypes.push(saved);
            state.prototypes.sort((a, b) => a.name.localeCompare(b.name, 'he'));
            state.activeProtoCode = saved.code;
            hideModalById('psProtoModal');
            renderAll();
            setStatus(`החומר "${saved.name}" נשמר.`);
        } catch {
            errEl.textContent = 'שגיאת תקשורת עם השרת.';
            errEl.classList.remove('d-none');
        }
    }

    // ---------- Toolbar, Side Tabs & Keyboard ----------
    function bindToolbar() {
        // File menu
        byId('ps-btn-new').addEventListener('click', () => {
            if (!confirmDiscardIfDirty()) return;
            startNewPreset();
            setStatus('נוצר מסמך חדש וריק.');
        });
        byId('ps-btn-open').addEventListener('click', openPresetLibraryModal);
        byId('ps-btn-save').addEventListener('click', handleQuickSave);
        byId('ps-btn-save-as').addEventListener('click', () => openSaveModal('save-as'));
        byId('ps-btn-preset-props').addEventListener('click', () => {
            openSaveModal(state.currentPresetId !== null ? 'edit-meta' : 'save');
        });
        byId('ps-btn-delete-preset').addEventListener('click', deleteCurrentPreset);

        // Document title pill
        byId('ps-doc-title-btn').addEventListener('click', () => {
            openSaveModal(state.currentPresetId !== null ? 'edit-meta' : 'save');
        });

        // Edit menu
        byId('ps-btn-undo').addEventListener('click', undo);
        byId('ps-menu-dup-block').addEventListener('click', duplicateSelectedBlock);
        byId('ps-menu-del-block').addEventListener('click', deleteSelectedBlock);
        byId('ps-menu-cancel-tool').addEventListener('click', () => {
            if (state.tool === 'draw') {
                setTool('select');
            } else if (state.selectedIndex !== null) {
                state.selectedIndex = null;
                renderLayersList();
                renderCanvases();
                renderInspector();
            }
        });

        // Side tabs: Props / Layers / JSON
        byId('ps-tab-btn-props').addEventListener('click', () => setSideTab('props'));
        byId('ps-tab-btn-layers').addEventListener('click', () => setSideTab('layers'));
        byId('ps-tab-btn-json').addEventListener('click', () => setSideTab('json'));
        byId('ps-btn-copy-json').addEventListener('click', async () => {
            const text = JSON.stringify(state.blocks, null, 2);
            try {
                await navigator.clipboard.writeText(text);
                setStatus('JSON הועתק ללוח.');
            } catch {
                setStatus('לא ניתן להעתיק אוטומטית.', true);
            }
        });

        // Draw badge exit button
        byId('ps-btn-exit-draw').addEventListener('click', () => setTool('select'));

        // Settings menu (Grid snap + New prototype)
        document.querySelectorAll('[data-grid-snap]').forEach((btn) => {
            btn.addEventListener('click', () => {
                state.gridSnap = Number(btn.dataset.gridSnap);
                renderGridSnapMenu();
                setStatus(state.gridSnap > 0 ? `הצמדה לרשת: ${state.gridSnap}` : 'הצמדה לרשת בוטלה (מצב חופשי).');
            });
        });
        byId('ps-menu-new-proto').addEventListener('click', () => openProtoModal(null));

        // Overlay search
        byId('ps-overlay-search').addEventListener('input', (e) => {
            state.overlaySearch = e.target.value;
            renderOverlayMenu();
        });

        // Prototypes search
        const protoSearchEl = byId('ps-proto-search');
        if (protoSearchEl) {
            protoSearchEl.addEventListener('input', (e) => {
                state.protoSearch = e.target.value;
                renderPrototypesList();
            });
        }

        // Active view switch from layer group headers
        byId('ps-layers-face-hdr').addEventListener('click', () => {
            if (state.activeView !== 'face') {
                state.activeView = 'face';
                state.selectedIndex = null;
                renderLayersList();
                renderCanvases();
                renderInspector();
            }
        });
        byId('ps-layers-sandwich-hdr').addEventListener('click', () => {
            if (state.activeView !== 'sandwich') {
                state.activeView = 'sandwich';
                state.selectedIndex = null;
                renderLayersList();
                renderCanvases();
                renderInspector();
            }
        });

        byId('ps-test-W').addEventListener('input', (e) => {
            state.testParams.W = Number(e.target.value || 80);
            renderCanvases();
        });
        byId('ps-test-H').addEventListener('input', (e) => {
            state.testParams.H = Number(e.target.value || 210);
            renderCanvases();
        });

        document.querySelectorAll('[data-test-param]').forEach((inp) => {
            inp.addEventListener('input', () => {
                const v = parseFloat(inp.value);
                state.testParams[inp.dataset.testParam] = Number.isFinite(v) ? v : 0;
                renderCanvases();
            });
        });

        document.addEventListener('keydown', (e) => {
            const openModalEl = document.querySelector('.modal.show');
            const keyLow = (e.key || '').toLowerCase();

            if ((e.ctrlKey || e.metaKey) && keyLow === 'o') {
                e.preventDefault();
                if (!openModalEl) openPresetLibraryModal();
                return;
            }
            if ((e.ctrlKey || e.metaKey) && keyLow === 's') {
                e.preventDefault();
                if (openModalEl && openModalEl.id === 'psSavePresetModal') {
                    confirmSaveFromModal();
                } else if (!openModalEl) {
                    handleQuickSave();
                }
                return;
            }

            if (openModalEl) return;

            if (e.key === 'Escape') {
                if (state.tool === 'draw') {
                    setTool('select');
                } else if (state.selectedIndex !== null) {
                    state.selectedIndex = null;
                    renderLayersList();
                    renderCanvases();
                    renderInspector();
                }
                return;
            }

            const tag = (e.target && e.target.tagName || '').toLowerCase();
            const isTyping = tag === 'input' || tag === 'textarea' || tag === 'select';

            if ((e.ctrlKey || e.metaKey) && keyLow === 'z' && !isTyping) {
                e.preventDefault();
                undo();
                return;
            }
            if ((e.ctrlKey || e.metaKey) && keyLow === 'd' && !isTyping) {
                e.preventDefault();
                duplicateSelectedBlock();
                return;
            }
            if (isTyping) return;

            if (e.key === 'Delete' || e.key === 'Backspace') {
                e.preventDefault();
                deleteSelectedBlock();
            } else if (['ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight'].includes(e.key) && state.selectedIndex !== null) {
                e.preventDefault();
                const step = (state.gridSnap || 1) * (e.shiftKey ? 5 : 1);
                const b = state.blocks[state.activeView][state.selectedIndex];
                if (!b) return;
                pushHistory();
                if (e.key === 'ArrowLeft' && !isFormula(b.x)) b.x = Number(b.x || 0) - step;
                if (e.key === 'ArrowRight' && !isFormula(b.x)) b.x = Number(b.x || 0) + step;
                if (e.key === 'ArrowUp' && !isFormula(b.y)) b.y = Number(b.y || 0) - step;
                if (e.key === 'ArrowDown' && !isFormula(b.y)) b.y = Number(b.y || 0) + step;
                setDirty(true);
                renderCanvases();
                renderInspector();
            }
        });

        window.addEventListener('beforeunload', (e) => {
            if (!state.dirty) return;
            e.preventDefault();
        });
    }

    // ---------- Boot ----------
    for (const p of state.prototypes) {
        if (p.pattern_id && p.svg_content) {
            upsertGlobalPatternDef(p.pattern_id, p.svg_content);
        }
    }

    setupCanvasEvents('face');
    setupCanvasEvents('sandwich');
    bindInspector();
    bindToolbar();
    initOpenPresetModal();
    initSavePresetModal();
    initProtoModal();
    setSideTab('props');
    renderGridSnapMenu();

    if (BOOT.initial_preset_id) {
        loadPresetById(BOOT.initial_preset_id);
    } else {
        startNewPreset();
    }
})();