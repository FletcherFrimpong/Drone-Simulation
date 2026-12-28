// The steering page's behaviour. steer.py serves this file fresh on every load, so edits here need only a page reload.
const $ = id => document.getElementById(id);
// film mode (?film=1, used by record_film.py): the view is lifted out of the page's scaled layout to fill the screen.
// This must happen before Google's map starts: moving the map afterwards rebuilds it and the drone is not drawn again
const FILM = new URLSearchParams(location.search).has('film');
if (FILM) { document.body.classList.add('film'); document.body.append($('video')); }

// keep the whole board the same shape as the design, scaled to fit the window
const fit = () => {
  const k = Math.min(innerWidth / 1087, innerHeight / 678);
  $('fit').style.transform = `translate(${(innerWidth - 1087 * k) / 2}px, ${(innerHeight - 678 * k) / 2}px) scale(${k})`;
};
addEventListener('resize', fit); fit();

// audit.py: who is at the controls. Asked once per browser session (remembered for next time), then sent as "by" with
// every command, approve, stop and refuse this page and its panels post (not the sticks), for the audit log and the
// flight record. With certs/roles.txt only an "approver" may approve a search: a refusal asks again on the next load.
(() => {
  if (!FILM && !sessionStorage.operatorAsked) {
    const name = prompt('Your name, for the flight log (who commanded and approved):', localStorage.operator || '');
    if (name !== null) localStorage.operator = name.trim().slice(0, 40);
    sessionStorage.operatorAsked = '1';
  }
  const send = window.fetch.bind(window);
  window.fetch = (url, opts) => {
    if (opts && opts.method === 'POST' && typeof url === 'string' && url.startsWith('/') && url !== '/stick' && localStorage.operator) {
      try {
        const body = JSON.parse(opts.body || '{}');
        if (body && typeof body === 'object' && !body.by) opts = { ...opts, body: JSON.stringify({ ...body, by: localStorage.operator }) };
      } catch (e) { /* not JSON: sent as it is */ }
    }
    const sent = send(url, opts);
    if (url === '/search/approve') sent.then(r => r.clone().json()).then(d => { if (/approver/.test(d.error || '')) delete sessionStorage.operatorAsked; }).catch(() => {});
    return sent;
  };
})();

const post = (path, body) => fetch(path, {method: 'POST', body: JSON.stringify(body)}).catch(() => {});

// ---- the pictures, all from Google's photo-real 3D Aberdeen: the drone seen from just behind, or what its own camera sees
const place = { lat0: 57.1553, lon0: -2.078 };      // the world's centre: replaced by what /map.json says as soon as it loads
const views = ['drone', 'camera'];
let view = views.includes(localStorage.getItem('view')) ? localStorage.getItem('view') : 'drone', chase = view !== 'camera';
const real = { map: null, parts: [], want: null, now: null, spin: 0 };
const inReal = () => !!window.GKEY;
const show = () => {
  chase = view !== 'camera';
  $('video').classList.toggle('real', chase);                     // the crosshair and grid belong to the camera's own view
  $('tdrone').classList.toggle('on', view === 'drone');
  $('tcam').classList.toggle('on', view === 'camera');
  if (inReal()) startReal();
  else $('g3dmsg').textContent = 'The cockpit shows Aberdeen with Google\'s photo-real 3D map, which needs a Google Maps key: save one as described in the README, then reload.';
};
const pick = v => { view = v; localStorage.setItem('view', view); show(); };
const swap = () => pick(views[(views.indexOf(view) + 1) % views.length]);
$('swap').onclick = e => {
  const b = e.target.closest('b');
  if (b && views.includes(b.dataset.v)) pick(b.dataset.v);
  else swap();
};
$('railview').onclick = swap;

