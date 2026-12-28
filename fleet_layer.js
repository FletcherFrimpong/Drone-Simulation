// The other drones on the cockpit: when more than one drone is flown (fleet.py, DRONES=2 or more), a small switcher
// with one button per drone, each opening that drone's own cockpit (one steer.py per drone, each on its own port), and
// the other drones as labelled markers in Google's 3D city. Their positions come straight from their own cockpits'
// GET /status, which each cockpit lets only its sibling cockpit pages read. With one drone it shows nothing at all.
// Loaded after steer_page.js, whose top-level `real` (the 3D map) it reads, like team_layer.js.
(() => {
  'use strict';
  const POLL = 1000;                                 // ms between asks for the other drones' positions
  /* global real, lastTel */
  const map3d = () => (typeof real !== 'undefined' && real.map) || null;
  const el = (tag, props = {}, kids = []) => { const e = Object.assign(document.createElement(tag), props); e.append(...kids); return e; };
  const fleet = { me: 0, drones: [], tel: new Map(), pins: new Map(), lib: null };
  window.fleetLayer = fleet;                         // for poking at from the console

  document.head.append(el('style', { textContent: `
#fleet{position:absolute;left:50%;top:14px;transform:translateX(-50%);z-index:6;display:flex;gap:6px;font:600 11px Inter,-apple-system,sans-serif}
#fleet[hidden],body.film #fleet{display:none}
#fleet a{background:#111;color:#f2f2f3;text-decoration:none;border-radius:8px;height:32px;padding:0 12px;display:flex;align-items:center;gap:7px}
#fleet a.me{background:#5ee1ff;color:#06222a}
#fleet a i{width:7px;height:7px;border-radius:50%;background:#66666c}
#fleet a i.on{background:#59d37a}` }));
  const bar = el('div', { id: 'fleet', hidden: true });
  (document.getElementById('video') || document.body).append(bar);

  // ---- the switcher: one link per drone, this one highlighted; a green dot when that drone's cockpit has a position
  function drawBar() {
    bar.hidden = fleet.drones.length < 2;
    if (bar.hidden) return;
    bar.replaceChildren(...fleet.drones.map(d => {
      const t = d.n === fleet.me ? (typeof lastTel !== 'undefined' ? lastTel : null) : fleet.tel.get(d.n);
      return el('a', { href: `http://localhost:${d.cockpit_port}/`, className: d.n === fleet.me ? 'me' : '', title: `Fly ${d.callsign}` },
        [el('i', { className: t && t.lat != null ? 'on' : '' }), d.name]);
    }));
  }

  // ---- the 3D city: one Marker3DElement per other drone, at its height above sea level (as the cockpit draws its own)
  async function drawPins() {
    const map = map3d();
    if (!map || !window.google || !google.maps || !google.maps.importLibrary) return;
    try { fleet.lib = fleet.lib || await google.maps.importLibrary('maps3d'); } catch (e) { return; }
    if (!fleet.lib.Marker3DElement) return;
    const absolute = fleet.lib.AltitudeMode ? fleet.lib.AltitudeMode.ABSOLUTE : 'ABSOLUTE';
    for (const d of fleet.drones) {
      if (d.n === fleet.me) continue;
      const t = fleet.tel.get(d.n);
      let pin = fleet.pins.get(d.n);
      if (!t || t.lat == null || t.amsl == null) { if (pin) { pin.remove(); fleet.pins.delete(d.n); } continue; }
      const at = { lat: t.lat, lng: t.lon, altitude: t.amsl };
      if (!pin) {
        pin = new fleet.lib.Marker3DElement({ position: at, altitudeMode: absolute, extruded: true, label: d.name });
        pin._at = '';
        fleet.pins.set(d.n, pin);
        map.append(pin);
      }
      const key = `${t.lat.toFixed(5)},${t.lon.toFixed(5)},${t.amsl.toFixed(0)}`;   // about a metre: Google redraws for every change
      if (pin._at !== key) { pin._at = key; pin.position = at; }
    }
  }

  // ---- ask each other cockpit where its drone is, one round at a time
  let asking = false;
  function poll() {
    if (asking || fleet.drones.length < 2) return;
    asking = true;
    Promise.all(fleet.drones.filter(d => d.n !== fleet.me).map(d =>
      fetch(`http://localhost:${d.cockpit_port}/status`).then(r => r.ok ? r.json() : null).catch(() => null)
        .then(j => fleet.tel.set(d.n, j && j.tel))))
      .finally(() => { asking = false; drawBar(); drawPins(); });
  }

  fetch('/fleet').then(r => r.json()).then(f => {
    fleet.me = f.me; fleet.drones = f.drones || [];
    drawBar();
    if (fleet.drones.length > 1) { poll(); setInterval(poll, POLL); }
  }).catch(() => 0);                                 // an older cockpit without /fleet: one drone, nothing to show
})();
