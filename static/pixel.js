(() => {
  const s = document.currentScript;
  if (!s) return;
  const endpoint = new URL(s.src).origin;
  const site = s.dataset.site;
  window.leadnadoTrack = () => {
    if (navigator.globalPrivacyControl || navigator.doNotTrack === '1' || !site) return;
    try {
      const key = 'leadnado_' + site;
      let id = localStorage.getItem(key);
      if (!id) {
        id = crypto.randomUUID();
        localStorage.setItem(key, id);
      }
      navigator.sendBeacon(
        endpoint + '/collect/' + encodeURIComponent(site),
        JSON.stringify({ visitor: id, path: location.pathname })
      );
    } catch (e) {}
  };
})();
