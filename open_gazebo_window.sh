#!/bin/sh
# Opens Gazebo's 3D window on the simulation that is already running.
# Homebrew: the one on the PATH, else where it installs itself on Apple silicon, else on Intel Macs
BREW=$(command -v brew || { [ -x /opt/homebrew/bin/brew ] && echo /opt/homebrew/bin/brew; } || { [ -x /usr/local/bin/brew ] && echo /usr/local/bin/brew; })
[ -n "$BREW" ] || { echo "Homebrew (brew) not found: it provides Gazebo here; see README.md, Setting up on a new Mac."; exit 1; }
eval "$("$BREW" shellenv)"
cd "$(dirname "$0")/PX4-Autopilot/build/px4_sitl_default/rootfs" && . ./gz_env.sh
GZ_IP=127.0.0.1 exec gz sim -g --render-engine-gui-api-backend metal
