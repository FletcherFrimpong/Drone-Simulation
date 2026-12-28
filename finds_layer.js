// Possible people the drone's camera has spotted (picture.py's finds, through steer.py's GET /finds): one review queue
// (possible first, then candidates, each newest first, then confirmed and false; the hub sends them in that order), each
// find with a zoomed crop of its best picture and Confirm / False / Look again buttons; a slider for the confidence
// threshold and pictures-needed (POST to picture.py's :8092/finds/settings, which lets this page's origin in); and a pin
// for each find on the phones in Google's 3D city. Candidates (not yet on the phones) are shown here only.
// Loaded after steer_page.js, whose top-level `real` (the 3D map) it reads. Hidden while there is no detector and no find.
(() => {
  'use strict';
  const POLL = 1000;                                 // ms between asks for the finds
  /* global real */
  const getReal = () => typeof real !== 'undefined' ? real : undefined;
  const el = (tag, props = {}, kids = []) => { const e = Object.assign(document.createElement(tag), props); e.append(...kids); return e; };
  const escHtml = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const ago = s => s == null ? '' : s < 60 ? `${Math.round(s)} s` : s < 3600 ? `${Math.round(s / 60)} min` : `${Math.round(s / 3600)} h`;
  const SETTINGS = 'http://127.0.0.1:8092/finds/settings';     // picture.py: only the cockpit pages may post here
  const COLOUR = { candidate: '#8b8b90', possible: '#ffd600', confirmed: '#ff3b30', false: '#77777d' };
  const CLUE = { possible: '#0a84ff', confirmed: '#5856d6' };    // clues (a backpack...) are blue on the phones too
  const colourOf = f => (f.kind === 'clue' && CLUE[f.state]) || COLOUR[f.state] || '#fff';
  const THUMB = [72, 48];                                   // px: the crop shown for each find
  const finds = { list: [], detector: {}, open: localStorage.findsPanel === 'open', pins: new Map(), lib: null, pinLib: null };
  window.findsLayer = finds;                         // for poking at from the console

  document.head.append(el('style', { textContent: `
#finds{position:absolute;right:14px;bottom:14px;z-index:6;width:220px;font:11px Inter,-apple-system,sans-serif;color:#f2f2f3}
#finds[hidden],body.film #finds{display:none}
#finds .fh{display:flex;align-items:center;gap:8px;background:#111;border-radius:8px;height:32px;padding:0 11px;font-weight:600;cursor:pointer;user-select:none;-webkit-user-select:none;margin-left:auto;width:max-content}
#finds .fh i{width:8px;height:8px;border-radius:50%;background:#77777d}
#finds .fh em{font-style:normal;background:#ffd600;color:#221c00;border-radius:8px;padding:1px 6px;font-size:9.5px;font-weight:800}
#finds .fb{margin-bottom:6px;background:rgba(17,17,19,.93);backdrop-filter:blur(10px);-webkit-backdrop-filter:blur(10px);border:1px solid #2a2a2e;border-radius:14px;padding:8px;display:flex;flex-direction:column;gap:6px;max-height:190px;overflow:auto}
#finds .fb[hidden]{display:none}
#finds .fr{display:flex;gap:8px;align-items:center}
#finds .fr.false{opacity:.45}
#finds .fr .ni{width:72px;height:48px;border-radius:5px;flex:none;background:#1b1b1d no-repeat;cursor:zoom-in}
#finds .fs{display:grid;grid-template-columns:auto 1fr 30px;gap:2px 6px;align-items:center;color:#8b8b90;font-size:9.5px;padding:0 2px 4px;border-bottom:1px solid #2a2a2e}
#finds .fs input{width:100%;accent-color:#ffd600;margin:0}#finds .fs b{color:#f2f2f3;font-weight:700;text-align:right}
#finds .fr div{flex:1;min-width:0;display:flex;flex-direction:column;gap:2px}
#finds .fr b{font-weight:700;font-size:11px}#finds .fr b u{text-decoration:none;font-size:8px;letter-spacing:.1em;margin-left:5px}
#finds .fr span{color:#8b8b90;font-size:9.5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
#finds .fr p{display:flex;flex-wrap:wrap;gap:4px;margin:2px 0 0}
#finds button{background:#2c2c2f;color:#fff;border:0;border-radius:7px;padding:3px 8px;font:700 8.5px Inter,-apple-system,sans-serif;letter-spacing:.08em;cursor:pointer}
#finds button.ok{background:#ff3b30}#finds button:disabled{opacity:.4}#finds .note{color:#8b8b90;font-size:9.5px}
#finds .none{color:#66666c}#finds .err{color:#ffb02e;font-size:9.5px}
#findbig{position:absolute;inset:0;z-index:9;background:rgba(0,0,0,.85);display:grid;place-items:center;cursor:zoom-out}
#findbig[hidden]{display:none}#findbig img{max-width:94%;max-height:94%;border-radius:8px}` }));

  const head = el('div', { className: 'fh tap', title: 'Possible people the camera has spotted' });
  const list = el('div', { style: 'display:flex;flex-direction:column;gap:6px' }), err = el('div', { className: 'err', hidden: true });
  // the confidence threshold and how many pictures make a find, as the hub has them
  const score = el('input', { type: 'range', min: 0.2, max: 0.9, step: 0.05, value: 0.35, title: 'Ignore boxes the detector is less sure of than this' });
  const frames = el('input', { type: 'range', min: 1, max: 10, step: 1, value: 3, title: 'Pictures a find must be seen in (within 10 s) before the phones hear of it' });
  const scoreSays = el('b', { textContent: '0.35' }), framesSays = el('b', { textContent: '3' });
  const sliders = el('div', { className: 'fs' }, [el('span', { textContent: 'Min score' }), score, scoreSays,
    el('span', { textContent: 'Pictures' }), frames, framesSays]);
  const body = el('div', { className: 'fb', hidden: !finds.open }, [sliders, list, err]);
  const panel = el('div', { id: 'finds', hidden: true }, [body, head]);
  const big = el('div', { id: 'findbig', hidden: true }, [el('img', { alt: 'the best picture of this find' })]);
  const host = document.getElementById('video') || document.body;
  host.append(panel, big);
  big.onclick = () => { big.hidden = true; };
  head.onclick = () => { finds.open = !finds.open; localStorage.findsPanel = finds.open ? 'open' : 'folded'; body.hidden = !finds.open; draw(); };

  let moving = false;                                // while a slider is held, the hub's answers don't move it back
  function setting(which) {
    moving = false; err.hidden = true;
    const wanted = which === 'score' ? { min_score: +score.value } : { min_frames: +frames.value };
    // a plain-text body: picture.py reads it as JSON, and the browser need not ask first (no preflight)
    fetch(SETTINGS, { method: 'POST', body: JSON.stringify(wanted) })
      .then(r => r.json().then(j => { if (!r.ok || j.error) throw new Error(j.error || `picture.py said ${r.status}`); poll(); }))
      .catch(x => { err.textContent = `Not changed: ${x.message}`; err.hidden = false; });
  }
  for (const [input, says, which] of [[score, scoreSays, 'score'], [frames, framesSays, 'frames']]) {
    input.oninput = () => { moving = true; says.textContent = which === 'score' ? (+input.value).toFixed(2) : input.value; };
    input.onchange = () => setting(which);
  }

  // "Look again": this cockpit flies its drone back to the find and circles it (steer.py's /look, look_again.py)
  function lookAgain(f, button) {
    button.disabled = true; err.hidden = true;
    fetch('/look', { method: 'POST', body: JSON.stringify({ lat: f.lat, lon: f.lon, by: 'Cockpit' }) })
      .then(r => r.status === 404 ? Promise.reject(new Error('look again not available'))
        : r.ok ? r.json() : Promise.reject(new Error(`the cockpit said ${r.status}`)))
      .then(j => { if (j.error) throw new Error(j.error); err.textContent = j.said || `Looking again at #${f.n}`; err.hidden = false; })
      .catch(x => { err.textContent = x.message === 'look again not available' ? x.message : `Not looking: ${x.message}`; err.hidden = false; })
      .finally(() => { button.disabled = false; });
  }

  function mark(n, state, button) {
    button.disabled = true; err.hidden = true;
    fetch(`/finds/${n}`, { method: 'POST', body: JSON.stringify({ state }) })
      .then(r => r.ok ? r.json() : Promise.reject(new Error(`the cockpit said ${r.status}`)))
      .then(j => { if (j.error) throw new Error(j.error); poll(); })
      .catch(x => { err.textContent = `Not marked: ${x.message}`; err.hidden = false; button.disabled = false; });
  }

  // The crop: the best picture as the thumbnail's background, scaled and shifted so the find's box (with as much again
  // around it) fills the thumbnail. Kept while the picture and box are the same, so redrawing does not fetch it again.
  function crop(f) {
    const [w, h] = THUMB;
    const [fw, fh] = f.frame || [640, 360];
    if (!f.box) return `background-size:${w}px ${h}px`;
    const [x0, y0, x1, y1] = f.box;
    const across = Math.max(2 * (x1 - x0), 2 * (y1 - y0) * w / h, 24);       // image pixels shown across
    const k = w / across, cx = (x0 + x1) / 2, cy = (y0 + y1) / 2;
    return `background-size:${fw * k}px ${fh * k}px;background-position:${-(cx - across / 2) * k}px ${-(cy - across * h / w / 2) * k}px`;
  }
  const pictures = new Map();
  function picture(f) {
    if (!f.jpg) return el('i', { className: 'ni' });
    const src = `${f.jpg}?best=${encodeURIComponent(f.snapshot || '')}`;
    const look = crop(f);
    let pic = pictures.get(f.n);
    if (!pic || pic._src !== src || pic._look !== look) {
      pic = el('i', { className: 'ni', title: 'the best picture: tap for all of it' });
      pic.style.cssText = `background-image:url("${src}");${look}`;
      pic._src = src; pic._look = look;
      pic.onclick = () => { big.firstChild.src = src; big.hidden = false; };
      pictures.set(f.n, pic);
    }
    return pic;
  }

  function draw() {
    const live = finds.list.filter(f => f.state === 'possible' || f.state === 'confirmed');
    panel.hidden = !(finds.list.length || finds.detector.running);
    if (panel.hidden) return;
    const waiting = live.filter(f => f.state === 'possible').length;
    const unsure = finds.list.filter(f => f.state === 'candidate').length;
    head.innerHTML = `<i style="background:${finds.detector.running ? '#30d158' : '#77777d'}"></i>FINDS · ${live.length}` +
      `${waiting ? `<em>${waiting} to check</em>` : ''}${unsure ? ` <span style="color:#8b8b90;font-weight:500">+${unsure} unsure</span>` : ''}`;
    if (!finds.open) return;
    const s = finds.settings;
    if (s && !moving) {
      score.value = s.min_score; scoreSays.textContent = (+s.min_score).toFixed(2);
      frames.value = s.min_frames; framesSays.textContent = String(s.min_frames);
    }
    list.replaceChildren();
    if (!finds.list.length) list.append(el('div', { className: 'none', textContent: 'Nobody spotted yet' }));
    for (const f of finds.list) {                    // the hub's review order: possible, candidates, confirmed, false
      const pic = picture(f);
      const label = { candidate: 'UNSURE', possible: 'POSSIBLE', confirmed: 'CONFIRMED', false: 'FALSE' }[f.state] || '';
      const words = el('div');
      words.innerHTML = `<b>${escHtml(f.callsign)}<u style="color:${colourOf(f)}">${label}</u></b>` +
        `<span>seen ${f.sightings}× · score ${(+f.best_score).toFixed(2)} · ${ago(f.age)} ago</span>` +
        `<span>${(+f.lat).toFixed(5)}, ${(+f.lon).toFixed(5)} · ±${Math.round(f.uncertainty)} m${f.by ? ` · ${escHtml(f.by)}` : ''}</span>` +
        (f.state === 'candidate' ? '<span class="note">not on the phones until seen again</span>' : '');
      const buttons = [];
      if (f.state === 'possible' || f.state === 'candidate') {
        const yes = el('button', { className: 'ok', textContent: 'CONFIRM' }), no = el('button', { textContent: 'FALSE' });
        yes.onclick = () => mark(f.n, 'confirmed', yes); no.onclick = () => mark(f.n, 'false', no);
        buttons.push(yes, no);
      }
      if (f.state !== 'false') {
        const again = el('button', { textContent: 'LOOK AGAIN', title: 'Fly back and circle this spot' });
        again.onclick = () => lookAgain(f, again);
        buttons.push(again);
      }
      if (buttons.length) words.append(el('p', {}, buttons));
      list.append(el('div', { className: `fr ${f.state}` }, [pic, words]));
    }
    for (const n of pictures.keys()) if (!finds.list.some(f => f.n === n)) pictures.delete(n);
  }

  // ---- the 3D city: a pin per live find, yellow while possible, red once confirmed, on the ground where they stand
  async function drawPins() {
    const r = getReal();
    if (!r || !r.map || !window.google || !google.maps || !google.maps.importLibrary) return;
    try {
      if (!finds.lib) {
        finds.lib = await google.maps.importLibrary('maps3d');
        try { finds.pinLib = await google.maps.importLibrary('marker'); } catch (e) { finds.pinLib = null; }
      }
    } catch (e) { return; }
    if (!finds.lib.Marker3DElement) return;
    const here = new Set();
    for (const f of finds.list) {
      if ((f.state !== 'possible' && f.state !== 'confirmed') || !Number.isFinite(f.lat) || !Number.isFinite(f.lon)) continue;
      here.add(f.n);
      const key = `${f.state}|${f.kind}|${f.lat.toFixed(5)},${f.lon.toFixed(5)}`;     // about a metre: Google redraws on every change
      let pin = finds.pins.get(f.n);
      if (pin && pin._key === key) continue;
      if (pin) pin.remove();
      const ground = finds.lib.AltitudeMode ? finds.lib.AltitudeMode.RELATIVE_TO_GROUND : 'RELATIVE_TO_GROUND';
      pin = new finds.lib.Marker3DElement({ position: { lat: f.lat, lng: f.lon, altitude: 2 }, altitudeMode: ground, extruded: true, label: f.callsign });
      if (finds.pinLib && finds.pinLib.PinElement) {
        try { pin.append(new finds.pinLib.PinElement({ background: colourOf(f), borderColor: '#ffffff', glyphColor: '#111', glyph: String(f.n), scale: 1.2 })); } catch (e) { /* the plain pin */ }
      }
      pin._key = key;
      finds.pins.set(f.n, pin);
      r.map.append(pin);
    }
    for (const [n, pin] of finds.pins) if (!here.has(n)) { pin.remove(); finds.pins.delete(n); }
  }

  let asking = false;
  function poll() {
    if (asking) return;
    asking = true;
    fetch('/finds').then(r => r.ok ? r.json() : Promise.reject(r.status)).then(d => {
      finds.list = d.finds || []; finds.detector = d.detector || {}; finds.settings = d.settings || null;
    }).catch(() => { finds.detector = {}; })                 // keep what is shown until the hub answers again
      .finally(() => { asking = false; draw(); drawPins(); });
  }
  setInterval(poll, POLL);
  poll();
})();
