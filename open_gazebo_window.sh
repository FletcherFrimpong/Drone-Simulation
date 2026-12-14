#!/bin/sh
# Opens Gazebo's 3D window on the simulation that is already running.
eval "$(/opt/homebrew/bin/brew shellenv)"
cd "$(dirname "$0")/PX4-Autopilot/build/px4_sitl_default/rootfs" && . ./gz_env.sh
GZ_IP=127.0.0.1 exec gz sim -g --render-engine-gui-api-backend metal
