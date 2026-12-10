#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────
#  Désinstallation de Quai : arrête et supprime le service et le
#  démarrage automatique de l'affichage. Le dossier (et config.toml)
#  reste en place : supprimez-le vous-même si vous le souhaitez.
# ─────────────────────────────────────────────────────────────
set -uo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LINE="$(printf '%q' "$DIR/deploy/kiosk.sh") start"   # même ligne que install.sh

"$DIR/deploy/kiosk.sh" stop || true

sudo systemctl disable --now quai 2>/dev/null || true
sudo rm -f /etc/systemd/system/quai.service
sudo systemctl daemon-reload

for file in "$HOME/.config/labwc/autostart" "$HOME/.config/wayfire.ini" "$HOME/.config/lxsession/LXDE-pi/autostart"; do
  if [ -f "$file" ]; then
    # grep -F : le chemin n'est pas interprété comme une expression régulière.
    grep -vF -- "$LINE" "$file" > "$file.quai-tmp" || true
    cat "$file.quai-tmp" > "$file" && rm -f "$file.quai-tmp"
  fi
done

echo "Quai est désinstallé. Le dossier $DIR n'a pas été supprimé."
