#!/bin/sh
# scrabble - Developed by acidvegas in Python (https://github.com/acidvegas)
# setup.sh

set -e
set --
if [ -n "$ARCADE_URL" ]; then
	set -- --network arcade -e ARCADE_URL -e ARCADE_PUBLIC_URL=${ARCADE_PUBLIC_URL:-https://arcade.\{domain\}} -e ARCADE_GAME=scrabble -e ARCADE_KEY
fi
if [ -n "$SCRABBLE_PUBLIC_URL" ]; then
	set -- "$@" -e SCRABBLE_PUBLIC_URL
fi
if [ -n "$SCRABBLE_TRUST_PROXY" ]; then
	set -- "$@" -e SCRABBLE_TRUST_PROXY
fi
docker build -t scrabble .
docker run --rm --user root -v scrabble_data:/data scrabble chown -R app:app /data # data made by older root containers
docker rm -f scrabble 2>/dev/null || true
docker run -d \
	--name scrabble \
	--restart unless-stopped \
	--cap-drop ALL \
	--security-opt no-new-privileges \
	--memory 1536m \
	--cpus 3 \
	--ulimit nofile=8192 \
	--pids-limit 128 \
	--read-only \
	--tmpfs /tmp \
	--tmpfs /home/app:uid=10105,gid=10105 \
	-p 127.0.0.1:1337:1337 \
	-v scrabble_data:/data \
	"$@" \
	scrabble