const GROUND = 10;      // Google's camera aims at heights above sea level; the beach front is about 10 m up
const LV = window.landingView;
const LEGS = 0.228;                                               // the legs hang 0.228 m below the body
const deg = a => ((a % 360) + 360) % 360;                         // Google takes every angle as 0–360
function startReal() {                                            // loads Google's photo-real 3D map once
  if (real.started) return;
  real.started = true;
  window.gReady = async () => {
    try {
      const lib = await google.maps.importLibrary('maps3d');
      // Safari's engine could otherwise get a model's settings before Google's element was fully set up, which
      // broke the whole map ("Oops! Something went wrong"); so wait until both elements are registered
      await Promise.all(['gmp-map-3d', 'gmp-model-3d'].map(n => customElements.whenDefined(n)));
      real.map = new lib.Map3DElement({ center: { lat: place.lat0, lng: place.lon0, altitude: 30 }, range: 60, tilt: 68, heading: 0, mode: lib.MapMode ? lib.MapMode.SATELLITE : 'SATELLITE', defaultUIHidden: true });
      $('g3d').append(real.map);
      // our own X500, built from Gazebo's meshes by make_drone_model.py, as one model each way: parked (blades still)
      // and flying (propellers as blurred discs, which is all a camera sees of a propeller turning 100 times a second)
      const modes = lib.AltitudeMode || {};
      // on the ground things sit on Google's bare ground, as the simulator's ground is (it has no trees). Google's visible
      // surface (RELATIVE_TO_MESH) was tried: it includes the tree tops, and a drone parked under trees sat on the canopy.
      // In the air the drone is placed by its height above sea level (see below)
      const ground = modes.RELATIVE_TO_GROUND || 'RELATIVE_TO_GROUND';
      real.modes = { surface: ground, absolute: modes.ABSOLUTE || 'ABSOLUTE', clamp: modes.CLAMP_TO_GROUND || 'CLAMP_TO_GROUND' };
      const at = { lat: place.lat0, lng: place.lon0, altitude: 1 };
      const model = src => new lib.Model3DElement({ src: (window.MODELS || '') + src, position: at, altitudeMode: ground, scale: 1, orientation: { heading: 0, tilt: 0, roll: 0 } });
      if (lib.Model3DElement) {
        real.parked = model('/models/drone_parked.glb');
        // the flying drone's propellers are motion-blur discs, as a camera sees blades turning 100 times a second.
        // Swapping between blur versions to show them turning was tried: Google's map then dropped the drone in about
        // half the frames while it drew each new version, so the drone stays one model
        real.flying = model('/models/drone_flying.glb');
        // in the air the drone is placed by its height above sea level, as the camera is and as the simulated drone
        // flies (the simulator has the real ground, hills included). Placed above the ground beneath it instead, it rose
        // and fell with every sea wall, bank and dune under it while the camera stayed level: bumps in the air
        real.flying.altitudeMode = lib.AltitudeMode ? lib.AltitudeMode.ABSOLUTE : 'ABSOLUTE';
        real.shadow = new lib.Model3DElement({ src: (window.MODELS || '') + '/models/shadow.glb', position: at, altitudeMode: ground, scale: 1 });
        [real.parked, real.shadow].forEach(m => real.map.append(m));
      }
      // landing cues (landing_view.js): a dark patch where the legs meet the ground, darker and sharper the nearer they are,
      // and a thin line from the drone down to a ring on the ground while it flies
      if (lib.Polygon3DElement && lib.Polyline3DElement) {
        real.contact = new lib.Polygon3DElement({ altitudeMode: real.modes.clamp, fillColor: 'rgba(0,0,0,0)', strokeWidth: 0, drawsOccludedSegments: false });
        real.drop = new lib.Polyline3DElement({ altitudeMode: ground, strokeColor: 'rgba(255,255,255,0.85)', strokeWidth: 2, outerColor: 'rgba(0,0,0,0.5)', outerWidth: 1 });
        real.ring = new lib.Polyline3DElement({ altitudeMode: real.modes.clamp, strokeColor: 'rgba(255,255,255,0.85)', strokeWidth: 2, outerColor: 'rgba(0,0,0,0.5)', outerWidth: 1 });
      }
      requestAnimationFrame(glide);
      startSmallMap();
    } catch (e) { $('g3dmsg').textContent = 'Google 3D view did not start: ' + e.message; }
  };
  window.gm_authFailure = () => { $('g3dmsg').textContent = 'Google refused the key: check that Maps JavaScript API and Map Tiles API are switched on for it.'; };
  const s = document.createElement('script');
  s.src = `https://maps.googleapis.com/maps/api/js?key=${encodeURIComponent(window.GKEY)}&v=weekly&libraries=maps3d&loading=async&callback=gReady`;
  s.onerror = () => { $('g3dmsg').textContent = 'Could not reach Google Maps.'; };
  document.head.append(s);
}
// Google's map redraws a model each time one of its settings changes, and gives up drawing models that change too often:
// so a setting is only touched when it really differs (positions to about 2 cm, angles to a tenth of a degree)
function put(el, name, value) {
  const key = JSON.stringify(value, (k, v) => typeof v === 'number' ? Math.round(v * (k === 'lat' || k === 'lng' ? 5e6 : 10)) : v);
  if (el['_' + name] !== key) { el['_' + name] = key; el[name] = value; }
}
function place3d(el, lat, lon, alt, orientation) { put(el, 'position', { lat, lng: lon, altitude: alt }); put(el, 'orientation', orientation); }
// a circle of radius r metres round (lat, lon), as Google's map takes a ring of points
function circle(lat, lon, r, points = 20) {
  const mLat = r / 111320, mLon = mLat / Math.cos(lat * Math.PI / 180);
  return Array.from({ length: points + 1 }, (_, i) => { const a = 2 * Math.PI * i / points; return { lat: lat + Math.cos(a) * mLat, lng: lon + Math.sin(a) * mLon }; });
}
// the landing cues, changed at most 10 times a second (each change makes Google redraw them): the contact patch under
// the legs, darker and sharper the nearer the ground; in the air, a line down to a ring on the ground under the drone
function landingCues(n, agl, landed, s) {
  if (!real.contact) return;
  const now = performance.now();
  if (now - (real.cuesAt || 0) < 100) return;
  real.cuesAt = now;
  const dark = landed ? 0.8 : LV.contact(agl);
  put(real.contact, 'fillColor', `rgba(0,0,0,${dark.toFixed(2)})`);
  put(real.contact, 'outerCoordinates', circle(n.lat, n.lon, 0.2 * s));
  real.dropOn = !landed && agl > 0.5;
  if (real.dropOn) {
    put(real.drop, 'coordinates', [{ lat: n.lat, lng: n.lon, altitude: agl }, { lat: n.lat, lng: n.lon, altitude: 0 }]);
    put(real.ring, 'coordinates', circle(n.lat, n.lon, 0.5 * s));
  }
}
// Google's surface and the simulator's ground (from AWS elevation tiles) can differ by a few metres: Google's own
// height at the take-off spot is asked once per take-off spot, and the difference is added to every height above sea
// level the view is given, so the drone lands on the road it shows. Used live only, never kept (Google's terms).
// Needs the Elevation API on the key; without it the difference stays 0, as before.
function groundOffset(w) {
  const o = real.offset || (real.offset = { value: 0, key: '' });
  if (w.amsl == null || w.lat == null || w.armed) return o.value;
  const key = `${w.lat.toFixed(3)},${w.lon.toFixed(3)}`;
  if (o.key === key || o.asking) return o.value;
  o.asking = true;
  google.maps.importLibrary('elevation').then(lib => new lib.ElevationService().getElevationForLocations({ locations: [{ lat: w.lat, lng: w.lon }] }))
    .then(r => {
      const g = r && r.results && r.results[0] && r.results[0].elevation;
      const sim = w.amsl - w.height - LEGS;                // the simulator's ground at the take-off spot, above sea level
      if (Number.isFinite(g) && Math.abs(g - sim) < 15) o.value = g - sim;
      o.key = key;
    })
    .catch(() => { o.key = key; })
    .finally(() => { o.asking = false; });
  return o.value;
}
function showDrone(on, spinning) {                                // the drone itself is left out of its own camera's view
  const shown = { parked: on && !spinning, flying: on && spinning, shadow: on, contact: on, drop: on && real.dropOn, ring: on && real.dropOn };
  for (const k in shown) if (real[k] && (real[k].parentNode === real.map) !== shown[k]) shown[k] ? real.map.append(real[k]) : real[k].remove();
}
// how often the camera and drone move, in ms. When the drone was nine separate models, Google's map stopped drawing it
// above 15 steps a second; as one model it holds at every screen frame (tested at 15, 30 and 60 a second), so the city
// glides under the drone instead of jumping half a metre a step. ?step=66 in the address tries another rate
const STEP = +(new URLSearchParams(location.search).get('step') || 16);
function glide() {                                                // the camera and the drone follow the readings smoothly
  requestAnimationFrame(glide);
  if (!real.map || !real.want || !inReal() || !real.map.isConnected) return;
  // readings arrive a few times a second: between them the drone is carried on at its last speed (for at most half a
  // second), and the drawn drone closes on that predicted spot quickly, so it flies with the real one instead of trailing it
  // the easing is by time, not by frame, so a slow frame doesn't make the drone lurch: about 70% of the way in 0.1 s
  const tick = performance.now(), gap = Math.min(0.25, (tick - (real.tick || tick)) / 1000); real.tick = tick;
  const n = real.now || (real.now = { ...real.want }), w = real.want, f = 1 - Math.exp(-gap / 0.08), v = real.vel;
  const ahead = v ? Math.min(0.5, (performance.now() - v.at) / 1000) : 0;
  const tLat = w.lat + (v ? v.lat * ahead : 0), tLon = w.lon + (v ? v.lon * ahead : 0), tH = w.height + (v ? v.h * ahead : 0);
  n.lat += (tLat - n.lat) * f; n.lon += (tLon - n.lon) * f; n.height += (tH - n.height) * f;
  // turning is predicted the same way, from the turn rate between readings: eased towards each reading alone, the view
  // jumped on every reading and stood still in between, which showed as a fidget whenever the drone turned
  const tHdg = w.heading + (v ? (v.turn || 0) * ahead : 0);
  n.heading += (((tHdg - n.heading) % 360 + 540) % 360 - 180) * f;
  n.roll += ((w.roll || 0) - (n.roll || 0)) * f; n.pitch += ((w.pitch || 0) - (n.pitch || 0)) * f;
  // with the drone in view, camera and models change together 15 times a second: changed any faster (tested: 30 a second),
  // Google's map never finishes drawing the models and the drone vanishes. The drone's own camera has no models, so it runs every frame.
  const now = performance.now();
  if (chase && now - (real.moved || 0) < STEP - 4) return;
  real.moved = now;
  // where the drone took off, in metres above sea level (the autopilot's height above sea level less its height above
  // take-off); GROUND, a guess for the beach front, only until the first reading with both arrives
  const home = (w.amsl != null ? w.amsl - w.height : GROUND + LEGS) + groundOffset(w);
  const h = Math.max(0, n.height), psi = n.heading * Math.PI / 180, mLat = 1 / 111320, mLon = mLat / Math.cos(n.lat * Math.PI / 180);
  // metres between the legs and the ground below (the simulator's ground), eased like the height
  const agl = Math.max(0, (w.clear != null ? w.clear : w.height) + (n.height - w.height));
  const landed = !w.in_air;
  const cam = LV.camera(landed ? 0 : agl, h);
  if (chase) {
    // Google's city is built from aircraft photos: it looks real from the air and lumpy up close, so the camera films
    // from behind and above like a chase drone, pulling back and looking further down as the drone climbs
    // aimed a little above the legs (half a metre at touchdown, so the ground and the gap show under the drone)
    real.map.center = { lat: n.lat, lng: n.lon, altitude: home - LEGS + h + 0.25 * (real.s || 1) + Math.max(0, 0.5 - h) };
    real.map.heading = deg(n.heading + cam.turn);
    // high up the camera sits behind and above, pulling back and levelling out as the drone climbs; below 40 m above
    // the ground it comes lower and closer (landing_view.js), about 7 m back and 12 degrees below level at touchdown.
    // Google's tilt is degrees from straight down: 50 is a steep look down, 78 nearly level
    real.map.tilt = cam.tilt; real.map.range = cam.range;
  } else {
    // the drone's own camera: fixed to the body, looking straight ahead (it dips when the nose dips), held level like a gimbal
    const look = Math.max(20, Math.min(90, 90 + n.pitch)) * Math.PI / 180, r = 120;
    const eye = home + n.height + 0.25;
    real.map.center = { lat: n.lat + Math.cos(psi) * r * Math.sin(look) * mLat, lng: n.lon + Math.sin(psi) * r * Math.sin(look) * mLon, altitude: eye - r * Math.cos(look) };
    real.map.heading = deg(n.heading); real.map.tilt = look * 180 / Math.PI; real.map.range = r;
  }
  showDrone(chase, !!w.armed);
  if (!real.parked) return;
  const drone = w.armed ? real.flying : real.parked;
  // its size: enlarged far away so it can be seen, life size near the ground or the camera (landing_view.js), eased
  const pixels = $('g3d').clientHeight || 400, fov = real.map.fov || 35;
  const wanted = chase ? LV.scale(agl, real.map.range, fov, pixels, landed) : 1;
  real.s = LV.ease(real.s, wanted, gap);
  // Google redraws a model for every change: the size is only touched when it moved by about 3%
  const s = Math.abs(Math.log(real.s / (real.drawn || 1))) > 0.03 ? (real.drawn = real.s) : (real.drawn || real.s);
  [drone, real.shadow].forEach(m => { if (m._s !== s) { m._s = s; m.scale = s; } });
  // the model is grown from its middle, so its middle is lifted by the legs' grown length: the feet stay on the ground.
  // On the ground (parked, or landed with the motors running): on Google's visible surface. In the air: by its height
  // above sea level, level with the camera (placed above the ground beneath it instead, it rose and fell with every
  // sea wall and bank under it while the camera stayed level: bumps in the air)
  put(drone, 'altitudeMode', landed ? real.modes.surface : real.modes.absolute);
  const body = landed ? LEGS * s : home + n.height - LEGS + LEGS * s;
  const tilt = { heading: deg(n.heading), tilt: deg(n.pitch || 0), roll: deg(n.roll || 0) };
  place3d(drone, n.lat, n.lon, body, tilt);
  // the shadow: the drone's own size at every height (a shadow that shrank as it climbed read as the drone going away)
  put(real.shadow, 'position', { lat: n.lat, lng: n.lon, altitude: 0.15 });   // just above the ground, or Google's road surface hides half of it
  landingCues(n, agl, landed, s);
  if (!real.shown) { real.shown = true; $('g3dmsg').textContent = ''; }
}
show();

