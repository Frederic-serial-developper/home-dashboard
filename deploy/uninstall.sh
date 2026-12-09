#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────
#  Désinstallation de Quai : arrête et supprime le service et le
#  démarrage automatique de l'affichage. Le dossier (et config.toml)
#  reste en place : supprimez-le vous-même si vous le souhaitez.
# ─────────────────────────────────────────────────────────────
set -uo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LINE="$DIR/deploy/kiosk.sh start"

"$DIR/deploy/kiosk.sh" stop || true

sudo systemctl disable --now quai 2>/dev/null || true
sudo rm -f /etc/systemd/system/quai.service
sudo systemctl daemon-reload

for file in "$HOME/.config/labwc/autostart" "$HOME/.config/wayfire.ini" "$HOME/.config/lxsession/LXDE-pi/autostart"; do
  [ -f "$file" ] && sed -i "\|$LINE|d" "$file"
done

echo "Quai est désinstallé. Le dossier $DIR n'a pas été supprimé."
