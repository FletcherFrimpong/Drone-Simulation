#!/bin/sh
# Puts the 3D window in front and makes its view follow the drone from close behind.
#   ./look.sh          close (3 m behind)        ./look.sh far     wide view (25 m behind)
# Homebrew: the one on the PATH, else where it installs itself on Apple silicon, else on Intel Macs
BREW=$(command -v brew || { [ -x /opt/homebrew/bin/brew ] && echo /opt/homebrew/bin/brew; } || { [ -x /usr/local/bin/brew ] && echo /usr/local/bin/brew; })
[ -n "$BREW" ] || { echo "Homebrew (brew) not found: it provides Gazebo here; see README.md, Setting up on a new Mac."; exit 1; }
eval "$("$BREW" shellenv)"; export GZ_IP=127.0.0.1
[ "$1" = "far" ] && OFF='x: -22, y: -6, z: 10' || OFF='x: -3, y: -1.2, z: 1.3'
pgrep -f "gz sim -g" >/dev/null || { echo "The 3D window is not open. Run ./open_gazebo_window.sh & first."; exit 1; }
gz service -s /gui/follow --reqtype gz.msgs.StringMsg --reptype gz.msgs.Boolean --timeout 3000 --req 'data: "x500_mono_cam_0"' >/dev/null 2>&1
gz service -s /gui/follow/offset --reqtype gz.msgs.Vector3d --reptype gz.msgs.Boolean --timeout 3000 --req "$OFF" >/dev/null 2>&1
osascript -e "tell application \"System Events\" to set frontmost of (first process whose unix id is $(pgrep -f 'gz sim -g' | head -1)) to true" >/dev/null 2>&1
echo "The view now follows the drone."