// ---- commands and steering
const down = new Set();
const cmds = {KeyT: 'takeoff', KeyL: 'land', KeyH: 'home', Space: 'hold'};
const flying = ['KeyW', 'KeyS', 'KeyA', 'KeyD', 'KeyQ', 'KeyE', 'ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight'];
addEventListener('keydown', e => {
  if (e.metaKey || e.ctrlKey || e.altKey) return;      // a browser shortcut (Cmd+T, Cmd+L ...) is not a flight command
  if (!$('pick').hidden) return;                        // the place picker is open: keys are for its search box
  if (cmds[e.code]) { e.preventDefault(); if (!e.repeat) post('/cmd', {name: cmds[e.code]}); }
  if (flying.includes(e.code)) { e.preventDefault(); down.add(e.code); }
  if (e.code === 'KeyV' && !e.repeat) swap();
  if (e.code === 'KeyM' && !e.repeat) sound.toggle();
});
addEventListener('keyup', e => { if (e.key === 'Meta' || e.key === 'Control') down.clear(); else down.delete(e.code); });   // macOS sends no key-up for a key let go while Cmd is held
addEventListener('blur', () => { down.clear(); for (const id in drag) drag[id] = {x: 0, y: 0}; });   // a lost window lets go of every key and stick
document.querySelectorAll('[data-c]').forEach(b => b.onclick = () => post('/cmd', {name: b.dataset.c}));
$('newbat').onclick = () => post('/cmd', {name: 'battery'});     // a full pack: only works on the ground
// on-screen sticks, like a drone remote: drag the left one for height and turn, the right one to move; let go and it springs back
const drag = {stL: {x: 0, y: 0}, stR: {x: 0, y: 0}};
['stL', 'stR'].forEach(id => {
  const ring = $(id).querySelector('.ring');
  const at = e => {
    const r = ring.getBoundingClientRect(), reach = r.width * 0.3;
    let x = (e.clientX - r.left - r.width / 2) / reach, y = -(e.clientY - r.top - r.height / 2) / reach;
    const m = Math.hypot(x, y); if (m > 1) { x /= m; y /= m; }
    drag[id] = {x: Math.abs(x) < 0.15 ? 0 : x, y: Math.abs(y) < 0.15 ? 0 : y};
  };
  ring.onpointerdown = e => { e.preventDefault(); ring.setPointerCapture(e.pointerId); at(e); };
  ring.onpointermove = e => { if (ring.hasPointerCapture(e.pointerId)) at(e); };
  ring.onpointerup = ring.onpointercancel = () => { drag[id] = {x: 0, y: 0}; };
});
const showStick = (id, values) => {             // values: {name: amount}, names as in the labels' data-on
  const el = $(id), c = v => Math.max(-1, Math.min(1, v)).toFixed(2), [x, y] = Object.values(values);
  el.querySelector('.knob').style.setProperty('--x', c(x)); el.querySelector('.knob').style.setProperty('--y', c(y));
  el.classList.toggle('lit', x !== 0 || y !== 0);
  el.querySelectorAll('[data-on]').forEach(s => { const v = values[s.dataset.on.slice(0, -1)];
    s.classList.toggle('on', s.dataset.on.endsWith('+') ? v > 0 : v < 0); });
};
const key = (plus, minus) => (down.has(plus) ? 1 : 0) - (down.has(minus) ? 1 : 0);
const dead = v => !Number.isFinite(v) || Math.abs(v) < 0.12 ? 0 : v;
let wasActive = false;
setInterval(() => {
  const s = {forward: key('ArrowUp', 'ArrowDown'), right: key('KeyD', 'KeyA'), up: key('KeyW', 'KeyS'),
             turn: (key('ArrowRight', 'ArrowLeft') || key('KeyE', 'KeyQ')) * 0.6};
  const pad = [...navigator.getGamepads()].find(p => p && p.mapping === 'standard' && p.axes.length >= 4);   // only a controller with the usual stick layout
  if (pad) {
    const g = {forward: -dead(pad.axes[3]), right: dead(pad.axes[2]), up: -dead(pad.axes[1]), turn: dead(pad.axes[0])};
    for (const k in g) if (g[k] !== 0) s[k] = g[k];
  }
  if (tour.on) Object.assign(s, tourSticks());
  // light the on-screen controls for whatever is steering right now: a click, the keyboard or a game controller
  if (drag.stL.x || drag.stL.y) { s.turn = drag.stL.x * 0.6; s.up = drag.stL.y; }
  if (drag.stR.x || drag.stR.y) { s.right = drag.stR.x; s.forward = drag.stR.y; }
  // the sticks show whatever is steering: a drag, the keyboard or a game controller
  showStick('stL', {turn: s.turn / 0.6, up: s.up});
  showStick('stR', {right: s.right, forward: s.forward});
  const active = Object.values(s).some(v => v !== 0);
  // numbered, so a message that arrives after a newer one (they travel on separate connections) is dropped; counted
  // from the page's start time, so a reloaded page's numbers carry on above the old page's
  s.seq = Math.round((performance.timeOrigin + performance.now()) * 1000);
  if (active || wasActive) post('/stick', s);       // one last all-zero message tells the drone to stop
  wasActive = active;
}, 50);

