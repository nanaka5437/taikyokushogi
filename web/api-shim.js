// Static (GitHub Pages) build: route the GUI's fetch('/api/...') calls to the
// WebAssembly engine running in a Web Worker instead of the Python server.
// The worker keeps the whole game state, so long AI searches never block the UI.
(() => {
    const worker = new Worker('engine-worker.js', {type: 'module'});
    const pending = new Map();
    let nextId = 1;

    worker.onmessage = (e) => {
        const {id, status, body, contentType} = e.data;
        const entry = pending.get(id);
        if (!entry) return;
        pending.delete(id);
        entry.resolve(new Response(body, {status, headers: {'Content-Type': contentType}}));
    };
    worker.onerror = (e) => {
        const msg = 'Engine failed to load: ' + (e.message || e);
        const statusEl = document.getElementById('status');
        if (statusEl) statusEl.textContent = msg;
        for (const entry of pending.values()) {
            entry.reject(new Error(msg));
        }
        pending.clear();
    };

    const realFetch = window.fetch.bind(window);
    window.fetch = (input, init = {}) => {
        const rawUrl = typeof input === 'string'
            ? input
            : (input instanceof URL ? input.href : input.url);
        const url = new URL(rawUrl, location.href);
        const isApi = url.origin === location.origin && url.pathname.startsWith('/api/');
        if (!isApi) return realFetch(input, init);
        let parsedBody = {};
        if (init.body) {
            try {
                parsedBody = typeof init.body === 'string' ? JSON.parse(init.body) : init.body;
            } catch (err) {
                return Promise.reject(err);
            }
        }
        return new Promise((resolve, reject) => {
            const id = nextId++;
            pending.set(id, {resolve, reject});
            worker.postMessage({
                id,
                method: init.method || (input && typeof input === 'object' && input.method) || 'GET',
                path: url.pathname,
                query: Object.fromEntries(url.searchParams),
                body: parsedBody,
            });
        });
    };
})();
