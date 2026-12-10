#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────
#  Mise à jour de Quai.
#  - Dossier cloné avec git : récupère la dernière version.
#  - Sinon : remplacez d'abord les fichiers à la main (en gardant config.toml).
#  Puis réapplique l'installation (sans risque) et redémarre le service.
#  L'écran se recharge tout seul dans la minute qui suit.
# ─────────────────────────────────────────────────────────────
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$DIR"

if [ -d .git ]; then
  echo "▸ Récupération de la dernière version"
  git pull --ff-only
else
  echo "▸ Pas de dépôt git : on suppose que les nouveaux fichiers sont déjà en place."
fi

echo "▸ Vérification"
python3 -m unittest discover -s tests >/dev/null 2>&1 \
  && echo "  ✓ tests réussis" \
  || echo "  ! des tests échouent : lancez « python3 -m unittest discover -s tests -v » pour le détail"

ARGS=()
grep -qs "deploy/kiosk.sh start" "$HOME/.config/labwc/autostart" || ARGS+=(--no-kiosk)
"$DIR/deploy/install.sh" "${ARGS[@]}"

# Plus d'installation en attente (bandeau de l'admin après une mise à jour qui touchait deploy/).
rm -f "$DIR/.cache/update.json"
