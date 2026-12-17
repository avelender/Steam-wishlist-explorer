#!/bin/sh
# Run Steam Wishlist Explorer
cd "$(dirname "$0")" || exit 1
exec python3 server.py