// ---- live readings
const heights = [], trail = [];
let lastSample = 0;
const clock = s => `${String(Math.floor(s / 60)).padStart(2, '0')}:${String(Math.floor(s % 60)).padStart(2, '0')}`;
const pct = (v, max) => `${Math.max(0, Math.min(100, 100 * v / max))}%`;

// the small map: Google's satellite map with street names, north up and following the drone, with the drone's trail,
// its home and the drone itself drawn on top
let mapInfo = null, mapZoom = +(localStorage.mapZoom || 260);    // metres across the map; click the map to change
const small = { map: null };
async function startSmallMap() {                                  // once Google's script has loaded for the 3D view
  try {
    const { Map } = await google.maps.importLibrary('maps');
    small.map = new Map($('gmap'), { center: { lat: place.lat0, lng: place.lon0 }, zoom: 17, mapTypeId: 'hybrid', tilt: 0,
      disableDefaultUI: true, gestureHandling: 'none', keyboardShortcuts: false, clickableIcons: false, isFractionalZoomEnabled: true });
  } catch (e) { small.map = null; }
}
function followOnSmallMap(t, span) {                              // same scale as the drawing on top: span metres across the map's shorter side
  if (!small.map || t.lat == null) return;
  const el = $('gmap'), across = Math.min(el.clientWidth, el.clientHeight) || 100;
  const zoom = Math.log2(156543.03392 * Math.cos(t.lat * Math.PI / 180) * across / span);
  const key = `${t.lat.toFixed(6)},${t.lon.toFixed(6)},${zoom.toFixed(2)}`;
  if (small.key !== key) { small.key = key; small.map.moveCamera({ center: { lat: t.lat, lng: t.lon }, zoom }); }
}
fetch('/map.json').then(r => r.json()).then(d => { mapInfo = d; if (d.lat0) Object.assign(place, d); }).catch(() => 0);
$('map').addEventListener('click', () => { mapZoom = { 260: 520, 520: 1400, 1400: 120, 120: 260 }[mapZoom] || 260; localStorage.mapZoom = mapZoom; });

