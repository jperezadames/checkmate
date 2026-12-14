#!/usr/bin/env bash
# Start CheckMate.
#
#   ./start.sh                  the server: open http://127.0.0.1:8000/ yourself
#   ./start.sh --kiosk          the server, then the game screen full screen (Chromium kiosk mode)
#                               on the Pi's screen, also when run over SSH; on a Mac, the browser
#   ./start.sh --mock           a fake camera: make the moves by clicking the screen's board
#   ./start.sh --mock --kiosk   both
#
# Uses config.local.json when there is one (CHECKMATE_CONFIG overrides it). CHECKMATE_FAKE
# works as usual, e.g. CHECKMATE_FAKE=all ./start.sh on a laptop. Ctrl+C stops everything.

set -u
cd "$(dirname "$0")"

PORT="${PORT:-8000}"
URL="http://127.0.0.1:${PORT}/"
KIOSK_WANTED=0
for arg in "$@"; do
  case "$arg" in
    --kiosk|-kiosk|kiosk) KIOSK_WANTED=1 ;;
    --mock|-mock|mock) export CHECKMATE_FAKE="${CHECKMATE_FAKE:-camera}" ;;
    -h|--help) sed -n '2,11p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown option: $arg (try --help)"; exit 2 ;;
  esac
done

if [ ! -x .venv/bin/uvicorn ]; then
  echo "No .venv here. Set it up first:"
  echo "  python3 -m venv --system-site-packages .venv && .venv/bin/pip install -r requirements.txt"
  exit 1
fi
if [ -z "${CHECKMATE_CONFIG:-}" ] && [ -f config.local.json ]; then
  export CHECKMATE_CONFIG=config.local.json
fi
# server.host from the config: "0.0.0.0" lets other devices on the network (a phone on the
# same hotspot) open the game and /api/live at http://<the Pi's IP>:8000/.
HOST="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["server"].get("host", "127.0.0.1"))' \
        "${CHECKMATE_CONFIG:-config.json}" 2>/dev/null || echo 127.0.0.1)"
[ -f ui/dist/index.html ] || echo "Note: ui/dist is missing, so the game screen won't load (build it: cd ui && npm run build)."

if curl -s -o /dev/null "${URL}api/health"; then
  echo "Something is already running on port ${PORT}. Stop it first (Ctrl+C in its terminal, or: pkill -f uvicorn)."
  exit 1
fi

echo "Starting the server (config: ${CHECKMATE_CONFIG:-config.json}${CHECKMATE_FAKE:+, fake: $CHECKMATE_FAKE}) ..."
.venv/bin/uvicorn checkmate.server:app --host "$HOST" --port "$PORT" &
SERVER=$!
KIOSK=""
stop() {
  trap - INT TERM EXIT
  [ -n "$KIOSK" ] && kill "$KIOSK" 2>/dev/null
  kill "$SERVER" 2>/dev/null
  wait "$SERVER" 2>/dev/null
  echo "Stopped."
}
trap stop INT TERM EXIT

for _ in $(seq 1 60); do
  curl -s -o /dev/null "${URL}api/health" && break
  if ! kill -0 "$SERVER" 2>/dev/null; then
    echo "The server didn't start: see the error above."
    exit 1
  fi
  sleep 0.5
done
echo "Server ready: ${URL}  (camera view: ${URL}api/live)"
if [ "$HOST" = 0.0.0.0 ]; then
  for ip in $(hostname -I 2>/dev/null || ipconfig getifaddr en0 2>/dev/null); do
    case "$ip" in *:*) ;; *) echo "  from another device on this network: http://${ip}:${PORT}/  and  http://${ip}:${PORT}/api/live" ;; esac
  done
fi

if [ "$KIOSK_WANTED" = 1 ]; then
  if [ "$(uname)" = Darwin ]; then
    open "$URL"
  else
    CHROMIUM="$(command -v chromium || command -v chromium-browser || true)"
    if [ -z "$CHROMIUM" ]; then
      echo "Chromium not found: open ${URL} yourself."
    else
      # Over SSH there's no display set: use the Pi's own screen.
      export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
      if [ -z "${WAYLAND_DISPLAY:-}" ] && [ -z "${DISPLAY:-}" ]; then
        export WAYLAND_DISPLAY=wayland-0
      fi
      # The Pi's desktop (labwc) is Wayland; Chromium looks for X11 unless told, and exits.
      OZONE=""
      [ -n "${WAYLAND_DISPLAY:-}" ] && OZONE="--ozone-platform=wayland"
      echo "Opening the game screen in kiosk mode (Alt+F4 closes it; its log: /tmp/checkmate-kiosk.log) ..."
      "$CHROMIUM" $OZONE --kiosk --user-data-dir=/tmp/checkmate-kiosk --noerrdialogs --disable-infobars \
        --password-store=basic "$URL" >/tmp/checkmate-kiosk.log 2>&1 &
      KIOSK=$!
    fi
  fi
fi

echo "Ctrl+C stops everything."
wait "$SERVER"
