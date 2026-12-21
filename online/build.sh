#!/bin/sh
set -eu
mkdir -p dist/web
cp server.mjs data.json run.sh dist/
cp -R web/. dist/web/
chmod 755 dist/run.sh
test -f dist/server.mjs
test -f dist/data.json
test -f dist/web/index.html