function drawMap(t) {
  const c = $('mapc'), w = c.width = c.clientWidth * 2, h = c.height = c.clientHeight * 2, x = c.getContext('2d');
  const span = mapZoom, k = Math.min(w, h) / span, px = (e, n) => [w / 2 + (e - t.east) * k, h / 2 - (n - t.north) * k];
  const known = !!small.map;                                     // north is up, the drone stays in the middle
  if (known) followOnSmallMap(t, span);
  else {
    const step = 50;
    x.strokeStyle = '#34343a'; x.lineWidth = 2; x.beginPath();
    for (let g = Math.floor((t.east - w / k) / step) * step; g < t.east + w / k; g += step) { const [a] = px(g, 0); x.moveTo(a, 0); x.lineTo(a, h); }
    for (let g = Math.floor((t.north - h / k) / step) * step; g < t.north + h / k; g += step) { const [, b] = px(0, g); x.moveTo(0, b); x.lineTo(w, b); }
    x.stroke();
  }
  if (trail.length > 1) {
    x.strokeStyle = known ? '#5ad1ff' : '#8b8b90'; x.lineWidth = 4; x.beginPath();
    trail.forEach((p, i) => { const [a, b] = px(p[0], p[1]); i ? x.lineTo(a, b) : x.moveTo(a, b); });
    x.stroke();
  }
  if (t.home) {
    const [a, b] = px(t.home[0], t.home[1]);
    x.fillStyle = '#ffd45a'; x.beginPath(); x.arc(a, b, 13, 0, 7); x.fill();
    x.fillStyle = '#111'; x.font = 'bold 17px -apple-system,sans-serif'; x.textAlign = 'center'; x.textBaseline = 'middle'; x.fillText('H', a, b + 1);
  }
  x.translate(w / 2, h / 2);
  x.fillStyle = '#1b1b1d'; x.strokeStyle = '#fff'; x.lineWidth = 3; x.beginPath(); x.arc(0, 0, 18, 0, 7); x.fill(); x.stroke();
  x.rotate(t.heading * Math.PI / 180);
  x.fillStyle = '#fff'; x.beginPath(); x.moveTo(0, -11); x.lineTo(7, 8); x.lineTo(0, 4); x.lineTo(-7, 8); x.closePath(); x.fill();
  $('maplbl').textContent = `${$('maplbl').dataset.place ? $('maplbl').dataset.place + ' · ' : ''}${span} M ACROSS · CLICK TO ZOOM`;
}

// ---- sound: made here from the drone's readings, no recordings. Four rotors that follow the throttle and beat against
// each other as the drone tilts, wind that rises with speed, and surf near the shore. Browsers only allow sound after
// a click or a key press, so it starts with the first one.
const sound = {
  on: localStorage.sound !== 'off', ctx: null, n: {},
  start() {
    if (this.ctx || !this.on) return;
    const c = this.ctx = new (window.AudioContext || window.webkitAudioContext)(), n = this.n;
    const gain = (v, to) => { const g = c.createGain(); g.gain.value = v; g.connect(to); return g; };
    const filter = (type, f, q, to) => { const b = c.createBiquadFilter(); b.type = type; b.frequency.value = f; b.Q.value = q; b.connect(to); return b; };
    const hiss = c.createBuffer(1, c.sampleRate * 4, c.sampleRate), d = hiss.getChannelData(0);
    for (let i = 0; i < d.length; i++) d[i] = Math.random() * 2 - 1;
    const noise = to => { const s = c.createBufferSource(); s.buffer = hiss; s.loop = true; s.loopStart = Math.random() * 2; s.connect(to); s.start(0, Math.random() * 3); };
    const limit = c.createDynamicsCompressor(); limit.connect(c.destination);
    n.all = gain(0, limit);
    n.rotors = gain(0, n.all); n.tone = filter('lowpass', 900, 0.7, n.rotors);
    n.motor = [0, 1, 2, 3].map(() => {            // each rotor: its blades' buzz, and a softer hum an octave below
      const buzz = c.createOscillator(), hum = c.createOscillator();
      buzz.type = 'sawtooth'; hum.type = 'triangle';
      buzz.connect(gain(0.22, n.tone)); hum.connect(gain(0.3, n.tone)); buzz.start(); hum.start();
      return { buzz, hum };
    });
    n.wash = gain(0, n.all); n.washTone = filter('bandpass', 1400, 0.6, n.wash); noise(n.washTone);       // air thrown down by the blades
    n.wind = gain(0, n.all); n.windTone = filter('lowpass', 400, 0.5, n.wind); noise(n.windTone);
    n.surf = gain(0, n.all); n.swell = gain(0.55, n.surf); noise(filter('lowpass', 520, 0.4, n.swell));
    const wave = c.createOscillator(); wave.frequency.value = 0.11; wave.connect(gain(0.4, n.swell.gain)); wave.start();   // a wave about every 9 seconds
    n.all.gain.setTargetAtTime(0.8, c.currentTime, 0.3);
  },
  toggle() {
    this.on = !this.on; localStorage.sound = this.on ? 'on' : 'off';
    if (this.on) { this.start(); this.ctx.resume(); } else if (this.ctx) this.ctx.suspend();
    this.label();
  },
  label() { $('snd').textContent = this.on ? 'SOUND ON' : 'SOUND OFF'; $('snd').style.opacity = this.on ? '' : 0.55; },
  // t: the drone's readings, or null when there are none (everything fades out)
  follow(t) {
    if (!this.ctx) return;
    const n = this.n, now = this.ctx.currentTime, to = (param, v, slow = 0.18) => param.setTargetAtTime(v, now, slow);
    const flying = t && t.armed;
    // how hard the motors work, 0 to 1: the autopilot's own figure, or a fair guess from the motion if it sends none
    const tilt = t ? Math.hypot(t.roll, t.pitch) : 0;
    const work = !flying ? 0 : t.throttle != null ? t.throttle / 100
      : t.height < 0.3 && t.speed < 0.3 ? 0.12 : Math.max(0.2, Math.min(1, 0.6 + 0.05 * t.climb + 0.0004 * tilt * tilt));
    const pitch = 75 + 230 * work;                // blade-pass frequency, Hz: about 100 idling on the ground, 220 hovering
    n.motor.forEach((m, i) => {
      const lean = flying ? 0.004 * ((i < 2 ? 1 : -1) * t.pitch + (i % 2 ? 1 : -1) * t.roll) : 0;    // front and back, left and right work unequally in a tilt
      const f = pitch * (1 + [-0.013, 0.006, -0.004, 0.011][i] + lean);
      to(m.buzz.frequency, f, 0.12); to(m.hum.frequency, f / 2, 0.12);
    });
    to(n.tone.frequency, 500 + 2600 * work);
    to(n.rotors.gain, flying ? 0.16 + 0.5 * work : 0, flying ? 0.18 : 0.5);
    to(n.wash.gain, flying ? 0.05 + 0.22 * work * work : 0, 0.3);
    const speed = t ? Math.hypot(t.speed, t.climb) : 0;
    to(n.windTone.frequency, 300 + 110 * speed, 0.4);
    to(n.wind.gain, t ? Math.min(0.45, 0.02 + 0.0006 * t.height + 0.0022 * speed * speed) : 0, 0.5);
    const shore = t && mapInfo && mapInfo.sea_east != null ? Math.hypot(Math.max(0, mapInfo.sea_east - t.east), t.height) : null;   // metres to the water's edge
    to(n.surf.gain, shore == null ? 0 : 0.3 / (1 + (shore / 110) ** 2), 1.0);
  },
};
sound.label();
$('snd').onclick = () => sound.toggle();
['pointerdown', 'keydown'].forEach(kind => addEventListener(kind, () => sound.start(), { capture: true }));

