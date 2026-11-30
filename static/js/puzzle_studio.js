(function () {
    'use strict';

    const SVG_NS = 'http://www.w3.org/2000/svg';
    const root = document.getElementById('puzzle-studio-root');
    const bootstrapEl = document.getElementById('puzzle-studio-bootstrap');
    if (!root || !bootstrapEl) return;

    const BOOT = JSON.parse(bootstrapEl.textContent);
    const SAVE_PRESET_URL = root.dataset.savePresetUrl;
    const DELETE_PRESET_URL_TPL = root.dataset.deletePresetUrlTemplate;
    const SAVE_PROTO_URL = root.dataset.saveProtoUrl;
    const CSRF_TOKEN = root.querySelector('input[name="csrfmiddlewaretoken"]')?.value || '';

    const state = {
        prototypes: BOOT.prototypes || [],
        presets: BOOT.presets || [],
        customizers: BOOT.customizers || [],

        currentPresetId: null, // null = новый несохранённый пресет
        name: '',
        description: '',
        blocks: {face: [], sandwich: []},
        customizerIds: [],

        overlayPresetIds: new Set(),
        activeView: 'face',
        selectedIndex: null,
        tool: 'select', // 'select' | 'draw'
        activeProtoCode: (BOOT.prototypes && BOOT.prototypes[0]) ? BOOT.prototypes[0].code : '',
        gridSnap: 2,
        dirty: false,
        history: [],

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

    // ---------- DOM refs ----------
    const $ = (id) => document.getElementById(id);
    const svgMap = {
        face: $('ps-svg-face'),
        sandwich: $('ps-svg-sandwich'),
    };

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
            if (doc.querySelector('parsererror')) return null;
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
    function getProto(code) {
        return state.prototypes.find((p) => p.code === code) || null;
    }

    function deepClone(obj) {
        return JSON.parse(JSON.stringify(obj));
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
        return String(rawText).replace(/\{([^}]+)\}/g, (full, expr) => {
            const val = evalFormula(expr.trim(), params);
            return Number.isInteger(val) ? String(val) : String(Math.round(val * 100) / 100);
        });
    }

    function resolveBlockVisual(block) {
        const proto = getProto(block.component);
        const p = state.testParams;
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
        const isCustom = textParamKey ? Boolean(p.customFlags[textParamKey]) : false;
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
        const el = $('ps-status-msg');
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
        $('ps-dirty-dot').classList.toggle('d-none', !flag);
    }

    function pushHistory() {
        state.history.push(deepClone(state.blocks));
        if (state.history.length > 40) state.history.shift();
        $('ps-btn-undo').disabled = state.history.length === 0;
    }

    function undo() {
        if (!state.history.length) return;
        state.blocks = state.history.pop();
        state.selectedIndex = null;
        $('ps-btn-undo').disabled = state.history.length === 0;
        setDirty(true);
        renderAll();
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
        $('ps-btn-undo').disabled = true;
        setDirty(false);

        syncTestParamsFromLinkedCustomizer();
        renderAll();
    }

    function startNewPreset(copyFromCurrent = false) {
        if (copyFromCurrent) {
            state.currentPresetId = null;
            state.name = (state.name || 'פריסט') + ' (עותק)';
            state.blocks = deepClone(state.blocks);
            state.customizerIds = [];
        } else {
            state.currentPresetId = null;
            state.name = '';
            state.description = '';
            state.blocks = {face: [], sandwich: []};
            state.customizerIds = [];
        }
        state.selectedIndex = null;
        state.history = [];
        $('ps-btn-undo').disabled = true;
        setDirty(true);
        renderAll();
        $('ps-preset-name').focus();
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

    // ---------- Rendering UI ----------
    function renderPresetSelect() {
        const sel = $('ps-preset-select');
        sel.innerHTML = '';
        if (state.currentPresetId === null) {
            const opt = document.createElement('option');
            opt.value = '';
            opt.textContent = '— פריסט חדש (לא שמור) —';
            opt.selected = true;
            sel.appendChild(opt);
        }
        for (const p of state.presets) {
            const opt = document.createElement('option');
            opt.value = String(p.id);
            opt.textContent = p.name;
            if (p.id === state.currentPresetId) opt.selected = true;
            sel.appendChild(opt);
        }
        $('ps-preset-name').value = state.name;
        $('ps-preset-desc').value = state.description;
        $('ps-btn-delete-preset').disabled = state.currentPresetId === null;
    }

    function renderOverlayMenu() {
        const menu = $('ps-overlay-menu');
        menu.innerHTML = '';
        for (const p of state.presets) {
            if (p.id === state.currentPresetId) continue;
            const label = document.createElement('label');
            label.className = 'dropdown-item d-flex align-items-center gap-2 rounded small';
            label.style.cursor = 'pointer';
            const cb = document.createElement('input');
            cb.type = 'checkbox';
            cb.className = 'form-check-input m-0';
            cb.checked = state.overlayPresetIds.has(p.id);
            cb.addEventListener('change', () => {
                if (cb.checked) state.overlayPresetIds.add(p.id);
                else state.overlayPresetIds.delete(p.id);
                $('ps-overlay-count').textContent = String(state.overlayPresetIds.size);
                renderCanvases();
            });
            const span = document.createElement('span');
            span.textContent = p.name;
            label.append(cb, span);
            menu.appendChild(label);
        }
        $('ps-overlay-count').textContent = String(state.overlayPresetIds.size);
    }

    function renderCustomizerMenu() {
        const menu = $('ps-customizer-menu');
        menu.innerHTML = '';
        for (const c of state.customizers) {
            const label = document.createElement('label');
            label.className = 'dropdown-item d-flex align-items-center gap-2 rounded small';
            label.style.cursor = 'pointer';
            const cb = document.createElement('input');
            cb.type = 'checkbox';
            cb.className = 'form-check-input m-0';
            cb.checked = state.customizerIds.includes(c.id);
            cb.addEventListener('change', () => {
                if (cb.checked) {
                    if (!state.customizerIds.includes(c.id)) state.customizerIds.push(c.id);
                } else {
                    state.customizerIds = state.customizerIds.filter((id) => id !== c.id);
                }
                setDirty(true);
                $('ps-customizer-count').textContent = String(state.customizerIds.length);
                syncTestParamsFromLinkedCustomizer();
                renderTestParamsBar();
                renderCanvases();
            });
            const span = document.createElement('span');
            span.textContent = c.name;
            label.append(cb, span);
            menu.appendChild(label);
        }
        $('ps-customizer-count').textContent = String(state.customizerIds.length);
    }

    function createSwatchSvg(proto, width = 34, height = 22) {
        const svg = svgEl('svg', {
            viewBox: `0 0 ${width} ${height}`,
            width,
            height,
            class: 'flex-shrink-0 rounded border'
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
        const list = $('ps-proto-list');
        const sel = $('ps-f-component');
        list.innerHTML = '';
        sel.innerHTML = '';

        for (const p of state.prototypes) {
            const opt = document.createElement('option');
            opt.value = p.code;
            opt.textContent = `${p.name} [${p.code}]`;
            sel.appendChild(opt);

            const item = document.createElement('div');
            item.className = 'ps-proto-item' + (p.code === state.activeProtoCode ? ' active' : '');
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
                state.activeProtoCode = p.code;
                setTool('draw');
                renderPrototypesList();
            });
            list.appendChild(item);
        }
    }

    function renderLayersList() {
        const list = $('ps-layers-list');
        const blocks = state.blocks[state.activeView] || [];
        $('ps-active-view-label').textContent = state.activeView === 'face' ? 'פנים — Face' : 'חתך — Sandwich';
        $('ps-layers-count').textContent = String(blocks.length);
        list.innerHTML = '';

        const indexed = blocks.map((b, idx) => ({b, idx}))
            .sort((a, b) => Number(b.b.order ?? 10) - Number(a.b.order ?? 10));

        if (!indexed.length) {
            list.innerHTML = '<div class="text-muted small text-center py-2">אין בלוקים בתצוגה זו</div>';
            return;
        }

        for (const {b, idx} of indexed) {
            const proto = getProto(b.component);
            const row = document.createElement('div');
            row.className = 'ps-layer-item' + (state.selectedIndex === idx ? ' active' : '');

            const left = document.createElement('div');
            left.className = 'd-flex align-items-center gap-2 overflow-hidden';
            if (proto) left.appendChild(createSwatchSvg(proto, 20, 14));
            const title = document.createElement('span');
            title.className = 'text-truncate';
            title.textContent = b.text ? `${proto ? proto.name : b.component} (${b.text})` : (proto ? proto.name : b.component);
            left.appendChild(title);

            const right = document.createElement('span');
            right.className = 'text-muted font-monospace flex-shrink-0';
            right.style.fontSize = '0.72rem';
            right.textContent = `z:${b.order ?? 10}`;

            row.append(left, right);
            row.addEventListener('click', () => {
                state.selectedIndex = idx;
                setTool('select');
                renderAll();
            });
            list.appendChild(row);
        }
    }

    function renderTestParamsBar() {
        const container = $('ps-test-params-row');
        container.innerHTML = '';
        const linked = state.customizers.find((c) => state.customizerIds.includes(c.id));
        const metaMap = {};
        if (linked) {
            for (const prm of linked.params) metaMap[prm.key] = prm.label;
        }

        for (const key of ['p1', 'p2', 'p3', 'p4', 'p5']) {
            const col = document.createElement('div');
            col.className = 'col-6 col-md-4 col-xl';
            const labelText = metaMap[key] ? `${key} (${metaMap[key]})` : key;
            col.innerHTML = `
                <div class="d-flex align-items-center justify-content-between mb-1">
                    <label class="small text-truncate mb-0 fw-semibold" title="${escapeHtml(labelText)}" style="font-size:0.72rem;">${escapeHtml(labelText)}</label>
                    <input type="checkbox" class="form-check-input m-0" data-custom-flag="${key}" title="סמן כערך ששונה בהזמנה (טקסט אדום)" ${state.testParams.customFlags[key] ? 'checked' : ''}>
                </div>
                <input type="number" step="any" class="form-control form-control-sm font-monospace" data-test-param="${key}" value="${state.testParams[key]}">
            `;
            container.appendChild(col);
        }

        container.querySelectorAll('[data-test-param]').forEach((inp) => {
            inp.addEventListener('input', () => {
                const v = parseFloat(inp.value);
                state.testParams[inp.dataset.testParam] = Number.isFinite(v) ? v : 0;
                renderCanvases();
            });
        });
        container.querySelectorAll('[data-custom-flag]').forEach((cb) => {
            cb.addEventListener('change', () => {
                state.testParams.customFlags[cb.dataset.customFlag] = cb.checked;
                renderCanvases();
            });
        });
    }

    // ---------- SVG Canvas Rendering ----------
    function appendSvgBlock(parent, block, opts = {}) {
        const v = resolveBlockVisual(block);
        const g = svgEl('g', {
            class: opts.interactive ? 'ps-svg-block' : '',
            'data-block-idx': opts.interactive ? opts.idx : null,
            opacity: opts.overlayOpacity || null,
            'pointer-events': opts.interactive ? null : 'none',
        });

        if (v.fillType === 'PATTERN' && v.patternId) {
            g.appendChild(svgEl('rect', {
                x: v.x, y: v.y, width: v.w, height: v.h,
                fill: v.fillColor, opacity: v.opacity,
            }));
            g.appendChild(svgEl('rect', {
                x: v.x, y: v.y, width: v.w, height: v.h,
                fill: `url(#${v.patternId})`,
                stroke: v.borderColor,
                'stroke-width': v.borderWidth,
                'stroke-dasharray': v.borderDasharray || null,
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
            // Направляющая контура стандартной двери (0..80 × 0..200)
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
            // Зона сечения сэндвича (68..398 × 10..70)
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

            // 1. Полупрозрачная подложка из выбранных базовых пресетов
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

            // 2. Блоки редактируемого пресета
            const blocks = state.blocks[view] || [];
            const sorted = blocks.map((b, idx) => ({b, idx}))
                .sort((a, b) => Number(a.b.order ?? 10) - Number(b.b.order ?? 10));

            for (const {b, idx} of sorted) {
                appendSvgBlock(svg, b, {interactive: true, idx});
            }

            // 3. Рамка выделения и ручки
            if (state.activeView === view && state.selectedIndex !== null && blocks[state.selectedIndex]) {
                renderSelectionOverlay(svg, view, blocks[state.selectedIndex]);
            }

            // 4. Черновой прямоугольник в процессе рисования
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

        $('ps-json-preview').textContent = JSON.stringify(state.blocks, null, 2);
    }

    // ---------- Inspector ----------
    function renderInspector() {
        const blocks = state.blocks[state.activeView] || [];
        const b = state.selectedIndex !== null ? blocks[state.selectedIndex] : null;

        $('ps-inspector-empty').classList.toggle('d-none', Boolean(b));
        $('ps-inspector-form').classList.toggle('d-none', !b);
        $('ps-block-actions').classList.toggle('d-none', !b);

        if (!b) return;

        $('ps-f-component').value = b.component || '';
        $('ps-f-x').value = b.x ?? 0;
        $('ps-f-y').value = b.y ?? 0;
        $('ps-f-w').value = b.w ?? 0;
        $('ps-f-h').value = b.h ?? 0;
        $('ps-f-order').value = b.order ?? 10;
        $('ps-f-font-size').value = b.font_size ?? '';
        $('ps-f-text').value = b.text || '';
        $('ps-f-text-x').value = b.text_x ?? '';
        $('ps-f-text-y').value = b.text_y ?? '';
        $('ps-f-fill-color').value = b.fill_color || '';
        $('ps-f-text-color').value = b.text_color || '';
        $('ps-f-border-color').value = b.border_color || '';
        $('ps-f-border-width').value = b.border_width ?? '';
        $('ps-f-opacity').value = b.opacity ?? '';

        for (const field of ['x', 'y', 'w', 'h']) {
            const badge = document.querySelector(`[data-fx-for="${field}"]`);
            if (badge) badge.classList.toggle('d-none', !isFormula(b[field]));
        }
    }

    function setTool(tool) {
        state.tool = tool;
        $('ps-tool-select').className = 'btn ' + (tool === 'select' ? 'btn-primary' : 'btn-outline-primary');
        $('ps-tool-draw').className = 'btn ' + (tool === 'draw' ? 'btn-primary' : 'btn-outline-primary');
        renderCanvases();
    }

    function renderAll() {
        renderPresetSelect();
        renderOverlayMenu();
        renderCustomizerMenu();
        renderPrototypesList();
        renderLayersList();
        renderTestParamsBar();
        renderCanvases();
        renderInspector();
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
                return;
            }

            state.selectedIndex = null;
            renderLayersList();
            renderCanvases();
            renderInspector();
        });

        svg.addEventListener('pointermove', (e) => {
            const pt = clientToSvg(svg, e.clientX, e.clientY);
            $('ps-cursor-coords').textContent = `X: ${Math.round(pt.x)} , Y: ${Math.round(pt.y)}`;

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
                } else {
                    renderCanvases();
                }
            } else if (d.type === 'move' && !d.moved) {
                state.history.pop();
                $('ps-btn-undo').disabled = state.history.length === 0;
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

        $('ps-f-component').addEventListener('change', (e) => {
            pushHistory();
            updateSelected((b) => {
                b.component = e.target.value;
            }, true);
        });

        for (const key of ['x', 'y', 'w', 'h']) {
            const inp = $('ps-f-' + key);
            inp.addEventListener('focus', () => {
                state.lastFormulaInput = inp;
            });
            inp.addEventListener('input', () => {
                updateSelected((b) => {
                    b[key] = parseVal(inp.value);
                });
            });
        }

        $('ps-f-order').addEventListener('input', (e) => {
            updateSelected((b) => {
                b.order = Number(e.target.value || 10);
            }, true);
        });

        $('ps-f-font-size').addEventListener('input', (e) => {
            updateSelected((b) => {
                if (e.target.value === '') delete b.font_size;
                else b.font_size = Number(e.target.value);
            });
        });

        $('ps-f-text').addEventListener('input', (e) => {
            updateSelected((b) => {
                if (e.target.value) b.text = e.target.value;
                else delete b.text;
            }, true);
        });

        for (const coord of ['text_x', 'text_y']) {
            const inp = $('ps-f-' + coord.replace('_', '-'));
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

        $('ps-btn-reset-text-pos').addEventListener('click', () => {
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
            $(id).addEventListener('input', (e) => {
                updateSelected((b) => {
                    const v = e.target.value.trim();
                    if (v) b[key] = v;
                    else delete b[key];
                });
            });
        }

        for (const [id, key] of [['ps-f-border-width', 'border_width'], ['ps-f-opacity', 'opacity']]) {
            $(id).addEventListener('input', (e) => {
                updateSelected((b) => {
                    if (e.target.value === '') delete b[key];
                    else b[key] = Number(e.target.value);
                });
            });
        }

        document.querySelectorAll('[data-insert-var]').forEach((btn) => {
            btn.addEventListener('click', () => {
                const target = state.lastFormulaInput || $('ps-f-h');
                const v = btn.dataset.insertVar;
                const pos = target.selectionStart ?? target.value.length;
                target.value = target.value.slice(0, pos) + v + target.value.slice(target.selectionEnd ?? pos);
                target.focus();
                target.dispatchEvent(new Event('input'));
            });
        });

        document.querySelectorAll('[data-insert-text]').forEach((btn) => {
            btn.addEventListener('click', () => {
                const target = $('ps-f-text');
                const v = btn.dataset.insertText;
                const pos = target.selectionStart ?? target.value.length;
                target.value = target.value.slice(0, pos) + v + target.value.slice(target.selectionEnd ?? pos);
                target.focus();
                target.dispatchEvent(new Event('input'));
            });
        });

        $('ps-btn-dup-block').addEventListener('click', duplicateSelectedBlock);
        $('ps-btn-del-block').addEventListener('click', deleteSelectedBlock);
        $('ps-btn-edit-selected-proto').addEventListener('click', () => {
            const p = getProto($('ps-f-component').value);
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
    let protoModal = null;

    function initProtoModal() {
        const modalEl = $('psProtoModal');
        if (window.bootstrap) {
            protoModal = new window.bootstrap.Modal(modalEl);
        }

        const previewInputs = [
            'ps-p-fill-type', 'ps-p-pattern-svg', 'ps-p-fill-color',
            'ps-p-border-color', 'ps-p-text-color', 'ps-p-border-width',
            'ps-p-opacity', 'ps-p-font-size', 'ps-p-name',
        ];
        for (const id of previewInputs) {
            const el = $(id);
            if (!el) continue;
            el.addEventListener('input', updateProtoPreview);
            el.addEventListener('change', updateProtoPreview);
        }

        $('ps-btn-new-proto').addEventListener('click', () => openProtoModal(null));
        $('ps-btn-save-proto').addEventListener('click', savePrototype);
    }

    function openProtoModal(proto) {
        $('ps-p-error').classList.add('d-none');
        $('psProtoModalTitle').textContent = proto ? `עריכת חומר: ${proto.name}` : 'חומר (אב טיפוס) חדש';
        $('ps-p-id').value = proto ? String(proto.id) : '';
        $('ps-p-name').value = proto ? proto.name : '';
        $('ps-p-code').value = proto ? proto.code : '';
        $('ps-p-fill-type').value = proto ? proto.fill_type : 'SOLID';
        $('ps-p-pattern-svg').value = proto ? (proto.pattern_svg || '') : '';
        $('ps-p-fill-color').value = proto ? proto.fill_color : '#fab005';
        $('ps-p-border-color').value = proto ? proto.border_color : '#000000';
        $('ps-p-text-color').value = proto ? proto.default_text_color : '#000000';
        $('ps-p-border-width').value = proto ? proto.border_width : 1;
        $('ps-p-opacity').value = proto ? proto.opacity : 1;
        $('ps-p-font-size').value = proto ? proto.default_font_size : 11;
        updateProtoPreview();
        if (protoModal) protoModal.show();
    }

    function updateProtoPreview() {
        const fillType = $('ps-p-fill-type').value;
        const patternTextarea = $('ps-p-pattern-svg');
        patternTextarea.disabled = fillType !== 'PATTERN';

        const svg = $('ps-p-preview');
        svg.innerHTML = '';

        const fillColor = $('ps-p-fill-color').value;
        const borderColor = $('ps-p-border-color').value;
        const borderWidth = Number($('ps-p-border-width').value || 1);
        const opacity = Number($('ps-p-opacity').value || 1);
        const rawPatternSvg = patternTextarea.value.trim();
        const textColor = $('ps-p-text-color').value;
        const fontSize = Number($('ps-p-font-size').value || 11);

        let renderedPattern = false;
        if (fillType === 'PATTERN' && rawPatternSvg) {
            const livePatId = 'ps_modal_live_pat';
            const markup = normalizePatternSvg(rawPatternSvg, livePatId);
            const patNode = parseSvgPatternNode(markup);
            if (patNode) {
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
        t.textContent = $('ps-p-name').value || 'דוגמה';
        svg.appendChild(t);
    }

    async function savePrototype() {
        const errEl = $('ps-p-error');
        errEl.classList.add('d-none');

        const payload = {
            id: $('ps-p-id').value ? Number($('ps-p-id').value) : null,
            name: $('ps-p-name').value.trim(),
            code: $('ps-p-code').value.trim(),
            fill_type: $('ps-p-fill-type').value,
            pattern_svg: $('ps-p-pattern-svg').value.trim(),
            fill_color: $('ps-p-fill-color').value,
            border_color: $('ps-p-border-color').value,
            border_width: $('ps-p-border-width').value,
            opacity: $('ps-p-opacity').value,
            default_text_color: $('ps-p-text-color').value,
            default_font_size: $('ps-p-font-size').value,
        };

        try {
            const resp = await fetch(SAVE_PROTO_URL, {
                method: 'POST',
                headers: {'Content-Type': 'application/json', 'X-CSRFToken': CSRF_TOKEN},
                body: JSON.stringify(payload),
            });
            const data = await resp.json();
            if (!resp.ok || !data.ok) {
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
            if (protoModal) protoModal.hide();
            renderAll();
            setStatus(`החומר "${saved.name}" נשמר.`);
        } catch {
            errEl.textContent = 'שגיאת תקשורת עם השרת.';
            errEl.classList.remove('d-none');
        }
    }

    // ---------- Preset Save / Delete API ----------
    async function saveCurrentPreset() {
        const name = $('ps-preset-name').value.trim();
        if (!name) {
            setStatus('יש להזין שם לפריסט.', true);
            $('ps-preset-name').focus();
            return;
        }

        const payload = {
            id: state.currentPresetId,
            name,
            description: $('ps-preset-desc').value.trim(),
            blocks_config: state.blocks,
            customizer_ids: state.customizerIds,
        };

        try {
            const resp = await fetch(SAVE_PRESET_URL, {
                method: 'POST',
                headers: {'Content-Type': 'application/json', 'X-CSRFToken': CSRF_TOKEN},
                body: JSON.stringify(payload),
            });
            const data = await resp.json();
            if (!resp.ok || !data.ok) {
                setStatus(data.error || 'שגיאה בשמירת הפריסט.', true);
                return;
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
            state.description = saved.description;
            state.blocks = deepClone(saved.blocks_config);
            state.customizerIds = [...saved.customizer_ids];
            setDirty(false);
            renderAll();
            setStatus(`הפריסט "${saved.name}" נשמר בהצלחה.`);
        } catch {
            setStatus('שגיאת תקשורת עם השרת.', true);
        }
    }

    async function deleteCurrentPreset() {
        if (state.currentPresetId === null) return;
        if (!window.confirm(`למחוק לצמיתות את הפריסט "${state.name}"?`)) return;

        const url = DELETE_PRESET_URL_TPL.replace('999999', String(state.currentPresetId));
        try {
            const resp = await fetch(url, {
                method: 'POST',
                headers: {'X-CSRFToken': CSRF_TOKEN},
            });
            const data = await resp.json();
            if (!resp.ok || !data.ok) {
                setStatus('לא ניתן למחוק את הפריסט.', true);
                return;
            }
            state.presets = state.presets.filter((p) => p.id !== state.currentPresetId);
            state.overlayPresetIds.delete(state.currentPresetId);
            if (state.presets.length) loadPresetById(state.presets[0].id);
            else startNewPreset(false);
            setStatus('הפריסט נמחק.');
        } catch {
            setStatus('שגיאת תקשורת עם השרת.', true);
        }
    }

    // ---------- Toolbar & Keyboard ----------
    function bindToolbar() {
        $('ps-preset-select').addEventListener('change', (e) => {
            const id = Number(e.target.value);
            if (!id) return;
            if (state.dirty && !window.confirm('יש שינויים שלא נשמרו. להמשיך?')) {
                renderPresetSelect();
                return;
            }
            loadPresetById(id);
        });

        $('ps-btn-new').addEventListener('click', () => startNewPreset(false));
        $('ps-btn-duplicate').addEventListener('click', () => startNewPreset(true));
        $('ps-btn-delete-preset').addEventListener('click', deleteCurrentPreset);
        $('ps-btn-save').addEventListener('click', saveCurrentPreset);
        $('ps-btn-undo').addEventListener('click', undo);

        $('ps-tool-select').addEventListener('click', () => setTool('select'));
        $('ps-tool-draw').addEventListener('click', () => setTool('draw'));

        $('ps-grid-snap').addEventListener('change', (e) => {
            state.gridSnap = Number(e.target.value);
        });

        $('ps-preset-name').addEventListener('input', (e) => {
            state.name = e.target.value;
            setDirty(true);
        });
        $('ps-preset-desc').addEventListener('input', (e) => {
            state.description = e.target.value;
            setDirty(true);
        });

        $('ps-test-W').addEventListener('input', (e) => {
            state.testParams.W = Number(e.target.value || 80);
            renderCanvases();
        });
        $('ps-test-H').addEventListener('input', (e) => {
            state.testParams.H = Number(e.target.value || 210);
            renderCanvases();
        });

        document.addEventListener('keydown', (e) => {
            const tag = (e.target && e.target.tagName || '').toLowerCase();
            const isTyping = tag === 'input' || tag === 'textarea' || tag === 'select';

            if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') {
                e.preventDefault();
                saveCurrentPreset();
                return;
            }
            if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'z' && !isTyping) {
                e.preventDefault();
                undo();
                return;
            }
            if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'd' && !isTyping) {
                e.preventDefault();
                duplicateSelectedBlock();
                return;
            }
            if (isTyping) return;

            if (e.key === 'Delete' || e.key === 'Backspace') {
                e.preventDefault();
                deleteSelectedBlock();
            } else if (e.key.toLowerCase() === 'v') {
                setTool('select');
            } else if (e.key.toLowerCase() === 'r') {
                setTool('draw');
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
    }

    function escapeHtml(s) {
        return String(s).replace(/[&<>"']/g, (c) => ({
            '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
        }[c]));
    }

    // ---------- Boot ----------
    setupCanvasEvents('face');
    setupCanvasEvents('sandwich');
    bindInspector();
    bindToolbar();
    initProtoModal();

    if (BOOT.initial_preset_id) {
        loadPresetById(BOOT.initial_preset_id);
    } else if (state.presets.length) {
        loadPresetById(state.presets[0].id);
    } else {
        startNewPreset(false);
    }
})();