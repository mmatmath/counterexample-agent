#!/bin/bash
# What a jury member does on a NEW machine (clean Ubuntu 24.04): install python3 + g++, unpack the repo, one command.
set -e
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq && apt-get install -y -qq python3 g++ > /dev/null
echo "python: $(python3 --version), g++: $(g++ --version | head -1)"
mkdir -p /opt/hackbot && tar -xf /data/hackbot_clean.tar -C /opt/hackbot
cd /opt/hackbot
./start.sh /data/tasks --no-submit