function update(t) {
  sound.follow(t);
  lastTel = t;
  if (typeof filmUpdate === 'function') filmUpdate(t);
  if (t && t.lat && t.t_ms != null) {                // the autopilot's own velocities and turn rate, for glide() to carry the
    if (!real.vel || real.vel.t_ms !== t.t_ms) {      // drone on with; a repeat of the same reading keeps the prediction going
      const m = 1 / 111320;
      real.vel = { lat: (t.vn || 0) * m, lon: (t.ve || 0) * m / Math.cos(t.lat * Math.PI / 180), h: t.climb || 0, turn: t.yaw_rate || 0, at: performance.now(), t_ms: t.t_ms };
    }
  }
  if (t && t.lat) real.want = { lat: t.lat, lon: t.lon, height: t.height, heading: t.heading, roll: t.roll, pitch: t.pitch, armed: t.armed, throttle: t.throttle, amsl: t.amsl, clear: t.clear, in_air: t.in_air };
  if (!t) { $('amber').textContent = 'WAITING FOR DRONE'; return; }
  const tilt = Math.hypot(t.roll, t.pitch);
  // the landing readout: height above the ground to a tenth of a metre and the climb, amber below 5 m, red below 1 m,
  // and LANDED from the autopilot's own judgement (its landed state), as DJI's apps show it
  const agl = t.clear != null ? Math.max(0, t.clear) : Math.max(0, t.height), climb = t.climb || 0;
  const arrow = Math.abs(climb) < 0.1 ? '' : ` ${climb > 0 ? '▲' : '▼'}${Math.abs(climb).toFixed(1)}`;
  $('amber').textContent = t.in_air ? `${t.mode} • ${agl.toFixed(1)} M UP${arrow}` : `${t.mode} • ${t.height.toFixed(1)} M`;
  $('amber').className = 'amber' + (t.in_air && agl < 1 ? ' red' : t.in_air && agl < 5 ? ' low' : '');
  $('landed').hidden = !!t.in_air;
  $('landed').textContent = t.armed ? 'LANDED' : 'ON THE GROUND';
  // battery warning: a pill at the bottom of the view with a battery that empties, the percentage and what is happening;
  // the edge-of-the-map warning uses the same pill with a map pin instead of the battery
  $('alarm').hidden = !t.alarm;
  if (t.alarm && t.alarm.startsWith('EDGE')) {
    $('alarm').className = '';
    $('alarm').innerHTML = `<svg viewBox="0 0 24 24"><path d="M12 21s-6-5.5-6-11a6 6 0 0 1 12 0c0 5.5-6 11-6 11z"/><circle cx="12" cy="10" r="2"/></svg><b>${t.alarm}</b>`;
  } else if (t.alarm) {
    const p = Math.max(0, t.battery || 0);
    $('alarm').className = /EMPTY|FAILING|DEAD|TOO LOW/.test(t.alarm) ? 'bad' : '';
    $('alarm').innerHTML = `<svg viewBox="0 0 24 24"><rect x="2" y="7" width="17" height="10" rx="2"/><path d="M22 11v2"/>` +
      `<rect x="4" y="9" width="${Math.max(1, 13 * p / 100).toFixed(1)}" height="6" rx="1" fill="currentColor" stroke="none"/></svg>` +
      `<span class="pc">${p}%</span><b>${t.alarm}</b>`;
  }
  $('lvl').style.setProperty('--w', pct(tilt, 30)); $('tilt').textContent = `${tilt.toFixed(0)}°`;
  $('hor').style.transform = `translateY(${(t.pitch * 2).toFixed(1)}px) rotate(${(-t.roll).toFixed(1)}deg)`;
  $('timer').textContent = $('ft').textContent = clock(t.flight);
  $('bat').textContent = t.battery == null ? '–' : `${t.battery}%`;
  $('bat').style.color = t.battery == null ? '' : t.battery <= 7 ? '#ff5a4d' : t.battery <= 15 ? '#ff9f43' : t.battery <= 40 ? '#ffd45a' : '#59d37a';
  const left = t.battery_min == null ? '' : ` · ${t.battery_v.toFixed(1)} V` + (t.armed ? ` · about ${Math.floor(t.battery_min)} min left` : '');
  $('motors').textContent = (t.armed ? (t.steering ? 'motors running · you are steering' : 'motors running') : 'motors off') + left;
  // on the ground with a part-used pack it can be swapped: a quiet choice while there is plenty left, and a green
  // prompt only once it's low (15% or less; at 7% or less take-off is refused until a full one is fitted)
  $('newbat').hidden = !(t.battery_min != null && !t.armed && t.battery < 100);
  const low = t.battery <= 15;
  $('newbat').classList.toggle('quiet', !low);
  $('newbat').textContent = low ? 'FIT A FULL BATTERY' : 'SWAP BATTERY';
  $('gpsbar').style.setProperty('--w', pct(t.sats || 0, 12)); $('batbar').style.setProperty('--w', pct(t.battery || 0, 100));
  $('spd').textContent = `${t.speed.toFixed(1)} m/s`; $('hgt').textContent = `${t.height.toFixed(1)} m`;
  $('east').textContent = `${t.east.toFixed(0)} m`.replace('-', '−'); $('north').textContent = `${t.north.toFixed(0)} m`.replace('-', '−');
  $('face').textContent = $('deg').textContent = `${t.heading.toFixed(0)}°`;
  document.querySelectorAll('#modes p').forEach(p => p.classList.toggle('on', p.dataset.m === t.mode));
  $('needle').style.transform = `translate(-50%,-78%) rotate(${t.heading}deg)`;
  $('coords').textContent = `${Math.abs(t.lat).toFixed(4)}° ${t.lat >= 0 ? 'N' : 'S'}, ${Math.abs(t.lon).toFixed(4)}° ${t.lon >= 0 ? 'E' : 'W'}`;
  $('hval').textContent = `H ${t.height.toFixed(1)}`;
  if (Date.now() - lastSample > 2000) {                        // a point every 2 s: about 3 minutes of height, 10 of track
    lastSample = Date.now();
    heights.push(t.height); if (heights.length === 1) heights.push(t.height); if (heights.length > 90) heights.shift();
    trail.push([t.east, t.north]); if (trail.length > 300) trail.shift();
    const top = Math.max(10, ...heights) * 1.1;
    $('hpath').setAttribute('d', 'M0 46' + heights.map((v, i) => `L${(100 * i / Math.max(1, heights.length - 1)).toFixed(1)} ${(46 - 44 * v / top).toFixed(1)}`).join('') + 'L100 46z');
  }
  drawMap(t);
}
// The badge says LIVE only while readings are really arriving: not when this page has lost the steering program,
// nor when the steering program has lost the drone.
let missed = 0, asking = false;
const live = ok => { $('badge').textContent = ok ? 'LIVE' : 'NO LINK'; $('badge').style.color = ok ? '' : '#ff6b5e'; };
setInterval(() => {                                  // 10 a second, as the drone reports; one question at a time, so a slow
  if (asking) return;                                // answer does not pile requests up behind it
  asking = true;
  fetch('/status').then(r => r.json()).then(j => { missed = 0; live(j.link); update(j.tel); if (!j.tel && j.text) $('amber').textContent = j.text.toUpperCase().slice(0, 40); })
    .catch(() => { if (++missed > 10) { live(false); $('amber').textContent = 'STEERING PROGRAM NOT RUNNING'; } })
    .finally(() => { asking = false; });
}, 100);

