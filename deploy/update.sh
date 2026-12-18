#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────
#  Mise à jour de Quai.
#  - Dossier cloné avec git : récupère la dernière version.
#  - Sinon : remplacez d'abord les fichiers à la main (en gardant config.toml).
#  Puis lance les tests, réapplique l'installation (sans risque) et redémarre
#  le service. L'écran se recharge tout seul dans la minute qui suit.
#
#     ./deploy/update.sh           mise à jour (annulée si des tests échouent)
#     ./deploy/update.sh --force   installe même si des tests échouent
#
#  Si des tests échouent après « git pull », le dossier revient à la version
#  d'avant et rien n'est réinstallé : le service continue avec l'ancienne version.
# ─────────────────────────────────────────────────────────────
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$DIR"
FORCE=0
[ "${1:-}" = "--force" ] && FORCE=1

PREVIOUS=""
if [ -d .git ]; then
  PREVIOUS="$(git rev-parse HEAD)"
  echo "▸ Récupération de la dernière version"
  git pull --ff-only
else
  echo "▸ Pas de dépôt git : on suppose que les nouveaux fichiers sont déjà en place."
fi

echo "▸ Vérification"
# QUAI_SKIP_DEPLOY_TESTS : les tests de ce script ne se relancent pas eux-mêmes.
if QUAI_SKIP_DEPLOY_TESTS=1 python3 -m unittest discover -s tests >/dev/null 2>&1; then
  echo "  ✓ tests réussis"
elif [ "$FORCE" -eq 1 ]; then
  echo "  ! des tests échouent : installation forcée (--force)"
else
  echo "  ✗ des tests échouent : détail avec « python3 -m unittest discover -s tests -v »" >&2
  if [ -n "$PREVIOUS" ] && [ "$(git rev-parse HEAD)" != "$PREVIOUS" ]; then
    git reset --hard --quiet "$PREVIOUS"
    echo "  ↩ retour à la version précédente (${PREVIOUS:0:7}) : rien n'a été installé." >&2
  else
    echo "  Rien n'a été installé." >&2
  fi
  echo "  Pour installer malgré tout : ./deploy/update.sh --force" >&2
  exit 1
fi

ARGS=()
grep -qs "deploy/kiosk.sh start" "$HOME/.config/labwc/autostart" || ARGS+=(--no-kiosk)
"$DIR/deploy/install.sh" ${ARGS[@]+"${ARGS[@]}"}

# Plus d'installation en attente (bandeau de l'admin après une mise à jour qui touchait deploy/).
# Une version encore à l'essai le reste : si elle ne démarre pas, quai.boot revient à la précédente.
python3 -m quai.boot deploy-done "$DIR/.cache/update.json" \
  || echo "  ! impossible de mettre à jour .cache/update.json (bandeau de l'admin)" >&2
