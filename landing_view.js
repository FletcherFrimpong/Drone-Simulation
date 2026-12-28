// How big the drone is drawn in the Google 3D view, and where the chase camera sits, so that a landing can be judged.
//
// The X500 is about half a metre across. Drawn life size it is a dot from a filming distance, so far away it is
// enlarged (up to MAX_SCALE times) to cover about MIN_PIXELS on the screen, as Cesium's minimumPixelSize and deck.gl's
// sizeMinPixels do. Near the ground or near the camera it goes back to life size, so that next to cars and kerbs it
// looks as big as it is and the gap under it can be seen. Low down the camera also comes in lower and closer, as flight
// simulators do for a landing: about 7 m back and 12 degrees below level at touchdown, the horizon still in view.
// Pure functions, used by steer_page.js and tested by tests/test_landing_view.py (with node).
(function (root) {
  const DRONE_M = 0.5;         // metres across the X500, rotor tip to rotor tip
  const MIN_PIXELS = 40;       // far away, drawn at least this many pixels across (about the old 8x at a 50 m range)
  const MAX_SCALE = 8;         // and never more than this many times life size
  const smoothstep = (a, b, x) => { const t = Math.min(1, Math.max(0, (x - a) / (b - a))); return t * t * (3 - 2 * t); };
  const lerp = (a, b, t) => a + (b - a) * t;

  // times life size: agl, metres between the legs and the ground; distance, from the camera to the drone in metres;
  // fov, the view's vertical angle in degrees; pixels, the view's height on the screen; landed: on the ground
  function scale(agl, distance, fov, pixels, landed) {
    const perPixel = 2 * distance * Math.tan(fov * Math.PI / 360) / Math.max(1, pixels);    // metres a pixel covers there
    const visible = Math.min(MAX_SCALE, Math.max(1, MIN_PIXELS * perPixel / DRONE_M));
    // life size within 2 m of the ground (enlarged again by 15 m up) and within 8 m of the camera (enlarged from 25 m)
    const weight = landed ? 0 : Math.min(smoothstep(2, 15, agl), smoothstep(8, 25, distance));
    return Math.exp(weight * Math.log(visible));
  }

  // eases the drawn size towards the wanted one by time (about 63% in a quarter of a second), on a log scale so
  // growing and shrinking look alike; never pops however slow a frame was
  function ease(current, wanted, seconds) {
    if (!(current > 0)) return wanted;
    const f = 1 - Math.exp(-Math.max(0, seconds) / 0.25);
    return Math.exp(Math.log(current) + (Math.log(wanted) - Math.log(current)) * f);
  }

  // the chase camera: range (metres from the drone), tilt (Google's degrees from straight down) and turn (degrees off
  // the drone's tail). High up: behind and above, pulling back and levelling out as the drone climbs, as before.
  // Below 40 m above the ground it comes lower and closer, a little to one side, so the gap under the drone shows
  function camera(agl, height) {
    const t = smoothstep(3, 40, agl), h = Math.max(0, height);
    return {
      range: lerp(7 + 0.5 * agl, 30 + 0.8 * h, t),
      tilt: lerp(78, 50 + Math.min(18, 0.45 * h), t),
      turn: 20 * (1 - t),
    };
  }

  // how dark the contact patch under the drone is (0 to 0.8): dark and sharp on the ground, gone by 0.75 m up
  function contact(agl) {
    const k = Math.max(0, 1 - Math.max(0, agl) / 0.75);
    return 0.8 * k * k;
  }

  const api = { scale, ease, camera, contact, smoothstep, DRONE_M, MIN_PIXELS, MAX_SCALE };
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.landingView = api;
})(this);
