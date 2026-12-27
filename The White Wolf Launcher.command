#!/bin/sh
# To double-click: opens the window that makes the native port from the Windows game, and starts it. The same as: port/create.py
cd "$(dirname "$0")" && exec /usr/bin/python3 port/create.py
