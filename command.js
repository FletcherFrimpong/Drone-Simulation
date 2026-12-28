// The command view (command.html, served by steer.py at /command): every drone, the team, the searches, the finds and
// the timeline on one full-screen map, from GET /command/state once a second, with a live camera tile per drone
// (Google's 3D city seen from where that drone's camera points). Actions go to POST /command/act, which passes them to
// that drone's own cockpit (command.py): the cockpit makes its usual checks and writes the audit log.
(() => {
  'use strict';
  const POLL = 1000;
  const COLOURS = ['#38e1d0', '#ff9d3b', '#b98cff', '#7dff9a', '#ff7aa8'];
  const TRAIL = 500;                                  // points kept per drone
  const FOV = 69, PITCH = 45;                         // the simulated camera: width and tilt down (tak_shapes.py)
  const $ = id => document.getElementById(id);
  const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const colour = n => COLOURS[n % COLOURS.length];
  const fmt = (v, d = 0) => Number.isFinite(v) ? v.toFixed(d) : '–';
  const clock = t => new Date(t * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
  const v = { map: null, g: null, lib3d: null, drones: new Map(), people: new Map(), finds: new Map(), searches: new Map(),
              trails: new Map(), tiles: new Map(), selected: null, fitted: false, last: null, tab: 'finds', follow: false };
  window.commandView = v;
  // the Layers popover (route_layer.js) switches these; each overlay below checks its flag when it is drawn
  v.layers = { trails: true, reach: true, searches: true, finds: true, team: true, shapes: true };
  // for the add-on layers (chat_layer.js, draw_layer.js, route_layer.js ...): v.onMap(fn(v)) once the map is up,
  // v.onState(fn(state, v)) after every poll; and the helpers below
  const mapHooks = [], stateHooks = [];
  v.onMap = fn => { mapHooks.push(fn); if (v.map) fn(v); };
  v.onState = fn => { stateHooks.push(fn); if (v.last) fn(v.last, v); };

  $('who').value = localStorage.operator || '';
  $('who').addEventListener('change', () => { localStorage.operator = $('who').value.trim(); });
  const by = () => ($('who').value.trim() || 'command view');
  setInterval(() => { $('clock').textContent = new Date().toLocaleTimeString(); }, 1000);

  function toast(text) {
    const t = $('toast');
    t.textContent = text;
    t.classList.add('on');
    clearTimeout(toast.timer);
    toast.timer = setTimeout(() => t.classList.remove('on'), 3500);
  }
  async function act(body, ask) {
    if (ask && !confirm(ask)) return;
    try {
      const r = await fetch('/command/act', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ...body, by: by() }) });
      const d = await r.json();
      toast(d.error ? `Refused: ${d.error}` : (d.said || 'Sent'));
    } catch (e) { toast('The cockpit did not answer'); }
    poll();
  }
  async function mark(n, state) {
    try {
      const r = await fetch(`/finds/${n}`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ state }) });
      toast(r.ok ? `Find #${n} marked ${state}` : 'Not marked');
    } catch (e) { toast('picture.py did not answer'); }
    poll();
  }

  // a little ring gauge: value 0..1
  function ring(value, c, label, size = 44, width = 4) {
    const r = (size - width) / 2, len = 2 * Math.PI * r, f = Number.isFinite(value) ? Math.max(0, Math.min(1, value)) : 0;
    return `<div class="ring" style="width:${size}px;height:${size}px"><svg width="${size}" height="${size}">
      <circle cx="${size / 2}" cy="${size / 2}" r="${r}" fill="none" stroke="rgba(255,255,255,.09)" stroke-width="${width}"/>
      <circle cx="${size / 2}" cy="${size / 2}" r="${r}" fill="none" stroke="${c}" stroke-width="${width}" stroke-linecap="round"
        stroke-dasharray="${len * f} ${len}" style="filter:drop-shadow(0 0 4px ${c})"/></svg><b>${label}</b></div>`;
  }

  // ---- the map
  function loadMap() {
    if (!window.GKEY) { $('nomap').textContent = 'No Google Maps key saved, so no map: the lists still work.'; return; }
    window.cmdReady = async () => {
      const { Map } = await google.maps.importLibrary('maps');
      v.g = google.maps;
      v.map = new Map($('map'), { center: { lat: 0, lng: 0 }, zoom: 3, mapTypeId: 'satellite', tilt: 0, disableDefaultUI: true, gestureHandling: 'greedy' });
      v.map.addListener('dragstart', () => { v.follow = false; });
      v.map.addListener('click', e => {
        if (!drawing.on) return;
        drawing.pts.push(e.latLng.toJSON());
        drawing.shape.setPath(drawing.pts.slice());
      });
      v.map.addListener('contextmenu', e => { if (!drawing.on) menuAt(e.domEvent.clientX, e.domEvent.clientY, e.latLng.toJSON()); });
      defineOverlay();
      $('nomap')?.remove();
      v.Html = Html;
      mapHooks.forEach(fn => { try { fn(v); } catch (e) { console.error(e); } });
      try {
        v.lib3d = await google.maps.importLibrary('maps3d');
        await customElements.whenDefined('gmp-map-3d');
      } catch (e) { v.lib3d = null; }
      if (v.last) draw(v.last);
    };
    const s = document.createElement('script');
    s.src = `https://maps.googleapis.com/maps/api/js?key=${encodeURIComponent(window.GKEY)}&v=weekly&loading=async&callback=cmdReady`;
    document.head.append(s);
  }

  // HTML pinned to a place on the map (drones, tags, finds, people), so they can glow and pulse
  let Html;
  function defineOverlay() {
    Html = class extends v.g.OverlayView {
      constructor(el) { super(); this.el = el; this.at = null; this.setMap(v.map); }
      onAdd() { this.getPanes().overlayMouseTarget.append(this.el); }
      onRemove() { this.el.remove(); }
      move(at) { this.at = at; this.draw(); }
      draw() {
        const p = this.at && this.getProjection() && this.getProjection().fromLatLngToDivPixel(new v.g.LatLng(this.at));
        if (!p) return;
        this.el.style.left = `${p.x}px`;
        this.el.style.top = `${p.y}px`;
      }
    };
  }

  const ll = (lat, lon) => ({ lat, lng: lon });
  function ahead(lat, lon, bearing, metres) {
    const b = bearing * Math.PI / 180;
    return ll(lat + metres * Math.cos(b) / 111320, lon + metres * Math.sin(b) / (111320 * Math.cos(lat * Math.PI / 180)));
  }
  function keep(store, key, make) {
    let it = store.get(key);
    if (!it) { it = make(); store.set(key, it); }
    it.seen = true;
    return it;
  }
  function sweep(store) {
    for (const [k, it] of store) {
      if (it.seen) { it.seen = false; continue; }
      Object.values(it).forEach(o => { if (o && o.setMap) o.setMap(null); if (Array.isArray(o)) o.forEach(x => x.setMap && x.setMap(null)); });
      store.delete(k);
    }
  }
  const reachOf = d => Math.max(25, Math.max(d.clear ?? d.height ?? 0, 2) / Math.tan(PITCH * Math.PI / 180) * 1.6);

  function drawDrones(s) {
    const g = v.g;
    for (const d of s.drones) {
      if (!d.live) continue;
      const c = colour(d.n), here = ll(d.lat, d.lon), reach = reachOf(d);
      const it = keep(v.drones, d.n, () => {
        const el = document.createElement('div');
        el.className = 'ov';
        el.style.setProperty('--c', c);
        el.innerHTML = `<div class="dr"><svg width="26" height="26" viewBox="-13 -13 26 26"><path d="M0,-11 L8,8 L0,3.5 L-8,8 Z" fill="${c}" stroke="#08090b" stroke-width="1.6"/></svg></div><div class="lab"></div>`;
        el.addEventListener('click', () => select(d.n, true));
        return {
          glow: new g.Circle({ map: v.map, strokeColor: c, strokeOpacity: .18, strokeWeight: 9, fillOpacity: 0, clickable: false }),
          ring: new g.Circle({ map: v.map, strokeColor: c, strokeOpacity: .9, strokeWeight: 1.5, fillColor: c, fillOpacity: .06, clickable: false }),
          cone: new g.Polygon({ map: v.map, strokeColor: c, strokeOpacity: .7, strokeWeight: 1, fillColor: c, fillOpacity: .22, clickable: false }),
          trail: new g.Polyline({ map: v.map, path: [], strokeColor: c, strokeOpacity: .9, strokeWeight: 2.5, clickable: false }),
          next: new g.Polyline({ map: v.map, strokeColor: c, strokeOpacity: 0, clickable: false,
                                 icons: [{ icon: { path: 'M 0,-1 0,1', strokeOpacity: .9, strokeColor: c, scale: 2 }, offset: '0', repeat: '9px' }] }),
          html: new Html(el), el,
        };
      });
      it.glow.setCenter(here); it.glow.setRadius(reach);
      it.ring.setCenter(here); it.ring.setRadius(reach);
      it.glow.setVisible(v.layers.reach); it.ring.setVisible(v.layers.reach); it.trail.setVisible(v.layers.trails);   // layers
      it.html.move(here);
      it.el.querySelector('svg').style.transform = `rotate(${d.heading || 0}deg)`;
      it.el.querySelector('.lab').innerHTML = `${esc(d.name)} <span style="color:var(--c);font-size:9px">${d.auto === false ? 'MANUAL' : 'AUTO'}</span><small>${fmt(d.clear ?? d.height)} m · ${fmt(d.battery)}% · ${esc(d.task)}</small>`;
      it.el.querySelector('.dr').style.opacity = d.in_air ? 1 : .55;
      if (d.in_air && Number.isFinite(d.heading) && v.layers.reach) {
        it.cone.setPath([here, ahead(d.lat, d.lon, d.heading - FOV / 2, reach), ahead(d.lat, d.lon, d.heading, reach * 1.05), ahead(d.lat, d.lon, d.heading + FOV / 2, reach)]);
        it.cone.setVisible(true);
      } else it.cone.setVisible(false);
      // where it is heading next: the next waypoint of its search
      const route = d.search?.route, i = d.search?.progress?.index;
      if (route && Number.isInteger(i) && route[i] && d.search.state === 'flying') { it.next.setPath([here, ll(route[i][0], route[i][1])]); it.next.setVisible(true); } else it.next.setVisible(false);
      const trail = v.trails.get(d.n) || [];
      const lastPt = trail[trail.length - 1];
      if (!lastPt || Math.abs(lastPt.lat - d.lat) + Math.abs(lastPt.lng - d.lon) > 2e-6) trail.push(here);
      if (trail.length > TRAIL) trail.shift();
      v.trails.set(d.n, trail);
      it.trail.setOptions({ path: trail.slice() });   // a copy, set as an option: Maps JS v67's setPath fails on this line once drawn
      if (d.search && d.search.polygon) {
        const sr = keep(v.searches, `${d.n}:${d.search.id}`, () => ({
          area: new g.Polygon({ map: v.map, strokeColor: c, strokeWeight: 2, strokeOpacity: .9, fillColor: c, fillOpacity: .04, clickable: false }),
          route: new g.Polyline({ map: v.map, strokeColor: '#ffffff', strokeOpacity: .45, strokeWeight: 1, clickable: false }),
          covered: [],
        }));
        sr.area.setPath(d.search.polygon.map(p => ll(p[0], p[1])));
        sr.route.setPath((d.search.route || []).map(p => ll(p[0], p[1])));
        [sr.area, sr.route, ...sr.covered].forEach(o => o.setVisible(v.layers.searches));   // layers
        const key = JSON.stringify(d.covered);
        if (key !== sr.key) {
          sr.key = key;
          sr.covered.forEach(p => p.setMap(null));
          sr.covered = (d.covered || []).map(r => new g.Polygon({ map: v.map, paths: r.map(p => ll(p[0], p[1])), strokeWeight: 0, fillColor: c, fillOpacity: .3, clickable: false, visible: v.layers.searches }));
        }
      }
    }
    sweep(v.drones);
    sweep(v.searches);
  }

  function drawPeople(s) {
    for (const p of s.people) {
      const it = keep(v.people, p.uid, () => {
        const el = document.createElement('div');
        el.className = 'ov';
        el.innerHTML = '<div class="pp"></div><div class="lab"></div>';
        return { html: new Html(el), el };
      });
      it.el.style.setProperty('--pc', p.colour || '#00ffff');
      it.el.style.setProperty('--c', p.colour || '#00ffff');
      it.el.querySelector('.lab').innerHTML = `${esc(p.callsign)}<small>${esc(p.device || 'iTAK')}</small>`;
      it.el.style.display = v.layers.team ? '' : 'none';                     // layers
      it.html.move(ll(p.lat, p.lon));
    }
    sweep(v.people);
  }

  function drawFinds(s) {
    for (const f of s.finds) {
      if (f.state !== 'possible' && f.state !== 'confirmed') continue;
      const it = keep(v.finds, f.n, () => {
        const el = document.createElement('div');
        el.className = 'ov';
        el.innerHTML = '<div class="fd"></div>';
        el.addEventListener('click', () => { v.tab = 'finds'; lists(v.last, true); goTo(f.lat, f.lon, 20); });
        return { html: new Html(el), el };
      });
      it.el.style.setProperty('--fc', f.state === 'confirmed' ? '#ff4d4d' : '#ffd23f');
      it.el.querySelector('.fd').textContent = f.n;
      it.el.style.display = v.layers.finds ? '' : 'none';                    // layers
      it.html.move(ll(f.lat, f.lon));
    }
    sweep(v.finds);
  }

  // Google's free 3D allowance is used up for today (command.html hears Google say so): say it on the tile, never a
  // blank picture. Drone 1's tile shows the open map view instead (eye.py /open, drawn from OpenStreetMap: it follows
  // the first drone only); the others just say so.
  function spentTile(it, d) {
    if (it.spent) return;
    it.spent = true;
    if (it.map3d) { it.map3d.remove(); it.map3d = null; }
    const first = d.n === (v.last?.drones?.[0]?.n ?? 0), note = document.createElement('div');
    note.className = first ? 'spent' : 'spent all';
    note.textContent = first ? "Google's free 3D allowance is used up for today: open map view" : "Google's free 3D allowance is used up for today. No camera view for this drone until it resets.";
    if (first) {
      const f = document.createElement('iframe');
      f.className = 'open3d'; f.title = 'Open map view from the drone';
      f.src = `http://${location.hostname}:8093/open`;
      it.el.prepend(f);
    }
    it.el.append(note);
  }
  window.addEventListener('g3dspent', () => { if (v.last) drawTiles(v.last); });

  // ---- a camera tile per drone: Google's 3D city from where the drone's camera points (45 degrees down, ahead)
  function drawTiles(s) {
    const box = $('tiles');
    for (const d of s.drones) {
      const c = colour(d.n);
      const it = keep(v.tiles, d.n, () => {
        const el = document.createElement('div');
        el.className = 'tile';
        el.style.setProperty('--c', c);
        el.innerHTML = `<div class="x"></div><div class="cap"><i></i><span class="tag">${esc(d.name)}</span><span class="m"></span></div><div class="foot"><b class="h"></b><b class="b"></b></div>`;
        el.addEventListener('click', () => select(d.n, true));
        box.insertBefore(el, $('legend'));
        return { el, map3d: null, put: {}, setMap() { el.remove(); } };
      });
      // the 3D library may arrive after the tile was made; with a layout that shows one camera (v.onScreen), only that
      // one is made: each 3D view counts against Google's daily 3D allowance
      if (window.G3D_SPENT) spentTile(it, d);
      else if (!it.map3d && v.lib3d && d.live && (!v.onScreen || v.onScreen(d.n))) {
        it.map3d = new v.lib3d.Map3DElement({ center: { lat: d.lat, lng: d.lon, altitude: 0 }, range: 40, tilt: PITCH, heading: 0,
                                              mode: v.lib3d.MapMode ? v.lib3d.MapMode.SATELLITE : 'SATELLITE', defaultUIHidden: true });
        it.el.prepend(it.map3d);
      }
      it.el.classList.toggle('sel', v.selected === d.n);
      it.el.querySelector('.m').textContent = d.live ? (d.mode || '') : 'NO LINK';
      it.el.querySelector('.h').textContent = `${fmt(d.clear ?? d.height)} m up · ${fmt(d.heading)}°`;
      it.el.querySelector('.b').textContent = `${fmt(d.battery)}%`;
      if (d.live) {
        // the latest real reading; glide() moves the camera between readings every frame
        const h = Math.max(d.clear ?? d.height ?? 0, 3);
        it.fix = { lat: d.lat, lon: d.lon, h, ground: (d.amsl ?? h) - h, heading: d.heading || 0, vn: d.vn || 0, ve: d.ve || 0,
                   turn: d.yaw_rate || 0, at: performance.now() };
      } else it.fix = null;
    }
    sweep(v.tiles);
  }

  // ---- the camera tiles' smooth motion: each frame, carry the drone on from its last reading with its own velocity
  // and turn rate (at most 1.5 s ahead), and ease the shown camera towards that, so it glides rather than jumping once
  // a second. Only tiles on screen are moved (v.onScreen(n), set by a layout such as panel_layer.js): the others keep
  // still, so they load no imagery and leave the computer to the one being watched.
  const M_LAT = 111320;
  v.smooth = new Map();                     // n -> {lat, lon, h, heading, ground}: what is shown, for the flight display too
  let lastFrame = performance.now();
  function glide(now) {
    const dt = Math.min(0.1, (now - lastFrame) / 1000);
    lastFrame = now;
    for (const [n, it] of v.tiles) {
      const f = it.fix;
      if (!f || !it.map3d || (v.onScreen && !v.onScreen(n))) continue;
      const ahead_s = Math.min(1.1, (now - f.at) / 1000);
      const plat = f.lat + f.vn * ahead_s / M_LAT, plon = f.lon + f.ve * ahead_s / (M_LAT * Math.cos(f.lat * Math.PI / 180));
      const phead = f.heading + f.turn * Math.min(ahead_s, 0.4) * 0.8;   // turns change fast: carry them on only briefly
      let s = v.smooth.get(n);
      if (!s || Math.abs(s.lat - plat) > 0.002 || Math.abs(s.lon - plon) > 0.002) s = { lat: plat, lon: plon, h: f.h, heading: phead, ground: f.ground };
      const k = 1 - Math.exp(-dt * 4);       // ease: most of the way in under a second, so a new reading never jolts it
      s.lat += (plat - s.lat) * k; s.lon += (plon - s.lon) * k; s.h += (f.h - s.h) * k; s.ground += (f.ground - s.ground) * k;
      s.heading += ((((phead - s.heading) % 360) + 540) % 360 - 180) * k;
      v.smooth.set(n, s);
      const at = ahead(s.lat, s.lon, s.heading, s.h);                      // 45 degrees down: as far ahead as high
      it.map3d.center = { lat: at.lat, lng: at.lng, altitude: s.ground };
      it.map3d.range = s.h * Math.SQRT2 + 4;
      it.map3d.heading = ((s.heading % 360) + 360) % 360;
      if (it.map3d.tilt !== PITCH) it.map3d.tilt = PITCH;
    }
    requestAnimationFrame(glide);
  }
  requestAnimationFrame(glide);

  function fit(s) {
    if (v.fitted || !v.map) return;
    const pts = [...s.drones.filter(d => d.live).map(d => ll(d.lat, d.lon)), ...s.people.map(p => ll(p.lat, p.lon)), ...s.finds.map(f => ll(f.lat, f.lon))];
    if (!pts.length) return;
    const b = new v.g.LatLngBounds();
    pts.forEach(p => b.extend(p));
    v.map.fitBounds(b, { top: 120, bottom: 220, left: 330, right: 350 });
    v.g.event.addListenerOnce(v.map, 'idle', () => { if (v.map.getZoom() > 18) v.map.setZoom(18); });
    v.fitted = true;
  }
  function goTo(lat, lon, zoom = 19) {
    if (!v.map || !Number.isFinite(lat)) return;
    v.map.panTo(ll(lat, lon));
    if (v.map.getZoom() < zoom - 2) v.map.setZoom(zoom);
  }
  function select(n, follow) {
    v.selected = v.selected === n && !follow ? null : n;
    v.follow = !!follow;
    const d = (v.last?.drones || []).find(x => x.n === n);
    if (d) goTo(d.lat, d.lon, 18);
    lists(v.last, true);
  }

  // ---- the panels
  function droneCard(d) {
    const c = colour(d.n), s = d.search, p = s?.progress, busy = !!s && ['flying', 'pending', 'paused'].includes(s.state);
    const buttons = [];
    if (s && s.state === 'pending') buttons.push(`<button class="go" data-do="approve" data-n="${d.n}" data-id="${esc(s.id)}">Approve search</button>`,
                                                 `<button class="no" data-do="refuse" data-n="${d.n}" data-id="${esc(s.id)}">Turn down</button>`);
    if (s && (s.state === 'flying' || s.state === 'paused')) buttons.push(`<button class="no" data-do="stop" data-n="${d.n}" data-id="${esc(s.id)}">Stop search</button>`);
    if (d.in_air) buttons.push(`<button data-do="hold" data-n="${d.n}">Hold</button>`, `<button data-do="home" data-n="${d.n}">Home</button>`, `<button data-do="land" data-n="${d.n}">Land</button>`);
    else if (d.live) buttons.push(`<button class="go" data-do="takeoff" data-n="${d.n}">Take off</button>`);
    const auto = d.auto !== false;
    const mode = `<div class="mode" title="AUTO takes tasks; MANUAL is flown by hand from its cockpit"><button class="${auto ? '' : 'on'}" data-do="manual" data-n="${d.n}">MANUAL</button><button class="${auto ? 'on' : ''}" data-do="auto" data-n="${d.n}">AUTO</button></div>`;
    const bat = d.battery, bc = bat < 25 ? '#ff4d4d' : bat < 45 ? '#ffd23f' : c;
    return `<div class="asset${v.selected === d.n ? ' sel' : ''}" style="--c:${c}" data-select="${d.n}">
      <div class="hd">${ring(bat / 100, bc, `${fmt(bat)}%`)}
        <div style="flex:1;min-width:0"><div class="nm"><i></i>${esc(d.name)}<span class="muted" style="font-weight:600;font-size:10.5px;margin-left:auto">${esc(d.mode || '')}</span></div>
        <div class="tk${busy ? ' live' : ''}">${esc(d.task)}</div></div></div>
      <div style="margin-top:8px">${mode}</div>
      <div class="kv"><div><b>${fmt(d.clear ?? d.height)} m</b><span>HEIGHT</span></div><div><b>${fmt(d.speed, 1)}</b><span>M/S</span></div><div><b>${fmt(d.heading)}°</b><span>FACING</span></div></div>
      ${s ? `<div class="sub">${esc(s.name || 'Search')} · ${esc(s.state)}${p ? ` · lane ${p.pass}/${p.passes}` : ''}${s.pod != null ? ` · POD ${Math.round(s.pod * 100)}%` : ''}</div>
        ${p ? `<div class="bar"><i style="width:${Math.round(100 * (p.index / Math.max(p.waypoints, 1)))}%"></i></div>` : ''}` : ''}
      <div class="btns">${buttons.join('')}<a href="http://localhost:${d.cockpit}/" target="_blank" style="margin-left:auto;color:var(--c);font-weight:700;align-self:center;text-decoration:none">cockpit ↗</a></div></div>`;
  }
  function nearestFlying(f) {
    const up = (v.last?.drones || []).filter(d => d.in_air && d.live);
    up.sort((a, b) => Math.hypot(a.lat - f.lat, a.lon - f.lon) - Math.hypot(b.lat - f.lat, b.lon - f.lon));
    return up[0];
  }
  function findCard(f) {
    const d = (v.last?.drones || []).find(x => x.n === f.drone), near = nearestFlying(f);
    return `<div class="find" data-lat="${f.lat}" data-lon="${f.lon}">
      ${f.jpg ? `<img src="${esc(f.jpg)}" alt="Find ${f.n}">` : '<div class="nopic">no picture</div>'}
      <div><b>${esc(f.callsign || `Find #${f.n}`)}</b>
        <div class="st ${esc(f.state)}">${esc(String(f.state).toUpperCase())}${f.by ? ` · ${esc(f.by)}` : ''}</div>
        <div class="sub">${d ? `<span style="color:${colour(d.n)}">${esc(d.name)}</span>` : 'drone ' + f.drone} · ${fmt(f.best_score * 100)}% · ${f.sightings} looks</div>
        <div class="btns">${f.state !== 'confirmed' ? `<button class="go" data-mark="confirmed" data-n="${f.n}">Confirm</button>` : ''}
          <button class="no" data-mark="false" data-n="${f.n}">False</button>
          ${near ? `<button data-do="look" data-n="${near.n}" data-find="${f.n}" data-lat="${f.lat}" data-lon="${f.lon}">Look</button>` : ''}</div></div></div>`;
  }
  function eventRow(e, s) {
    const d = e.drone != null ? s.drones.find(x => x.n === e.drone) : null;
    return `<div class="ev${e.kind === 'emergency' ? ' bad' : ''}" data-lat="${e.lat ?? ''}" data-lon="${e.lon ?? ''}"><time>${clock(e.t)}</time>
      <div><b>${esc(e.said)}</b>${d ? ` · <i style="--c:${colour(d.n)}">${esc(d.name)}</i>` : ''}${e.by ? ` · ${esc(e.by)}` : ''}${e.detail ? `<small>${esc(e.detail)}</small>` : ''}</div></div>`;
  }
  function mission(s) {
    const searches = s.drones.map(d => d.search).filter(x => x && ['flying', 'pending', 'paused'].includes(x.state));
    const prog = searches.length ? searches.reduce((a, x) => a + (x.progress ? x.progress.index / Math.max(x.progress.waypoints, 1) : 0), 0) / searches.length : null;
    const pods = s.drones.map(d => d.search?.pod ?? d.search?.pod_expected).filter(Number.isFinite);
    const live = s.drones.filter(d => d.live && Number.isFinite(d.battery));
    const bat = live.length ? live.reduce((a, d) => a + d.battery, 0) / live.length / 100 : null;
    $('mission').innerHTML = [
      [prog, '#38e1d0', prog == null ? '–' : `${Math.round(prog * 100)}%`, 'SEARCH'],
      [pods.length ? Math.max(...pods) : null, '#b98cff', pods.length ? `${Math.round(Math.max(...pods) * 100)}%` : '–', 'POD'],
      [bat, bat != null && bat < .3 ? '#ff4d4d' : '#43d17a', bat == null ? '–' : `${Math.round(bat * 100)}%`, 'FLEET BATTERY'],
    ].map(([val, c, label, name]) => `<div class="gauge">${ring(val, c, label, 58, 5)}<span>${name}</span></div>`).join('');
    $('nSearch').textContent = searches.filter(x => x.state === 'flying').length;
  }
  function lists(s, force) {
    if (!s) return;
    const cards = s.drones.map(droneCard).join('') || '<p class="muted">No drones answering.</p>';
    if (cards !== lists.cards) { lists.cards = cards; $('drones').innerHTML = cards; }   // unchanged: kept, so a click is not lost
    const team =  s.people.map(p => `<div class="person" data-lat="${p.lat}" data-lon="${p.lon}"><i style="background:${esc(p.colour || '#0ff')};box-shadow:0 0 6px ${esc(p.colour || '#0ff')}"></i>
      <b>${esc(p.callsign)}</b><span class="muted">${esc(p.device || '')}</span><span style="flex:1"></span><span class="muted">${p.battery != null ? p.battery + '%' : ''}</span></div>`).join('')
      + (s.away ? `<p class="muted" style="margin:6px 4px">${s.away} connected without a position yet.</p>` : '')
      + (!s.people.length && !s.away ? '<p class="muted" style="margin:6px 4px">No one connected with iTAK.</p>' : '');
    if (team !== lists.team) { lists.team = team; $('people').innerHTML = team; }
    const open = s.finds.filter(f => f.state === 'possible' || f.state === 'confirmed');
    const key = v.tab + '|' + (v.tab === 'finds' ? open.map(f => `${f.n}:${f.state}:${f.snapshot}:${nearestFlying(f)?.n}`).join(',') : s.timeline.map(e => e.t).join(','));
    if (force || key !== lists.key) {             // redrawn only when it changes, so pictures do not flicker
      lists.key = key;
      $('list').innerHTML = v.tab === 'finds' ? (open.map(findCard).join('') || '<p class="muted">Nothing found yet.</p>')
                                              : (s.timeline.map(e => eventRow(e, s)).join('') || '<p class="muted">Nothing yet.</p>');
    }
    document.querySelectorAll('#tabs button').forEach(b => b.classList.toggle('on', b.dataset.tab === v.tab));
    const possible = s.finds.filter(f => f.state === 'possible').length;
    $('tFinds').textContent = possible ? `(${possible})` : '';
    $('nAir').textContent = s.drones.filter(d => d.in_air).length;
    $('nAssets').textContent = s.drones.length;
    $('nTeam').textContent = s.people.length + (s.away || 0);
    $('nPeople').textContent = s.people.length + (s.away || 0);
    $('nFinds').textContent = possible;
    mission(s);
    const L = s.launch || {};
    $('launchSaid').hidden = !L.said || L.state === 'idle' || (L.state === 'ready' && Date.now() / 1000 - (L.since || 0) > 120);
    $('launchSaid').textContent = L.said || '';
    $('launch').disabled = L.state === 'starting';
    const M = s.mission || {};
    if (M.lines && M.lines.length) $('missionSaid').textContent = M.lines.join(' · ');
    const sos = $('sos');
    sos.hidden = !s.alerts.length;
    sos.textContent = s.alerts.map(a => `${a.kind}: ${a.who}`).join(' · ');
  }

  document.addEventListener('click', e => {
    const b = e.target.closest('button');
    if (b && b.dataset.tab) { v.tab = b.dataset.tab; return lists(v.last, true); }
    if (b && b.dataset.mark) return mark(+b.dataset.n, b.dataset.mark);
    if (b && b.dataset.do) {
      const body = { drone: +b.dataset.n, do: b.dataset.do };
      if (b.dataset.id) body.id = b.dataset.id;
      if (b.dataset.do === 'look') Object.assign(body, { lat: +b.dataset.lat, lon: +b.dataset.lon }, b.dataset.find ? { find: +b.dataset.find } : {});
      if (b.dataset.do === 'goto') Object.assign(body, { lat: +b.dataset.lat, lon: +b.dataset.lon, alt: +b.dataset.alt });
      $('menu').hidden = true;
      const asks = { land: 'Land this drone where it is?', home: 'Send this drone home?', stop: 'Stop this search?' };
      return act(body, asks[b.dataset.do]);
    }
    if (e.target.closest('a')) return;
    const sel = e.target.closest('[data-select]');
    if (sel) return select(+sel.dataset.select, false);
    const at = e.target.closest('[data-lat]');
    if (at && at.dataset.lat !== '') goTo(+at.dataset.lat, +at.dataset.lon);
  });

  // ---- draw a search on the map, then choose who flies it
  const drawing = { on: false, pts: [], shape: null, picked: new Set() };
  function startDrawing() {
    if (!v.map) return toast('No map');
    drawing.on = true; drawing.pts = []; drawing.picked = new Set(['all']);
    document.body.classList.add('drawing');
    $('sheet').hidden = false; $('sheetForm').hidden = true; $('startSearch').hidden = true; $('done').hidden = false; $('undo').hidden = false;
    $('sheetSaid').textContent = 'Click the map to add corners. Press Done when the area is drawn.';
    $('missionSaid').textContent = '';
    if (!drawing.shape) drawing.shape = new v.g.Polygon({ map: v.map, strokeColor: '#ffffff', strokeWeight: 2, fillColor: '#38e1d0', fillOpacity: .15, clickable: false });
    drawing.shape.setMap(v.map);
    drawing.shape.setPath([]);
  }
  function stopDrawing() {
    drawing.on = false;
    document.body.classList.remove('drawing');
    $('sheet').hidden = true;
    if (drawing.shape) drawing.shape.setMap(null);
  }
  function pickers() {
    const s = v.last || { drones: [] };
    const auto = s.drones.filter(d => d.live && d.auto !== false);
    $('who2').innerHTML = `<button class="pick${drawing.picked.has('all') ? ' on' : ''}" data-pick="all">All on AUTO (${auto.length})</button>`
      + auto.map(d => `<button class="pick${drawing.picked.has(d.n) ? ' on' : ''}" data-pick="${d.n}" style="--c:${colour(d.n)}">${esc(d.name)}</button>`).join('');
  }
  $('draw').addEventListener('click', startDrawing);
  $('cancel').addEventListener('click', stopDrawing);
  $('undo').addEventListener('click', () => { drawing.pts.pop(); drawing.shape.setPath(drawing.pts.slice()); });
  $('done').addEventListener('click', () => {
    if (drawing.pts.length < 3) return toast('Add at least 3 corners');
    document.body.classList.remove('drawing');
    drawing.on = false;
    $('sheetSaid').textContent = `${drawing.pts.length} corners. Who should search it?`;
    $('sheetForm').hidden = false; $('startSearch').hidden = false; $('done').hidden = true; $('undo').hidden = true;
    pickers();
  });
  $('who2').addEventListener('click', e => {
    const b = e.target.closest('[data-pick]');
    if (!b) return;
    const k = b.dataset.pick === 'all' ? 'all' : +b.dataset.pick;
    if (k === 'all') drawing.picked = new Set(['all']);
    else { drawing.picked.delete('all'); drawing.picked.has(k) ? drawing.picked.delete(k) : drawing.picked.add(k); }
    pickers();
  });
  $('startSearch').addEventListener('click', async () => {
    const body = { polygon: drawing.pts.map(p => [p.lat, p.lng]), height: +$('height').value || 20, name: $('sname').value || 'SEARCH', by: by(),
                   drones: drawing.picked.has('all') ? 'all' : [...drawing.picked] };
    if (!drawing.picked.size) return toast('Choose who searches it');
    try {
      const r = await fetch('/command/search', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
      const d = await r.json();
      if (d.error) return toast(`Refused: ${d.error}`);
      toast(d.said);
      $('missionSaid').textContent = d.said;
      setTimeout(stopDrawing, 6000);
    } catch (e) { toast('The cockpit did not answer'); }
  });
  $('launch').addEventListener('click', async () => {
    if (!confirm('Add another simulated drone at the take-off spot? It takes about a minute.')) return;
    try {
      const r = await fetch('/command/launch', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ by: by() }) });
      const d = await r.json();
      toast(d.error ? `Refused: ${d.error}` : d.said);
    } catch (e) { toast('The cockpit did not answer'); }
    poll();
  });

  // ---- right-click the map: send the selected drone there
  function menuAt(x, y, at) {
    const m = $('menu');
    const s = v.last || { drones: [] };
    const d = s.drones.find(x => x.n === v.selected);
    if (!d) {
      m.innerHTML = '<div class="sub">Select a drone first (click it or its card).</div>';
    } else {
      const alt = Math.max(Math.round(d.height || 0), 20);
      m.innerHTML = `<div class="sub" style="color:${colour(d.n)}">${esc(d.name)} · ${d.auto === false ? 'MANUAL' : 'AUTO'}</div>
        ${d.in_air ? `<button data-do="goto" data-n="${d.n}" data-lat="${at.lat}" data-lon="${at.lng}" data-alt="${alt}">Fly here at ${alt} m</button>
        <button data-do="look" data-n="${d.n}" data-lat="${at.lat}" data-lon="${at.lng}">Look here (circle it)</button>` : `<button data-do="takeoff" data-n="${d.n}">Take off first</button>`}`;
    }
    m.style.left = `${Math.min(x, innerWidth - 190)}px`;
    m.style.top = `${Math.min(y, innerHeight - 120)}px`;
    m.hidden = false;
  }
  document.addEventListener('mousedown', e => { if (!e.target.closest('#menu')) $('menu').hidden = true; });

  function draw(s) {
    if (!v.map || !Html) return;
    for (const f of [drawDrones, drawPeople, drawFinds, drawTiles, fit]) {     // one failing must not stop the rest
      try { f(s); } catch (e) { console.error(e); }
    }
    if (v.follow && v.selected != null) {
      const d = s.drones.find(x => x.n === v.selected);
      if (d && d.live) v.map.panTo(ll(d.lat, d.lon));
    }
  }
  let asking = false;
  function poll() {
    if (asking) return;
    asking = true;
    fetch('/command/state').then(r => r.ok ? r.json() : Promise.reject(r.status)).then(s => {
      v.last = s;
      lists(s);
      draw(s);
      stateHooks.forEach(fn => { try { fn(s, v); } catch (e) { console.error(e); } });
    }).catch(e => { if (e instanceof Error) console.error(e); toast('The cockpit is not answering'); }).finally(() => { asking = false; });
  }
  Object.assign(v, { colour, toast, by, ll, ahead, esc, fmt, act, mark, poll, goTo, select, drawing, redraw: () => v.last && draw(v.last) });
  loadMap();
  poll();
  setInterval(poll, POLL);
})();
