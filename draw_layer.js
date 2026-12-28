// Markers, shapes, measuring and coordinates on the command view (command.html), shared both ways with iTAK / ATAK.
// A toolbar on the map's left edge: Marker, Circle, Area, Line, Measure, Go to. What is drawn here is written as the
// CoT the phones draw themselves and sent through steer.py's POST /command/objects (map_objects.py checks it); every
// object, the phones' and ours, comes back from GET /command/objects (polled every 2 s) and is drawn on the map.
// Click one for its name, who made it, its remarks and its distance from the selected drone; Delete, Send drone here,
// Search this area. Bottom-left: the cursor's lat/lon and MGRS, and a box that goes to "lat, lon" or an MGRS string.
//
// The CoT forms are the ones ATAK writes itself, which iTAK reads too (sources: ATAK-CIV on GitHub,
// deptofdefense/AndroidTacticalAssaultKit-CIV: DrawingCircle / ShapeDetailHandler, EditablePolyline,
// StrokeFillDetailHandler, RangeAndBearingMapItem; FreeTAKServer's CoT domain docs,
// https://babeloff.github.io/FreeTAKServer-User-Docs/About/architecture/cot_domain ("ellipse major / minor in metres,
// angle from true north"); the cottak crate's samples, https://docs.rs/crate/cottak/0.1.0/source/src/cot_measure.rs and
// cot_circle.rs; tak_shapes.py here):
// - a spot marker is b-m-p-s-m with <color argb> and <usericon iconsetpath="COT_MAPPING_SPOTMAP/b-m-p-s-m/<argb>">;
//   units are a-<affiliation>-G with a 2525 iconsetpath;
// - a circle is u-d-c-c: <shape><ellipse major minor angle="360"/> (radius in metres) plus a KML style link;
// - a line or area is u-d-f with one <link point="lat,lon,hae"/> per corner, closed when the first comes again;
//   u-d-r (a rectangle) is four corners;
// - a range & bearing line is u-rb-a: <range value> metres, <bearing value> degrees, <rangeUnits value="1">,
//   <bearingUnits value="0"> (degrees), <northRef value="1"> (true north) from the event's point;
// - all have <contact callsign>, <remarks>, <strokeColor>/<strokeWeight>/<fillColor> (signed ARGB ints),
//   <labels_on value="true"/> and <archive/> (kept by the phones like their own drawings).
(() => {
  'use strict';

  // ======================================================================== pure helpers (tested with node)
  const DAY = 86400;
  const xesc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&apos;' }[c]));
  const stamp = t => new Date(t * 1000).toISOString();                     // 2026-12-27T10:00:00.000Z
  const num = (x, d = 7) => Number(x).toFixed(d);

  // '#ff4d4d' (+ alpha 0..255) -> the signed 32-bit ARGB number TAK writes (opaque red is -65536)
  function argb(hex, alpha = 255) {
    const h = String(hex).replace('#', '');
    const rgb = parseInt(h.length === 3 ? h.split('').map(c => c + c).join('') : h.slice(0, 6), 16) || 0;
    const v = ((alpha & 255) * 2 ** 24) + rgb;
    return v >= 2 ** 31 ? v - 2 ** 32 : v;
  }
  // and back: {hex: '#rrggbb', alpha: 0..1}
  function fromArgb(value) {
    let v = Number(value);
    if (!Number.isFinite(v)) return null;
    if (v < 0) v += 2 ** 32;
    const a = Math.floor(v / 2 ** 24) & 255, rgb = v % 2 ** 24;
    return { hex: '#' + rgb.toString(16).padStart(6, '0'), alpha: a / 255 };
  }
  // KML's aabbggrr
  function kml(hex, alpha = 255) {
    const h = String(hex).replace('#', '').padStart(6, '0');
    return alpha.toString(16).padStart(2, '0') + h.slice(4, 6) + h.slice(2, 4) + h.slice(0, 2);
  }

  const KINDS = {          // marker kinds: the CoT type the phones draw for each, and its colour unless one is chosen
    person:  { label: 'Person',        type: 'a-n-G',     icon: 'COT_MAPPING_2525B/a-n/a-n-G', colour: '#43d17a' },
    hazard:  { label: 'Hazard',        type: 'a-h-G',     icon: 'COT_MAPPING_2525B/a-h/a-h-G', colour: '#ff4d4d' },
    lz:      { label: 'Landing zone',  type: 'b-m-p-s-m', colour: '#38e1d0' },
    meet:    { label: 'Meeting point', type: 'b-m-p-s-m', colour: '#4d9dff' },
    clue:    { label: 'Clue',          type: 'b-m-p-s-m', colour: '#ffd23f' },
  };
  const COLOURS = ['#ff4d4d', '#ff9d3b', '#ffd23f', '#43d17a', '#38e1d0', '#4d9dff', '#b98cff', '#ffffff'];

  function uid(kind, rand = Math.random) {
    let s = '';
    for (let i = 0; i < 10; i++) s += 'abcdefghijkmnpqrstuvwxyz23456789'[Math.floor(rand() * 32)];
    return `cmd.${kind}.${s}`;
  }
  function head(o, type, lat, lon) {
    const now = o.now ?? Date.now() / 1000;
    return `<event version="2.0" uid="${xesc(o.uid)}" type="${type}" how="h-g-i-g-o" time="${stamp(now)}" start="${stamp(now)}" `
      + `stale="${stamp(now + (o.stale ?? DAY))}"><point lat="${num(lat)}" lon="${num(lon)}" hae="0.0" ce="9999999.0" le="9999999.0"/>`;
  }
  const tail = o => `<contact callsign="${xesc(o.name || 'Marker')}"/><remarks>${xesc(o.remarks || '')}</remarks>`
    + `<labels_on value="true"/><archive/><precisionlocation altsrc="???"/></detail></event>`;
  const strokes = (colour, fill, weight = 3) => `<strokeColor value="${argb(colour)}"/><strokeWeight value="${weight.toFixed(1)}"/>`
    + (fill ? `<fillColor value="${argb(colour, 0x40)}"/>` : '');

  // A marker: {uid, lat, lon, name, kind (KINDS key), colour, remarks, now}
  function markerCot(o) {
    const k = KINDS[o.kind] || KINDS.clue, c = o.colour || k.colour, a = argb(c);
    const icon = k.icon || `COT_MAPPING_SPOTMAP/b-m-p-s-m/${a}`;
    return head(o, k.type, o.lat, o.lon)
      + `<detail><color argb="${a}"/><usericon iconsetpath="${icon}"/><cmd_kind value="${xesc(o.kind || 'clue')}"/>` + tail(o);
  }
  // A circle: {uid, lat, lon (centre), radius (m), name, colour, remarks}
  function circleCot(o) {
    const c = o.colour || '#ff9d3b', r = Math.max(0.1, +o.radius).toFixed(2);
    return head(o, 'u-d-c-c', o.lat, o.lon)
      + `<detail><shape><ellipse major="${r}" minor="${r}" angle="360"/>`
      + `<link uid="${xesc(o.uid)}.Style" type="b-x-KmlStyle" relation="p-c"><Style><LineStyle><color>${kml(c)}</color><width>3.0</width></LineStyle>`
      + `<PolyStyle><color>${kml(c, 0x40)}</color></PolyStyle></Style></link></shape>`
      + `<__shapeExtras cpvis="true" editable="true"/>${strokes(c, true)}` + tail(o);
  }
  // An area (closed) or a line (open): {uid, pts: [{lat, lng}], closed, name, colour, remarks}
  function polyCot(o) {
    const c = o.colour || '#38e1d0', pts = o.pts.slice();
    if (o.closed && pts.length && (pts[0].lat !== pts[pts.length - 1].lat || pts[0].lng !== pts[pts.length - 1].lng)) pts.push(pts[0]);
    const centre = o.closed ? centroid(o.pts) : pts[0];
    return head(o, 'u-d-f', centre.lat, centre.lng)
      + `<detail>${pts.map(p => `<link point="${num(p.lat)},${num(p.lng)},0.0"/>`).join('')}`
      + `${strokes(c, !!o.closed)}<__shapeExtras cpvis="true" editable="true"/>` + tail(o);
  }
  // A range & bearing line from a to b: {uid, a: {lat, lng}, b: {lat, lng}, name, colour, remarks}
  function rangeBearingCot(o) {
    const c = o.colour || '#ffffff', m = distance(o.a, o.b), brg = bearing(o.a, o.b);
    return head(o, 'u-rb-a', o.a.lat, o.a.lng)
      + `<detail><range value="${m.toFixed(2)}"/><bearing value="${brg.toFixed(2)}"/><inclination value="0.0"/>`
      + `<rangeUnits value="1"/><bearingUnits value="0"/><northRef value="1"/>`
      + `<link uid="${xesc(o.uid)}.end" relation="p-p" type="b-m-p-w" point="${num(o.b.lat)},${num(o.b.lng)},0.0"/>`
      + `${strokes(c, false)}` + tail(o);
  }

  function centroid(pts) {
    const n = pts.length || 1;
    return { lat: pts.reduce((a, p) => a + p.lat, 0) / n, lng: pts.reduce((a, p) => a + p.lng, 0) / n };
  }
  // the sphere is good to ~0.3 % here: fine for a search area
  const R = 6371008.8, rad = d => d * Math.PI / 180, deg = r => r * 180 / Math.PI;
  function distance(a, b) {
    const dφ = rad(b.lat - a.lat), dλ = rad(b.lng - a.lng);
    const h = Math.sin(dφ / 2) ** 2 + Math.cos(rad(a.lat)) * Math.cos(rad(b.lat)) * Math.sin(dλ / 2) ** 2;
    return 2 * R * Math.asin(Math.min(1, Math.sqrt(h)));
  }
  function bearing(a, b) {           // initial bearing, degrees from true north, 0..360
    const φ1 = rad(a.lat), φ2 = rad(b.lat), dλ = rad(b.lng - a.lng);
    const y = Math.sin(dλ) * Math.cos(φ2), x = Math.cos(φ1) * Math.sin(φ2) - Math.sin(φ1) * Math.cos(φ2) * Math.cos(dλ);
    return (deg(Math.atan2(y, x)) + 360) % 360;
  }
  function destination(a, brg, metres) {
    const δ = metres / R, θ = rad(brg), φ1 = rad(a.lat), λ1 = rad(a.lng);
    const φ2 = Math.asin(Math.sin(φ1) * Math.cos(δ) + Math.cos(φ1) * Math.sin(δ) * Math.cos(θ));
    const λ2 = λ1 + Math.atan2(Math.sin(θ) * Math.sin(δ) * Math.cos(φ1), Math.cos(δ) - Math.sin(φ1) * Math.sin(φ2));
    return { lat: deg(φ2), lng: ((deg(λ2) + 540) % 360) - 180 };
  }
  // a circle as a polygon, for "Search this area"
  const circlePts = (c, r, n = 24) => Array.from({ length: n }, (_, i) => destination(c, i * 360 / n, r));
  const say = m => m >= 1000 ? `${(m / 1000).toFixed(m >= 10000 ? 1 : 2)} km` : `${Math.round(m)} m`;

  // ---- UTM and MGRS on WGS84 (Krüger series as in Karney 2011 / Veness' geodesy library: nanometre-accurate)
  const A_ = 6378137, F_ = 1 / 298.257223563, K0 = 0.9996;
  const E_ = Math.sqrt(F_ * (2 - F_)), N_ = F_ / (2 - F_);
  const n1 = N_, n2 = n1 * n1, n3 = n2 * n1, n4 = n3 * n1, n5 = n4 * n1, n6 = n5 * n1;
  const AA = A_ / (1 + N_) * (1 + n2 / 4 + n4 / 64 + n6 / 256);
  const ALPHA = [0, 1 / 2 * n1 - 2 / 3 * n2 + 5 / 16 * n3 + 41 / 180 * n4 - 127 / 288 * n5 + 7891 / 37800 * n6,
    13 / 48 * n2 - 3 / 5 * n3 + 557 / 1440 * n4 + 281 / 630 * n5 - 1983433 / 1935360 * n6,
    61 / 240 * n3 - 103 / 140 * n4 + 15061 / 26880 * n5 + 167603 / 181440 * n6,
    49561 / 161280 * n4 - 179 / 168 * n5 + 6601661 / 7257600 * n6,
    34729 / 80640 * n5 - 3418889 / 1995840 * n6,
    212378941 / 319334400 * n6];
  const BETA = [0, 1 / 2 * n1 - 2 / 3 * n2 + 37 / 96 * n3 - 1 / 360 * n4 - 81 / 512 * n5 + 96199 / 604800 * n6,
    1 / 48 * n2 + 1 / 15 * n3 - 437 / 1440 * n4 + 46 / 105 * n5 - 1118711 / 3870720 * n6,
    17 / 480 * n3 - 37 / 840 * n4 - 209 / 4480 * n5 + 5569 / 90720 * n6,
    4397 / 161280 * n4 - 11 / 504 * n5 - 830251 / 7257600 * n6,
    4583 / 161280 * n5 - 108847 / 3991680 * n6,
    20648693 / 638668800 * n6];
  const BANDS = 'CDEFGHJKLMNPQRSTUVWXX';

  function utmZone(lat, lon) {
    let zone = Math.floor((lon + 180) / 6) + 1;
    if (lon >= 180) zone = 60;
    if (lat >= 56 && lat < 64 && lon >= 3 && lon < 12) zone = 32;                // Norway
    if (lat >= 72 && lat <= 84 && lon >= 0 && lon < 42) zone = lon < 9 ? 31 : lon < 21 ? 33 : lon < 33 ? 35 : 37;   // Svalbard
    return zone;
  }
  // {zone, hemisphere 'N'|'S', easting, northing, band}; null outside 80S..84N (polar MGRS is UPS: not done here)
  function toUtm(lat, lon, zone) {
    if (!(lat >= -80 && lat <= 84) || !(lon >= -180 && lon <= 180)) return null;
    zone = zone || utmZone(lat, lon);
    const λ0 = rad((zone - 1) * 6 - 180 + 3), φ = rad(lat), λ = rad(lon) - λ0;
    const cosλ = Math.cos(λ), sinλ = Math.sin(λ), τ = Math.tan(φ);
    const σ = Math.sinh(E_ * Math.atanh(E_ * τ / Math.sqrt(1 + τ * τ)));
    const τp = τ * Math.sqrt(1 + σ * σ) - σ * Math.sqrt(1 + τ * τ);
    const ξp = Math.atan2(τp, cosλ), ηp = Math.asinh(sinλ / Math.sqrt(τp * τp + cosλ * cosλ));
    let ξ = ξp, η = ηp;
    for (let j = 1; j <= 6; j++) {
      ξ += ALPHA[j] * Math.sin(2 * j * ξp) * Math.cosh(2 * j * ηp);
      η += ALPHA[j] * Math.cos(2 * j * ξp) * Math.sinh(2 * j * ηp);
    }
    const easting = K0 * AA * η + 500000;
    let northing = K0 * AA * ξ;
    if (northing < 0) northing += 10000000;
    return { zone, hemisphere: lat >= 0 ? 'N' : 'S', easting, northing, band: BANDS[Math.floor(lat / 8 + 10)] };
  }
  function fromUtm(zone, hemisphere, easting, northing) {
    const x = easting - 500000, y = hemisphere === 'S' ? northing - 10000000 : northing;
    const η = x / (K0 * AA), ξ = y / (K0 * AA);
    let ξp = ξ, ηp = η;
    for (let j = 1; j <= 6; j++) {
      ξp -= BETA[j] * Math.sin(2 * j * ξ) * Math.cosh(2 * j * η);
      ηp -= BETA[j] * Math.cos(2 * j * ξ) * Math.sinh(2 * j * η);
    }
    const sinhηp = Math.sinh(ηp), sinξp = Math.sin(ξp), cosξp = Math.cos(ξp);
    const τp = sinξp / Math.sqrt(sinhηp * sinhηp + cosξp * cosξp);
    let τi = τp, δ;
    let guard = 0;
    do {
      const σi = Math.sinh(E_ * Math.atanh(E_ * τi / Math.sqrt(1 + τi * τi)));
      const τip = τi * Math.sqrt(1 + σi * σi) - σi * Math.sqrt(1 + τi * τi);
      δ = (τp - τip) / Math.sqrt(1 + τip * τip) * (1 + (1 - E_ * E_) * τi * τi) / ((1 - E_ * E_) * Math.sqrt(1 + τi * τi));
      τi += δ;
    } while (Math.abs(δ) > 1e-12 && ++guard < 20);
    const λ0 = rad((zone - 1) * 6 - 180 + 3);
    return { lat: deg(Math.atan(τi)), lng: deg(Math.atan2(sinhηp, cosξp) + λ0) };
  }

  const COLS = ['ABCDEFGH', 'JKLMNPQR', 'STUVWXYZ'];           // 100 km column letters, by zone mod 3
  const ROWS = ['ABCDEFGHJKLMNPQRSTUV', 'FGHJKLMNPQRSTUVABCDE']; // 100 km row letters, odd and even zones
  // '31U DQ 48251 11932' (digits: 5 = metre, 4 = 10 m ... ); null near the poles
  function mgrs(lat, lon, digits = 5) {
    const u = toUtm(lat, lon);
    if (!u) return null;
    const e = Math.floor(u.easting + 1e-6), n = Math.floor(u.northing + 1e-6);
    const col = COLS[(u.zone - 1) % 3][Math.floor(e / 100000) - 1];
    const row = ROWS[(u.zone - 1) % 2][Math.floor(n / 100000) % 20];
    const cut = x => String(Math.floor((x % 100000) / 10 ** (5 - digits))).padStart(digits, '0');
    return `${String(u.zone).padStart(2, '0')}${u.band} ${col}${row}${digits ? ` ${cut(e)} ${cut(n)}` : ''}`;
  }
  // '31U DQ 48251 11932', '31udq4825111932', '4QFJ 123 678' -> {lat, lng} (the centre of the square named); null if not MGRS
  function fromMgrs(text) {
    const m = String(text).toUpperCase().replace(/\s+/g, '').match(/^(\d{1,2})([C-HJ-NP-X])([A-HJ-NP-Z])([A-HJ-NP-V])(\d*)$/);
    if (!m || m[5].length % 2 || m[5].length > 10) return null;
    const zone = +m[1], band = m[2], digits = m[5].length / 2;
    if (zone < 1 || zone > 60) return null;
    const ci = COLS[(zone - 1) % 3].indexOf(m[3]), ri = ROWS[(zone - 1) % 2].indexOf(m[4]);
    if (ci < 0 || ri < 0) return null;
    const scale = 10 ** (5 - digits), half = digits < 5 ? scale / 2 : 0.5;
    const e = (ci + 1) * 100000 + (digits ? +m[5].slice(0, digits) * scale : 0) + (digits ? half : 50000);
    let n = ri * 100000 + (digits ? +m[5].slice(digits) * scale : 0) + (digits ? half : 50000);
    const bandLat = (BANDS.indexOf(band) - 10) * 8, hemisphere = bandLat >= 0 ? 'N' : 'S';
    // the northing repeats every 2000 km: take the first repeat at or above the band's bottom edge
    const bottom = toUtm(Math.max(bandLat, -80), (zone - 1) * 6 - 180 + 3, zone).northing;
    const floor = Math.floor(bottom / 100000) * 100000;
    while (n < floor) n += 2000000;
    const p = fromUtm(zone, hemisphere, e, n);
    return Number.isFinite(p.lat) ? p : null;
  }
  // "57.1, -2.1" / "57.1 -2.1" / an MGRS string -> {lat, lng}; null if neither
  function parseWhere(text) {
    const t = String(text || '').trim();
    const m = t.match(/^(-?\d+(?:\.\d+)?)\s*[, ]\s*(-?\d+(?:\.\d+)?)$/);
    if (m) {
      const lat = +m[1], lng = +m[2];
      return lat >= -90 && lat <= 90 && lng >= -180 && lng <= 180 ? { lat, lng } : null;
    }
    return fromMgrs(t);
  }

  const api = { argb, fromArgb, kml, KINDS, COLOURS, uid, markerCot, circleCot, polyCot, rangeBearingCot, centroid, distance,
                bearing, destination, circlePts, say, utmZone, toUtm, fromUtm, mgrs, fromMgrs, parseWhere };
  if (typeof module === 'object' && module.exports) { module.exports = api; return; }

  // ======================================================================== the page
  const v = window.commandView;
  if (!v || window.drawLayer) return;                 // no command view, or loaded already
  window.drawLayer = api;
  const el = (tag, cls, html) => { const e = document.createElement(tag); if (cls) e.className = cls; if (html != null) e.innerHTML = html; return e; };
  const esc = s => v.esc(s);
  const post = async (path, body) => {
    try {
      const r = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ...body, by: v.by() }) });
      return await r.json();
    } catch (e) { return { error: 'the command view server did not answer' }; }
  };

  document.head.append(Object.assign(document.createElement('style'), { textContent: `
#dl-bar{position:fixed;left:310px;top:76px;z-index:5;display:flex;flex-direction:column;gap:3px;padding:6px;width:64px}
#dl-bar button{display:flex;flex-direction:column;align-items:center;gap:3px;padding:7px 2px 6px;border:1px solid transparent;background:transparent;color:var(--muted);font-size:9.5px;letter-spacing:.02em}
#dl-bar button svg{width:18px;height:18px;stroke:currentColor;fill:none;stroke-width:1.7;stroke-linecap:round;stroke-linejoin:round}
#dl-bar button:hover{color:var(--ink);background:rgba(255,255,255,.07)}
#dl-bar button.on{color:var(--teal);background:rgba(56,225,208,.13);border-color:rgba(56,225,208,.35)}
#dl-hint{position:fixed;left:384px;top:76px;z-index:6;padding:8px 10px;display:flex;align-items:center;gap:8px;max-width:440px}
#dl-hint[hidden],#dl-pop[hidden],#dl-form[hidden]{display:none}
#dl-pop,#dl-form{position:fixed;z-index:9;padding:11px;width:250px}
#dl-pop h3,#dl-form h3{margin:0 0 6px;font-size:13px;display:flex;align-items:center;gap:7px}
#dl-pop h3 i,#dl-form h3 i{width:9px;height:9px;border-radius:50%;background:var(--c);box-shadow:0 0 8px var(--c);flex:none}
#dl-pop p{margin:3px 0;color:var(--muted);font-size:11px;word-wrap:break-word}
#dl-form label{display:block;color:var(--muted);font-size:10px;letter-spacing:.06em;margin:7px 0 3px}
#dl-form input,#dl-form select,#dl-where input{width:100%;background:rgba(255,255,255,.06);border:1px solid var(--line);border-radius:8px;color:var(--ink);padding:6px 8px;font:inherit}
#dl-form select option{background:#15181d}
.dl-sw{display:flex;gap:5px;flex-wrap:wrap}
.dl-sw b{width:20px;height:20px;border-radius:50%;cursor:pointer;border:2px solid transparent;box-shadow:0 0 6px rgba(0,0,0,.5)}
.dl-sw b.on{border-color:#fff}
#dl-where{position:fixed;left:310px;bottom:178px;z-index:5;padding:7px 10px;display:flex;align-items:center;gap:10px;font-variant-numeric:tabular-nums}
#dl-where .c{min-width:250px;font-size:11px}#dl-where .c small{display:block;color:var(--muted);font-size:10.5px}
#dl-where input{width:190px}
.dl-pin{display:flex;flex-direction:column;align-items:center;cursor:pointer}
.dl-pin .d{width:14px;height:14px;border-radius:50% 50% 50% 0;transform:rotate(-45deg);background:var(--c);border:2px solid #0b0c0f;box-shadow:0 0 10px var(--c)}
.dl-pin.phone .d{border-style:dashed;border-color:#fff}
.dl-pin.n-G .d,.dl-pin.f-G .d,.dl-pin.u-G .d{border-radius:3px;transform:none}
.dl-pin.h-G .d{border-radius:2px;transform:rotate(45deg)}
.dl-pin + .lab,.dl-tag + .lab{left:12px;top:-20px}
.dl-tag{width:6px;height:6px;border-radius:50%;background:var(--c)}
.dl-meas{position:absolute;transform:translate(-50%,-140%);white-space:nowrap;background:rgba(10,12,15,.86);border:1px solid var(--line);border-radius:8px;padding:4px 8px;font-weight:700;font-size:11px;display:flex;gap:6px;align-items:center}
.dl-meas button{padding:2px 6px;font-size:10px}
body.dl-tool #map{cursor:crosshair}
` }));

  // ---- the toolbar
  const ICONS = {
    marker: '<path d="M12 21s-6-6.2-6-11a6 6 0 0 1 12 0c0 4.8-6 11-6 11z"/><circle cx="12" cy="10" r="2.2"/>',
    circle: '<circle cx="12" cy="12" r="8"/><circle cx="12" cy="12" r="1" fill="currentColor"/><path d="M12 12h8"/>',
    area: '<path d="M5 7l7-4 7 5-2 11H7z"/>',
    line: '<path d="M4 18l6-7 4 4 6-9"/><circle cx="4" cy="18" r="1.3"/><circle cx="20" cy="6" r="1.3"/>',
    measure: '<path d="M3 17L17 3l4 4L7 21z"/><path d="M7 13l2 2M10 10l2 2M13 7l2 2"/>',
    goto: '<circle cx="12" cy="12" r="7"/><path d="M12 2v4M12 18v4M2 12h4M18 12h4"/>',
  };
  const TOOLS = [['marker', 'Marker'], ['circle', 'Circle'], ['area', 'Area'], ['line', 'Line'], ['measure', 'Measure'], ['goto', 'Go to']];
  const bar = el('div', 'glass', TOOLS.map(([k, label]) => `<button data-tool="${k}" title="${label}"><svg viewBox="0 0 24 24">${ICONS[k]}</svg>${label}</button>`).join(''));
  bar.id = 'dl-bar';
  const hint = el('div', 'glass'); hint.id = 'dl-hint'; hint.hidden = true;
  const pop = el('div', 'glass'); pop.id = 'dl-pop'; pop.hidden = true;
  const form = el('div', 'glass'); form.id = 'dl-form'; form.hidden = true;
  const where = el('div', 'glass', '<div class="c">Move over the map<small>MGRS –</small></div><input placeholder="Go to: lat, lon or MGRS" spellcheck="false">');
  where.id = 'dl-where';
  document.body.append(bar, hint, pop, form, where);

  const T = v.drawTool = { tool: null, pts: [], preview: null, line: null, label: null, end: null };
  function setTool(tool) {
    cancel();
    if (tool === 'goto') { where.querySelector('input').focus(); return; }
    if (v.drawing && v.drawing.on) return v.toast('Finish the search drawing first');
    if (v.routing?.on || v.noFly?.on) return v.toast('Finish the route or no-fly zone being drawn first');
    if (!v.map) return v.toast('No map');
    T.tool = tool;
    document.body.classList.add('dl-tool');
    bar.querySelectorAll('button').forEach(b => b.classList.toggle('on', b.dataset.tool === tool));
    showHint();
  }
  function showHint() {
    const n = T.pts.length;
    const say1 = { marker: 'Click the map where the marker goes.', circle: n ? 'Click the edge of the circle.' : 'Click the centre of the circle.',
                   area: `Click the corners (${n}).`, line: `Click the points along the line (${n}).`,
                   measure: n ? 'Click the second point.' : 'Click the first point.' }[T.tool];
    const multi = T.tool === 'area' || T.tool === 'line';
    hint.innerHTML = `<span>${say1}</span>${multi ? '<button data-h="undo">Undo</button><button class="go" data-h="done">Done</button>' : ''}<button class="no" data-h="cancel">Esc</button>`;
    hint.hidden = false;
  }
  function clearPreview() {
    [T.preview, T.line].forEach(o => o && o.setMap(null));
    if (T.label) T.label.setMap(null);
    T.preview = T.line = T.label = null;
  }
  function cancel() {
    T.tool = null; T.pts = [];
    clearPreview();
    document.body.classList.remove('dl-tool');
    bar.querySelectorAll('button').forEach(b => b.classList.remove('on'));
    hint.hidden = true; form.hidden = true;
  }
  bar.addEventListener('click', e => { const b = e.target.closest('[data-tool]'); if (b) (T.tool === b.dataset.tool ? cancel() : setTool(b.dataset.tool)); });
  hint.addEventListener('click', e => {
    const h = e.target.closest('[data-h]')?.dataset.h;
    if (h === 'cancel') cancel();
    if (h === 'undo') { T.pts.pop(); redrawPreview(); showHint(); }
    if (h === 'done') finishMulti();
  });
  document.addEventListener('keydown', e => {
    if (e.key !== 'Escape') return;
    if (!pop.hidden) pop.hidden = true;
    if (T.tool || !form.hidden) cancel();
    clearMeasure();
  });

  // ---- clicks on the map, or on a shape while a tool is on
  function clickAt(at, domEvent) {
    if (!T.tool || (v.drawing && v.drawing.on)) return false;
    if (!form.hidden) return true;                     // the details form is open: finish or cancel it first
    const g = v.g;
    if (T.tool === 'marker') { T.pts = [at]; askDetails('marker', domEvent); }
    else if (T.tool === 'circle') {
      if (!T.pts.length) {
        T.pts = [at];
        T.preview = new g.Circle({ map: v.map, center: at, radius: 1, strokeColor: '#fff', strokeWeight: 2, fillColor: '#fff', fillOpacity: .1, clickable: false });
        T.label = labelAt(at, '');
        showHint();
      } else { T.radius = distance(T.pts[0], at); T.preview.setRadius(T.radius); askDetails('circle', domEvent); }
    } else if (T.tool === 'area' || T.tool === 'line') { T.pts.push(at); redrawPreview(); showHint(); }
    else if (T.tool === 'measure') {
      if (!T.pts.length) {
        clearMeasure();
        T.pts = [at];
        M.line = new g.Polyline({ map: v.map, path: [at, at], strokeOpacity: 0, clickable: false,
                                  icons: [{ icon: { path: 'M 0,-1 0,1', strokeOpacity: 1, strokeColor: '#fff', scale: 2.5 }, offset: '0', repeat: '10px' }] });
        M.html = new v.Html(el('div', 'dl-meas'));
        showHint();
      } else { setMeasure(T.pts[0], at, true); T.tool = null; cancel(); }
    }
    return true;
  }
  function moveAt(at) {
    const u = mgrs(at.lat, at.lng);
    where.querySelector('.c').innerHTML = `${at.lat.toFixed(6)}, ${at.lng.toFixed(6)}<small>MGRS ${u ? esc(u) : '– (polar)'}</small>`;
    if (T.tool === 'circle' && T.pts.length === 1 && form.hidden) {
      const r = distance(T.pts[0], at);
      T.preview.setRadius(r);
      T.label.move(at); T.label.el.querySelector('.lab').textContent = `r ${say(r)}`;
    }
    if (T.tool === 'measure' && T.pts.length === 1) setMeasure(T.pts[0], at, false);
    if ((T.tool === 'area' || T.tool === 'line') && T.pts.length && T.preview) T.preview.setPath([...T.pts, at]);
  }
  function redrawPreview() {
    const g = v.g;
    if (!T.preview) T.preview = T.tool === 'area'
      ? new g.Polygon({ map: v.map, strokeColor: '#fff', strokeWeight: 2, fillColor: '#fff', fillOpacity: .1, clickable: false })
      : new g.Polyline({ map: v.map, strokeColor: '#fff', strokeWeight: 2.5, clickable: false });
    T.preview.setPath(T.pts.slice());
  }
  function finishMulti() {
    if (T.tool === 'area' && T.pts.length < 3) return v.toast('Add at least 3 corners');
    if (T.tool === 'line' && T.pts.length < 2) return v.toast('Add at least 2 points');
    T.preview.setPath(T.pts.slice());
    const r = hint.getBoundingClientRect();
    askDetails(T.tool, { clientX: r.left, clientY: r.bottom + 8 });
  }
  function labelAt(at, text) {
    const e = el('div', 'ov', `<div class="dl-tag" style="--c:#fff"></div><div class="lab" style="--c:#fff">${esc(text)}</div>`);
    const h = new v.Html(e); h.move(at);
    return h;
  }

  // ---- measuring: a dashed line, its length and bearing, Share as a range & bearing line
  const M = { line: null, html: null, a: null, b: null };
  function setMeasure(a, b, done) {
    M.a = a; M.b = b;
    M.line.setPath([a, b]);
    M.html.move({ lat: (a.lat + b.lat) / 2, lng: (a.lng + b.lng) / 2 });
    M.html.el.innerHTML = `${say(distance(a, b))} · ${bearing(a, b).toFixed(0).padStart(3, '0')}° T`
      + (done ? '<button data-m="share">Share</button><button data-m="clear">×</button>' : '');
  }
  function clearMeasure() {
    if (M.line) M.line.setMap(null);
    if (M.html) M.html.setMap(null);
    M.line = M.html = null;
  }
  document.addEventListener('click', async e => {
    const b = e.target.closest('[data-m]');
    if (!b) return;
    e.stopPropagation();
    if (b.dataset.m === 'clear') return clearMeasure();
    const name = prompt('Name for the shared range & bearing line', `R&B ${say(distance(M.a, M.b))}`);
    if (name == null) return;
    const d = await post('/command/objects', { xml: rangeBearingCot({ uid: uid('rb'), a: M.a, b: M.b, name, colour: '#ffffff' }) });
    v.toast(d.error ? `Not shared: ${d.error}` : 'Shared with the phones');
    if (!d.error) { clearMeasure(); refresh(); }
  }, true);

  // ---- the details form, then send
  let pick = COLOURS[0];
  function askDetails(what, at) {
    const kinds = Object.entries(KINDS).map(([k, x]) => `<option value="${k}">${x.label}</option>`).join('');
    const title = { marker: 'New marker', circle: `New circle · r ${say(T.radius || 0)}`, area: `New area · ${T.pts.length} corners`, line: `New line · ${say(pathLength(T.pts))}` }[what];
    pick = what === 'marker' ? KINDS.person.colour : what === 'circle' ? COLOURS[1] : what === 'area' ? COLOURS[4] : COLOURS[2];
    form.innerHTML = `<h3 style="--c:${pick}"><i></i>${title}</h3>
      <label>NAME</label><input data-f="name" maxlength="40" value="${{ marker: 'Person', circle: 'Circle', area: 'Area', line: 'Line' }[what]}">
      ${what === 'marker' ? `<label>KIND</label><select data-f="kind">${kinds}</select>` : ''}
      <label>COLOUR</label><div class="dl-sw">${COLOURS.map(c => `<b data-c="${c}" style="background:${c}"${c === pick ? ' class="on"' : ''}></b>`).join('')}</div>
      <label>REMARKS</label><input data-f="remarks" maxlength="200" placeholder="Optional">
      <div class="btns" style="margin-top:10px"><button class="go" data-f="save">Save</button>
      ${what === 'area' || what === 'circle' ? '<button data-f="search">Save &amp; search</button>' : ''}<span style="flex:1"></span><button class="no" data-f="cancel">Cancel</button></div>`;
    form.dataset.what = what;
    place(form, at.clientX + 12, at.clientY - 20);
    form.hidden = false;
    hint.hidden = true;
    const name = form.querySelector('[data-f=name]');
    name.focus(); name.select();
  }
  const pathLength = pts => pts.slice(1).reduce((a, p, i) => a + distance(pts[i], p), 0);
  function place(box, x, y) {
    box.hidden = false;
    const w = box.offsetWidth || 250, h = box.offsetHeight || 220;
    box.style.left = `${Math.max(8, Math.min(x, innerWidth - w - 8))}px`;
    box.style.top = `${Math.max(70, Math.min(y, innerHeight - h - 8))}px`;
  }
  form.addEventListener('change', e => {
    if (e.target.dataset.f !== 'kind') return;
    const k = KINDS[e.target.value];
    const name = form.querySelector('[data-f=name]');
    if (Object.values(KINDS).some(x => x.label === name.value)) name.value = k.label;
    setPick(k.colour);
  });
  function setPick(c) {
    pick = c;
    form.querySelectorAll('[data-c]').forEach(b => b.classList.toggle('on', b.dataset.c === c));
    form.querySelector('h3').style.setProperty('--c', c);
  }
  form.addEventListener('keydown', e => { if (e.key === 'Enter') form.querySelector('[data-f=save]').click(); });
  form.addEventListener('click', async e => {
    const sw = e.target.closest('[data-c]');
    if (sw) return setPick(sw.dataset.c);
    const f = e.target.closest('button[data-f]')?.dataset.f;
    if (!f) return;
    if (f === 'cancel') return cancel();
    const what = form.dataset.what, val = k => form.querySelector(`[data-f=${k}]`)?.value.trim();
    const o = { name: val('name') || what, remarks: val('remarks'), colour: pick };
    let xml, area = null;
    if (what === 'marker') xml = markerCot({ ...o, uid: uid('mk'), lat: T.pts[0].lat, lon: T.pts[0].lng, kind: val('kind') });
    else if (what === 'circle') { xml = circleCot({ ...o, uid: uid('ci'), lat: T.pts[0].lat, lon: T.pts[0].lng, radius: T.radius }); area = circlePts(T.pts[0], T.radius); }
    else if (what === 'area') { xml = polyCot({ ...o, uid: uid('ar'), pts: T.pts, closed: true }); area = T.pts.slice(); }
    else xml = polyCot({ ...o, uid: uid('ln'), pts: T.pts, closed: false });
    const d = await post('/command/objects', { xml });
    if (d.error) return v.toast(`Not sent: ${d.error}`);
    v.toast(`${o.name} sent to the phones`);
    cancel();
    refresh();
    if (f === 'search' && area) searchArea(area, o.name);
  });

  // "Search this area": the command view's own Draw search sheet, with the corners already drawn (command.js)
  function searchArea(pts, name) {
    if (pts.length < 3) return v.toast('Not an area');
    pop.hidden = true;
    cancel();
    document.getElementById('draw').click();                   // startDrawing(): opens the sheet, empties the corners
    pts.forEach(p => v.drawing.pts.push({ lat: p.lat, lng: p.lng }));
    if (v.drawing.shape) v.drawing.shape.setPath(v.drawing.pts);
    document.getElementById('done').click();                   // the picker: who searches it
    const sname = document.getElementById('sname');
    if (sname && name) sname.value = String(name).toUpperCase().slice(0, 30);
  }

  // ======================================================================== everyone's objects on the map
  const shown = new Map();                  // uid -> {xml, obj, parts: [google objects / Html]}
  function parse(item) {
    const doc = new DOMParser().parseFromString(item.xml, 'application/xml');
    const ev = doc.documentElement;
    if (!ev || ev.nodeName !== 'event' || doc.getElementsByTagName('parsererror').length) return null;
    const pt = ev.getElementsByTagName('point')[0], detail = ev.getElementsByTagName('detail')[0];
    const q = (tag, attr = 'value') => detail?.getElementsByTagName(tag)[0]?.getAttribute(attr);
    const o = { uid: item.uid, type: ev.getAttribute('type') || '', by: item.by, time: item.time, phone: item.by === 'phone',
                lat: +pt?.getAttribute('lat'), lng: +pt?.getAttribute('lon') };
    o.name = q('contact', 'callsign') || o.type;
    o.remarks = detail?.getElementsByTagName('remarks')[0]?.textContent || '';
    o.stroke = fromArgb(q('strokeColor')) || fromArgb(q('color', 'argb')) || fromArgb(q('color')) || { hex: '#ffffff', alpha: 1 };
    o.fill = fromArgb(q('fillColor'));
    o.kind = q('cmd_kind');
    o.pts = [...(detail?.getElementsByTagName('link') || [])].map(l => l.getAttribute('point')).filter(Boolean)
      .map(s => s.split(',').map(Number)).filter(p => Number.isFinite(p[0]) && Number.isFinite(p[1])).map(p => ({ lat: p[0], lng: p[1] }));
    const t = o.type;
    if (t.startsWith('u-d-c')) {
      o.shape = 'circle';
      const e = detail?.getElementsByTagName('ellipse')[0];
      o.radius = Math.max(+e?.getAttribute('major') || 0, +e?.getAttribute('minor') || 0);
    } else if (t === 'u-rb-a') {
      o.shape = 'line';
      const r = +q('range'), b = +q('bearing');
      const end = o.pts[0] || (Number.isFinite(r) && Number.isFinite(b) ? destination(o, b, r) : null);
      o.pts = end ? [{ lat: o.lat, lng: o.lng }, end] : [];
      o.range = r; o.bearing = b;
    } else if (t.startsWith('u-d-') && o.pts.length >= 2) {
      const a = o.pts[0], z = o.pts[o.pts.length - 1];
      o.shape = t.startsWith('u-d-r') || (o.pts.length > 3 && a.lat === z.lat && a.lng === z.lng) ? 'area' : 'line';
      if (o.shape === 'area' && (a.lat !== z.lat || a.lng !== z.lng)) o.pts.push(a);    // areas are kept closed: first corner again
    } else if (t.startsWith('b-m-r')) return null;            // routes: route_layer.js draws those
    else if (t.startsWith('a-') || t.startsWith('b-m-p') || t.startsWith('u-d-') || t.startsWith('b-i-x')) o.shape = 'point';
    else return null;
    if (!Number.isFinite(o.lat) || !Number.isFinite(o.lng)) return null;
    return o;
  }

  function render(o) {
    const g = v.g, c = o.stroke.hex, parts = [];
    const click = e => {
      const at = e.latLng.toJSON();
      if (v.drawing && v.drawing.on) {                 // drawing a search over a shape: the corner goes to command.js's drawing
        v.drawing.pts.push(at);
        if (v.drawing.shape) v.drawing.shape.setPath(v.drawing.pts);
        return;
      }
      if (!clickAt(at, e.domEvent)) openPop(o, e.domEvent);
    };
    if (o.shape === 'circle') {
      const s = new g.Circle({ map: v.map, center: { lat: o.lat, lng: o.lng }, radius: o.radius, strokeColor: c, strokeWeight: 2.5,
                               strokeOpacity: o.phone ? .75 : 1, fillColor: o.fill?.hex || c, fillOpacity: Math.max(.08, Math.min(.35, o.fill?.alpha ?? .15)) });
      s.addListener('click', click); parts.push(s);
    } else if (o.shape === 'area') {
      const s = new g.Polygon({ map: v.map, paths: o.pts, strokeColor: c, strokeWeight: 2.5, strokeOpacity: o.phone ? .75 : 1,
                                fillColor: o.fill?.hex || c, fillOpacity: Math.max(.06, Math.min(.35, o.fill?.alpha ?? .12)) });
      s.addListener('click', click); parts.push(s);
    } else if (o.shape === 'line') {
      const dashed = o.type === 'u-rb-a';
      const s = new g.Polyline({ map: v.map, path: o.pts, strokeColor: c, strokeWeight: dashed ? 0 : 3, strokeOpacity: dashed ? 0 : (o.phone ? .8 : 1),
                                 icons: dashed ? [{ icon: { path: 'M 0,-1 0,1', strokeOpacity: 1, strokeColor: c, scale: 2.5 }, offset: '0', repeat: '10px' }] : [] });
      s.addListener('click', click); parts.push(s);
    }
    // every object gets a label (a pin for points), at its point or its centre
    const at = o.shape === 'point' || o.shape === 'circle' ? { lat: o.lat, lng: o.lng } : o.shape === 'area' ? centroid(o.pts.slice(0, -1)) : o.pts[0] || o;
    const aff = (o.type.match(/^a-([a-z])-G/) || [])[1];
    const e = el('div', 'ov', o.shape === 'point'
      ? `<div class="dl-pin${o.phone ? ' phone' : ''}${aff ? ` ${aff}-G` : ''}"><div class="d"></div></div><div class="lab"></div>`
      : '<div class="dl-tag"></div><div class="lab"></div>');
    e.style.setProperty('--c', c);
    e.querySelector('.lab').innerHTML = `${esc(o.name)}<small>${o.phone ? 'from a phone' : esc(o.by || 'command view')}${o.type === 'u-rb-a' && Number.isFinite(o.range) ? ` · ${say(o.range)} ${Math.round(o.bearing)}°` : ''}</small>`;
    e.addEventListener('click', ev => { ev.stopPropagation(); if (!T.tool) openPop(o, ev); });
    const h = new v.Html(e); h.move(at); parts.push(h);
    return parts;
  }

  let fetching = false;
  async function refresh() {
    if (!v.map || !v.Html || fetching) return;
    let list;
    fetching = true;
    try { list = (await (await fetch('/command/objects')).json()).objects || []; } catch (e) { return; } finally { fetching = false; }
    const seen = new Set();
    for (const item of list) {
      seen.add(item.uid);
      const had = shown.get(item.uid);
      if (had && had.xml === item.xml) continue;
      if (had) had.parts.forEach(p => p.setMap(null));
      const o = parse(item);
      shown.set(item.uid, { xml: item.xml, obj: o, parts: o ? render(o) : [] });
    }
    for (const [k, it] of shown) if (!seen.has(k)) { it.parts.forEach(p => p.setMap(null)); shown.delete(k); if (pop.dataset.uid === k) pop.hidden = true; }
  }

  // ---- a popup for one object
  function openPop(o, at) {
    const s = v.last || { drones: [] };
    const d = s.drones.find(x => x.n === v.selected);
    const centre = o.shape === 'area' ? centroid(o.pts.slice(0, -1)) : o.shape === 'line' ? o.pts[0] : { lat: o.lat, lng: o.lng };
    const far = d && Number.isFinite(d.lat) ? `${say(distance({ lat: d.lat, lng: d.lon }, centre))} from ${esc(d.name)}, bearing ${bearing({ lat: d.lat, lng: d.lon }, centre).toFixed(0)}°` : 'Select a drone to see how far it is.';
    const size = o.shape === 'circle' ? `Radius ${say(o.radius)}` : o.shape === 'area' ? `${o.pts.length - 1} corners` : o.shape === 'line' ? `${say(pathLength(o.pts))} long` : esc(KINDS[o.kind]?.label || o.type);
    const canSearch = o.shape === 'circle' || o.shape === 'area';
    pop.innerHTML = `<h3 style="--c:${o.stroke.hex}"><i></i>${esc(o.name)}</h3>
      <p>${size} · made ${o.phone ? 'on a phone (iTAK / ATAK)' : `here by ${esc(o.by || 'command view')}`}</p>
      ${o.remarks ? `<p style="color:var(--ink)">${esc(o.remarks)}</p>` : ''}
      <p>${esc(centre.lat.toFixed(6))}, ${esc(centre.lng.toFixed(6))} · ${esc(mgrs(centre.lat, centre.lng) || '')}</p>
      <p>${far}</p>
      <div class="btns">${d && d.in_air ? '<button class="go" data-p="goto">Send drone here</button>' : ''}
        ${canSearch ? '<button data-p="search">Search this area</button>' : ''}
        <span style="flex:1"></span><button class="no" data-p="delete">Delete</button></div>`;
    pop.dataset.uid = o.uid;
    pop._o = o; pop._at = centre;
    place(pop, (at?.clientX ?? innerWidth / 2) + 14, (at?.clientY ?? innerHeight / 2) - 30);
  }
  pop.addEventListener('click', async e => {
    const p = e.target.closest('[data-p]')?.dataset.p, o = pop._o;
    if (!p || !o) return;
    if (p === 'delete') {
      if (!confirm(`Delete "${o.name}" from the command view and every phone?`)) return;
      const d = await post('/command/objects/delete', { uid: o.uid });
      v.toast(d.error ? `Not deleted: ${d.error}` : `${o.name} deleted`);
      if (!d.error) { pop.hidden = true; refresh(); }
    } else if (p === 'goto') {
      const d = (v.last?.drones || []).find(x => x.n === v.selected);
      if (!d) return v.toast('Select a drone first');
      pop.hidden = true;
      v.act({ drone: d.n, do: 'goto', lat: pop._at.lat, lon: pop._at.lng, alt: Math.max(Math.round(d.height || 0), 20) },
            `Send ${d.name} to ${o.name}?`);
    } else if (p === 'search') {
      searchArea(o.shape === 'circle' ? circlePts({ lat: o.lat, lng: o.lng }, o.radius) : o.pts.slice(0, -1), o.name);
    }
  });
  document.addEventListener('mousedown', e => {
    if (!pop.hidden && !e.target.closest('#dl-pop') && !e.target.closest('.ov')) pop.hidden = true;
  });

  // ---- Go to: "lat, lon" or MGRS
  let ping = null;
  where.querySelector('input').addEventListener('keydown', e => {
    if (e.key !== 'Enter') return;
    const p = parseWhere(e.target.value);
    if (!p) return v.toast('Not a place: write "57.15, -2.09" or an MGRS reference like 30V WJ 49950 32855');
    v.goTo(p.lat, p.lng, 18);
    if (ping) ping.setMap(null);
    ping = labelAt(p, mgrs(p.lat, p.lng) || `${p.lat.toFixed(5)}, ${p.lng.toFixed(5)}`);
    setTimeout(() => { if (ping) { ping.setMap(null); ping = null; } }, 15000);
    e.target.blur();
  });

  v.onMap(() => {
    v.map.addListener('click', e => clickAt(e.latLng.toJSON(), e.domEvent));
    v.map.addListener('mousemove', e => moveAt(e.latLng.toJSON()));
    refresh();
    setInterval(refresh, 2000);
  });
})();
