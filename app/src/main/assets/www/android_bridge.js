// Android bridge: provides window.pywebview.api (the same API the desktop app's page uses).
// Every call goes to Kotlin (window.HxNative), which answers it itself (clipboard, files,
// updates) or hands it to the Python engine. Results come back via window.__hxResolve.
(function () {
  'use strict';
  const pending = new Map();
  // Ids start somewhere else each time the page loads, so a late answer to a call made before a
  // reload can't be taken for the answer to a new one.
  let nextId = 1 + Math.floor(Math.random() * 2000000) * 1000;

  function call(method, args) {
    return new Promise((resolve) => {
      const id = nextId++;
      pending.set(id, resolve);
      try {
        window.HxNative.call(id, method, JSON.stringify(args));
      } catch (e) {
        // Opened outside the app (e.g. in a desktop browser): answer with an error.
        pending.delete(id);
        resolve({ error: 'Not running inside the Husnexa app' });
      }
    });
  }

  window.__hxResolve = function (id, json) {
    const resolve = pending.get(id);
    if (!resolve) return;
    pending.delete(id);
    let value = null;
    try { value = JSON.parse(json); } catch (e) { value = json; }
    resolve(value);
  };

  const api = new Proxy({}, {
    get(_target, name) {
      if (typeof name !== 'string' || name === 'then') return undefined;
      return (...args) => call(name, args);
    }
  });
  window.pywebview = { api, platform: 'android' };

  // Called by Kotlin once the Python engine is running.
  let readyFired = false;
  window.__hxReady = function () {
    if (readyFired) { window.dispatchEvent(new Event('hxengineready')); return; } // it was restarted
    readyFired = true;
    const fire = () => window.dispatchEvent(new Event('pywebviewready'));
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', () => setTimeout(fire, 0));
    else setTimeout(fire, 0);
  };

  // Called by Kotlin when a link is shared to the app ("Share → Husnexa").
  window.__hxSharedLink = function (url) {
    const send = () => window.dispatchEvent(new CustomEvent('hxshare', { detail: url }));
    if (readyFired) send();
    else window.addEventListener('pywebviewready', () => setTimeout(send, 200), { once: true });
  };
})();
