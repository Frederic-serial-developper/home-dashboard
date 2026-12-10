#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────
#  Installation de Quai sur le Raspberry Pi.
#  À lancer depuis le compte qui ouvre la session graphique (pas avec sudo) :
#
#     ./deploy/install.sh              installation complète
#     ./deploy/install.sh --no-kiosk   serveur seul, sans affichage automatique
#
#  Le script peut être relancé sans risque : config.toml n'est jamais écrasé
#  et les lignes de démarrage automatique ne sont pas dupliquées.
# ─────────────────────────────────────────────────────────────
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
USER_NAME="$(id -un)"
# Ligne de démarrage de l'affichage ; %q protège un chemin avec espaces (sinon inchangé).
LINE="$(printf '%q' "$DIR/deploy/kiosk.sh") start"
KIOSK=1
[ "${1:-}" = "--no-kiosk" ] && KIOSK=0

step() { printf '\n\033[1m▸ %s\033[0m\n' "$1"; }
ok()   { printf '  ✓ %s\n' "$1"; }
warn() { printf '  ! %s\n' "$1"; }

if [ "$(id -u)" -eq 0 ]; then
  echo "Lancez ce script sans sudo (il demandera le mot de passe quand il le faut)." >&2
  exit 1
fi

# Échappe un texte pour le côté remplacement d'une commande sed s|…|…|.
sed_escape() { printf '%s' "$1" | sed -e 's/[\\|&]/\\&/g'; }

# 1. Python ≥ 3.11 (tomllib) : celui-là même que lancera le service.
step "Vérification de Python"
PYTHON="$(command -v python3 || true)"
if [ -z "$PYTHON" ]; then
  echo "python3 est introuvable (sudo apt install python3)." >&2
  exit 1
fi
PYTHON="$(cd "$(dirname "$PYTHON")" && pwd -P)/$(basename "$PYTHON")"
if ! "$PYTHON" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)'; then
  echo "Python 3.11 ou plus est nécessaire (trouvé : $("$PYTHON" --version 2>&1))." >&2
  exit 1
fi
ok "$("$PYTHON" --version) ($PYTHON)"

# 2. Configuration
step "Configuration"
if [ -f "$DIR/config.toml" ]; then
  ok "config.toml existe déjà : conservé"
else
  cp "$DIR/config.example.toml" "$DIR/config.toml"
  ok "config.toml créé à partir de config.example.toml"
fi
chmod 600 "$DIR/config.toml"   # contient la clé API
if (cd "$DIR" && "$PYTHON" -c 'from quai.config import load_config; load_config("config.toml")'); then
  ok "config.toml est valide"
else
  warn "config.toml contient une erreur (voir ci-dessus) : corrigez-la puis relancez ce script"
fi

# 3. Service systemd
step "Service systemd « quai »"
sed -e "s|@USER@|$(sed_escape "$USER_NAME")|g" -e "s|@DIR@|$(sed_escape "$DIR")|g" \
    -e "s|@PYTHON@|$(sed_escape "$PYTHON")|g" "$DIR/deploy/quai.service" \
  | sudo tee /etc/systemd/system/quai.service >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable quai >/dev/null 2>&1
sudo systemctl restart quai
ok "service installé, activé au démarrage et (re)lancé"

# 4. Affichage en kiosque au démarrage de la session graphique
if [ "$KIOSK" -eq 1 ]; then
  step "Affichage automatique (Chromium en kiosque)"
  if ! command -v chromium >/dev/null 2>&1 && ! command -v chromium-browser >/dev/null 2>&1; then
    sudo apt-get update -qq && sudo apt-get install -y -qq chromium
  fi
  chmod +x "$DIR/deploy/kiosk.sh"

  # labwc (Raspberry Pi OS Bookworm récent et Trixie)
  mkdir -p "$HOME/.config/labwc"
  touch "$HOME/.config/labwc/autostart"
  grep -qF "$LINE" "$HOME/.config/labwc/autostart" || echo "$LINE &" >> "$HOME/.config/labwc/autostart"
  ok "labwc : ~/.config/labwc/autostart"

  # wayfire (premières versions de Bookworm)
  if [ -f "$HOME/.config/wayfire.ini" ] && ! grep -qF "$LINE" "$HOME/.config/wayfire.ini"; then
    grep -q '^\[autostart\]' "$HOME/.config/wayfire.ini" || printf '\n[autostart]\n' >> "$HOME/.config/wayfire.ini"
    sed -i "/^\[autostart\]/a quai = $(sed_escape "$LINE")" "$HOME/.config/wayfire.ini"
    ok "wayfire : ~/.config/wayfire.ini"
  fi

  # Ancien bureau X11 (LXDE)
  if [ -d /etc/xdg/lxsession/LXDE-pi ]; then
    mkdir -p "$HOME/.config/lxsession/LXDE-pi"
    AUTO="$HOME/.config/lxsession/LXDE-pi/autostart"
    [ -f "$AUTO" ] || cp /etc/xdg/lxsession/LXDE-pi/autostart "$AUTO"
    grep -qF "$LINE" "$AUTO" || echo "@$LINE" >> "$AUTO"
    ok "LXDE : ~/.config/lxsession/LXDE-pi/autostart"
  fi

  # 5. Pas de mise en veille de l'écran (le mode nuit s'en charge)
  step "Mise en veille de l'écran"
  if command -v raspi-config >/dev/null 2>&1; then
    sudo raspi-config nonint do_blanking 1 && ok "mise en veille désactivée"
  else
    warn "raspi-config absent : désactivez la mise en veille dans les paramètres de l'écran"
  fi
fi

PORT="$(grep -E '^[[:space:]]*port[[:space:]]*=' "$DIR/config.toml" | head -n1 | grep -oE '[0-9]+' || echo 8080)"
step "Terminé"
echo "  Interface : http://localhost:$PORT/"
echo "  Journaux  : journalctl -u quai -f"
grep -qE '^[[:space:]]*api_key[[:space:]]*=[[:space:]]*""' "$DIR/config.toml" \
  && echo "  À faire   : renseigner la clé PRIM dans config.toml, puis : sudo systemctl restart quai"
[ "$KIOSK" -eq 1 ] && echo "  L'affichage plein écran démarrera à la prochaine ouverture de session (ou : ./deploy/kiosk.sh start)."
exit 0
