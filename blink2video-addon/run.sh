#!/bin/sh
# Point d'entrée de l'add-on Home Assistant (issue #154).
#
# L'image applicative est faite pour « docker run » : elle tourne déjà en
# utilisateur non-root et lit son état dans /data. Home Assistant ajoute trois
# contraintes :
#   - ses options vivent dans /data/options.json, à recopier dans les réglages
#     de l'application (blink_reglages.json) ;
#   - /data et /media sont montés par le Supervisor et appartiennent à root ;
#   - les clips doivent atterrir dans /media, visible depuis le navigateur
#     Média de Home Assistant, et non dans /data.
set -eu

CLIPS="/media/blink2video"

# Options de l'add-on, lues avec python : jq n'est pas dans l'image.
option() {
    python - "$1" <<'PY'
import json
import sys

try:
    with open("/data/options.json", encoding="utf-8") as fichier:
        options = json.load(fichier)
except (OSError, ValueError):
    options = {}
valeur = options.get(sys.argv[1])
print("" if valeur is None else valeur)
PY
}

TZ_VAL="$(option timezone)"
TRUSTED_HOSTS="$(option trusted_hosts)"
# Le Supervisor donne à chaque add-on le fuseau de Home Assistant dans TZ
# (supervisor/docker/app.py, ENV_TIME) : à garder avant de le remplacer.
TZ_HA="${TZ:-}"

export BLINK_HOME=/data
export BLINK_BIND=0.0.0.0
export HOME=/home/blink2video

mkdir -p "$CLIPS"

# Recopie les options dans les réglages de l'application. Les hôtes de
# confiance de l'add-on font foi : ils sont réappliqués à chaque démarrage du
# conteneur. Le fuseau aussi, mais seulement s'il est renseigné ; laissé vide
# (le défaut depuis l'issue #178), il prend celui de Home Assistant au premier
# démarrage, puis la page web le règle librement. Le dossier des clips n'est
# amorcé que s'il est vide, pour ne pas défaire un choix fait depuis la page.
# Le bloc imprime le fuseau retenu, qui devient TZ pour les journaux.
FUSEAU="$(python - "$TZ_VAL" "$TZ_HA" "$TRUSTED_HOSTS" "$CLIPS" /data/blink_reglages.json <<'PY'
import json
import os
import sys
import uuid

fuseau, fuseau_ha, hotes, clips, chemin = sys.argv[1:6]
try:
    with open(chemin, encoding="utf-8") as fichier:
        reglages = json.load(fichier)
except FileNotFoundError:
    reglages = {}
except (OSError, ValueError):
    # Illisible : ne jamais l'écraser, l'application le signalera elle-même.
    print(fuseau.strip() or fuseau_ha.strip())
    sys.exit(0)
if not isinstance(reglages, dict):
    reglages = {}

if fuseau.strip():
    reglages["timezone"] = fuseau.strip()
elif not str(reglages.get("timezone") or "").strip():
    reglages["timezone"] = fuseau_ha.strip() or "Europe/Paris"
if hotes.strip():
    reglages["trusted_host"] = hotes.strip()
if not str(reglages.get("dossier_sorties") or "").strip():
    reglages["dossier_sorties"] = clips

# Écriture atomique, comme l'application : un arrêt en cours d'écriture ne
# doit pas laisser un JSON tronqué à la place des réglages.
temporaire = f"{chemin}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
try:
    with open(temporaire, "w", encoding="utf-8") as fichier:
        json.dump(reglages, fichier, ensure_ascii=False, indent=2)
        fichier.write("\n")
    os.replace(temporaire, chemin)
finally:
    if os.path.exists(temporaire):
        os.unlink(temporaire)
print(reglages["timezone"])
PY
)"
export TZ="${FUSEAU:-Europe/Paris}"

# L'application tourne en blink2video (uid 1000 dans l'image) : lui confier ce
# qu'elle doit écrire, puis redescendre vers elle. setpriv remplace le
# processus (pas de shell intermédiaire), donc SIGTERM atteint bien
# l'application, qui fait sortir le conteneur proprement.
chown -R blink2video:blink2video /data
chown blink2video:blink2video "$CLIPS"

if command -v setpriv >/dev/null 2>&1; then
    exec setpriv --reuid 1000 --regid 1000 --clear-groups \
        python blink2video.py start
fi
# setpriv absent (image de base inattendue) : rester root plutôt que de ne pas
# démarrer du tout.
exec python blink2video.py start
