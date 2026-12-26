// The steering page's behaviour. steer.py serves this file fresh on every load, so edits here need only a page reload.
const $ = id => document.getElementById(id);
// film mode (?film=1, used by record_film.py): the view is lifted out of the page's scaled layout to fill the screen.
// This must happen before Google's map starts: moving the map afterwards rebuilds it and the drone is not drawn again
const FILM = new URLSearchParams(location.search).has('film');
if (FILM) { document.body.classList.add('film'); document.body.append($('video')); }
const CAM = 'http://localhost:8090/';

// keep the whole board the same shape as the design, scaled to fit the window
const fit = () => {
  const k = Math.min(innerWidth / 1087, innerHeight / 678);
  $('fit').style.transform = `translate(${(innerWidth - 1087 * k) / 2}px, ${(innerHeight - 678 * k) / 2}px) scale(${k})`;
};
addEventListener('resize', fit); fit();

const post = (path, body) => fetch(path, {method: 'POST', body: JSON.stringify(body)}).catch(() => {});

// ---- the pictures: the drone seen from just behind, or what its own camera sees; each either in our drawn world
// (Gazebo) or, with "Real city" switched on, in Google's photo-real 3D Aberdeen
const place = { lat0: 57.1553, lon0: -2.078 };      // the world's centre: replaced by what /map.json says as soon as it loads
const views = ['drone', 'camera'];
let realOn = !!window.GKEY && (localStorage.getItem('real') === '1' || localStorage.getItem('view') === 'real');
let view = views.includes(localStorage.getItem('view')) ? localStorage.getItem('view') : 'drone', chase = view !== 'camera';
const real = { map: null, parts: [], want: null, now: null, spin: 0 };
const inReal = () => realOn && !!window.GKEY;
const show = () => {
  chase = view !== 'camera';
  $('view').src = inReal() ? '' : CAM + (chase ? 'chase' : 'video') + '?' + Date.now();   // a fresh connection every time, so a picture that stalled (simulator restarted) comes back
  $('view').style.visibility = inReal() ? 'hidden' : '';
  $('g3d').style.display = inReal() ? 'block' : 'none';
  $('video').classList.toggle('realmap', inReal());
  $('video').classList.toggle('real', inReal() && chase);           // the crosshair and grid belong to the camera's own view
  $('tdrone').classList.toggle('on', view === 'drone');
  $('tcam').classList.toggle('on', view === 'camera');
  $('treal').classList.toggle('on', inReal());
  if (inReal()) startReal();
};
const pick = v => { view = v; localStorage.setItem('view', view); show(); };
const swap = () => pick(views[(views.indexOf(view) + 1) % views.length]);
$('swap').onclick = e => {
  const b = e.target.closest('b');
  if (b && b.dataset.v === 'real') { realOn = !realOn; localStorage.setItem('real', realOn ? '1' : '0'); show(); }
  else if (b && views.includes(b.dataset.v)) pick(b.dataset.v);
  else swap();
};
$('railview').onclick = swap;
$('treal').style.display = window.GKEY ? '' : 'none';

const GROUND = 10;      // Google's camera aims at heights above sea level; the beach front is about 10 m up
const SIZE = 8;         // how many times life size the X500 is drawn, so it can be seen from a filming distance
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
      const ground = lib.AltitudeMode ? lib.AltitudeMode.RELATIVE_TO_GROUND : 'RELATIVE_TO_GROUND';
      const at = { lat: place.lat0, lng: place.lon0, altitude: 1 };
      const model = src => new lib.Model3DElement({ src: (window.MODELS || '') + src, position: at, altitudeMode: ground, scale: SIZE, orientation: { heading: 0, tilt: 0, roll: 0 } });
      if (lib.Model3DElement) {
        real.parked = model('/models/drone_parked.glb');
        real.flying = model('/models/drone_flying.glb');
        real.shadow = new lib.Model3DElement({ src: (window.MODELS || '') + '/models/shadow.glb', position: at, altitudeMode: ground, scale: SIZE });
        [real.parked, real.shadow].forEach(m => real.map.append(m));
      }
      requestAnimationFrame(glide);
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
function showDrone(on, spinning) {                                // the drone itself is left out of its own camera's view
  const shown = { parked: on && !spinning, flying: on && spinning, shadow: on };
  for (const k in shown) if ((real[k].parentNode === real.map) !== shown[k]) shown[k] ? real.map.append(real[k]) : real[k].remove();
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
  const h = Math.max(0, n.height), psi = n.heading * Math.PI / 180, mLat = 1 / 111320, mLon = mLat / Math.cos(n.lat * Math.PI / 180);
  if (chase) {
    // Google's city is built from aircraft photos: it looks real from the air and lumpy up close, so the camera films
    // from behind and above like a chase drone, pulling back and looking further down as the drone climbs
    real.map.center = { lat: n.lat, lng: n.lon, altitude: GROUND + Math.max(1, h) };
    real.map.heading = deg(n.heading);
    // low down the camera looks down more steeply, so it sits about 20 m above the drone and clear of the buildings
    // around it (Google's map can't tell the camera to avoid them); higher up it levels out to show the horizon.
    // Google's tilt is degrees from straight down: 50 is a steep look down, 68 a shallow one
    real.map.tilt = 50 + Math.min(18, h * 0.45); real.map.range = 30 + h * 0.8;
  } else {
    // the drone's own camera: fixed to the body, looking straight ahead (it dips when the nose dips), held level like a gimbal
    const look = Math.max(20, Math.min(90, 90 + n.pitch)) * Math.PI / 180, r = 120;
    const eye = GROUND + h + 0.25;
    real.map.center = { lat: n.lat + Math.cos(psi) * r * Math.sin(look) * mLat, lng: n.lon + Math.sin(psi) * r * Math.sin(look) * mLon, altitude: eye - r * Math.cos(look) };
    real.map.heading = deg(n.heading); real.map.tilt = look * 180 / Math.PI; real.map.range = r;
  }
  showDrone(chase, !!w.armed);
  if (!real.parked) return;
  const drone = w.armed ? real.flying : real.parked;
  const body = h + LEGS * SIZE, pr = (n.pitch || 0) * Math.PI / 180, rr = (n.roll || 0) * Math.PI / 180;
  const tilt = { heading: deg(n.heading), tilt: deg(n.pitch || 0), roll: deg(n.roll || 0) };
  place3d(drone, n.lat, n.lon, body, tilt);
  // the shadow stays on the ground under the drone, shrinking as it climbs, gone by about 40 m
  put(real.shadow, 'position', { lat: n.lat, lng: n.lon, altitude: 0.15 });   // just above the ground, or Google's road surface hides half of it
  put(real.shadow, 'scale', Math.round(SIZE * Math.max(0.05, 1 - h / 40) * 4) / 4);
  if (!real.shown) { real.shown = true; $('g3dmsg').textContent = ''; }
}
show();
const backdrop = () => { if (!inReal()) $('back').style.backgroundImage = `url(${CAM}${chase ? 'chase' : 'video'}.jpg?${Date.now()})`; };
backdrop(); setInterval(backdrop, 8000);
$('view').onerror = () => { if (!inReal()) setTimeout(show, 2000); };
document.addEventListener('visibilitychange', () => { if (!document.hidden) show(); });

