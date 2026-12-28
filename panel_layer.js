// panel_layer.js: the command view laid out as a command panel in the style of Fuselab Creative's "Drone Forge"
// mission-control design (layout and look only; our own drawing, icons and code). Loaded last: it rearranges what
// command.js and the other layers already built rather than replacing them.
//   - icon rail (Map, Fleet, Missions, Team, Intel, Weather, Comms, Logs, Settings): each opens its panel in one column
//   - top bar: Mission, Aircraft, Status, Phase, Autopilot, Mission time, Flight time
//   - Map column: selected drone card, fleet list, platform health out of 10, event log with All/Alerts/Info/Mission
//   - a large feed: the selected drone's camera (drone 0's real video, the others' 3D view) under a flight display
//     (speed and height scales, pitch ladder, heading, crosshair) driven by its real telemetry
//   - ring markers with curved labels on the map, a legend, and a small card for the next drone
// Every figure is a real reading (command.py's state); where there is none it says so.
(() => {
  const v = window.commandView;
  if (!v) return;
  const $ = id => document.getElementById(id);
  const esc = v.esc;
  const NO = '–';
  const RAIL = 72, COL = 318, GAP = 12;
  const ORANGE = '#ff6b2c', MINT = '#7ff0b4';

  // ---------------------------------------------------------------- styles
  document.head.insertAdjacentHTML('beforeend', `<style>
  :root{--glass:rgba(38,40,44,.62);--glass2:rgba(58,60,64,.5);--line:rgba(255,255,255,.08);--ink:#f2f3f4;--muted:#9a9ea5;
        --teal:${MINT};--amber:${ORANGE};--good:${MINT};--fl-orange:${ORANGE};--fl-mint:${MINT}}
  html,body{background:#0c0d0f;font-family:Inter,-apple-system,BlinkMacSystemFont,sans-serif}
  .glass{background:var(--glass);backdrop-filter:blur(22px) saturate(1.1);-webkit-backdrop-filter:blur(22px) saturate(1.1);border:1px solid var(--line);border-radius:14px;box-shadow:0 10px 40px rgba(0,0,0,.35)}
  .flTint{position:absolute;width:40000px;height:40000px;margin:-20000px 0 0 -20000px;background:rgba(8,10,12,.42);pointer-events:none}
  button{font-family:inherit}
  /* rail */
  #flRail{position:fixed;left:0;top:0;bottom:0;width:${RAIL}px;z-index:7;background:rgba(14,15,17,.92);border-right:1px solid var(--line);display:flex;flex-direction:column;align-items:center;padding-top:16px;gap:4px}
  #flRail .logo{font:900 17px/1 inherit;letter-spacing:-.04em;color:#fff;margin:2px 0 26px;font-style:italic}
  #flRail .logo b{color:${ORANGE}}
  #flRail button{width:58px;padding:8px 0 7px;border:0;border-radius:10px;background:transparent;color:#a8acb2;display:flex;flex-direction:column;align-items:center;gap:5px;font:500 10px/1 inherit;cursor:pointer}
  #flRail button svg{width:19px;height:19px;stroke:currentColor;fill:none;stroke-width:1.6;stroke-linecap:round;stroke-linejoin:round}
  #flRail button:hover{color:#fff;background:rgba(255,255,255,.05)}
  #flRail button.on{color:#fff;background:rgba(255,255,255,.12)}
  #flRail .sep{width:40px;border-top:1px solid var(--line);margin:3px 0}
  /* top bar */
  #top{left:${RAIL + GAP}px;top:${GAP}px;height:56px;border-radius:14px;gap:6px}
  #top .brand,#top .chip,#opsMission,#clock{display:none !important}
  #flTop{display:flex;align-items:center;gap:0;flex:0 1 auto;min-width:0}
  #flTop .f{display:flex;align-items:center;gap:8px;padding:0 16px;border-right:1px solid var(--line);min-width:0}
  #flTop .f:last-child{border-right:0}
  #flTop .f svg{width:15px;height:15px;stroke:#8d9198;fill:none;stroke-width:1.6;flex:none}
  #flTop .f div{display:flex;flex-direction:column;gap:3px;min-width:0;overflow:hidden}
  #flTop{flex:1 1 auto;overflow:hidden} #flTop .f{flex:0 1 auto}
  @media (max-width:1400px){#flTop .f svg{display:none} #flTop .f{padding:0 10px} #flTop .f span{letter-spacing:.08em}}
  @media (max-width:1150px){#flTop .f.opt{display:none}}
  #flFeed .none[hidden]{display:none}
  #flTop .f span{font:600 9px/1 inherit;letter-spacing:.14em;color:#80858c;text-transform:uppercase;white-space:nowrap}
  #flTop .f b{font:600 12.5px/1.1 inherit;color:#fff;text-transform:uppercase;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:150px;font-variant-numeric:tabular-nums}
  #flTop .f b.or{color:${ORANGE}} #flTop .f b.mi{color:${MINT}}
  #top button{background:rgba(255,255,255,.06);border:1px solid var(--line);color:#e8e9ea;border-radius:9px;padding:7px 10px;font:600 11px/1.15 inherit}
  #top button.go{background:${ORANGE};border-color:${ORANGE};color:#160a03}
  #top input{width:110px}
  #top a{display:none}
  /* the column */
  #flCol{position:fixed;left:${RAIL + GAP}px;top:${56 + GAP * 2}px;bottom:${GAP}px;width:${COL}px;z-index:5;display:flex;flex-direction:column;gap:10px;overflow-y:auto;scrollbar-width:none}
  #flCol::-webkit-scrollbar{display:none}
  #flCol>section{padding:13px 14px}
  #flCol h4{display:flex;align-items:center;gap:8px;margin:0 0 11px;font:600 10.5px/1 inherit;letter-spacing:.14em;color:#c9ccd0;text-transform:uppercase}
  #flCol h4 svg{width:14px;height:14px;stroke:#a7abb1;fill:none;stroke-width:1.6}
  #flCol h4 .sp{flex:1} #flCol h4 select,#flCol h4 .lnk{background:transparent;border:1px solid var(--line);border-radius:7px;color:#cfd2d6;font:500 10.5px inherit;padding:3px 6px;letter-spacing:0;text-transform:none}
  #flCol h4 .lnk{border:0;cursor:pointer}
  .sd{display:grid;grid-template-columns:118px 1fr;gap:10px;align-items:center}
  .sd .pic{height:84px;border-radius:10px;background:radial-gradient(ellipse at 50% 70%,rgba(255,107,44,.35),rgba(255,107,44,0) 70%),rgba(0,0,0,.25);display:flex;align-items:center;justify-content:center}
  .sd .pic svg{width:96px;height:66px}
  .sd .nm{display:flex;align-items:center;gap:6px;margin-bottom:8px}
  .sd .nm b{font:700 14px inherit;color:#fff;flex:1}
  .pill{display:inline-flex;align-items:center;gap:5px;padding:3px 7px;border-radius:6px;font:700 9px/1 inherit;letter-spacing:.06em;text-transform:uppercase;border:1px solid}
  .pill.or{color:${ORANGE};border-color:rgba(255,107,44,.55);background:rgba(255,107,44,.1)} .pill.mi{color:${MINT};border-color:rgba(127,240,180,.45);background:rgba(127,240,180,.08)}
  .pill.gr{color:#a7abb1;border-color:var(--line)} .pill.rd{color:#ff6b6b;border-color:rgba(255,80,80,.5);background:rgba(255,80,80,.1)}
  .kv{display:grid;grid-template-columns:auto 1fr;gap:6px 10px;font-size:11.5px;color:#a8acb2}
  .kv b{text-align:right;color:#fff;font-weight:600;font-variant-numeric:tabular-nums}
  .sd .ctl{grid-column:1/-1;display:flex;gap:6px;margin-top:2px}
  .sd .ctl button{flex:1;background:rgba(255,255,255,.06);border:1px solid var(--line);color:#e8e9ea;border-radius:8px;padding:6px 0;font:600 10.5px inherit;cursor:pointer}
  .sd .ctl button.on{background:rgba(127,240,180,.14);color:${MINT};border-color:rgba(127,240,180,.4)}
  .sd .ctl button.mn.on{background:rgba(255,107,44,.15);color:${ORANGE};border-color:rgba(255,107,44,.45)}
  .fr{display:grid;grid-template-columns:18px 1fr 66px 48px 84px;gap:6px;align-items:center;padding:8px 8px;margin:0 -4px;border-radius:8px;background:rgba(255,255,255,.035);margin-bottom:5px;font-size:11.5px;cursor:pointer;font-variant-numeric:tabular-nums}
  .fr:hover{background:rgba(255,255,255,.07)} .fr.sel{background:rgba(255,255,255,.1)}
  .fr b{color:#fff;font-weight:700} .fr em{font-style:normal;color:#c9ccd0;text-align:right} .fr i{font-style:normal;display:flex;align-items:center;gap:5px;color:#c9ccd0;font-size:10.5px;justify-content:flex-start}
  .fr i:before{content:"";width:6px;height:6px;border-radius:2px;background:var(--d)}
  .fr svg{width:15px;height:15px;stroke:#9a9ea5;fill:none;stroke-width:1.5}
  .ph{display:grid;grid-template-columns:repeat(4,1fr);gap:6px}
  .ph div{background:rgba(255,255,255,.045);border-radius:9px;padding:9px 8px 8px;min-width:0}
  .ph i{display:block;width:7px;height:7px;border-radius:50%;margin-bottom:12px;background:var(--d);box-shadow:0 0 8px var(--d)}
  .ph span{display:block;font-size:10.5px;color:#a8acb2;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .ph b{display:block;font:600 14px/1.3 inherit;color:#fff;font-variant-numeric:tabular-nums}
  .tabs{display:flex;gap:4px} .tabs button{background:rgba(255,255,255,.05);border:1px solid var(--line);color:#b8bcc1;border-radius:7px;padding:4px 7px;font:700 9px/1 inherit;letter-spacing:.08em;cursor:pointer;position:relative}
  .tabs button.on{background:rgba(255,255,255,.16);color:#fff}
  .tabs button sup{position:absolute;top:-7px;right:-6px;background:${ORANGE};color:#160a03;border-radius:8px;padding:2px 4px;font-size:8.5px}
  .ev{display:grid;grid-template-columns:62px 58px 58px 1fr;gap:6px;align-items:center;padding:7px 8px;margin:0 -4px 4px;border-radius:7px;background:rgba(255,255,255,.035);font-size:10.5px;color:#c9ccd0;font-variant-numeric:tabular-nums}
  .ev.al{background:rgba(255,107,44,.16);border:1px solid rgba(255,107,44,.35)}
  .ev .lv{display:flex;align-items:center;gap:5px;font-weight:700;letter-spacing:.06em;font-size:9.5px} .ev .lv:before{content:"";width:6px;height:6px;border-radius:50%;background:var(--d)}
  .ev .tx{white-space:nowrap;overflow:hidden;text-overflow:ellipsis} .ev b{color:#fff;font-weight:600}
  #flCol .more{max-height:210px;overflow-y:auto}
  /* the other panels, shown in the column's place */
  #left,#right{left:${RAIL + GAP}px !important;right:auto !important;top:${56 + GAP * 2}px !important;bottom:${GAP}px !important;width:${COL}px !important}
  body:not(.fl-fleet) #left{display:none} body:not(.fl-right) #right{display:none !important} body:not(.fl-map) #flCol{display:none}
  body.fl-weather #right>#mission,body.fl-weather #right>#tabs,body.fl-weather #right>#list,body.fl-weather #right>#chatPane{display:none !important}
  body.fl-weather #right #ops{display:block}
  body:not(.fl-weather) #right #ops{display:none}
  body.fl-weather #right #ops #zBox{display:block}
  /* tools, readouts, sheets: beside the column */
  #dl-bar{left:${RAIL + COL + GAP * 2}px !important;top:${56 + GAP * 2}px !important}
  #dl-hint{left:${RAIL + COL + GAP * 2 + 76}px !important}
  #dl-where{left:${RAIL + COL + GAP * 2}px !important;bottom:${GAP}px !important}
  #tiles{left:-9999px !important;right:auto !important;width:600px;opacity:0;pointer-events:none}
  #flLegend{position:fixed;left:${RAIL + COL + GAP * 2}px;bottom:62px;z-index:5;display:flex;flex-direction:column;gap:7px;padding:10px 12px;font:600 9.5px/1 inherit;letter-spacing:.12em;color:#c9ccd0;text-transform:uppercase}
  #flLegend div{display:flex;align-items:center;gap:8px} #flLegend svg{width:15px;height:15px;fill:none;stroke-width:1.5}
  #rtSheet,#rtList{right:${GAP}px !important;top:auto !important;bottom:${GAP}px !important}
  #sheet{left:auto !important;right:${GAP}px !important}
  #sosBanner{left:${RAIL + GAP}px !important;top:${56 + GAP * 2}px !important}
  /* the feed */
  #flFeed{position:fixed;right:${GAP}px;top:${56 + GAP * 2}px;width:min(46vw,760px);aspect-ratio:16/10.4;z-index:5;overflow:hidden;padding:0;background:#000;border-radius:14px}
  #flFeed .view{position:absolute;inset:0}
  #flFeed .view>.tile{position:absolute !important;inset:0 !important;width:auto !important;height:auto !important;margin:0 !important;border:0 !important;border-radius:0 !important;opacity:1 !important;pointer-events:auto}
  #flFeed .view>.tile .cap,#flFeed .view>.tile .foot{display:none}
  #flFeed .view>.tile .vbtns{top:10px !important;right:10px !important;left:auto !important;bottom:auto !important;z-index:4}
  #flFeed canvas{position:absolute;inset:0;width:100%;height:100%;z-index:3;pointer-events:none}
  #flFeed .hd{position:absolute;left:12px;top:10px;z-index:4;display:flex;gap:7px;align-items:center;font:700 10.5px/1 inherit;letter-spacing:.1em}
  #flFeed .hd b{background:rgba(0,0,0,.55);padding:5px 8px;border-radius:6px;color:#fff}
  #flFeed .none{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;color:#8d9198;font-size:12px;z-index:2}
  body.fl-small #flFeed{width:min(30vw,420px)}
  #flPip{position:fixed;right:${GAP}px;bottom:${GAP}px;z-index:5;width:180px;padding:11px 12px;cursor:pointer}
  #flPip .t{display:flex;align-items:center;justify-content:space-between;font:700 12px inherit;color:#fff;margin-bottom:6px}
  #flPip svg.q{width:100%;height:58px}
  #flPip .b{display:flex;justify-content:space-between;align-items:end;font:600 11px inherit;color:#d5d8db;margin-top:2px}
  #flPip .bars{display:flex;gap:2px;align-items:end} #flPip .bars i{width:3px;background:${ORANGE};border-radius:1px}
  /* ring markers */
  .flRing{position:absolute;width:150px;height:150px;transform:translate(-50%,-50%);pointer-events:none}
  .flRing svg{width:150px;height:150px;overflow:visible}
  .flRing text{font:800 8.5px Inter,sans-serif;letter-spacing:.14em;text-transform:uppercase}
  </style>`);

  // ---------------------------------------------------------------- icons (our own simple line icons)
  const I = {
    map: '<path d="M3 6l6-3 6 3 6-3v15l-6 3-6-3-6 3z"/><path d="M9 3v15M15 6v15"/>',
    fleet: '<circle cx="6" cy="6" r="2.5"/><circle cx="18" cy="6" r="2.5"/><circle cx="6" cy="18" r="2.5"/><circle cx="18" cy="18" r="2.5"/><path d="M8 8l3 3m2 2l3 3M16 8l-3 3m-2 2l-3 3"/><rect x="10" y="10" width="4" height="4" rx="1"/>',
    mission: '<path d="M6 3h9l4 4v14H6z"/><path d="M15 3v4h4M9 13l2 2 4-4"/>',
    team: '<path d="M12 12v9M8 8a5.7 5.7 0 0 1 8 0M5 5a10 10 0 0 1 14 0"/><circle cx="12" cy="11" r="1.4"/>',
    intel: '<path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>',
    weather: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',
    comms: '<circle cx="12" cy="12" r="9"/><path d="M15.5 8.5l-2 5-5 2 2-5z"/>',
    logs: '<path d="M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01"/>',
    settings: '<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/>',
    target: '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="4"/><path d="M12 1v4M12 19v4M1 12h4M19 12h4"/>',
    plane: '<path d="M2 12h20M12 2l3 10-3 10M7 8h3M7 16h3"/>',
    clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    gauge: '<path d="M4 18a9 9 0 1 1 16 0"/><path d="M12 13l4-4"/>',
    health: '<path d="M12 5v14M5 12h14" stroke-width="2.4"/>',
    alert: '<path d="M12 3l10 18H2z"/><path d="M12 10v5M12 18h.01"/>',
    drone: '<circle cx="5" cy="5" r="2.6"/><circle cx="19" cy="5" r="2.6"/><circle cx="5" cy="19" r="2.6"/><circle cx="19" cy="19" r="2.6"/><path d="M7 7l3.5 3.5M17 7l-3.5 3.5M7 17l3.5-3.5M17 17l-3.5-3.5"/><rect x="10" y="10" width="4" height="4" rx="1"/>',
  };
  const icon = (k, extra = '') => `<svg viewBox="0 0 24 24" ${extra}>${I[k]}</svg>`;
  // our own top view of an X500-style quadcopter, for the selected drone card and the small card
  const QUAD = c => `<svg viewBox="0 0 120 80"><g stroke="${c}" stroke-width="2.2" fill="none" stroke-linecap="round">
    <path d="M60 40L28 16M60 40L92 16M60 40L28 64M60 40L92 64"/></g>
    ${[[28, 16], [92, 16], [28, 64], [92, 64]].map(([x, y]) => `<ellipse cx="${x}" cy="${y}" rx="17" ry="5" fill="rgba(255,255,255,.08)" stroke="rgba(255,255,255,.55)" stroke-width="1"/><circle cx="${x}" cy="${y}" r="3.2" fill="#d9dce0"/>`).join('')}
    <rect x="49" y="31" width="22" height="18" rx="5" fill="#e9ebee"/><rect x="54" y="35" width="12" height="10" rx="2" fill="#2a2d31"/>
    <circle cx="60" cy="49.5" r="3" fill="#111" stroke="${c}" stroke-width="1.2"/></svg>`;

  // ---------------------------------------------------------------- the rail
  const MODES = [['map', 'Map'], ['fleet', 'Fleet'], ['mission', 'Missions'], ['team', 'Team'], ['intel', 'Intel'], ['weather', 'Weather'],
                 ['comms', 'Comms'], ['logs', 'Logs'], ['settings', 'Settings']];
  document.body.insertAdjacentHTML('beforeend', `<nav id="flRail"><div class="logo">S<b>A</b>R</div>${MODES.map(([k, t], i) =>
    (i === 1 || i === 6 || i === 8 ? '<div class="sep"></div>' : '') + `<button data-mode="${k}" title="${t}">${icon(k)}${t}</button>`).join('')}</nav>`);
  let mode = 'map';
  function setMode(m) {
    mode = m;
    document.querySelectorAll('#flRail button').forEach(b => b.classList.toggle('on', b.dataset.mode === m));
    const right = ['mission', 'intel', 'weather', 'comms', 'logs'].includes(m);
    document.body.classList.toggle('fl-map', m === 'map');
    document.body.classList.toggle('fl-fleet', m === 'fleet' || m === 'team');
    document.body.classList.toggle('fl-right', right);
    document.body.classList.toggle('fl-weather', m === 'weather');
    const tab = { intel: 'Finds', logs: 'Timeline', comms: 'Chat', mission: 'Timeline' }[m];
    if (tab) [...document.querySelectorAll('#right #tabs button')].find(b => b.textContent.trim().startsWith(tab))?.click();
    if (m === 'team') $('people')?.scrollIntoView({ block: 'start' });
    if (m === 'fleet') $('left').scrollTop = 0;
    if (m === 'settings') { setMode('map'); $('flSettings').hidden = !$('flSettings').hidden; return; }
  }
  $('flRail').addEventListener('click', e => { const b = e.target.closest('button[data-mode]'); if (b) setMode(b.dataset.mode); });

  // ---------------------------------------------------------------- the top bar
  const F = (k, label, id, cls = '') => `<div class="f">${icon(k)}<div><span>${label}</span><b id="${id}" class="${cls}">${NO}</b></div></div>`;
  $('top').insertAdjacentHTML('afterbegin', `<div id="flTop">${F('target', 'Mission', 'tMission')}${F('drone', 'Aircraft', 'tAir')}
    ${F('mission', 'Status', 'tStatus', 'mi').replace('class="f"', 'class="f opt"')}${F('gauge', 'Phase', 'tPhase', 'or')}${F('plane', 'Autopilot', 'tAuto')}
    ${F('clock', 'Mission time', 'tMt')}${F('clock', 'Flight time', 'tFt').replace('class="f"', 'class="f opt"')}</div>`);

  // ---------------------------------------------------------------- the Map column
  document.body.insertAdjacentHTML('beforeend', `<div id="flCol">
    <section class="glass"><h4>${icon('drone')}Selected drone<span class="sp"></span><select id="flPick"></select></h4><div id="flSel" class="sd"></div></section>
    <section class="glass"><h4>${icon('fleet')}Fleet list<span class="sp"></span><select id="flFilter"><option value="all">Filter: all</option><option value="air">Flying</option><option value="ground">On the ground</option></select></h4><div id="flFleet"></div></section>
    <section class="glass"><h4>${icon('health')}Platform health<span class="sp"></span><button class="lnk" id="flHealthMore">View all ›</button></h4><div id="flHealth" class="ph"></div></section>
    <section class="glass"><h4>${icon('alert')}Event log<span class="sp"></span><span class="tabs" id="flEvTabs">${['All', 'Alerts', 'Info', 'Mission'].map((t, i) =>
      `<button data-ev="${t.toLowerCase()}" class="${i ? '' : 'on'}">${t.toUpperCase()}</button>`).join('')}</span></h4><div id="flEv" class="more"></div></section>
  </div>
  <div id="flSettings" class="glass" hidden style="position:fixed;left:${RAIL + GAP}px;bottom:${GAP}px;z-index:9;padding:14px;width:${COL - 28}px">
    <h4 style="margin:0 0 10px;font:600 10.5px inherit;letter-spacing:.14em;color:#c9ccd0">SETTINGS</h4>
    <p style="color:#a8acb2;font-size:11.5px;margin:0 0 8px">Operator name is in the top bar. Map layers and style: the Layers button.</p>
    <div id="flLinks" style="display:flex;flex-direction:column;gap:6px;font-size:12px"></div></div>
  <div id="flFeed" class="glass"><div class="view"></div><div class="none">No camera for this drone</div><canvas width="1520" height="988"></canvas>
    <div class="hd"><b id="flFeedName">–</b><b id="flFeedSrc">3D VIEW</b></div></div>
  <div id="flPip" class="glass"></div>
  <div id="flLegend" class="glass">
    <div><svg viewBox="0 0 24 24" stroke="#d7dade">${I.drone}</svg>Drones</div>
    <div><svg viewBox="0 0 24 24" stroke="#d7dade" stroke-dasharray="2 2.5"><path d="M2 12h20"/></svg>Flight paths</div>
    <div><svg viewBox="0 0 24 24" stroke="${ORANGE}"><rect x="4" y="4" width="16" height="16"/></svg>Sectors</div>
    <div><svg viewBox="0 0 24 24" stroke="#d7dade" stroke-dasharray="2.5 2"><circle cx="12" cy="12" r="9"/></svg>Range rings</div>
    <div><svg viewBox="0 0 24 24" stroke="#ff4d4d"><path d="M4 4l16 16M20 4L4 20"/></svg>No-fly zones</div>
  </div>`);
  $('flHealthMore').addEventListener('click', () => setMode('weather'));
  $('flPick').addEventListener('change', e => v.select(+e.target.value, true));
  $('flFilter').addEventListener('change', () => v.last && fleet(v.last));
  let evTab = 'all';
  $('flEvTabs').addEventListener('click', e => { const b = e.target.closest('button'); if (!b) return; evTab = b.dataset.ev;
    document.querySelectorAll('#flEvTabs button').forEach(x => x.classList.toggle('on', x === b)); v.last && events(v.last); });

  // ---------------------------------------------------------------- helpers
  const kmh = d => typeof d.speed === 'number' ? (d.speed * 3.6).toFixed(1) + ' km/h' : NO;
  const hhmmss = t => { t = Math.max(0, Math.floor(t)); return [Math.floor(t / 3600), Math.floor(t / 60) % 60, t % 60].map(x => String(x).padStart(2, '0')).join(':'); };
  function metres(a, b, c, d) {
    const R = 6371000, r = x => x * Math.PI / 180, dl = r(c - a), dn = r(d - b);
    const h = Math.sin(dl / 2) ** 2 + Math.cos(r(a)) * Math.cos(r(c)) * Math.sin(dn / 2) ** 2;
    return 2 * R * Math.asin(Math.sqrt(h));
  }
  function status(d) {      // the pill: what the drone is doing, from its own state
    if (!d.live) return ['Offline', 'rd'];
    const t = String(d.task || '');
    if (/search/.test(t) && /waiting/.test(t)) return ['Awaiting approval', 'or'];
    if (/search/.test(t)) return ['On search', 'or'];
    if (d.route?.state === 'flying') return ['On route', 'or'];
    if (/home/.test(t)) return ['Returning', 'or'];
    if (/landing/.test(t)) return ['Landing', 'or'];
    if (/pilot/.test(t)) return ['Pilot control', 'or'];
    if (/flying to/.test(t) || /^flying/.test(t)) return ['En route', 'mi'];
    if (/hovering/.test(t)) return ['Holding', 'mi'];
    return ['On the ground', 'gr'];
  }
  const sel = s => (s.drones || []).find(d => d.n === v.selected) || (s.drones || [])[0];

  // ---------------------------------------------------------------- top bar
  function top(s) {
    const d = sel(s);
    const live = (s.drones || []).find(x => x.search && ['flying', 'pending', 'paused'].includes(x.search.state));
    const routed = (s.drones || []).find(x => x.route?.state === 'flying');
    $('tMission').textContent = (live?.search?.name || routed?.route?.name || (s.mission?.name) || 'Standby').slice(0, 22);
    $('tAir').textContent = d ? d.name : NO;
    const anyUp = (s.drones || []).some(x => x.in_air);
    $('tStatus').textContent = live || routed ? 'Active' : anyUp ? 'Airborne' : 'Ready';
    $('tPhase').textContent = $('mPhase')?.textContent || NO;
    $('tAuto').textContent = d ? `${d.auto ? 'AUTO' : 'MANUAL'} · ${d.mode || NO}` : NO;
    $('tAuto').className = d && !d.auto ? 'or' : '';
    $('tFt').textContent = d && d.in_air ? hhmmss(d.flight || 0) : '00:00:00';
  }
  setInterval(() => { const c = $('mClock')?.textContent || ''; $('tMt').textContent = c.replace('T+', '').padStart(8, '00:'); }, 1000);

  // ---------------------------------------------------------------- selected drone
  function selected(s) {
    const d = sel(s);
    const pick = $('flPick');
    const opts = (s.drones || []).map(x => `<option value="${x.n}">${esc(x.name)}</option>`).join('');
    if (pick.dataset.o !== opts) { pick.innerHTML = opts; pick.dataset.o = opts; }
    if (!d) { $('flSel').innerHTML = '<p style="color:#9a9ea5">No drones.</p>'; return; }
    pick.value = d.n;
    const [st, cls] = status(d);
    const home = Array.isArray(d.home_ll) && d.lat != null ? metres(d.lat, d.lon, d.home_ll[0], d.home_ll[1]) : null;
    const eta = home == null ? NO : home < 3 ? 'at home' : (d.speed || 0) > 1 ? hhmmss(home / d.speed) : `${Math.round(home)} m away`;
    const sig = !d.live ? 'Lost' : typeof d.sats === 'number' ? `Live · ${d.sats} sats` : 'Live';
    const key = JSON.stringify([d.n, st, d.battery, sig, eta, d.auto, d.in_air]);
    if ($('flSel').dataset.k === key) return;
    $('flSel').dataset.k = key;
    $('flSel').innerHTML = `<div class="pic">${QUAD(v.colour(d.n))}</div><div>
      <div class="nm"><b>${esc(d.name)}</b><span class="pill ${cls}">${esc(st)}</span></div>
      <div class="kv"><span>Battery</span><b>${typeof d.battery === 'number' ? d.battery + '%' : NO}</b><span>Signal</span><b>${esc(sig)}</b>
      <span>ETA (Return)</span><b>${esc(eta)}</b></div></div>
      <div class="ctl"><button class="mn ${d.auto ? '' : 'on'}" data-do="manual" data-n="${d.n}">Manual</button><button class="${d.auto ? 'on' : ''}" data-do="auto" data-n="${d.n}">Auto</button>
      ${d.in_air ? `<button data-do="hold" data-n="${d.n}">Hold</button><button data-do="home" data-n="${d.n}">Home</button><button data-do="land" data-n="${d.n}">Land</button>`
                 : `<button data-do="takeoff" data-n="${d.n}">Take off</button>`}</div>`;
  }

  // ---------------------------------------------------------------- fleet list
  function fleet(s) {
    const f = $('flFilter').value;
    const rows = (s.drones || []).filter(d => f === 'all' || (f === 'air') === !!d.in_air).map(d => {
      const [st, cls] = status(d);
      const dot = { or: ORANGE, mi: MINT, gr: '#8d9198', rd: '#ff5a5a' }[cls];
      return `<div class="fr${d.n === v.selected ? ' sel' : ''}" data-n="${d.n}" style="--d:${dot}">${icon('drone')}<b>${esc(d.name)}</b>
        <em>${d.live && d.in_air ? kmh(d) : NO}</em><em>${d.live && typeof d.height === 'number' && d.in_air ? Math.round(d.height) + ' m' : NO}</em><i>${esc(st)}</i></div>`;
    }).join('') || '<p style="color:#9a9ea5;margin:0">None.</p>';
    if ($('flFleet').innerHTML !== rows) $('flFleet').innerHTML = rows;
  }
  $('flFleet').addEventListener('click', e => { const r = e.target.closest('.fr'); if (r) v.select(+r.dataset.n, true); });

  // ---------------------------------------------------------------- platform health, scored from real readings
  let videoOk = null;
  async function probeVideo() {
    try { const r = await fetch('http://localhost:8888/drone/index.m3u8', { cache: 'no-store' }); videoOk = r.ok; } catch { videoOk = false; }
  }
  probeVideo(); setInterval(probeVideo, 15000);
  function scores(d) {
    const out = {};
    out.Battery = typeof d.battery === 'number' ? Math.max(0, Math.min(10, Math.round(d.battery / 10))) : null;
    const f = Array.isArray(d.faults) ? d.faults : null;
    if (typeof d.throttle === 'number' || f) {
      let p = 10;
      if (typeof d.throttle === 'number') p = d.throttle >= 90 ? 5 : d.throttle >= 75 ? 8 : 10;
      if (f && f.includes('motors')) p = 2;
      out.Propulsion = p;
    } else out.Propulsion = null;
    if (typeof d.sats === 'number') {
      let n = d.fix >= 3 ? (d.sats >= 10 ? 10 : d.sats >= 8 ? 8 : d.sats >= 6 ? 6 : 4) : d.fix === 2 ? 3 : 1;
      if (f && (f.includes('GPS') || f.includes('compass'))) n = Math.min(n, 3);
      out.Navigation = n;
    } else out.Navigation = null;
    out.Camera = d.n === 0 ? (videoOk == null ? null : videoOk ? 10 : 0) : null;    // only drone 0's camera is streamed
    return out;
  }
  function health(s) {
    const d = sel(s);
    if (!d) return;
    const html = Object.entries(scores(d)).map(([k, x]) => {
      const c = x == null ? '#5b5f65' : x >= 8 ? MINT : x >= 5 ? '#ffd23f' : ORANGE;
      return `<div style="--d:${c}"><i></i><span>${k}</span><b>${x == null ? 'no data' : x + '/10'}</b></div>`;
    }).join('');
    if ($('flHealth').innerHTML !== html) $('flHealth').innerHTML = html;
  }

  // ---------------------------------------------------------------- event log
  const ALERT = /alarm|emergency|alert|refus|battery|lost|fail|nofly|sos|warn/i, MISSION = /search|route|look|mission|approve|goto|launch|takeoff|land|home|hold/i;
  function events(s) {
    const tl = s.timeline || [];
    const lvl = e => ALERT.test(e.kind + ' ' + (e.detail || '')) ? 'alerts' : MISSION.test(e.kind) ? 'mission' : 'info';
    const name = n => (s.drones || []).find(d => d.n === n)?.callsign || (n == null ? '' : 'drone ' + n);
    const alerts = tl.filter(e => lvl(e) === 'alerts').length;
    const b = document.querySelector('#flEvTabs [data-ev="alerts"]');
    b.innerHTML = 'ALERTS' + (alerts ? `<sup>${alerts}</sup>` : '');
    const html = tl.filter(e => evTab === 'all' || lvl(e) === evTab).slice(0, 40).map(e => {
      const l = lvl(e), c = { alerts: ORANGE, mission: MINT, info: '#c9ccd0' }[l];
      return `<div class="ev${l === 'alerts' ? ' al' : ''}" style="--d:${c}"><span class="lv" style="color:${c}">${l === 'alerts' ? 'ALERT' : l.toUpperCase()}</span>
        <span>${new Date(e.t * 1000).toLocaleTimeString([], { hour12: false })}</span><b>${esc(name(e.drone))}</b>
        <span class="tx" title="${esc(e.said + ' ' + (e.detail || ''))}">${esc(e.said)}${e.detail ? ' · ' + esc(e.detail) : ''}</span></div>`;
    }).join('') || '<p style="color:#9a9ea5;margin:0">Nothing yet.</p>';
    if ($('flEv').innerHTML !== html) $('flEv').innerHTML = html;
  }

  // ---------------------------------------------------------------- the feed: the selected drone's camera tile
  let inFeed = null;
  v.onScreen = n => inFeed ? inFeed === v.tiles.get(n) : false;      // command.js moves only the camera on screen
  function feed(s) {
    const d = sel(s);
    const view = document.querySelector('#flFeed .view');
    const it = d && v.tiles.get(d.n);
    if (inFeed && inFeed !== it) { $('tiles').insertBefore(inFeed.el, $('legend')); inFeed = null; }
    if (it && it.el.parentNode !== view) { view.appendChild(it.el); inFeed = it; }
    document.querySelector('#flFeed .none').hidden = !!it;
    $('flFeedName').textContent = d ? d.name : '–';
    $('flFeedSrc').textContent = it?.el.querySelector('video') ? 'LIVE CAMERA' : '3D VIEW';
  }

  // the flight display: speed and height scales, pitch ladder, heading, crosshair, from the drone's real readings
  const hudCv = document.querySelector('#flFeed canvas'), hx = hudCv.getContext('2d');
  function hud() {
    const s = v.last;
    let d = s && sel(s);
    const W = hudCv.width, H = hudCv.height;
    hx.clearRect(0, 0, W, H);
    if (!d || !d.live) return;
    const sm = v.smooth.get(d.n);
    if (sm) d = { ...d, heading: ((sm.heading % 360) + 360) % 360, height: d.height + (sm.h - (d.clear ?? d.height ?? sm.h)) };
    const G = 'rgba(160,255,190,.95)', GF = 'rgba(120,240,160,.22)';
    hx.lineWidth = 2; hx.strokeStyle = G; hx.fillStyle = G; hx.font = '600 22px ui-monospace,Menlo,monospace'; hx.textAlign = 'center';
    const cx = W / 2, cy = H / 2;
    // pitch ladder (rolls with the drone)
    hx.save(); hx.translate(cx, cy); hx.rotate(-(d.roll || 0) * Math.PI / 180);
    const ppd = 9, off = (d.pitch || 0) * ppd;
    for (let p = -30; p <= 30; p += 10) {
      const y = off - p * ppd; if (Math.abs(y) > H * .36) continue;
      const w = p === 0 ? 260 : 90;
      hx.globalAlpha = p === 0 ? .9 : .7;
      hx.beginPath(); hx.moveTo(-w, y); hx.lineTo(-w / 3, y); hx.moveTo(w / 3, y); hx.lineTo(w, y); hx.stroke();
      if (p) { hx.fillText(String(Math.abs(p)), -w - 26, y + 8); hx.fillText(String(Math.abs(p)), w + 26, y + 8); }
    }
    hx.restore(); hx.globalAlpha = 1;
    // crosshair
    hx.beginPath(); hx.arc(cx, cy, 22, 0, Math.PI * 2); hx.stroke();
    hx.beginPath(); hx.moveTo(cx - 6, cy); hx.lineTo(cx + 6, cy); hx.moveTo(cx, cy - 6); hx.lineTo(cx, cy + 6); hx.stroke();
    // heading arc
    const hd = d.heading || 0;
    hx.beginPath(); hx.arc(cx, cy + 520, 620, -Math.PI / 2 - .32, -Math.PI / 2 + .32); hx.stroke();
    for (let a = Math.ceil((hd - 18) / 5) * 5; a <= hd + 18; a += 5) {
      const ang = (a - hd) * Math.PI / 180 * 1.0 - Math.PI / 2, r = 620;
      const x = cx + Math.cos(ang) * r, y = cy + 520 + Math.sin(ang) * r;
      const big = a % 10 === 0;
      hx.beginPath(); hx.moveTo(x, y); hx.lineTo(cx + Math.cos(ang) * (r + (big ? 16 : 8)), cy + 520 + Math.sin(ang) * (r + (big ? 16 : 8))); hx.stroke();
      if (big) hx.fillText(String(((a % 360) + 360) % 360 / 10 | 0), cx + Math.cos(ang) * (r + 36), cy + 520 + Math.sin(ang) * (r + 36) + 7);
    }
    hx.beginPath(); hx.moveTo(cx, cy - 92); hx.lineTo(cx - 9, cy - 106); hx.lineTo(cx + 9, cy - 106); hx.closePath(); hx.fill();
    // tapes
    function tape(x, value, step, unit, label, left) {
      const top = H * .18, bot = H * .82, mid = (top + bot) / 2, pxPer = 9;
      hx.fillStyle = GF; hx.fillRect(x - 46, top, 92, bot - top); hx.strokeRect(x - 46, top, 92, bot - top);
      hx.fillStyle = G; hx.textAlign = left ? 'right' : 'left';
      if (typeof value !== 'number') { hx.textAlign = 'center'; hx.fillText('no data', x, mid); return; }
      for (let t = Math.floor((value - 40) / step) * step; t <= value + 40; t += step) {
        const y = mid - (t - value) * pxPer * (5 / step); if (y < top + 10 || y > bot - 10) continue;
        hx.beginPath(); hx.moveTo(left ? x + 46 : x - 46, y); hx.lineTo(left ? x + 32 : x - 32, y); hx.stroke();
        hx.fillText(String(t), left ? x + 26 : x - 26, y + 7);
      }
      hx.fillStyle = 'rgba(10,20,14,.92)'; hx.fillRect(x - 58, mid - 22, 116, 44); hx.strokeRect(x - 58, mid - 22, 116, 44);
      hx.fillStyle = '#fff'; hx.textAlign = 'center'; hx.font = '700 28px ui-monospace,Menlo,monospace'; hx.fillText(value.toFixed(1), x, mid + 10);
      hx.font = '600 18px ui-monospace,Menlo,monospace'; hx.fillStyle = G; hx.fillText(label, x, top - 12); hx.fillText(unit, x, bot + 26);
      hx.font = '600 22px ui-monospace,Menlo,monospace';
    }
    tape(150, typeof d.speed === 'number' ? d.speed * 3.6 : null, 5, 'km/h', 'SPD', false);
    tape(W - 150, typeof d.height === 'number' ? d.height : null, 5, 'm', 'ALT', true);
    hx.textAlign = 'center'; hx.fillStyle = G;
    hx.fillText(`${d.mode || ''}  ·  ${String(Math.round(hd)).padStart(3, '0')}°  ·  ${typeof d.climb === 'number' ? (d.climb >= 0 ? '+' : '') + d.climb.toFixed(1) + ' m/s' : ''}`, cx, H - 30);
  }
  (function frame() { hud(); requestAnimationFrame(frame); })();     // every frame, with the smoothed camera

  // ---------------------------------------------------------------- the small card: the next drone
  function pip(s) {
    const ds = s.drones || [];
    const d = ds.find(x => x.n !== (sel(s) || {}).n && x.live) || ds.find(x => x.n !== (sel(s) || {}).n);
    $('flPip').hidden = !d;
    if (!d) return;
    const [st, cls] = status(d);
    const bars = d.live ? (typeof d.sats === 'number' ? Math.min(4, Math.max(1, Math.round(d.sats / 3))) : 2) : 0;
    const html = `<div class="t">${esc(d.name)}<span class="pill ${cls}">${esc(st)}</span></div><svg class="q" viewBox="0 0 120 80">${QUAD(v.colour(d.n)).replace(/^<svg[^>]*>|<\/svg>$/g, '')}</svg>
      <div class="b"><span>${typeof d.battery === 'number' ? d.battery + '%' : NO}</span><span class="bars">${[1, 2, 3, 4].map(i => `<i style="height:${3 + i * 3}px;opacity:${i <= bars ? 1 : .2}"></i>`).join('')}</span></div>`;
    if ($('flPip').dataset.h !== html) { $('flPip').innerHTML = html; $('flPip').dataset.h = html; $('flPip').dataset.n = d.n; }
  }
  $('flPip').addEventListener('click', () => v.select(+$('flPip').dataset.n, true));

  // ---------------------------------------------------------------- ring markers with curved labels
  const rings = new Map();
  function ringLabel(d) {
    if (!d.in_air) return ['LAUNCH SITE', MINT];
    const [st] = status(d);
    return [{ 'On search': 'SEARCH AREA', 'On route': 'ON ROUTE', 'Returning': 'RETURNING', 'Landing': 'LANDING',
              'Pilot control': 'PILOT CONTROL', 'Awaiting approval': 'AWAITING APPROVAL' }[st] || (st === 'En route' ? 'EN ROUTE' : 'AREA OF PATROL'),
            /search|route|return|landing|pilot|approval/i.test(st) ? ORANGE : MINT];
  }
  function ringsDraw(s) {
    if (!v.map || !v.Html) return;
    const seen = new Set();
    for (const d of s.drones || []) {
      if (!d.live || d.lat == null) continue;
      seen.add(d.n);
      let r = rings.get(d.n);
      if (!r) {
        const el = document.createElement('div'); el.className = 'flRing';
        r = { el, ov: new v.Html(el), key: '' }; r.ov.setMap(v.map); rings.set(d.n, r);
      }
      r.ov.move({ lat: d.lat, lng: d.lon });
      const [label, c] = ringLabel(d), id = 'flr' + d.n;
      const key = label + c;
      if (r.key !== key) {
        r.key = key;
        r.el.innerHTML = `<svg viewBox="-75 -75 150 150"><defs><path id="${id}" d="M -58 0 A 58 58 0 0 1 58 0"/></defs>
          <circle r="66" fill="none" stroke="${c}" stroke-opacity=".35" stroke-width="1" stroke-dasharray="2 4"/>
          <circle r="52" fill="${c}" fill-opacity=".1" stroke="${c}" stroke-width="2.5" style="filter:drop-shadow(0 0 6px ${c})"/>
          <circle r="44" fill="none" stroke="${c}" stroke-opacity=".55" stroke-width="1"/>
          <path d="M -56 -14 A 58 58 0 0 1 56 -14" fill="none" stroke="${c}" stroke-width="12" stroke-opacity=".9" stroke-linecap="round"/>
          <text fill="#14100c" dy="3.2"><textPath href="#${id}" startOffset="50%" text-anchor="middle">${label}</textPath></text>
          <path d="M 52 8 l 7 -2 l -3 7 z" fill="${c}"/><path d="M -52 -8 l -7 2 l 3 -7 z" fill="${c}"/></svg>`;
      }
    }
    for (const [n, r] of rings) if (!seen.has(n)) { r.ov.setMap(null); rings.delete(n); }
  }

  // ---------------------------------------------------------------- settings: cockpit links
  function links(s) {
    const html = (s.drones || []).map(d => `<a style="color:${MINT};text-decoration:none" href="http://localhost:${d.cockpit}/" target="_blank">${esc(d.callsign || d.name)} cockpit ↗</a>`).join('');
    if ($('flLinks').innerHTML !== html) $('flLinks').innerHTML = html;
  }

  v.onMap(() => {
    const T = new v.g.OverlayView();
    const el = document.createElement('div'); el.className = 'flTint';
    T.onAdd = () => T.getPanes()?.mapPane?.appendChild(el);
    T.draw = () => { const pr = T.getProjection(), c = v.map.getCenter(); if (!pr || !c) return; if (!el.parentNode) T.getPanes()?.mapPane?.appendChild(el); const p = pr.fromLatLngToDivPixel(c); el.style.left = p.x + 'px'; el.style.top = p.y + 'px'; };
    T.onRemove = () => el.remove();
    T.setMap(v.map);
    v.map.addListener('center_changed', () => T.draw());
  });

  v.onState(s => {
    if (v.selected == null && s.drones?.length) v.selected = s.drones[0].n;
    for (const f of [top, selected, fleet, health, events, feed, pip, ringsDraw, links]) { try { f(s); } catch (e) { console.error(e); } }
  });
  setMode('map');
})();
