#!/bin/sh
# Termux:  pkg install python nodejs && sh start.sh
cd "$(dirname "$0")" || exit 1
exec python3 server.py --port "${PORT:-8080}"
