// "Export KML / GPX": the search so far (every drone's track, each search's area, plan and covered patches, every
// find) as a file for other teams' maps: KML for MRMap and Google Earth, GPX for CalTopo and Garmin.
// The buttons are plain links to picture.py's export.py routes on 127.0.0.1:8092: the browser downloads the file
// (picture.py sends it as an attachment), no page script reads it, so the hub needs no CORS for it.
// Each find's share page is http://127.0.0.1:8092/finds/<n>/share (shareUrl below, for the finds panel).
(() => {
  'use strict';
  const HUB = 'http://127.0.0.1:8092';
  const el = (tag, props = {}, kids = []) => { const e = Object.assign(document.createElement(tag), props); e.append(...kids); return e; };
  window.exportLayer = { shareUrl: n => `${HUB}/finds/${encodeURIComponent(n)}/share` };

  document.head.append(el('style', { textContent: `
#export{position:absolute;left:calc(max(19%,120px) + 14px);bottom:14px;z-index:4;display:flex;align-items:center;gap:4px;background:rgba(17,17,19,.93);border:1px solid #2a2a2e;border-radius:9px;padding:4px 5px 4px 10px;font:600 10px Inter,-apple-system,sans-serif;color:#8b8b90}
body.film #export{display:none}
#export a{background:#2c2c2f;color:#fff;border-radius:6px;padding:4px 8px;text-decoration:none;font-weight:700;letter-spacing:.06em}
#export a:hover{background:#3a3a3e}` }));

  const link = (kind, what) => el('a', { href: `${HUB}/export.${kind}`, textContent: kind.toUpperCase(), title: `Download ${what}`, download: '' });
  const host = document.getElementById('video') || document.body;
  host.append(el('div', { id: 'export', title: 'Tracks, search areas and finds, for MRMap, CalTopo or Google Earth' },
    ['EXPORT', link('kml', 'a KML file (MRMap, Google Earth)'), link('gpx', 'a GPX file (CalTopo, Garmin)')]));
})();
