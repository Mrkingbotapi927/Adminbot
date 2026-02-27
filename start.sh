#!/bin/bash

# Start Docker Daemon in the background
dockerd --host=unix:///var/run/docker.sock --host=tcp://0.0.0.0:2375 &

# Wait for Docker to start
echo "Waiting for Docker to start..."
while (! docker stats --no-stream > /dev/null 2>&1); do
  # Docker takes a few seconds to initialize
  echo "Connecting to Docker..."
  sleep 1
done
echo "Docker started!"

# Now run the bot
python bot.py
