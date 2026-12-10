#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────
#  Affichage de Quai en plein écran (Chromium en mode kiosque).
#
#  kiosk.sh start    lance l'affichage (attend que le serveur réponde)
#  kiosk.sh stop     ferme l'affichage
#  kiosk.sh restart  relance l'affichage
#
#  Lancé automatiquement à l'ouverture de la session graphique
#  (voir install.sh). Si Chromium se ferme ou plante, il est relancé.
# ─────────────────────────────────────────────────────────────
set -u

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SELF="$DIR/deploy/kiosk.sh"
PROFILE="$HOME/.config/quai-kiosk"
RUNTIME="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
PIDFILE="$RUNTIME/quai-kiosk.pid"

# Port lu dans config.toml (8080 par défaut).
PORT="$(grep -E '^[[:space:]]*port[[:space:]]*=' "$DIR/config.toml" 2>/dev/null | head -n1 | grep -oE '[0-9]+' || true)"
URL="http://localhost:${PORT:-8080}/"

browser() {
  for name in chromium chromium-browser; do
    command -v "$name" >/dev/null 2>&1 && { echo "$name"; return; }
  done
  echo "Chromium est introuvable (sudo apt install chromium)" >&2
  exit 1
}

# Lancé depuis SSH : on rejoint la session graphique de l'écran.
use_screen_session() {
  export XDG_RUNTIME_DIR="$RUNTIME"
  if [ -z "${WAYLAND_DISPLAY:-}" ] && [ -z "${DISPLAY:-}" ]; then
    local socket
    socket="$(ls "$RUNTIME" 2>/dev/null | grep -E '^wayland-[0-9]+$' | head -n1 || true)"
    if [ -n "$socket" ]; then export WAYLAND_DISPLAY="$socket"; else export DISPLAY=":0"; fi
  fi
}

wait_for_server() {
  for _ in $(seq 1 120); do
    python3 -c "import urllib.request,sys; urllib.request.urlopen(sys.argv[1] + 'api/health', timeout=2)" "$URL" \
      >/dev/null 2>&1 && return 0
    sleep 1
  done
  echo "Le serveur Quai ne répond pas sur $URL (on lance quand même)." >&2
}

run_loop() {
  echo $$ > "$PIDFILE"
  wait_for_server
  local bin
  bin="$(browser)"
  while true; do
    # Évite la bulle « Restaurer les pages ? » après une coupure de courant.
    sed -i 's/"exited_cleanly":false/"exited_cleanly":true/; s/"exit_type":"[^"]*"/"exit_type":"Normal"/' \
      "$PROFILE/Default/Preferences" 2>/dev/null || true
    "$bin" \
      --kiosk "$URL" \
      --user-data-dir="$PROFILE" \
      --noerrdialogs --disable-infobars --no-first-run \
      --disable-session-crashed-bubble --disable-pinch \
      --overscroll-history-navigation=0 \
      --disable-features=Translate,TranslateUI,OverscrollHistoryNavigation,TouchpadOverscrollHistoryNavigation \
      --check-for-update-interval=31536000 \
      --password-store=basic \
      --ozone-platform-hint=auto \
      >/dev/null 2>&1
    sleep 3
  done
}

# Vrai si le fichier PID désigne bien la boucle de relance de ce script. Après un
# redémarrage ou un plantage, le numéro peut avoir été repris par un autre programme :
# il ne faut alors ni croire l'affichage lancé, ni tuer ce programme.
is_running() {
  local pid
  [ -f "$PIDFILE" ] || return 1
  pid="$(cat "$PIDFILE" 2>/dev/null)"
  case "$pid" in ''|*[!0-9]*) return 1 ;; esac
  kill -0 "$pid" 2>/dev/null || return 1
  ps -p "$pid" -o args= 2>/dev/null | grep -qF -- "kiosk.sh _loop"
}

stop() {
  if is_running; then kill "$(cat "$PIDFILE")" 2>/dev/null || true; fi
  rm -f "$PIDFILE"
  # Ne ferme que le Chromium de Quai (profil dédié), pas un autre navigateur ouvert.
  pkill -f -- "--user-data-dir=$PROFILE" 2>/dev/null || true
}

case "${1:-start}" in
  start)
    if is_running; then echo "L'affichage tourne déjà."; exit 0; fi
    use_screen_session
    nohup setsid "$SELF" _loop >/dev/null 2>&1 &
    echo "Affichage lancé sur $URL"
    ;;
  stop)
    stop
    echo "Affichage arrêté."
    ;;
  restart)
    stop
    sleep 1
    "$SELF" start
    ;;
  _loop)
    run_loop
    ;;
  *)
    echo "Usage : $0 {start|stop|restart}" >&2
    exit 2
    ;;
esac