// ---- film mode (?film=1): full screen real city from the chase camera, with the names of well-known places
if (FILM) pick('drone');
const SPOTS = [                                       // from OpenStreetMap; shown within "near" metres
  { lat: 57.15524, lon: -2.07966, near: 110, name: 'Beach Ballroom', sub: 'On the Esplanade since 1929' },
  { lat: 57.15110, lon: -2.07938, near: 130, name: "Codona's", sub: 'Amusement park and the big wheel' },
  { lat: 57.15634, lon: -2.08101, near: 110, name: 'Linx Ice Arena', sub: 'Beach Boulevard' },
  { lat: 57.15718, lon: -2.08386, near: 130, name: 'Broad Hill', sub: 'Looking over the Links and the sea' },
  { lat: 57.15873, lon: -2.08842, near: 170, name: 'Pittodrie Stadium', sub: 'Home of Aberdeen FC' },
  { lat: 57.15422, lon: -2.08229, near: 110, name: 'Transition Extreme', sub: 'Skate park and climbing centre' },
  { lat: 57.15306, lon: -2.07734, near: 140, name: 'Aberdeen Beach', sub: 'Two miles of sand along the North Sea' },
  { lat: 57.15665, lon: -2.07734, near: 140, name: 'Aberdeen Beach', sub: 'Two miles of sand along the North Sea' },
  { lat: 57.15907, lon: -2.07767, near: 120, name: 'Aberdeen Beach', sub: 'Looking north towards the Don' },
];
function filmUpdate(t) {
  if (!(FILM || tour.on) || !t) return;
  $('fh').textContent = `${Math.max(0, t.height).toFixed(0)} m`;
  $('fs').textContent = `${(t.speed || 0).toFixed(1)} m/s`;
  if (t.battery != null) $('fb').textContent = `${t.battery}%`;
  const m = 111320, c = Math.cos(t.lat * Math.PI / 180);
  let best = null, bestD = 1e9;
  for (const p of SPOTS) {
    const d = Math.hypot((p.lat - t.lat) * m, (p.lon - t.lon) * m * c);
    if (d < p.near && d < bestD) { best = p; bestD = d; }
  }
  if (best && t.height > 8) { $('fspotb').textContent = best.name; $('fspots').textContent = best.sub; }
  $('fspot').classList.toggle('on', !!best && t.height > 8);
}

// ---- the tour pilot (startTour() from the console): flies the beach and the well-known places with the on-screen
// sticks, exactly as a person would, so the sticks, readings and map show every move. Any key or drag hands back control
let lastTel = null;
const TOUR = [                      // east, north (metres from the world's centre), a name, seconds to stop and look
  [-100, -6, 'Beach Ballroom'], [40, -60, 'the beach'], [40, -350, 'along the beach'], [-83, -467, "Codona's", 4],
  [-260, -120, 'Transition Extreme'], [-355, 209, 'Broad Hill'], [-560, 355, 'Pittodrie Stadium', 6, 285],
  [-182, 115, 'Linx Ice Arena'], [20, 420, 'the beach, north end'], [40, 150, 'along the beach'], [-180, -20, 'home'],
];
const TOUR_HEIGHT = 45;
const tour = {on: false, i: 0, hold: 0, sticks: {forward: 0, right: 0, up: 0, turn: 0}, landing: false};
function startTour() {
  if (picker.data && picker.data.current.place !== 'aberdeen') return 'the tour flies Aberdeen beach: choose Aberdeen first (P)';
  Object.assign(tour, {on: true, i: 0, hold: 0, landing: false});
  document.body.classList.add('tourcap');
  if (!lastTel || !lastTel.in_air) post('/cmd', {name: 'takeoff'});
  return 'tour started';
}
function stopTour() { tour.on = false; tour.sticks = {forward: 0, right: 0, up: 0, turn: 0}; return 'tour stopped'; }
addEventListener('keydown', () => tour.on && stopTour());
function tourSticks() {
  const t = lastTel, want = {forward: 0, right: 0, up: 0, turn: 0};
  if (!t || !t.armed || t.height < 1.5) return tour.sticks;        // until the take-off has lifted it
  const [e, n, name, stay, face] = TOUR[tour.i];
  const de = e - t.east, dn = n - t.north, dist = Math.hypot(de, dn);
  const wrap = a => ((a + 540) % 360) - 180;
  const err = wrap(Math.atan2(de, dn) * 180 / Math.PI - t.heading);
  want.up = Math.max(-1, Math.min(1, (TOUR_HEIGHT - t.height) / 12));
  if (dist > 12) {
    want.turn = Math.max(-1, Math.min(1, err / 50)) * 0.6;
    const facing = Math.max(0, Math.cos(err * Math.PI / 180)) ** 3;   // only push forward once roughly facing the place
    want.forward = Math.min(1, dist / 60) * facing;
  } else if (stay && tour.hold < stay * 20) {                      // stop and look around (20 ticks a second)
    tour.hold++;
    if (face != null) want.turn = Math.max(-1, Math.min(1, wrap(face - t.heading) / 40)) * 0.6;
  } else if (tour.i < TOUR.length - 1) {
    tour.i++; tour.hold = 0;
  } else if (!tour.landing) {
    tour.landing = true; post('/cmd', {name: 'land'}); stopTour(); return tour.sticks;
  }
  for (const k in want) tour.sticks[k] += Math.max(-0.06, Math.min(0.06, want[k] - tour.sticks[k]));   // smooth, like a thumb
  for (const k in tour.sticks) if (Math.abs(tour.sticks[k]) < 0.02) tour.sticks[k] = 0;
  return tour.sticks;
}

