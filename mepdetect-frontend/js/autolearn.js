/* Authenticated project workspace for the existing MEPdetect administration shell. */
(() => {
    'use strict';
    const byId = name => document.getElementById('al-' + name);
    const node = (tag, text) => {
        const el = document.createElement(tag);
        if (text != null) el.textContent = String(text);
        return el;
    };
    const addButton = (text, action) => {
        const el = node('button', text);
        el.type = 'button';
        el.className = 'btn btn-sm';
        el.onclick = () => perform(action);
        return el;
    };
    let project = '', state, busy = false, pageIndex = 0, generation = 0, refreshTimer;
    const selected = new Set();
    const objectUrls = new Set();
    const empty = '-';
    function message(text, error = false) {
        byId('status').textContent = text;
        byId('status').dataset.error = String(error);
    }
    async function request(route, method = 'GET', payload, image = false) {
        const upload = payload instanceof FormData;
        const headers = { Authorization: 'Bearer ' + authToken };
        if (payload && !upload) headers['Content-Type'] = 'application/json';
        const res = await fetch(API_BASE + '/admin/autolearn/' + route + '?project=' + encodeURIComponent(project), {
            method, headers, cache: 'no-store',
            body: upload ? payload : payload && JSON.stringify(payload)
        });
        if (!res.ok) {
            const error = await res.json().catch(() => ({}));
            const detail = typeof error.detail === 'string' ? error.detail : (error.detail || []).map?.(x => x.msg).join(', ');
            throw Error(detail || 'Request failed (' + res.status + ')');
        }
        return image ? res.blob() : res.json();
    }
    async function perform(action) {
        if (busy) return;
        busy = true;
        clearTimeout(refreshTimer);
        const workspace = byId('workspace');
        workspace.inert = true;
        byId('open').inert = true;
        try { await action(); }
        catch (error) { message(error.message, true); }
        finally {
            workspace.inert = false;
            byId('open').inert = false;
            busy = false;
            if (state?.jobs.some(j => ['queued', 'running', 'training'].includes(j.status)) &&
                !document.getElementById('section-autolearn').style.display.match(/none/)) {
                refreshTimer = setTimeout(() => perform(load), 5000);
            }
        }
    }
    function table(host, headers, rows, noData) {
        host.replaceChildren();
        if (!rows.length) { host.append(node('p', noData)); return; }
        const el = node('table'); el.className = 'table';
        const tr = el.createTHead().insertRow();
        headers.forEach(h => tr.append(node('th', h)));
        const body = el.createTBody();
        rows.forEach(cells => {
            const row = body.insertRow();
            cells.forEach(value => {
                const cell = row.insertCell();
                if (value instanceof Node) cell.append(value);
                else cell.textContent = value ?? empty;
            });
        });
        host.append(el);
    }
    function options(select, items) {
        const current = select.value;
        select.replaceChildren(...items.map(([key, label]) => new Option(label, key)));
        if (Array.from(select.options).some(o => o.value === current)) select.value = current;
        refine(select);
    }
    // A search box over a long list: typing hides the options without every typed word
    // and picks the first one left. "All" (an empty value) is never hidden.
    const searches = new Map();
    function refine(select) {
        const words = (searches.get(select)?.value || '').toLowerCase().split(/\s+/).filter(Boolean);
        for (const option of select.options) {
            const text = option.text.toLowerCase();
            option.hidden = option.value !== '' && !words.every(word => text.includes(word));
        }
        return words.length > 0;
    }
    function searchable(select) {
        const box = node('input');
        box.type = 'search'; box.placeholder = 'Type to search'; box.autocomplete = 'off';
        box.setAttribute('aria-label', 'Search ' + (select.getAttribute('aria-label') || select.closest('label')?.firstChild?.textContent || 'list'));
        searches.set(select, box);
        select.before(box);
        const choose = () => {
            if (!refine(select)) return;
            const first = [...select.options].find(o => !o.hidden && o.value !== '');
            if (first && first.value !== select.value) {
                select.value = first.value;
                select.dispatchEvent(new Event('change'));
            }
        };
        box.oninput = choose;
        box.onkeydown = e => { if (e.key === 'Enter') { e.preventDefault(); choose(); } };
    }
    function cleanupImages() {
        generation++;
        objectUrls.forEach(url => URL.revokeObjectURL(url));
        objectUrls.clear();
    }
    async function thumbnail(id, img, epoch) {
        try {
            const blob = await request('images/' + encodeURIComponent(id), 'GET', null, true);
            if (epoch !== generation) return;
            const url = URL.createObjectURL(blob); objectUrls.add(url); img.src = url;
        } catch { if (epoch === generation) img.alt += ' (unavailable)'; }
    }
    const kind = () => byId('kind').value;
    // Gallery filters: drawing, sheet, description and status. Each list offers only
    // values found under the filters before it, and "All" (an empty value).
    const FILTERS = ['drawing', 'page', 'name', 'status'];
    let shownRows = [];
    const facet = {
        drawing: entry => entry.drawing_id || '',
        page: entry => String(entry.page ?? ''),
        name: entry => entry.description || state.symbols.find(s => s.id === entry.symbol_id)?.description || '',
        status: entry => entry.status || '',
    };
    function filtered() {
        const items = kind() === 'symbol' ? state.symbols : state.candidates;
        const drawings = new Map(state.drawings.map(d => [d.id, d.name]));
        const labels = {
            drawing: value => drawings.get(value) || value || 'none',
            page: value => 'Sheet ' + value,
            name: value => value || 'Unidentified symbol',
            status: value => value || 'none',
        };
        let rows = items;
        for (const key of FILTERS) {
            const select = byId('f-' + key), counts = new Map();
            for (const row of rows) counts.set(facet[key](row), (counts.get(facet[key](row)) || 0) + 1);
            const values = [...counts.keys()].sort((a, b) => key === 'page' ? Number(a) - Number(b) :
                labels[key](a).localeCompare(labels[key](b)));
            const current = select.value;
            select.replaceChildren(new Option('All (' + rows.length + ')', ''),
                ...values.map(v => new Option(labels[key](v) + ' (' + counts.get(v) + ')', '=' + v)));
            select.value = values.includes(current.slice(1)) ? current : '';
            refine(select);
            if (select.value) rows = rows.filter(row => '=' + facet[key](row) === select.value);
        }
        return rows;
    }
    function selection(rows) {
        // Only what the filters show can be selected, so a review never reaches hidden rows.
        const shown = new Set(rows.map(row => row.id));
        for (const id of [...selected]) if (!shown.has(id)) selected.delete(id);
        shownRows = rows;
    }
    function gallery() {
        delete byId('gallery').dataset.signature;
        cleanupImages();
        const host = byId('gallery');
        byId('variant').hidden = kind() !== 'candidate';
        const items = filtered();
        selection(items);
        const symbols = new Map(state.symbols.map(s => [s.id, s]));
        pageIndex = Math.max(0, Math.min(pageIndex, Math.ceil(items.length / 8) - 1));
        host.replaceChildren();
        for (const entry of items.slice(pageIndex * 8, pageIndex * 8 + 8)) {
            const box = node('article'); box.className = 'al-entry';
            const pictures = node('div'); pictures.className = 'al-pictures';
            const refs = kind() === 'symbol' ? [[entry.id, 'Legend']] : [[entry.symbol_id, 'Legend'], [entry.id, 'Detection']];
            for (const [id, title] of refs) {
                if (!id) continue;
                const fig = node('figure'), img = node('img');
                img.alt = title; fig.append(img, node('figcaption', title)); pictures.append(fig);
                thumbnail(id, img, generation);
            }
            const label = node('label');
            const checkbox = node('input'); checkbox.type = 'checkbox'; checkbox.checked = selected.has(entry.id);
            checkbox.onchange = () => {
                if (checkbox.checked) selected.add(entry.id); else selected.delete(entry.id);
                reviewControls();
            };
            label.append(checkbox, node('span', entry.description || symbols.get(entry.symbol_id)?.description || 'Unidentified symbol'));
            const score = entry.score ?? entry.confidence;
            const links = node('div'); links.className = 'al-actions';
            // Open the sheet at the entry's box: the legend row for a reference,
            // the plan location for a detection, and its legend reference.
            const sources = kind() === 'symbol' ? [[entry, 'Show in drawing']] :
                [[entry, 'Show in drawing'], [symbols.get(entry.symbol_id), 'Show legend']];
            for (const [target, title] of sources) {
                if (target && locate(target)) links.append(addButton(title, () => showInDrawing(target)));
            }
            box.append(pictures, label,
                node('small', 'Class ' + (state.classes[entry.class_id] ?? 'unassigned')),
                node('small', [entry.status, entry.method, Number.isFinite(score) ? 'score ' + score.toFixed(3) : '', 'p. ' + entry.page].filter(Boolean).join(' | ')),
                links);
            host.append(box);
        }
        if (!items.length) host.append(node('p', 'No entries in this project.'));
        const pager = byId('pagination'); pager.replaceChildren();
        if (items.length > 8) {
            const prev = addButton('Previous', () => { pageIndex--; gallery(); });
            const next = addButton('Next', () => { pageIndex++; gallery(); });
            prev.disabled = pageIndex === 0; next.disabled = (pageIndex + 1) * 8 >= items.length;
            pager.append(prev, node('span', (pageIndex + 1) + ' / ' + Math.ceil(items.length / 8)), next);
        }
        reviewControls();
    }
    function reviewControls() {
        byId('selection').textContent = selected.size + ' of ' + shownRows.length + ' selected';
        const form = byId('review');
        form.querySelector('[value=APPROVED]').disabled = !selected.size || !state.classes.length;
        form.querySelector('[value=REJECTED]').disabled = !selected.size;
    }
    function drawModels() {
        const metrics = ['map50', 'map50_95', 'precision', 'recall', 'count_wape'];
        const rows = state.models.map(m => {
            const action = node('div');
            if (!m.active && m.gate?.eligible && m.baseline_id === state.active) {
                action.append(addButton('Activate for project', () => mutate('models/' + m.id + '/activate', {})));
            } else if (m.gate && !m.active) {
                action.textContent = m.gate.reasons.join(', ') || 'Re-evaluation required';
            }
            const reference = m.baseline_metrics?.map50_95;
            return [m.id, m.created, m.active ? 'Active' : m.origin,
                ...metrics.map(metric => m.metrics?.[metric]?.toFixed(4) ?? empty),
                reference?.toFixed(4) ?? empty, action];
        });
        byId('rollback').disabled = !state.can_rollback || !state.enabled;
        table(byId('models'), ['Version', 'Created', 'State', 'mAP50', 'mAP50-95', 'Precision', 'Recall',
            'Count WAPE', 'Baseline mAP50-95', 'Decision'], rows, 'No model versions recorded.');
        const chart = byId('chart'); chart.replaceChildren();
        const models = state.models.filter(m => Number.isFinite(m.metrics?.map50));
        if (!models.length) return;
        chart.className = 'al-performance';
        chart.append(node('h3', 'mAP50 by version'));
        for (const m of models) {
            const row = node('div'), bar = node('meter');
            bar.min = 0; bar.max = 1; bar.value = m.metrics.map50; bar.setAttribute('aria-label', 'mAP50');
            row.append(node('span', m.id.slice(0, 10)), bar, node('span', m.metrics.map50.toFixed(3))); chart.append(row);
        }
    }
    async function load() {
        const data = await request('state');
        state = data;
        byId('workspace').hidden = false;
        const policy = byId('policy');
        if (!policy.dataset.dirty) {
            for (const name of ['schedule_hours', 'min_new_symbols']) policy.elements[name].value = state[name];
            for (const name of ['on_new_class', 'auto_promote']) policy.elements[name].checked = state[name];
        }
        const counts = new Map();
        for (const item of state.candidates) {
            if (['APPROVED', 'AUTO_ACCEPTED'].includes(item.status)) {
                const name = state.classes[item.class_id];
                counts.set(name, (counts.get(name) || 0) + 1);
            }
        }
        byId('summary').textContent = state.symbols.length + ' references | ' + state.candidates.length +
            ' proposals | ' + state.reviewed + ' reviewed | Accepted counts by class across imported drawings: ' +
            (Array.from(counts, ([key, n]) => key + ' ' + n).join(', ') || 'none');
        byId('project-title').textContent = 'Project ' + project;
        byId('toggle').textContent = state.enabled ? 'Turn learning off' : 'Turn learning on';
        const classText = byId('taxonomy').elements.classes;
        if (classText !== document.activeElement && classText.dataset.dirty !== 'true') classText.value = state.classes.join('\n');
        options(byId('review').elements.class_id, state.classes.map((name, i) => [String(i), i + ' | ' + name]));
        const names = byId('legend-names');
        names.replaceChildren(...[...new Set(state.symbols.map(x => x.description).filter(Boolean))].sort()
            .map(name => { const o = node('option'); o.value = name; return o; }));
        table(byId('drawings'), ['Drawing', 'Revision', 'Pages', 'Actions', 'Extraction notes'], state.drawings.map(d => {
            const actions = node('div'); actions.className = 'al-actions';
            actions.append(addButton('Extract legends', () => mutate('drawings/' + d.id + '/extract', {regions: []})));
            if (d.pages?.length) {
                const page = node('select'); page.setAttribute('aria-label', 'Page of ' + d.name);
                options(page, d.pages.map((p, i) => [String(i), 'Page ' + p.page]));
                actions.append(addButton('Takeoff JSON', async () => {
                    const takeoff = await request('drawings/' + d.id + '/takeoff');
                    const link = node('a');
                    link.href = URL.createObjectURL(new Blob([JSON.stringify(takeoff, null, 2)], {type:'application/json'}));
                    link.download = d.id + '-takeoff.json';
                    link.click();
                    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
                }));
                actions.append(page, addButton('Select region', () => region(d, d.pages[Number(page.value)])));
            }
            return [d.name, d.revision, d.pages?.length, actions, (d.warnings || []).join(' | ')];
        }), 'No drawings imported.');
        const visible = kind() === 'candidate' ? state.candidates : state.symbols;
        const signature = JSON.stringify([project, kind(), pageIndex, visible.map(row => [row.id, row.version])]);
        if (byId('gallery').dataset.signature !== signature) {
            gallery();
            byId('gallery').dataset.signature = signature;
        } else reviewControls();
        table(byId('datasets'), ['Dataset', 'Tiles', 'Size', 'Seed', 'Negative tiles', 'Instances by class'], state.datasets.map(d => [
            d.id, d.count, d.size, d.seed, d.negatives,
            Object.entries(d.distribution || {}).map(([id,n]) => (state.classes[id] ?? id) + ' (' + n + ')').join(', ')
        ]), 'No generated datasets.');
        options(byId('train').elements.dataset_id, state.datasets.map(d => [d.id, d.id]));
        const compatible = state.corpora.filter(c => JSON.stringify(c.classes) === JSON.stringify(state.classes));
        options(byId('train').elements.corpus_id, compatible.map(c => [c.id,
            c.id.slice(0, 10) + (c.verified ? ' - verified' : ' - experimental')]));
        byId('train').querySelector('button').disabled = !state.datasets.length || !compatible.length || !state.enabled;
        byId('prerequisites').textContent = compatible.length ? 'Validation is separate from the protected test set.' :
            'An operator must import an independent evaluation corpus with the current class IDs before training.';
        const mem = x => x == null ? empty : (x / 1024 ** 3).toFixed(1) + ' GiB';
        const r = state.resources || {};
        byId('resources').textContent = [
            'CPU cores ' + (r.cpu_count ?? empty), 'Available RAM ' + mem(r.ram_available_bytes),
            'Disk free ' + mem(r.disk_free_bytes), 'GPU ' + (r.gpu || empty),
            'CUDA ' + (r.cuda || empty), 'VRAM ' + mem(r.vram_bytes)
        ].join(' | ');
        table(byId('jobs'), ['Job', 'Operation', 'Status', 'Progress', 'Error', 'Controls'], state.jobs.map(j => {
            const actions = node('div'); actions.className = 'al-actions';
            const controls = j.status === 'paused' ? ['resume', 'cancel'] :
                ['queued', 'running', 'training'].includes(j.status) ? ['pause', 'cancel'] : [];
            for (const control of controls) actions.append(addButton(control, () => mutate('jobs/' + j.id + '/' + control, {})));
            return [j.id, j.kind, j.status, j.progress == null ? empty : j.progress + '%', j.error, actions];
        }), 'No queued jobs.');
        drawModels();
        // Saved regions change when an extraction finishes.
        if (preview) render();
        table(byId('audit'), ['Time', 'Action', 'Details'], state.audit.map(e =>
            [e.created || e.timestamp, e.action || e.event, typeof e.detail === 'object' ? JSON.stringify(e.detail) : e.detail]),
            'No audit events.');
    }
    async function mutate(route, payload, method = 'POST') {
        await request(route, method, payload);
        await load();
        message('Project updated.');
    }
    async function open() {
        if (!byId('open').reportValidity()) return;
        const next = byId('open').elements.project.value.trim();
        if (next !== project) {
            project = next; state = undefined; selected.clear(); pageIndex = 0;
            delete byId('gallery').dataset.signature;
            cleanupImages(); closeRegion(); byId('workspace').hidden = true;
            byId('taxonomy').elements.classes.dataset.dirty = 'false';
            delete byId('policy').dataset.dirty;
            byId('import').reset();
        }
        await load(); message('Project loaded.');
    }
    window.openAutolearn = () => perform(open);
    function onSubmit(id, action) {
        byId(id).onsubmit = event => { event.preventDefault(); perform(() => action(event, byId(id))); };
    }
    onSubmit('open', open);
    byId('policy').oninput = e => { e.currentTarget.dataset.dirty = 'true'; };
    onSubmit('policy', async (_, form) => {
        await mutate('settings', {enabled: state.enabled, classes: state.classes,
            schedule_hours: Number(form.elements.schedule_hours.value),
            min_new_symbols: Number(form.elements.min_new_symbols.value),
            on_new_class: form.elements.on_new_class.checked, auto_promote: form.elements.auto_promote.checked}, 'PUT');
        delete form.dataset.dirty;
    });
    byId('rollback').onclick = () => perform(() => mutate('rollback', {}));
    byId('toggle').onclick = () => perform(() => mutate('settings', {enabled: !state.enabled, classes: state.classes}, 'PUT'));
    byId('taxonomy').elements.classes.oninput = e => e.target.dataset.dirty = 'true';
    onSubmit('taxonomy', async (_, form) => {
        const classes = form.elements.classes.value.split(/\r?\n/).map(x => x.trim());
        if (classes.some(x => !x) || new Set(classes).size !== classes.length) throw Error('Use unique, nonempty class names.');
        if (state.classes.some((name, i) => classes[i] !== name)) throw Error('Preserve existing class IDs. Append new classes at the end.');
        await mutate('settings', {enabled: state.enabled, classes}, 'PUT');
        form.elements.classes.dataset.dirty = 'false';
    });
    onSubmit('import', async (_, form) => {
        if (!form.elements.authorized.checked) throw Error('Training permission required.');
        const data = new FormData(form); data.set('authorized', 'true');
        await mutate('drawings', data); form.reset();
    });
    byId('kind').onchange = () => { byId('review').elements.variant.checked = false; selected.clear(); pageIndex = 0; gallery(); };
    for (const key of FILTERS) byId('f-' + key).onchange = () => { pageIndex = 0; gallery(); };
    searchable(byId('f-name'));
    searchable(byId('review').elements.class_id);
    byId('select-shown').onclick = () => { shownRows.forEach(row => selected.add(row.id)); gallery(); };
    byId('clear-selection').onclick = () => { selected.clear(); gallery(); };
    onSubmit('review', async (event, form) => {
        const status = event.submitter.value;
        const class_id = status === 'APPROVED' ? Number(form.elements.class_id.value) : null;
        await mutate('review', {kind: kind(), ids: [...selected], status, class_id,
            save_variant: kind() === 'candidate' && form.elements.variant.checked});
        form.elements.variant.checked = false;
        selected.clear(); gallery();
    });
    onSubmit('generate', (_, form) => mutate('generate', Object.fromEntries([...new FormData(form)].map(([k,v]) => [k, Number(v)]))));
    onSubmit('train', (_, form) => mutate('train', {dataset_id: form.elements.dataset_id.value, epochs: Number(form.elements.epochs.value), corpus_id: form.elements.corpus_id.value, trials: Number(form.elements.trials.value)}));
    // Region marking. Each extraction searches every sheet again, so regions are
    // collected in a list and sent together: new references, exclusions and the
    // saved regions to remove.
    let preview, start, end, drawing, selectedPage, focus, pending = [], removals = [];
    // Description help: a suggestion read beside the symbol, or text picked with a box.
    // textBox is where that description is written on the sheet.
    let picking, held, suggested = '', textBox = null;
    // A reference being corrected: {source: 'auto' | 'saved', page, bbox, description}.
    let editing;
    const canvas = byId('canvas'), ctx = canvas.getContext('2d');
    const tones = {symbol: '#15803d', exclude: '#b91c1c', pending: '#1952cf', removed: '#94a3b8', focus: '#ea580c',
        proposal: '#7c3aed', accepted: '#0d9488', rejected: '#94a3b8', reference: '#15803d', text: '#0891b2'};
    const same = (a, b) => a.page === b.page && a.bbox.every((v, i) => Math.abs(v - b.bbox[i]) < 0.01);
    const saved = () => state?.drawings.find(d => d.id === drawing?.id)?.marked_regions || [];
    const extracting = () => (state?.jobs || []).some(j => j.kind === 'extract' && ['queued', 'running'].includes(j.status));
    function closeRegion() {
        preview?.close(); preview = start = end = drawing = selectedPage = focus = picking = held = editing = undefined;
        suggested = ''; textBox = null; byId('pick-text').classList.remove('btn-primary');
        byId('editing').hidden = true;
        pending = []; removals = [];
        canvas.width = canvas.height = 1; byId('region-panel').hidden = true; byId('region-list').replaceChildren();
    }
    async function region(d, page) {
        const keep = drawing?.id === d.id ? [pending, removals] : [[], []];
        closeRegion();
        [pending, removals] = keep;
        preview = await createImageBitmap(await request('images/' + page.id, 'GET', null, true));
        drawing = d; selectedPage = page;
        canvas.width = preview.width; canvas.height = preview.height;
        zoom(); render();
        byId('region-panel').hidden = false;
        byId('region-panel').scrollIntoView({block: 'start'});
    }
    // Legend symbols are a few pixels wide at fit-to-width. Scaling the canvas
    // in CSS keeps point() correct: it reads the displayed box.
    function zoom() {
        const factor = Number(byId('zoom').value) || 1;
        canvas.style.maxWidth = factor > 1 ? 'none' : '';
        canvas.style.width = factor > 1 ? factor * 100 + '%' : '';
    }
    byId('zoom').onchange = () => { zoom(); if (preview) render(); };
    byId('show-proposals').onchange = () => { if (preview) render(); };
    function toPage([x, y]) {
        const [x0, y0, x1, y1] = selectedPage.extent;
        return [x0 + x * (x1 - x0), selectedPage.coordinate_system === 'cad_world' ? y1 - y * (y1 - y0) : y0 + y * (y1 - y0)];
    }
    function toCanvas(bbox) {
        const [x0, y0, x1, y1] = selectedPage.extent, cad = selectedPage.coordinate_system === 'cad_world';
        const xs = [bbox[0], bbox[2]].map(x => (x - x0) / (x1 - x0) * canvas.width);
        const ys = [bbox[1], bbox[3]].map(y => (cad ? (y1 - y) : (y - y0)) / (y1 - y0) * canvas.height);
        return [Math.min(...xs), Math.min(...ys), Math.abs(xs[1] - xs[0]), Math.abs(ys[1] - ys[0])];
    }
    function render() {
        ctx.drawImage(preview, 0, 0);
        // 1.5 screen pixels at any zoom: thick canvas strokes hide small symbols.
        const width = 1.5 * canvas.width / (canvas.clientWidth || canvas.width);
        // Proposals first, so marked regions stay on top where they overlap.
        const proposals = byId('show-proposals').checked ? state.candidates.filter(c =>
            c.drawing_id === drawing.id && c.bbox).map(c => [c,
            ['APPROVED', 'AUTO_ACCEPTED'].includes(c.status) ? 'accepted' : c.status === 'REJECTED' ? 'rejected' : 'proposal']) : [];
        const dropped = r => pending.some(k => k.kind === 'drop' && same(k, r));
        const rows = proposals.concat(references().map(r => [r, dropped(r) ? 'removed' : 'reference']))
            .concat(saved().map(r => [r, removals.some(k => same(k, r)) || r.kind === 'drop' ? 'removed' : r.kind]))
            .concat(pending.map(r => [r, r.kind === 'drop' ? 'removed' : 'pending']));
        for (const [r, tone] of rows) {
            if (r.page !== selectedPage.page) continue;
            ctx.setLineDash(['removed', 'rejected'].includes(tone) ? [width * 3, width * 2] : []);
            ctx.strokeStyle = tones[tone]; ctx.lineWidth = width;
            ctx.strokeRect(...toCanvas(r.bbox));
        }
        if (focus?.page === selectedPage.page) {
            // Highlight with a halo: the box itself may sit on a saved region.
            const [x, y, w, h] = toCanvas(focus.bbox), pad = 4 * width;
            ctx.strokeStyle = tones.focus; ctx.lineWidth = 2 * width;
            ctx.strokeRect(x - pad, y - pad, w + 2 * pad, h + 2 * pad);
        }
        // The description text of the selected or edited reference, dashed.
        const text = textBox || (focus?.page === selectedPage.page ? focus.text_bbox : null);
        if (text) {
            ctx.setLineDash([width * 3, width * 2]); ctx.strokeStyle = tones.text; ctx.lineWidth = 1.5 * width;
            const [x, y, w, h] = toCanvas(text), pad = 2 * width;
            ctx.strokeRect(x - pad, y - pad, w + 2 * pad, h + 2 * pad);
        }
        ctx.setLineDash([width * 2, width]);
        if (start && end) {
            ctx.strokeStyle = tones.pending; ctx.lineWidth = width;
            ctx.strokeRect(start[0] * canvas.width, start[1] * canvas.height,
                (end[0] - start[0]) * canvas.width, (end[1] - start[1]) * canvas.height);
            // Handles: drag a corner or side to resize, the inside to move.
            ctx.setLineDash([]); ctx.fillStyle = tones.pending;
            const xs = [start[0], end[0]].map(v => v * canvas.width), ys = [start[1], end[1]].map(v => v * canvas.height);
            const size = Math.min(4 * width, Math.abs(xs[1] - xs[0]) / 4, Math.abs(ys[1] - ys[0]) / 4);
            for (const x of [xs[0], (xs[0] + xs[1]) / 2, xs[1]]) for (const y of [ys[0], (ys[0] + ys[1]) / 2, ys[1]]) {
                if (x === (xs[0] + xs[1]) / 2 && y === (ys[0] + ys[1]) / 2) continue;
                ctx.fillRect(x - size / 2, y - size / 2, size, size);
            }
        }
        ctx.setLineDash([]);
        list();
    }
    function list() {
        const host = byId('region-list'), items = [];
        const label = r => 'Page ' + r.page + ': ' + (r.kind === 'exclude' ? 'exclude' :
            r.kind === 'drop' ? 'delete reference "' + (r.description || '') + '"' : r.description) +
            (r.counted ? ' (also counted)' : '');
        for (const r of saved()) {
            const removed = removals.some(k => same(k, r));
            const row = node('li', label(r)); row.dataset.state = removed || r.kind === 'drop' ? 'removed' : r.kind;
            const button = node('button', removed ? 'Keep' : 'Remove'); button.type = 'button'; button.className = 'btn btn-sm';
            button.onclick = () => {
                removals = removed ? removals.filter(k => !same(k, r)) : [...removals, {page: r.page, bbox: r.bbox}];
                render();
            };
            row.append(' ', button);
            if (!removed && r.kind === 'symbol' && r.page === selectedPage?.page) {
                const edit = node('button', 'Edit'); edit.type = 'button'; edit.className = 'btn btn-sm';
                edit.onclick = () => beginEdit(r);
                row.append(' ', edit);
            }
            items.push(row);
        }
        pending.forEach((r, i) => {
            const row = node('li', label(r) + ' (new)'); row.dataset.state = r.kind === 'drop' ? 'removed' : 'pending';
            const button = node('button', 'Undo'); button.type = 'button'; button.className = 'btn btn-sm';
            button.onclick = () => { pending.splice(i, 1); render(); };
            row.append(' ', button); items.push(row);
        });
        host.replaceChildren(...items);
        const changes = pending.length + removals.length, running = extracting();
        byId('apply-region').disabled = !changes || running;
        byId('apply-region').textContent = 'Extract (' + pending.length + ' new, ' + removals.length + ' removed)';
        byId('apply-region').title = running ? 'Wait for the running extraction: it would overwrite this list.' : '';
        const box = !!(start && end && start[0] !== end[0] && start[1] !== end[1]);
        byId('add-region').disabled = picking || !box || !!editing;
        byId('delete-ref').textContent = editing?.source === 'proposal' ? 'Reject proposal' : 'Delete reference';
        byId('pick-text').hidden = editing?.source === 'proposal';
        byId('save-edit').disabled = picking || !box;
        byId('pick-text').disabled = selectedPage?.coordinate_system !== 'pdf_points';
    }
    function locate(entry) {
        const d = state.drawings.find(x => x.id === entry.drawing_id);
        const page = d?.pages?.find(p => p.page === entry.page);
        return d && page && entry.bbox ? [d, page] : null;
    }
    async function showInDrawing(entry) {
        const [d, page] = locate(entry);
        if (drawing?.id !== d.id || selectedPage?.page !== page.page) await region(d, page);
        else byId('region-panel').scrollIntoView({block: 'start'});
        focus = {page: page.page, bbox: entry.bbox, text_bbox: entry.text_bbox};
        // Zoom until the box is at least 48 screen pixels across, so it can be moved and resized.
        const [, , bw, bh] = toCanvas(entry.bbox), across = canvas.parentElement.clientWidth / canvas.width;
        const need = 48 / (across * Math.max(1e-6, Math.min(bw, bh)));
        const level = [4, 6, 8, 12, 16].find(z => z >= need) || 16;
        if (Number(byId('zoom').value) < level) byId('zoom').value = String(level);
        zoom();
        // References and proposals open for correction.
        beginEdit(entry);
        const area = entry.text_bbox ? [Math.min(entry.bbox[0], entry.text_bbox[0]), Math.min(entry.bbox[1], entry.text_bbox[1]),
            Math.max(entry.bbox[2], entry.text_bbox[2]), Math.max(entry.bbox[3], entry.text_bbox[3])] : entry.bbox;
        const [x, y, w, h] = toCanvas(area), k = canvas.clientWidth / canvas.width, view = canvas.parentElement;
        view.scrollLeft = (x + w / 2) * k - view.clientWidth / 2;
        view.scrollTop = (y + h / 2) * k - view.clientHeight / 2;
        if (!editing) message('Page ' + page.page + ': the orange box marks ' + (entry.description || 'the detection') + '.');
    }
    // Automatic legend references of the open page that no saved region stands for.
    function references() {
        if (!drawing || !selectedPage) return [];
        return (state?.symbols || []).filter(s => s.drawing_id === drawing.id && s.page === selectedPage.page &&
            s.bbox && s.method !== 'manual');
    }
    function fraction(bbox) {
        const [x, y, w, h] = toCanvas(bbox);
        return [[x / canvas.width, y / canvas.height], [(x + w) / canvas.width, (y + h) / canvas.height]];
    }
    // Load a reference into the selection: its box, description and text box. Drag a new
    // box or use Pick text to correct them, then save, or delete the reference.
    const isProposal = entry => (state?.candidates || []).includes(entry);
    const nameOf = entry => entry.description || state.symbols.find(s => s.id === entry.symbol_id)?.description || '';
    // A proposal is corrected at once: its box and what it shows. Nothing to extract.
    function beginProposal(entry) {
        editing = {source: 'proposal', id: entry.id, page: entry.page, bbox: entry.bbox, description: nameOf(entry),
            symbol_id: entry.symbol_id};
        [start, end] = fraction(entry.bbox);
        picking = held = undefined; byId('pick-text').classList.remove('btn-primary');
        byId('description').value = suggested = editing.description;
        textBox = null;
        focus = {page: entry.page, bbox: entry.bbox};
        byId('editing').hidden = false;
        byId('editing-label').textContent = 'Editing proposal "' + (editing.description || 'unidentified') + '" (' +
            entry.status + (Number.isFinite(entry.score) ? ', score ' + entry.score.toFixed(3) : '') + ').';
        render();
        message('Move the box or drag its corners and sides, pick the right legend description, then Save changes. Or reject it.');
    }
    function beginEdit(entry) {
        if (isProposal(entry)) return beginProposal(entry);
        const region = entry.method === 'manual' ? saved().find(r => same(r, entry)) : saved().includes(entry) ? entry : null;
        editing = {source: region ? 'saved' : 'auto', page: entry.page, bbox: entry.bbox,
            description: entry.description || ''};
        [start, end] = fraction(entry.bbox);
        picking = held = undefined; byId('pick-text').classList.remove('btn-primary');
        byId('region-type').value = region?.counted ? 'counted' : 'symbol';
        byId('description').value = suggested = editing.description;
        textBox = (region || entry).text_bbox || null;
        focus = {page: entry.page, bbox: entry.bbox};
        byId('editing').hidden = false;
        byId('editing-label').textContent = 'Editing "' + editing.description + '" (' +
            (region ? 'marked region' : 'automatic reference') + ').';
        render();
        message(textBox ? 'Drag a new box to change the symbol area, Pick text to change the description text, then Save changes.' :
            'No description text is saved for this reference: use Pick text to mark it, or type the description.');
    }
    function endEdit() {
        editing = undefined; start = end = undefined; textBox = null;
        byId('description').value = suggested = '';
        byId('editing').hidden = true; render();
    }
    async function saveProposal() {
        const bbox = selectionBox(start, end), description = byId('description').value.trim();
        const payload = {};
        if (!same({page: editing.page, bbox}, editing)) payload.bbox = bbox;
        if (description && description !== editing.description) {
            // A legend description names its reference; anything else is kept as typed.
            const names = state.symbols.filter(s => s.description === description);
            const match = names.find(s => s.drawing_id === drawing.id && s.page === editing.page) ||
                names.find(s => s.drawing_id === drawing.id) || names[0];
            if (match) payload.symbol_id = match.id; else payload.description = description;
        }
        if (!Object.keys(payload).length) throw Error('Nothing changed: move the box or change the description.');
        await request('candidates/' + editing.id + '/correct', 'POST', payload);
        endEdit(); await load();
        message('Proposal corrected. It is kept when the drawing is extracted again.');
    }
    async function saveEdit() {
        if (!editing) return;
        if (!start || !end || start[0] === end[0] || start[1] === end[1]) throw Error('Drag the symbol area first.');
        if (editing.source === 'proposal') return saveProposal();
        const description = byId('description').value.trim();
        if (!description) throw Error('Enter the symbol description.');
        const row = {page: editing.page, bbox: selectionBox(start, end), description};
        if (textBox) row.text_bbox = textBox;
        if (byId('region-type').value === 'counted') row.counted = true;
        if (editing.source === 'auto') row.replaces = editing.bbox;
        else if (!same(row, editing)) removals = [...removals.filter(k => !same(k, editing)), {page: editing.page, bbox: editing.bbox}];
        pending = pending.filter(r => !same(r, row) && !(r.kind === 'drop' && same(r, editing))).concat([row]);
        endEdit();
        message('Correction added to the list. Extract to apply it.');
    }
    async function deleteEdit() {
        if (!editing) return;
        if (editing.source === 'proposal') {
            await request('review', 'POST', {kind: 'candidate', ids: [editing.id], status: 'REJECTED', class_id: null});
            endEdit(); await load();
            message('Proposal rejected. It stays rejected when the drawing is extracted again.');
            return;
        }
        if (editing.source === 'saved') {
            if (!removals.some(k => same(k, editing))) removals = [...removals, {page: editing.page, bbox: editing.bbox}];
        } else {
            pending = pending.filter(r => !same(r, editing)).concat([{page: editing.page, bbox: editing.bbox, kind: 'drop',
                description: editing.description}]);
        }
        endEdit();
        message('Deletion added to the list. Extract to apply it.');
    }
    // A click without a drag selects the reference under the pointer, the smallest first.
    function pick(at) {
        const [px, py] = toPage(at), tolerance = 3 * (selectedPage.extent[2] - selectedPage.extent[0]) / canvas.clientWidth;
        const proposals = byId('show-proposals').checked ? state.candidates.filter(c =>
            c.drawing_id === drawing.id && c.page === selectedPage.page && c.bbox) : [];
        const hits = saved().filter(r => r.kind === 'symbol' && r.page === selectedPage.page).concat(references(), proposals)
            .filter(r => px >= Math.min(r.bbox[0], r.bbox[2]) - tolerance && px <= Math.max(r.bbox[0], r.bbox[2]) + tolerance &&
                py >= Math.min(r.bbox[1], r.bbox[3]) - tolerance && py <= Math.max(r.bbox[1], r.bbox[3]) + tolerance);
        const area = r => Math.abs((r.bbox[2] - r.bbox[0]) * (r.bbox[3] - r.bbox[1]));
        return hits.sort((a, b) => area(a) - area(b))[0];
    }
    function point(e) {
        const box = canvas.getBoundingClientRect(), clamp = x => Math.max(0, Math.min(1, x));
        return [clamp((e.clientX - box.left) / box.width), clamp((e.clientY - box.top) / box.height)];
    }
    // Dragging on the selection moves it; on a corner or side, resizes it. Elsewhere a
    // drag draws a new box and a click selects the box under the pointer.
    let drag;
    function grip(at) {
        if (picking || !start || !end) return null;
        const x0 = Math.min(start[0], end[0]), x1 = Math.max(start[0], end[0]);
        const y0 = Math.min(start[1], end[1]), y1 = Math.max(start[1], end[1]);
        // Grip within 7 screen pixels of a side, less on a small box so its inside still moves it.
        const tx = Math.min(7, 0.25 * (x1 - x0) * canvas.clientWidth) / canvas.clientWidth;
        const ty = Math.min(7, 0.25 * (y1 - y0) * canvas.clientHeight) / canvas.clientHeight;
        if (at[0] < x0 - tx || at[0] > x1 + tx || at[1] < y0 - ty || at[1] > y1 + ty) return null;
        const edges = {l: Math.abs(at[0] - x0) <= tx, r: Math.abs(at[0] - x1) <= tx,
            t: Math.abs(at[1] - y0) <= ty, b: Math.abs(at[1] - y1) <= ty};
        return {mode: Object.values(edges).some(Boolean) ? 'resize' : 'move', edges, box: [x0, y0, x1, y1]};
    }
    const cursors = g => !g ? 'crosshair' : g.mode === 'move' ? 'move' :
        (g.edges.l || g.edges.r) && (g.edges.t || g.edges.b) ? ((g.edges.l === g.edges.t) ? 'nwse-resize' : 'nesw-resize') :
        g.edges.l || g.edges.r ? 'ew-resize' : 'ns-resize';
    canvas.onpointerdown = e => {
        canvas.setPointerCapture(e.pointerId);
        const at = point(e), held_ = grip(at);
        if (held_) { drag = {...held_, from: at, moved: false}; return; }
        drag = {mode: 'new', from: at};
        if (picking && !held) held = [start, end];
        start = end = at; render();
    };
    canvas.onpointermove = e => {
        const at = point(e);
        if (!canvas.hasPointerCapture(e.pointerId)) { canvas.style.cursor = cursors(grip(at)); return; }
        if (!drag || drag.mode === 'new') { end = at; render(); return; }
        const dx = at[0] - drag.from[0], dy = at[1] - drag.from[1], clamp = v => Math.max(0, Math.min(1, v));
        let [x0, y0, x1, y1] = drag.box;
        if (drag.mode === 'move') {
            const mx = Math.max(-x0, Math.min(1 - x1, dx)), my = Math.max(-y0, Math.min(1 - y1, dy));
            x0 += mx; x1 += mx; y0 += my; y1 += my;
        } else {
            if (drag.edges.l) x0 = clamp(x0 + dx); if (drag.edges.r) x1 = clamp(x1 + dx);
            if (drag.edges.t) y0 = clamp(y0 + dy); if (drag.edges.b) y1 = clamp(y1 + dy);
        }
        drag.moved = drag.moved || Math.abs(dx) * canvas.clientWidth > 2 || Math.abs(dy) * canvas.clientHeight > 2;
        start = [Math.min(x0, x1), Math.min(y0, y1)]; end = [Math.max(x0, x1), Math.max(y0, y1)];
        render();
    };
    canvas.onpointerup = e => {
        if (!canvas.hasPointerCapture(e.pointerId)) return;
        canvas.releasePointerCapture(e.pointerId);
        const mode = drag?.mode, moved = drag?.moved, at = point(e);
        drag = undefined;
        if (mode === 'move' || mode === 'resize') {
            if (moved) { render(); message('Box adjusted. Save changes or add it to the list.'); return; }
            const hit = pick(at);  // a click inside the selection: maybe a smaller box under it
            if (hit && !(editing && same(hit, editing))) { focus = {page: hit.page, bbox: hit.bbox}; beginEdit(hit); }
            return;
        }
        end = at;
        if (start[0] === end[0] || start[1] === end[1]) {
            const hit = !picking && pick(end);
            if (picking) [start, end] = held || [undefined, undefined];
            else start = end = undefined;
            if (hit) { focus = {page: hit.page, bbox: hit.bbox}; beginEdit(hit); } else render();
            return;
        }
        if (picking) {
            // The text box only reads words; the symbol selection comes back.
            const box = selectionBox(start, end);
            [start, end] = held || [undefined, undefined];
            picking = held = undefined; byId('pick-text').classList.remove('btn-primary');
            textBox = box; render();
            perform(async () => {
                const found = await readText(box, 'inside');
                if (found.bbox) { textBox = found.bbox; render(); }
                if (!found.text) {
                    byId('description').focus();
                    message('Description text area marked. This sheet has no PDF text there: type the description.');
                    return;
                }
                byId('description').value = suggested = found.text;
                byId('description').focus();
                message('Description taken from the marked text. Edit it if needed.');
            });
            return;
        }
        render();
        if (byId('region-type').value !== 'symbol') return;
        byId('description').focus();
        if (editing || selectedPage.coordinate_system !== 'pdf_points') return;  // a correction keeps its text
        const description = byId('description');
        if (description.value.trim() && description.value !== suggested) return;  // keep typed text
        const box = selectionBox(start, end);
        perform(async () => {
            const found = await readText(box, 'beside');
            description.value = suggested = found.text;
            textBox = found.bbox || null; render();
            description.focus(); description.select();
            message(found.text ? 'Description suggested from the legend text beside the symbol. Edit it if needed.' :
                'No legend text beside the symbol. Type it or use Pick text.');
        });
    };
    function selectionBox(a, b) {
        const [p, q] = [toPage(a), toPage(b)];
        return [Math.min(p[0], q[0]), Math.min(p[1], q[1]), Math.max(p[0], q[0]), Math.max(p[1], q[1])];
    }
    async function readText(bbox, mode) {
        const result = await request('drawings/' + drawing.id + '/text', 'POST', {page: selectedPage.page, bbox, mode});
        return {text: (result.text || '').trim(), bbox: result.bbox || null};
    }
    byId('pick-text').onclick = () => {
        picking = !picking; held = undefined;
        byId('pick-text').classList.toggle('btn-primary', !!picking);
        message(picking ? 'Drag a box over the description text on the page.' : '');
        render();
    };
    function addRegion() {
        if (!start || !end || start[0] === end[0] || start[1] === end[1]) throw Error('Drag a box on the page first.');
        const row = {page: selectedPage.page, bbox: selectionBox(start, end)};
        if (byId('region-type').value === 'exclude') row.kind = 'exclude';
        else {
            row.description = byId('description').value.trim();
            if (!row.description) throw Error('Enter the symbol description.');
            if (textBox) row.text_bbox = textBox;
            if (byId('region-type').value === 'counted') row.counted = true;
        }
        pending = pending.filter(r => !same(r, row)).concat([row]);
        start = end = undefined; textBox = null; byId('description').value = suggested = '';
        render(); message(pending.length + ' new region(s) in the list.');
    }
    byId('add-region').onclick = () => perform(async () => addRegion());
    byId('save-edit').onclick = () => perform(async () => saveEdit());
    byId('delete-ref').onclick = () => perform(async () => deleteEdit());
    byId('cancel-edit').onclick = () => { endEdit(); message(''); };
    byId('description').onkeydown = e => {
        if (e.key === 'Enter') { e.preventDefault(); perform(async () => editing ? saveEdit() : addRegion()); }
    };
    byId('close-region').onclick = () => {
        if ((pending.length || removals.length) && !confirm('Discard the regions in the list?')) return;
        closeRegion();
    };
    byId('apply-region').onclick = () => perform(async () => {
        if (extracting()) throw Error('Wait for the running extraction to finish.');
        await mutate('drawings/' + drawing.id + '/extract', {regions: pending, remove: removals});
        pending = []; removals = []; render();
        message('Extraction queued. Saved regions update when it finishes.');
    });
})();