// ---- commands and steering
const down = new Set();
const cmds = {KeyT: 'takeoff', KeyL: 'land', KeyH: 'home', Space: 'hold'};
const flying = ['KeyW', 'KeyS', 'KeyA', 'KeyD', 'KeyQ', 'KeyE', 'ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight'];
addEventListener('keydown', e => {
  if (e.metaKey || e.ctrlKey || e.altKey) return;      // a browser shortcut (Cmd+T, Cmd+L ...) is not a flight command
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

const mapPhoto = new Image();                                   // the real place from above, with its street names
let mapInfo = null, mapZoom = +(localStorage.mapZoom || 260);    // metres across the map; click the map to change
mapPhoto.src = '/map.jpg';
fetch('/map.json').then(r => r.json()).then(d => { mapInfo = d; if (d.lat0) Object.assign(place, d); }).catch(() => 0);
$('map').addEventListener('click', () => { mapZoom = { 260: 520, 520: 1400, 1400: 120, 120: 260 }[mapZoom] || 260; localStorage.mapZoom = mapZoom; });

function drawMap(t) {
  const c = $('mapc'), w = c.width = c.clientWidth * 2, h = c.height = c.clientHeight * 2, x = c.getContext('2d');
  const span = mapZoom, k = Math.min(w, h) / span, px = (e, n) => [w / 2 + (e - t.east) * k, h / 2 - (n - t.north) * k];
  const known = mapInfo && mapPhoto.complete && mapPhoto.naturalWidth;
  if (known) {                                                   // north is up, the drone stays in the middle
    const H = mapInfo.half, [a, b] = px(-H, H);
    x.imageSmoothingQuality = 'high';
    x.drawImage(mapPhoto, a, b, 2 * H * k, 2 * H * k);
    x.fillStyle = 'rgba(0,0,0,.16)'; x.fillRect(0, 0, w, h);
    x.textAlign = 'center'; x.textBaseline = 'middle'; x.lineJoin = 'round';
    for (const p of mapInfo.places) {
      if (p.road ? span > 700 : span > 1000) continue;           // names only when close enough to read
      const [u, v] = px(p.e, p.n);
      if (u < -100 || v < -30 || u > w + 100 || v > h + 30) continue;
      x.save(); x.translate(u, v); if (p.road) x.rotate(-p.turn * Math.PI / 180);
      x.font = `${p.road ? 500 : 700} ${p.road ? 19 : 21}px -apple-system,sans-serif`;
      x.strokeStyle = 'rgba(0,0,0,.8)'; x.lineWidth = 5; x.strokeText(p.t, 0, 0);
      x.fillStyle = p.road ? '#fff' : '#ffd45a'; x.fillText(p.t, 0, 0);
      x.restore();
    }
  } else {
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
  $('maplbl').textContent = `${span} M ACROSS · CLICK TO ZOOM`;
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
  if (t && t.lat) real.want = { lat: t.lat, lon: t.lon, height: t.height, heading: t.heading, roll: t.roll, pitch: t.pitch, armed: t.armed, throttle: t.throttle };
  if (!t) { $('amber').textContent = 'WAITING FOR DRONE'; return; }
  const tilt = Math.hypot(t.roll, t.pitch);
  $('amber').textContent = `${t.mode} • ${t.height.toFixed(1)} M`;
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
if (FILM) {
  if (!inReal()) $('treal').click();
  if (typeof pick === 'function') pick('drone');
}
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