// ---- the place picker (P): fly anywhere. Choosing a place builds it the first time (a minute or two: the real
// ground out to 10 km and the buildings near the centre), then the simulator restarts there and this page reloads
const picker = { data: null, country: null, target: null, timer: null, found: null };
const esc = s => String(s).replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
function placeLabel(c) { return c && c.name ? (c.country ? `${c.name}, ${c.country}` : c.name) : '–'; }
function loadPlaces() {
  return fetch('/places').then(r => r.json()).then(d => {
    picker.data = d;
    const here = d.current;
    $('pnow').textContent = `Flying at ${placeLabel(here)}. Pick a city, or search for any place.`;
    $('where').textContent = here.place === 'aberdeen' ? 'Simulated · Aberdeen beach, live feed' : `Simulated · ${here.name}, live feed`;
    if (here.place !== 'aberdeen') $('maplbl').dataset.place = here.name.toUpperCase();
    if (d.switch && !d.switch.done && !d.switch.failed && Date.now() / 1000 - d.switch.at < 1800) followSwitch(d.switch);
    return d;
  });
}
function drawCountries() {
  const list = picker.data.countries;
  if (!picker.country) picker.country = (list.find(g => g.cities.some(c => c.place === picker.data.current.place)) || list[0]).country;
  $('pcountries').innerHTML = list.map(g => `<div class="tap${g.country === picker.country && !picker.found ? ' on' : ''}" data-country="${esc(g.country)}">${esc(g.country)}</div>`).join('');
  $('pcountries').querySelectorAll('[data-country]').forEach(el => el.onclick = () => { picker.country = el.dataset.country; picker.found = null; $('pq').value = ''; drawCountries(); drawCities(); });
}
function cityCard(c, i) {
  const here = c.place === picker.data.current.place;
  const badge = here ? '<em class="ok">YOU ARE HERE</em>' : c.built ? '<em class="ok">READY · ABOUT 30 S</em>' : '<em>FIRST VISIT · BUILT IN A MINUTE OR TWO</em>';
  const sub = c.spot || [c.near, c.country].filter(Boolean).join(', ') + (c.kind ? ` · ${c.kind}` : '');
  return `<div class="pc tap${here ? ' here' : ''}" data-i="${i}"><b>${esc(c.name)}</b><span>${esc(sub)}</span>${badge}</div>`;
}
function drawCities(note) {
  const cities = picker.found || (picker.data.countries.find(g => g.country === picker.country) || {cities: []}).cities;
  const title = picker.found ? (picker.found.length ? 'SEARCH RESULTS · FROM OPENSTREETMAP' : 'NOTHING FOUND: TRY ANOTHER NAME') : picker.country.toUpperCase();
  $('pcities').innerHTML = `<h4>${esc(title)}</h4>` + cities.map(cityCard).join('') + (note ? `<div id="pmsg">${esc(note)}</div>` : '');
  $('pcities').querySelectorAll('[data-i]').forEach(el => el.onclick = () => choosePlace(cities[+el.dataset.i]));
}
function openPicker() {
  $('pick').hidden = false;
  loadPlaces().then(() => { if ($('pstatus').hidden) { drawCountries(); drawCities(); } }).catch(() => { $('pcities').innerHTML = '<div id="pmsg">The steering program is not answering.</div>'; });
  setTimeout(() => $('pq').focus(), 50);
}
function closePicker() { if ($('pstatus').hidden || $('pstatus').classList.contains('bad')) $('pick').hidden = true; }
function choosePlace(c) {
  if (c.place === picker.data.current.place) return closePicker();
  post('/place', {place: c.place, name: c.name, country: c.country || '', lat: c.lat, lon: c.lon}).then(r => r && r.json()).then(r => {
    if (!r) return drawCities('The steering program is not answering.');
    if (r.error) return drawCities(r.error.charAt(0).toUpperCase() + r.error.slice(1) + '.');
    followSwitch({place: r.place, name: r.name, stage: `Getting ready to fly at ${r.name}`});
  });
}
function followSwitch(s) {
  picker.target = s.place;
  $('pick').hidden = false; $('pstatus').hidden = false; $('pstatus').classList.remove('bad'); $('pback').hidden = true;
  $('pstage').textContent = s.stage; $('psub').textContent = 'The simulator restarts at the new place; this page reloads when it is ready.';
  clearInterval(picker.timer);
  picker.timer = setInterval(() => fetch('/switch').then(r => r.json()).then(d => {
    const w = d.switch || {};
    if (w.failed) {
      clearInterval(picker.timer);
      $('pstatus').classList.add('bad'); $('pstage').textContent = 'That place could not be opened';
      $('psub').textContent = w.failed; $('pback').hidden = false;
    } else if (w.done && d.current === picker.target) {
      clearInterval(picker.timer); $('pstage').textContent = `Ready at ${w.name}`; setTimeout(() => location.reload(), 600);
    } else if (w.stage) $('pstage').textContent = w.stage;
  }).catch(() => { $('pstage').textContent = 'Restarting the simulator…'; }), 1000);
}
$('pback').onclick = () => { $('pstatus').hidden = true; loadPlaces().then(() => { drawCountries(); drawCities(); }); };
$('railplace').onclick = openPicker;
$('pclose').onclick = closePicker;
let searchWait = null;
$('pq').addEventListener('input', () => {
  clearTimeout(searchWait);
  const q = $('pq').value.trim();
  if (q.length < 2) { picker.found = null; drawCountries(); drawCities(); return; }
  searchWait = setTimeout(() => fetch('/places/search?q=' + encodeURIComponent(q)).then(r => r.json()).then(d => {
    if ($('pq').value.trim() !== q) return;
    picker.found = d.found; drawCountries(); drawCities(d.error);
  }), 450);
});
addEventListener('keydown', e => {
  if (e.metaKey || e.ctrlKey || e.altKey) return;
  if (!$('pick').hidden) { if (e.code === 'Escape') closePicker(); return; }
  if (e.code === 'KeyP' && !e.repeat) { e.preventDefault(); openPicker(); }
});
loadPlaces().catch(() => 0);
