"""Repères d'exécution, identiques que l'on tourne sur les sources ou en bundle.

Trois questions changent de réponse une fois l'outil figé par PyInstaller, et
chacune casse silencieusement si on ne la traite pas.

Où sont les données ? À côté des sources en développement, à côté de
l'exécutable une fois distribué. Surtout pas dans le dossier temporaire
d'extraction, qui disparaît à la fermeture : on y perdrait l'archive.

Où sont les ressources embarquées, ffmpeg en particulier ? Dans le dossier
d'extraction justement, que PyInstaller désigne par sys._MEIPASS.

Comment se relancer soi-même ? En développement on appelle l'interpréteur avec
un script ; en bundle il n'y a plus de script, seulement l'exécutable et ses
verbes. C'est le piège classique du motif « lanceur + bundle » : un programme
qui se relance par sys.executable + chemin de script fonctionne parfaitement en
développement et échoue une fois figé.
"""

from __future__ import annotations  # Python 3.8 (build Windows 7) : les annotations "int | None" ne s'évaluent qu'à l'écriture des chaînes, jamais à l'exécution.

import argparse
import contextlib
import json
import os
import secrets
import shutil
import signal
import subprocess
import sys
import time
import unicodedata
import urllib.request
from pathlib import Path
from typing import NamedTuple

import _amorcage


# Version de l'outil, et seule source de l'étiquette de publication : le
# workflow de release refuse une étiquette qui ne lui correspond pas. Un binaire
# doit pouvoir dire ce qu'il est, ne serait-ce que pour qu'un rapport de bogue
# soit exploitable.
VERSION = "0.31.12"
WINDOWS7_BUILD_MARKER = "windows7-build.txt"


# Source unique des verbes : leur ordre d'apparition dans l'aide, le programme
# qui les traite, et ce qu'ils font. Trois usages en découlent, l'aide affichée,
# la délégation d'un verbe au bon programme, et la relance de l'outil sur un
# autre verbe. Les tenir à trois endroits garantissait qu'ils divergent, ce qui
# s'est produit : « autostart » manquait dans une description, « list » et
# « login » n'apparaissaient nulle part dans la liste des verbes.
#
# Le programme « blink » désigne blink2video.py lui-même, qui traite ces verbes sans
# déléguer : le verbe lui est alors passé en argument.
# Chaque verbe porte ses deux libellés : l'aide en ligne prend le français,
# docs.py prend l'un ou l'autre selon le README qu'il remplit. Le README anglais
# a longtemps affiché la liste des verbes en français, faute de cette colonne.
# Nom du point d'entrée, sans extension. Les verbes qu'il traite lui-même le
# désignent par cette constante : le déduire d'un marqueur écrit à la main a
# survécu au renommage du fichier et cassé toute relance, silencieusement.
ENTREE = "blink2video"


# La configuration recommandée, en un seul endroit : « start » la lance,
# « autostart on » la planifie. Chaque activité a sa cadence, parce qu'elles
# n'ont pas le même coût : l'inventaire cloud est un appel de 0,13 s au compte,
# le manifeste USB réveille le module de synchronisation, l'assemblage ne fait
# rien quand rien n'a changé. Verbeux à lire, jamais à taper.
REGLAGES = "blink_reglages.json"
REGLAGES_DEFAUT = {"usb_minutes": 10, "cloud_minutes": 1, "port": 8765, "timestamp": False,
                   "timezone": "Europe/Paris", "merge_jour": True, "merge_semaine": False,
                   "merge_mois": False, "download_auto": True, "live_protocol": "webrtc",
                   "camera_audio_enabled": False, "camera_audio_track": 0,
                   "font_size": None, "font_color": "white", "box_opacity": 0.55,
                   "trusted_host": "", "webhook_notif_url": "",
                   "live_auto_stop_seconds": 0,
                   # Heure incrustée : "24h" ou "12h" (AM/PM).
                   "clock": "24h",
                   # Vide : dossier par défaut, voir dossier_sorties().
                   "dossier_sorties": "",
                   # En-tête de la page (issue #40) : vide = « blink2video »
                   # sans icône. Sert à distinguer une instance d'une autre.
                   "header_title": "", "header_icon": ""}
# Bornes de l'en-tête, en caractères : un titre qui tient sur la ligne, une
# icône d'un émoji, fût-il composé (famille, drapeau : plusieurs points de code).
ENTETE_MAX = {"header_title": 60, "header_icon": 16}
# Conservation par catégorie, en jours (issue #120) : 0 garde pour toujours,
# le comportement de toujours, donc la valeur par défaut. La purge elle-même
# est dans merge_daily.purger_anciens().
CONSERVATION = ("conservation_clips", "conservation_jour", "conservation_semaine",
                "conservation_mois", "conservation_directs", "conservation_photos")
CONSERVATION_MAX_JOURS = 3650
# Plafond d'une session de direct (serve.LIVE_MAX_SECONDS le reprend). Blink
# la ferme lui-même au bout d'environ six minutes de vidéo : son relais coupe
# la connexion, mesuré le 2026-09-28 sur une Mini et une Outdoor (356 à 375 s
# de flux, 6:01 selon ffmpeg), sans qu'il faille jamais « Continuer ». Sept
# minutes le laissent aller au bout, et restent un filet si ce relais ne
# fermait jamais. Au-delà, la case « Direct continu » de la page ouvre une
# nouvelle session.
DIRECT_MAX_SECONDES = 420
REGLAGES_DEFAUT.update({champ: 0 for champ in CONSERVATION})
# Chaque vidéo assemblée est refaite à partir de ce dont elle est faite tant
# que cette matière existe : une journalière effacée alors que ses clips
# bruts sont encore là revient au passage suivant, une mensuelle effacée
# alors que ses journalières restent aussi. Un niveau ne peut donc pas être
# gardé moins longtemps que sa source, et suppose qu'elle soit purgée.
SOURCE_CONSERVATION = {"conservation_jour": "conservation_clips",
                       "conservation_semaine": "conservation_jour",
                       "conservation_mois": "conservation_jour"}


def ordre_conservation_invalide(reglages: dict):
    """(niveau, source) du premier niveau gardé moins longtemps que sa
    source, ou dont la source est gardée pour toujours ; None si l'ordre
    tient."""
    for champ, source in SOURCE_CONSERVATION.items():
        jours = int(reglages.get(champ) or 0)
        if jours and not 0 < int(reglages.get(source) or 0) <= jours:
            return champ, source
    return None
# Remplace la variable d'environnement BLINK_DIRECT_WEBRTC (experimentale,
# BACKLOG.md 2026-09-03) une fois WebRTC valide en usage reel : un vrai
# reglage, pas juste une variable a poser avant de lancer le serveur. "mse"
# reste possible en repli volontaire (reglage cote page web) ; serve.py
# retombe de toute facon sur MSE si aiortc n'est pas installe, quel que
# soit ce choix. MJPEG deja compare a MSE une fois (audit 28.15) et son
# code mort retire depuis (commit 7339f85) : pas reintroduit comme
# troisieme option sans raison nouvelle.
PROTOCOLES_LIVE_VALIDES = ("webrtc", "mse")
# Formats de l'heure incrustée, repris par merge_daily --clock.
HORLOGES = ("24h", "12h")
# Hebdo et mensuel réencodaient par défaut la même matière que le quotidien
# (chaque assemblage ré-encode ses clips, jamais un simple regroupement de
# fichiers) : sur une installation neuve, ce triplement silencieux de
# l'espace et du temps CPU surprenait plus qu'il n'aidait. Quotidien reste
# seul par défaut ; les deux autres restent un choix explicite dans les
# réglages (signalé sur Reddit, 2026-08-26).
# Nombre d'éléments du bloc fixe en tête de standard() : serve, --port,
# valeur, --timezone, valeur, --trusted-host, valeur. blink_cli.route()
# s'appuie sur cette longueur pour greffer le supplément de « start » juste
# après (voir standard()).
LONGUEUR_BLOC_SERVE = 7


def _entier_borne(valeurs: dict, champ: str, defaut: int, minimum: int,
                  maximum: int | None = None) -> int:
    """Lit un entier borné dans le JSON des réglages, replie sur `defaut`
    dès que la valeur est absente, du mauvais type, ou hors plage.

    Mêmes bornes que la validation déjà faite côté écriture (`/api/reglages`
    dans serve.py) : ce plancher/plafond n'est pas nouveau, seule sa lecture
    l'est - un fichier modifié à la main ou corrompu (revue de code du
    0eab463, bug #10) ne pouvait jusqu'ici passer par aucun de ces deux
    contrôles, contrairement au formulaire web."""
    try:
        nombre = int(valeurs.get(champ, defaut))
    except (TypeError, ValueError):
        return defaut
    if nombre < minimum or (maximum is not None and nombre > maximum):
        return defaut
    return nombre


def _booleen(valeurs: dict, champ: str, defaut: bool) -> bool:
    """Lit un booléen, replie sur `defaut` si ce n'en est pas un.

    `bool(valeur)` seul rend presque tout vrai (seuls 0, "", None, [], {}
    sont faux en Python) : une chaîne "false" - une erreur plausible en
    éditant le JSON à la main, puisque JSON exige `false` sans guillemets -
    y devenait donc `True`, l'inverse de l'intention (revue de code du
    0eab463, bug #10). Seul un vrai booléen JSON (`true`/`false` sans
    guillemets) est désormais accepté ; tout le reste retombe sur le
    défaut plutôt que d'être mal interprété en silence."""
    valeur = valeurs.get(champ, defaut)
    return valeur if isinstance(valeur, bool) else defaut


def _entier_optionnel_borne(valeurs: dict, champ: str, defaut: int | None,
                            minimum: int, maximum: int) -> int | None:
    """Comme `_entier_borne`, mais `None` (absent ou explicite) est une
    valeur valide à part entière : la taille de police auto-adaptée à la
    hauteur de la vidéo (merge_daily.STYLE_PAR_DEFAUT), pas une erreur."""
    brut = valeurs.get(champ, defaut)
    if brut is None:
        return None
    try:
        nombre = int(brut)
    except (TypeError, ValueError):
        return defaut
    if nombre < minimum or nombre > maximum:
        return defaut
    return nombre


def _flottant_borne(valeurs: dict, champ: str, defaut: float,
                    minimum: float, maximum: float) -> float:
    """Comme `_entier_borne`, pour un nombre à virgule (l'opacité du bandeau)."""
    try:
        nombre = float(valeurs.get(champ, defaut))
    except (TypeError, ValueError):
        return defaut
    if nombre < minimum or nombre > maximum:
        return defaut
    return nombre


def texte_entete(valeur) -> str:
    """Titre ou icône de l'en-tête, sans caractère de contrôle ni espace en bord.

    Seuls les contrôles (catégorie Cc : retour à la ligne, tabulation...)
    partent : le liant invisible des émojis composés (U+200D, catégorie Cf)
    doit rester, sans quoi une famille deviendrait quatre visages."""
    if not isinstance(valeur, str):
        return ""
    return "".join(c for c in valeur if unicodedata.category(c) != "Cc").strip()


def lire_reglages() -> dict:
    """Cadences USB/cloud, port, horodatage et fuseau actuels, modifiables
    depuis la page web.

    Fichier absent ou illisible : les valeurs par défaut, identiques à
    celles qui étaient figées en dur ici avant que ce réglage existe."""
    try:
        valeurs = json.loads((app_dir() / REGLAGES).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return dict(REGLAGES_DEFAUT)
    if not isinstance(valeurs, dict):
        # JSON valide (`[]`, `"texte"`, `42`...) mais pas un objet : aussi
        # inexploitable qu'illisible (revue de code du 0eab463, bug #10 -
        # `.get()` sur autre chose qu'un dict levait AttributeError, jamais
        # intercepté).
        return dict(REGLAGES_DEFAUT)
    return {
        "usb_minutes": _entier_borne(valeurs, "usb_minutes",
                                     REGLAGES_DEFAUT["usb_minutes"], 1),
        "cloud_minutes": _entier_borne(valeurs, "cloud_minutes",
                                       REGLAGES_DEFAUT["cloud_minutes"], 1),
        "port": _entier_borne(valeurs, "port", REGLAGES_DEFAUT["port"], 1, 65535),
        "timestamp": _booleen(valeurs, "timestamp", REGLAGES_DEFAUT["timestamp"]),
        "timezone": str(valeurs.get("timezone", REGLAGES_DEFAUT["timezone"])) or
        REGLAGES_DEFAUT["timezone"],
        "merge_jour": _booleen(valeurs, "merge_jour", REGLAGES_DEFAUT["merge_jour"]),
        "merge_semaine": _booleen(valeurs, "merge_semaine", REGLAGES_DEFAUT["merge_semaine"]),
        "merge_mois": _booleen(valeurs, "merge_mois", REGLAGES_DEFAUT["merge_mois"]),
        "download_auto": _booleen(valeurs, "download_auto", REGLAGES_DEFAUT["download_auto"]),
        "live_protocol": valeurs.get("live_protocol") if valeurs.get("live_protocol")
        in PROTOCOLES_LIVE_VALIDES else REGLAGES_DEFAUT["live_protocol"],
        "camera_audio_enabled": _booleen(valeurs, "camera_audio_enabled",
                                         REGLAGES_DEFAUT["camera_audio_enabled"]),
        "camera_audio_track": _entier_borne(valeurs, "camera_audio_track", 0, 0, 1),
        "font_size": _entier_optionnel_borne(valeurs, "font_size",
                                             REGLAGES_DEFAUT["font_size"], 8, 500),
        "font_color": str(valeurs.get("font_color", REGLAGES_DEFAUT["font_color"])) or
        REGLAGES_DEFAUT["font_color"],
        "box_opacity": _flottant_borne(valeurs, "box_opacity",
                                       REGLAGES_DEFAUT["box_opacity"], 0.0, 1.0),
        "trusted_host": str(valeurs.get(
            "trusted_host", REGLAGES_DEFAUT["trusted_host"])).strip(),
        "webhook_notif_url": str(valeurs.get(
            "webhook_notif_url", REGLAGES_DEFAUT["webhook_notif_url"])).strip(),
        # Le plafond dur qui coupe de toute façon chaque direct : au-delà, le
        # réglage serait inopérant. Une copie à 300 en dur ici, restée quand
        # le plafond est passé à 420, relisait 301 à 420 s comme 0.
        "live_auto_stop_seconds": _entier_borne(
            valeurs, "live_auto_stop_seconds",
            REGLAGES_DEFAUT["live_auto_stop_seconds"], 0, DIRECT_MAX_SECONDES),
        "clock": valeurs.get("clock") if valeurs.get("clock") in HORLOGES
        else REGLAGES_DEFAUT["clock"],
        "dossier_sorties": str(valeurs.get("dossier_sorties") or "").strip(),
        # Fichier retouché à la main au-delà de la borne : tronqué, pas perdu.
        **{champ: texte_entete(valeurs.get(champ))[:maximum]
           for champ, maximum in ENTETE_MAX.items()},
        **{champ: _entier_borne(valeurs, champ, 0, 0, CONSERVATION_MAX_JOURS)
           for champ in CONSERVATION},
    }


def _ecrire_texte_atomique(cible: Path, contenu: str) -> None:
    """Remplace un petit fichier UTF-8 après écriture complète à côté de lui.

    Temporaire propre à chaque appel, y compris dans un même processus, et
    remplacement qui retente un refus passager de Windows (antivirus,
    indexeur) : nico579_commons.atomique, la même pour les quatre
    applications. L'appelant conserve la création des dossiers, la
    sérialisation et les verrous de transaction : un replace atomique ne
    protège pas à lui seul une lecture-modification-écriture concurrente. Les
    erreurs remontent.
    """
    from nico579_commons import atomique

    temporaire = atomique.chemin_part(cible)
    try:
        temporaire.write_text(contenu, encoding="utf-8")
        atomique.remplacer(temporaire, cible)
    finally:
        temporaire.unlink(missing_ok=True)


def ecrire_reglages(usb_minutes: int, cloud_minutes: int, port: int, timestamp: bool,
                    timezone: str, merge_jour: bool, merge_semaine: bool,
                    merge_mois: bool, download_auto: bool, live_protocol: str, *,
                    camera_audio_enabled: bool | None = None,
                    camera_audio_track: int | None = None,
                    font_size: int | None = None, font_color: str = "white",
                    box_opacity: float = 0.55, trusted_host: str = "",
                    webhook_notif_url: str = "",
                    live_auto_stop_seconds: int = 0,
                    clock: str = "24h",
                    dossier_sorties: str | None = None,
                    header_title: str = "", header_icon: str = "",
                    dossier: Path | None = None,
                    **conservation) -> None:
    inconnus = set(conservation) - set(CONSERVATION)
    if inconnus:
        raise TypeError(f"ecrire_reglages: {sorted(inconnus)}")
    cible = (app_dir() if dossier is None else dossier) / REGLAGES
    try:
        actuel = json.loads(cible.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        actuel = {}
    if not isinstance(actuel, dict):
        actuel = {}

    if dossier_sorties is None:
        # Absent de l'appel : garder celui déjà enregistré. Le remettre à vide
        # renverrait en silence les clips suivants vers le dossier par défaut.
        dossier_sorties = str(actuel.get("dossier_sorties") or "")

    if camera_audio_enabled is None:
        camera_audio_enabled = _booleen(actuel, "camera_audio_enabled", False)
    if camera_audio_track is None:
        camera_audio_track = _entier_borne(actuel, "camera_audio_track", 0, 0, 1)

    _ecrire_texte_atomique(cible, json.dumps({
        "usb_minutes": int(usb_minutes), "cloud_minutes": int(cloud_minutes),
        "port": int(port), "timestamp": bool(timestamp),
        "timezone": str(timezone), "merge_jour": bool(merge_jour),
        "merge_semaine": bool(merge_semaine), "merge_mois": bool(merge_mois),
        "download_auto": bool(download_auto), "live_protocol": str(live_protocol),
        "camera_audio_enabled": bool(camera_audio_enabled),
        "camera_audio_track": int(camera_audio_track),
        "font_size": int(font_size) if font_size is not None else None,
        "font_color": str(font_color), "box_opacity": float(box_opacity),
        "trusted_host": str(trusted_host).strip(),
        "webhook_notif_url": str(webhook_notif_url).strip(),
        "live_auto_stop_seconds": int(live_auto_stop_seconds),
        "clock": clock if clock in HORLOGES else "24h",
        "dossier_sorties": str(dossier_sorties).strip(),
        "header_title": texte_entete(header_title)[:ENTETE_MAX["header_title"]],
        "header_icon": texte_entete(header_icon)[:ENTETE_MAX["header_icon"]],
        **{champ: int(conservation.get(champ, 0) or 0) for champ in CONSERVATION},
    }))


LANGUE = "blink_langue.txt"

# Langues de l'interface. L'allemand est venu en troisième (issue #176) ;
# une langue de plus s'ajoute ici, dans chaque table LIBELLES, dans I18N de
# serve_app.js et dans les boutons de langue de la page.
LANGUES = ("fr", "en", "de")


def langue_connue(code: str) -> str:
    """Le code s'il désigne une langue de l'interface, sinon « fr »."""
    return code if code in LANGUES else "fr"


def lire_langue() -> str:
    """Langue de la dernière page web chargée, l'un des codes de LANGUES.

    Fichier absent (rien encore chargé) ou illisible : « fr », le même
    défaut que detectLang() côté navigateur quand la langue système n'est
    pas reconnue. Sert au menu du systray (tray.py) pour hériter de la
    langue de la page plutôt que de rester figé en français."""
    try:
        contenu = (app_dir() / LANGUE).read_text(encoding="utf-8").strip()
    except OSError:
        return "fr"
    return langue_connue(contenu)


def ecrire_langue(code: str) -> None:
    """Mémorise la langue affichée par la page web (POST /api/lang), à
    chaque chargement ou changement explicite - pas seulement le choix
    manuel : sans ça, un premier lancement jamais retouché aux boutons
    de langue laisserait le menu du systray dans le défaut, même si la page
    s'affichait déjà en anglais (langue détectée du navigateur)."""
    _ecrire_texte_atomique(app_dir() / LANGUE, langue_connue(code))


def traduire(libelles: dict, cle: str, **valeurs) -> str:
    """Rend libelles[langue][cle] dans la langue de la page (lire_langue()),
    formatée avec valeurs au besoin.

    Même dictionnaire par langue que LIBELLES dans tray.py, réutilisé ici
    pour les messages que les commandes (download, login, merge...)
    impriment sur leur propre sortie standard : ces processus n'ont pas de
    page web à qui déléguer la traduction, seulement le fichier
    `blink_langue.txt` laissé par le dernier chargement de la page (issue
    GitHub #6 : ces messages restaient tout en français).

    Une clé absente de la langue demandée se rend en anglais, comme le fait
    gettext : c'est le cas des messages de mise à jour venus du commun, qui
    ne connaît que le français et l'anglais."""
    textes = libelles.get(lire_langue(), {})
    texte = textes[cle] if cle in textes else libelles["en"][cle]
    return texte.format(**valeurs) if valeurs else texte


# Messages que runtime.py imprime lui-même (bootstrap, boucle --loop).
# Sûr dès le bootstrap, avant toute dépendance installée : lire_langue()
# n'utilise que la stdlib et retombe sur « fr » si rien n'est encore écrit.
_LIBELLES_RUNTIME = {
    "fr": {
        "repetition": "Répétition toutes les {minutes} min. Ctrl+C pour arrêter.",
        "tour_interrompu": "Tour interrompu par une erreur, nouvel essai au prochain : {erreur}",
        "arret": "\nArrêt.",
        "aide_loop": "répéter toutes les N minutes au lieu d'agir une fois (défaut 10)",
        "reprise_reportee": "Reprise de l'état reportée : {erreur}",
        "echec_marqueur_restauration": "Échec du marqueur initial et de la restauration des réglages : {detail}",
        "arret_en_cours": "arrêt en cours",
        "purge_verrou_en_cours": "purge du verrou déjà en cours pour « {owner} »",
        "verrou_reserve": "déjà réservé par « {owner} » (pid {pid}) depuis {age} s",
        "pas_un_verbe": "« {element} » n'est pas un verbe",
        "cadence_entiere": "la cadence doit être un nombre entier de minutes",
        "cadence_positive": "la cadence doit être strictement supérieure à zéro",
        "jours_entier": "le nombre de jours doit être un entier",
        "jours_positifs": "le nombre de jours doit être positif ou nul",
        "port_entier": "le port doit être un nombre entier",
        "port_plage": "le port doit être compris entre 1 et 65535",
        "journal_repetition": "répétition toutes les {minutes} min",
        "journal_tour_interrompu": "tour interrompu par une erreur, nouvel essai au prochain : {erreur}",
        "journal_arret_repetition": "arrêt de la répétition",
        "verrou_inaccessible": "verrou en cours de suppression ou inaccessible : {fichier}",
        "publication_en_cours": "publication de progression en cours",
        "verbe_inconnu": "verbe inconnu : {verbe}",
        "dossier_sorties_absent": "Dossier des vidéos introuvable : {dossier}. Rien n'y sera écrit tant qu'il n'est pas revenu. Son disque est-il monté ?",
    },
    "en": {
        "repetition": "Repeating every {minutes} min. Ctrl+C to stop.",
        "tour_interrompu": "Run interrupted by an error, retrying next time: {erreur}",
        "arret": "\nStopped.",
        "aide_loop": "repeat every N minutes instead of running once (default 10)",
        "reprise_reportee": "State recovery postponed: {erreur}",
        "echec_marqueur_restauration": "Initial marker failed and settings could not be restored: {detail}",
        "arret_en_cours": "shutting down",
        "purge_verrou_en_cours": "lock cleanup already in progress for “{owner}”",
        "verrou_reserve": "already reserved by “{owner}” (pid {pid}) for {age} s",
        "pas_un_verbe": "“{element}” is not a verb",
        "cadence_entiere": "the interval must be a whole number of minutes",
        "cadence_positive": "the interval must be greater than zero",
        "jours_entier": "the number of days must be a whole number",
        "jours_positifs": "the number of days must be zero or more",
        "port_entier": "the port must be a whole number",
        "port_plage": "the port must be between 1 and 65535",
        "journal_repetition": "repeating every {minutes} min",
        "journal_tour_interrompu": "run interrupted by an error, retrying next time: {erreur}",
        "journal_arret_repetition": "repetition stopped",
        "verrou_inaccessible": "lock being removed or not accessible: {fichier}",
        "publication_en_cours": "progress publication in progress",
        "verbe_inconnu": "unknown verb: {verbe}",
        "dossier_sorties_absent": "Videos folder not found: {dossier}. Nothing will be written there until it is back. Is its disk mounted?",
    },
    "de": {
        "repetition": "Wiederholung alle {minutes} Min. Strg+C zum Beenden.",
        "tour_interrompu": "Durchlauf durch einen Fehler unterbrochen, neuer Versuch beim nächsten: {erreur}",
        "arret": "\nBeendet.",
        "aide_loop": "alle N Minuten wiederholen statt einmal auszuführen (Standard 10)",
        "reprise_reportee": "Wiederherstellung des Zustands verschoben: {erreur}",
        "echec_marqueur_restauration": "Anfangsmarkierung fehlgeschlagen und Einstellungen nicht wiederherstellbar: {detail}",
        "arret_en_cours": "wird beendet",
        "purge_verrou_en_cours": "Bereinigung der Sperre für „{owner}“ läuft bereits",
        "verrou_reserve": "bereits von „{owner}“ (PID {pid}) seit {age} s reserviert",
        "pas_un_verbe": "„{element}“ ist kein Befehl",
        "cadence_entiere": "das Intervall muss eine ganze Zahl von Minuten sein",
        "cadence_positive": "das Intervall muss größer als null sein",
        "jours_entier": "die Anzahl der Tage muss eine ganze Zahl sein",
        "jours_positifs": "die Anzahl der Tage muss null oder größer sein",
        "port_entier": "der Port muss eine ganze Zahl sein",
        "port_plage": "der Port muss zwischen 1 und 65535 liegen",
        "journal_repetition": "Wiederholung alle {minutes} Min.",
        "journal_tour_interrompu": "Durchlauf durch einen Fehler unterbrochen, neuer Versuch beim nächsten: {erreur}",
        "journal_arret_repetition": "Wiederholung beendet",
        "verrou_inaccessible": "Sperre wird gerade entfernt oder ist nicht zugänglich: {fichier}",
        "publication_en_cours": "Fortschrittsmeldung läuft",
        "verbe_inconnu": "unbekannter Befehl: {verbe}",
        "dossier_sorties_absent": "Videoordner nicht gefunden: {dossier}. Dort wird nichts geschrieben, bis er wieder da ist. Ist sein Laufwerk eingebunden?",
    },
}


def _msg(cle: str, **valeurs) -> str:
    return traduire(_LIBELLES_RUNTIME, cle, **valeurs)


JETON_WEBHOOK = "blink_webhook_token.txt"


def lire_jeton_webhook() -> str:
    """Secret du webhook de snapshot (issue GitHub #9), généré une seule fois.

    Contrairement au jeton de session (uuid4, un par processus, jamais
    montré), celui-ci doit survivre aux redémarrages et être copiable dans
    un système tiers (smarthome) : il vit dans un fichier, pas en mémoire.
    secrets.token_urlsafe plutôt qu'uuid4 : c'est l'API dédiée à un secret
    qui doit résister à une devinette, pas seulement désigner un processus."""
    chemin = app_dir() / JETON_WEBHOOK
    try:
        jeton = chemin.read_text(encoding="utf-8").strip()
    except OSError:
        jeton = ""
    if jeton:
        return jeton
    return regenerer_jeton_webhook()


def regenerer_jeton_webhook() -> str:
    """Invalide l'ancien secret (tout système déjà configuré avec devra être
    mis à jour) : sert autant à créer le premier jeton qu'à révoquer une
    URL éventée."""
    jeton = secrets.token_urlsafe(32)
    _ecrire_texte_atomique(app_dir() / JETON_WEBHOOK, jeton)
    return jeton


SUPPRESSION_AUTO = "blink_suppression_auto.json"


def lire_suppression_auto() -> set:
    """Caméras dont les clips USB sont supprimés du Sync Module une fois
    téléchargés avec succès (issue GitHub #1 : libérer la mémoire tampon).

    Par caméra, pas globalement : une caméra encore incertaine (peu de recul
    sur la fiabilité du téléchargement) doit pouvoir rester en conservation
    pendant qu'une autre, déjà éprouvée, libère sa mémoire. Fichier absent ou
    illisible : ensemble vide, personne n'est supprimé par défaut."""
    import json

    try:
        contenu = (app_dir() / SUPPRESSION_AUTO).read_text(encoding="utf-8")
    except OSError:
        return set()
    try:
        cameras = json.loads(contenu)
    except json.JSONDecodeError:
        return set()
    if not isinstance(cameras, list):
        return set()
    return {str(c) for c in cameras if isinstance(c, str)}


def ecrire_suppression_auto(cameras: set) -> None:
    """Enregistre l'ensemble des caméras en suppression automatique (USB)."""
    _ecrire_texte_atomique(app_dir() / SUPPRESSION_AUTO,
                           json.dumps(sorted(cameras), ensure_ascii=False))


def options_fusion(reglages: dict) -> list:
    """Options communes aux fusions automatiques et demandées par la page.

    L'appelant décide de lancer la fusion selon merge_jour. Une fois lancée,
    elle conserve partout le même fuseau et les mêmes sorties activées.
    """
    options = ["--timezone", reglages["timezone"]]
    if not reglages["timestamp"]:
        options.append("--no-timestamp")
    else:
        # Seulement quand ça s'écarte du défaut de merge_daily lui-même :
        # une installation qui n'a jamais touché ces réglages doit lancer
        # exactement la même ligne de commande qu'avant leur existence.
        if reglages["font_size"] is not None:
            options += ["--font-size", str(reglages["font_size"])]
        if reglages["font_color"] != "white":
            options += ["--font-color", reglages["font_color"]]
        if reglages["box_opacity"] != 0.55:
            options += ["--box-opacity", str(reglages["box_opacity"])]
        if reglages["clock"] != "24h":
            options += ["--clock", reglages["clock"]]
    if not reglages["merge_semaine"]:
        options.append("--no-weekly")
    if not reglages["merge_mois"]:
        options.append("--no-monthly")
    # Seulement les durées choisies : sans conservation, la ligne de
    # commande reste exactement celle d'avant ce réglage.
    for champ, option in OPTIONS_CONSERVATION.items():
        if reglages.get(champ):
            options += [option, str(reglages[champ])]
    return options


OPTIONS_CONSERVATION = {
    "conservation_clips": "--keep-clips-days",
    "conservation_jour": "--keep-daily-days",
    "conservation_semaine": "--keep-weekly-days",
    "conservation_mois": "--keep-monthly-days",
    "conservation_directs": "--keep-live-days",
    "conservation_photos": "--keep-snapshots-days",
}


def standard() -> tuple:
    """Composition recommandée : mêmes verbes que l'ancienne constante
    STANDARD, mais les cadences USB/cloud, le port, l'horodatage et le
    fuseau viennent de `lire_reglages()` plutôt que d'être figés ici, pour
    que le réglage depuis la page web prenne effet au prochain démarrage.

    Les LONGUEUR_BLOC_SERVE premiers éléments (serve, --port, valeur,
    --timezone, valeur, --trusted-host, valeur) sont un bloc fixe :
    blink_cli.route() les traite comme la partie « verbe » sur laquelle un
    supplément tapé à la main (« start --port 8899 ») se greffe, afin qu'un
    --port, --timezone ou --trusted-host explicite l'emporte toujours sur la
    valeur enregistrée (argparse retient la dernière occurrence d'une
    option)."""
    c = lire_reglages()
    merge = []
    if c["merge_jour"]:
        merge = ["merge", "--loop", "5", *options_fusion(c)]
    elif any(c[champ] for champ in CONSERVATION):
        # Assemblage désactivé mais une durée de conservation choisie : la
        # même boucle, réduite à la purge (issue #120).
        merge = ["merge", "--loop", "5", "--purge-only", *options_fusion(c)]
    download = []
    if c["download_auto"]:
        # Un seul worker inventorie d'abord les deux sources : la barre connaît
        # ainsi le nombre global de clips à rapatrier, notamment juste après un
        # changement de dossier. Il conserve ensuite les deux cadences sans
        # réveiller l'USB aussi souvent que le cloud.
        download = ["download", "--from", "all",
                    "--usb-loop", str(c["usb_minutes"]),
                    "--cloud-loop", str(c["cloud_minutes"])]
    return ("serve", "--port", str(c["port"]), "--timezone", c["timezone"],
            "--trusted-host", c["trusted_host"],
            "watch", "--loop", "10",
            *download, *merge)


class Verbe(NamedTuple):
    """Un verbe : le programme qui l'exécute, et son libellé dans chaque langue.

    Un tuple nommé plutôt qu'un tuple simple parce que la table est lue depuis
    cinq endroits, dont un fichier .spec : le jour où une troisième colonne est
    apparue, tous ceux qui déballaient « module, texte » ont cassé d'un coup.
    Nommer les champs supprime la classe entière de ces pannes."""

    module: str
    fr: str
    en: str
    de: str


VERBES = {
    "login": Verbe(ENTREE,
              "se connecter au compte Blink, vérification en deux étapes gérée",
              "sign in to the Blink account, two-step verification handled",
              "beim Blink-Konto anmelden, mit Zwei-Faktor-Bestätigung"),
    "list": Verbe(ENTREE,
             "ce que contient le module de synchronisation en ce moment",
             "what the Sync Module currently holds",
             "was das Sync-Modul gerade enthält"),
    "download": Verbe(ENTREE,
                 "récupérer les nouveaux clips du stockage local et du cloud",
                 "fetch new clips from local storage and the cloud",
                 "neue Clips aus dem lokalen Speicher und der Cloud abholen"),
    "merge": Verbe("merge_daily",
              "normaliser, horodater et assembler jour, semaine et mois",
              "normalize, stamp and assemble day, week and month",
              "Tag, Woche und Monat normalisieren, mit Zeitstempel versehen und zusammenfügen"),
    "watch": Verbe("watch",
              "contrôler l'état de l'installation et alerter s'il se dégrade",
              "check the installation and alert when it degrades",
              "die Installation prüfen und warnen, wenn sie sich verschlechtert"),
    "serve": Verbe("serve",
              "servir l'interface web, pour regarder, écarter, voir en direct",
              "serve the web interface, to watch, discard, see live",
              "die Weboberfläche bereitstellen: ansehen, aussortieren, live schauen"),
    "start": Verbe(ENTREE,
             "tout lancer avec les réglages recommandés",
             "start everything with the recommended settings",
             "alles mit den empfohlenen Einstellungen starten"),
    "open": Verbe(ENTREE,
            "ouvrir l'interface web dans le navigateur",
            "open the web interface in the browser",
            "die Weboberfläche im Browser öffnen"),
    "stop": Verbe(ENTREE,
            "arrêter l'instance qui tourne en fond",
            "stop the instance running in the background",
            "die im Hintergrund laufende Instanz beenden"),
    "restart": Verbe(ENTREE,
               "arrêter puis relancer avec les réglages actuels",
               "stop then relaunch with the current settings",
               "beenden und mit den aktuellen Einstellungen neu starten"),
    "update": Verbe("maj",
              "installer la dernière version publiée",
              "install the latest published release",
              "die neueste veröffentlichte Version installieren"),
    "autostart": Verbe("autostart",
                  "inscrire à l'ouverture de session la commande qui suit",
                  "register the command that follows with your session",
                  "den folgenden Befehl beim Anmelden ausführen lassen"),
    "smoketest": Verbe("smoketest",
                  "vérifier que l'installation fonctionne sur cette machine",
                  "check that the installation works on this machine",
                  "prüfen, ob die Installation auf diesem Rechner funktioniert"),
}

# Verbes confiés à un autre programme, déduits de la table ci-dessus.
DELEGUES = {nom: verbe.module for nom, verbe in VERBES.items()
            if verbe.module != ENTREE}


def extraire_mode_bootstrap(argv: list) -> list:
    """Retire --bootstrap=... de `argv` s'il y est, et reporte sa valeur dans
    la variable d'environnement BLINK_BOOTSTRAP. Renvoie `argv` sans lui.

    --bootstrap n'est déclaré par aucun parseur de verbe, seulement compris
    par bootstrap() : laissé dans argv, il fait échouer argparse sur
    "unrecognized arguments" avant même que bootstrap() ait pu le lire. À
    appeler donc AVANT tout parse_args(), pas seulement au sein de
    bootstrap() elle-même - route() (blink_cli.py) s'en sert tout en haut
    pour couvrir aussi les verbes comme download, dont les arguments
    n'étaient nettoyés par personne avant d'atteindre argparse (revue du
    27/08, bug 4)."""
    nettoye = []
    for argument in argv:
        if argument.startswith("--bootstrap="):
            os.environ["BLINK_BOOTSTRAP"] = argument.split("=", 1)[1]
        else:
            nettoye.append(argument)
    return nettoye


def bootstrap() -> None:
    """Prépare un environnement Python isolé, puis s'y relance.

    À appeler tout en haut d'un point d'entrée, AVANT les imports de aiohttp ou
    de blinkpy : c'est le problème de l'œuf et de la poule, on ne peut pas
    vérifier des dépendances après avoir échoué à les importer.

    Le moteur est _amorcage.py, copie octet pour octet de
    nico579_commons.amorcage, commun aux quatre applications (il tourne avant
    l'installation de la bibliothèque commune, qu'il ne peut donc pas importer :
    test_amorcage_commun.py compare les deux). Les dépendances sont celles de
    requirements.in, installées depuis le verrou requirements.txt ; il n'y a
    plus de seconde liste ici. Sous Python 3.8 (édition Windows 7), le verrou,
    compilé pour 3.11, ne s'applique pas : on installe requirements.in.

    Quatre modes, choisis par --bootstrap= ou par la variable BLINK_BOOTSTRAP :
      auto (défaut) : venv dans ~/.blink2video/venv, créé au besoin, puis relance ;
                      si les dépendances sont déjà là et qu'aucun venv n'existe
                      (une image Docker), l'environnement courant suffit
      force         : comme auto, même si un autre environnement est actif
      pip           : installation dans l'environnement courant
      none          : aucune installation, on vérifie et on explique

    Sans effet dans un bundle, qui embarque déjà tout."""
    if frozen():
        return
    sys.argv[1:] = extraire_mode_bootstrap(sys.argv[1:])
    amorcage().lancer()


def amorcage() -> "_amorcage.Amorcage":
    return _amorcage.Amorcage(
        "blink2video", Path(__file__).resolve().parent, variable="BLINK_BOOTSTRAP",
        verrou=None if sys.version_info < (3, 9) else "requirements.txt",
        reutiliser_environnement=True, langue=lire_langue)


def frozen() -> bool:
    """Vrai lorsque le programme tourne depuis un bundle PyInstaller."""
    return bool(getattr(sys, "frozen", False))


POINTEUR_STOCKAGE = "blink_home.txt"
MARQUEUR_CONFIGURATION_INITIALE = ".blink_configuration_initiale_effectuee"
MARQUEUR_CONFIGURATION_EN_ATTENTE = ".blink_configuration_initiale_en_attente"
# Compte rendu de la reprise de l'état d'une version ≤ 0.13 (voir
# _migrer_etat_historique) : sa présence dit aussi qu'elle est faite.
MARQUEUR_MIGRATION = ".blink_etat_migre.json"
# L'état que cette reprise copie. Noms littéraux pour ceux que définissent
# d'autres modules, que runtime ne peut pas importer :
# test_runtime_dossier_stockage.py vérifie qu'ils concordent.
ETAT_HISTORIQUE = (REGLAGES, "blink_auth.json", LANGUE, JETON_WEBHOOK,
                   SUPPRESSION_AUTO, ".blink_passages.json",
                   ".blink_watch_state.json", ".blink_raccourci_cree",
                   ".blink_maj.json")
# Ce que le programme produit, rangé sous dossier_sorties().
DOSSIERS_SORTIES = ("Blink_Clips", "Blink_Daily", "Blink_Weekly", "Blink_Monthly",
                    "Blink_Normalized", "Blink_Excluded", "Blink_Direct",
                    "Blink_Snapshots")


def _dossier_ancre() -> Path:
    """Dossier du programme : à côté de l'exécutable (figé) ou des sources.

    Jusqu'à 0.13, c'était aussi celui des données, sauf si
    `POINTEUR_STOCKAGE`, posé ici, les redirigeait ailleurs. Il ne sert plus
    qu'à retrouver ces données-là (migration, mise à jour depuis une de ces
    versions) et à ce qui accompagne le programme lui-même."""
    if frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def app_dir_depuis(ancre: Path) -> Path:
    """Dossier des données d'une version ≤ 0.13 installée dans `ancre` : la
    cible de son `blink_home.txt`, sinon l'ancre elle-même.

    Sert à la reprise de leur état, et à maj.py, qui doit encore comprendre
    les racines que lui transmettent les lanceurs de ces versions. Là, la
    version fraîchement extraite tourne depuis un dossier
    temporaire, dont l'ancre naturelle ne connaît pas `blink_home.txt` de
    l'installation réelle. Elle a besoin d'annoncer le bon dossier à la
    version relancée sans pour autant l'enfermer dans l'ancre elle-même si
    l'utilisateur a redirigé son stockage : suivre le pointeur depuis l'ancre
    fournie donne l'un ou l'autre correctement, contrairement à imposer
    l'ancre elle-même sans le lire (BLINK_HOME l'écraserait alors, y compris
    pour un stockage explicitement redirigé ailleurs - c'est ce qui, en
    pratique, ramenait le dossier de données à celui de l'exécutable après
    chaque mise à jour, signalé sur Reddit, 2026-08-26)."""
    pointeur = ancre / POINTEUR_STOCKAGE
    try:
        cible = pointeur.read_text(encoding="utf-8").strip()
    except OSError:
        cible = ""
    if cible:
        return Path(cible).expanduser().resolve()
    return ancre


def _dossier_etat_standard() -> Path:
    """Dossier d'état standard de l'OS, celui que donne platformdirs.

    runtime.py doit rester importable avant que bootstrap() ait installé les
    dépendances (sources lancées avec un Python qui ne les a pas encore). À
    défaut de platformdirs, les mêmes règles que lui pour les trois systèmes
    pris en charge : test_runtime_dossier_stockage.py compare les deux
    résultats, et la CI le fait tourner sous chacun d'eux."""
    try:
        from platformdirs import user_data_dir
    except ImportError:
        if os.name == "nt":
            base = (os.environ.get("LOCALAPPDATA")
                    or str(Path.home() / "AppData" / "Local"))
        elif sys.platform == "darwin":
            base = str(Path.home() / "Library" / "Application Support")
        else:
            base = (os.environ.get("XDG_DATA_HOME", "").strip()
                    or str(Path.home() / ".local" / "share"))
        return (Path(base) / ENTREE).resolve()
    return Path(user_data_dir(ENTREE, appauthor=False)).resolve()


# Dossiers d'état déjà créés par ce processus.
_ETATS_CREES: set = set()


def app_dir() -> Path:
    """Dossier d'état : réglages, session Blink, préférences, journaux et
    fichiers qui pilotent les processus. Jamais ce que le programme produit,
    rangé dans dossier_sorties().

    La variable BLINK_HOME l'impose (tests, Docker, installation portable).
    Sinon, le dossier standard de l'OS (LOCALAPPDATA sous Windows), même
    convention que lidar2map et watch2notif. Il ne dépend plus de
    l'emplacement du programme : sources et exécutable, ou deux copies de
    l'exécutable, partagent le même état, et une mise à jour ne le touche
    jamais. preparer_etat(), au démarrage, y reprend celui d'une version
    ≤ 0.13."""
    force = os.environ.get("BLINK_HOME")
    if force:
        return Path(force).expanduser().resolve()
    etat = _dossier_etat_standard()
    if etat not in _ETATS_CREES:
        try:
            etat.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass  # La première écriture dira pourquoi.
        else:
            _ETATS_CREES.add(etat)
    return etat


def preparer_etat() -> None:
    """Reprend, une fois, l'état d'une version ≤ 0.13 (voir
    _migrer_etat_historique). Sans effet avec BLINK_HOME.

    Appelée au démarrage (blink2video.py), avant tout module qui tire des
    constantes de app_dir() ou de dossier_sorties() à son import. Explicite,
    comme migrer_donnees_existantes() de watch2notif, plutôt que cachée
    dans app_dir() : un simple calcul de chemin, dans un test, ne doit
    jamais copier un état ni déplacer les fiches d'une instance en cours.
    Jamais bloquante : en cas d'échec, l'ancien état reste en place et la
    reprise sera retentée au lancement suivant."""
    if os.environ.get("BLINK_HOME"):
        return
    etat = app_dir()
    try:
        if (etat / MARQUEUR_MIGRATION).is_file():
            return
        # start et ses verbes démarrent ensemble : un seul processus copie,
        # les autres attendent son verrou puis trouvent le marqueur.
        with verrou("migration-etat", "migration", attente=60, racine=etat):
            if not (etat / MARQUEUR_MIGRATION).is_file():
                _migrer_etat_historique(etat)
    except (OSError, BusyError) as erreur:
        ajouter_ligne("migration.log", _msg("reprise_reportee", erreur=erreur))


def _copier_si_absent(source: Path, cible: Path) -> bool:
    """Copie atomique d'un fichier, sans jamais écraser la cible."""
    import uuid

    if cible.exists() or not source.is_file():
        return False
    cible.parent.mkdir(parents=True, exist_ok=True)
    temporaire = cible.with_name(f".{cible.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        shutil.copy2(source, temporaire)
        temporaire.replace(cible)
    finally:
        temporaire.unlink(missing_ok=True)
    return True


def _migrer_etat_historique(etat: Path) -> None:
    """Reprend dans `etat` l'état d'une version ≤ 0.13, une seule fois.

    Ces versions rangeaient tout au même endroit : à côté du programme, ou
    dans la cible de son blink_home.txt. Réglages, session Blink,
    préférences et marqueurs sont copiés sans écraser ce que `etat` contient
    déjà, jamais déplacés : revenir à 0.13 reste possible. Les fiches des
    processus en cours sont en revanche déplacées, pour que stop les trouve
    à un seul endroit, y compris celles d'une instance lancée avant la mise
    à jour. Les clips ne bougent pas : si l'ancien dossier en contient, le
    réglage dossier_sorties y pointe, rien ne change sur le disque.

    Le marqueur n'est posé que si quelque chose a été repris. Sans rien à
    reprendre, l'examen recommence au lancement suivant, pour quelques
    accès disque : le finaliseur d'une mise à jour, lancé depuis un dossier
    temporaire sans données, ne clôt pas la reprise avant que la version
    installée ait pu la faire, et rien de ce qu'un essai aurait écrit dans
    `etat` ne peut l'empêcher non plus."""
    import datetime as dt

    ancre = _dossier_ancre()
    ancien = app_dir_depuis(ancre)
    repris = []
    if ancien != etat:
        for nom in ETAT_HISTORIQUE:
            if _copier_si_absent(ancien / nom, etat / nom):
                repris.append(nom)
    # Fiches et marqueurs vivaient à côté du programme (l'ancienne racine de
    # contrôle), même quand les données étaient redirigées.
    if ancre != etat:
        for nom in (MARQUEUR_CONFIGURATION_INITIALE, MARQUEUR_CONFIGURATION_EN_ATTENTE):
            if _copier_si_absent(ancre / nom, etat / nom):
                repris.append(nom)
        fiches = ancre / INSTANCES
        for fiche in sorted(fiches.glob("*.json")) if fiches.is_dir() else []:
            cible = etat / INSTANCES / fiche.name
            if not cible.exists():
                cible.parent.mkdir(parents=True, exist_ok=True)
                # move : copie puis suppression si l'état est sur un autre volume.
                shutil.move(str(fiche), str(cible))
                repris.append(f"{INSTANCES.name}/{fiche.name}")

    sorties = ""
    if ancien != etat and any((ancien / nom).is_dir() for nom in DOSSIERS_SORTIES):
        chemin = etat / REGLAGES
        try:
            reglages = json.loads(chemin.read_text(encoding="utf-8"))
        except FileNotFoundError:
            reglages = {}
        except (OSError, ValueError):
            reglages = None  # Illisible : surtout ne pas l'écraser.
        if isinstance(reglages, dict) and not str(reglages.get("dossier_sorties") or "").strip():
            reglages["dossier_sorties"] = sorties = str(ancien)
            _ecrire_texte_atomique(chemin, json.dumps(reglages))

    if not (repris or sorties):
        return
    _ecrire_texte_atomique(etat / MARQUEUR_MIGRATION, json.dumps({
        "version": VERSION,
        "date": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "depuis": str(ancien),
        "repris": repris,
        "dossier_sorties": sorties,
    }, ensure_ascii=False, indent=2))


def _sorties_par_defaut() -> Path:
    """BLINK_HOME s'il est fourni, comme avant 0.14 ; sinon un dossier
    visible, Documents/blink2video."""
    force = os.environ.get("BLINK_HOME")
    if force:
        return Path(force).expanduser().resolve()
    try:
        from platformdirs import user_documents_dir
    except ImportError:
        # Même repli que _dossier_etat_standard(), avant bootstrap().
        documents = Path.home() / "Documents"
    else:
        documents = Path(user_documents_dir())
    return (documents / ENTREE).resolve()


def dossier_sorties() -> Path:
    """Dossier de ce que le programme produit : clips, vidéos assemblées,
    directs, captures (voir DOSSIERS_SORTIES), avec leurs registres et
    vignettes.

    Réglable depuis la page (réglage dossier_sorties) ; à défaut, BLINK_HOME
    s'il est fourni, sinon Documents/blink2video. Les modules en tirent des
    constantes à leur import : un changement s'applique au redémarrage que
    la page déclenche après l'enregistrement."""
    choisi = lire_reglages()["dossier_sorties"]
    if choisi:
        return Path(choisi).expanduser().resolve()
    return _sorties_par_defaut()


class DossierSortiesAbsent(OSError):
    """Le dossier choisi dans les réglages n'est pas là. C'est un OSError : les
    écritures qui survivent déjà à un disque plein survivent aussi à celui-ci."""


def dossier_sorties_manquant() -> Path | None:
    """Dossier choisi dans les réglages s'il a disparu, None sinon.

    Issue #134 : un dossier choisi sur un disque à part, encore démonté au
    démarrage, ne doit pas renaître sur le disque système. Les clips y seraient
    masqués au montage, et absents de la sauvegarde. Seul un dossier choisi est
    concerné : celui par défaut et BLINK_HOME (un volume Docker neuf, par
    exemple) se créent à la demande. Un point de montage vide existe, lui, et
    passe : d'où le conseil du README de choisir un sous-dossier du disque."""
    choisi = lire_reglages().get("dossier_sorties")
    if not choisi:
        return None
    dossier = Path(choisi).expanduser().resolve()
    # os.path, pas Path.is_dir() : un refus d'accès y vaut absence, sans lever.
    return None if os.path.isdir(dossier) else dossier


def exiger_dossier_sorties(chemin: Path) -> None:
    """Lève DossierSortiesAbsent si `chemin` est sous un dossier choisi absent.

    Un chemin ailleurs (--output explicite) reste libre."""
    manquant = dossier_sorties_manquant()
    if manquant is None:
        return
    cible = Path(chemin).resolve()
    if cible == manquant or manquant in cible.parents:
        raise DossierSortiesAbsent(_msg("dossier_sorties_absent", dossier=manquant))


def creer_sous_sorties(dossier: Path) -> None:
    """mkdir de tout ce qui s'écrit sous dossier_sorties().

    Passer par ici est la règle : un seul mkdir(parents=True) direct, pour une
    simple vignette, recréerait le dossier absent, et toutes les écritures
    repartiraient sur le disque système. Seul le choix du dossier dans les
    réglages le crée, voir ecrire_dossier_stockage()."""
    exiger_dossier_sorties(dossier)
    dossier.mkdir(parents=True, exist_ok=True)


def ajouter_ligne(nom_fichier: str, ligne: str) -> None:
    """Ajoute une ligne à un fichier de app_dir(), append-only, jamais fatal.

    Pour les traces qui doivent survivre même sans console : le lancement
    normal se fait sous pythonw (autostart), qui n'a ni stdout ni stderr
    observables. watch.py a son propre journal() pour la même raison ;
    ceci en est l'équivalent partagé pour les autres appelants (le
    timestamp reste au format choisi par l'appelant, pas ajouté ici, pour
    ne pas le dupliquer avec un éventuel print() de la même ligne)."""
    try:
        with (app_dir() / nom_fichier).open("a", encoding="utf-8") as fichier:
            fichier.write(ligne + "\n")
    except OSError:
        pass


def journal_demarrage(texte: str) -> None:
    """Trace horodatée d'un démarrage ou d'une interface qui échoue.

    L'exécutable Windows n'a pas de console : ses print() se perdent, et un
    double-clic sans effet restait sans la moindre explication."""
    import datetime as dt

    moment = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ajouter_ligne("demarrage.log", f"{moment}  {texte.strip()}")


def lire_dossier_stockage() -> str:
    """Dossier des sorties tel qu'affiché dans le panneau de réglages : la
    valeur effective, y compris quand c'est celle par défaut."""
    return str(dossier_sorties())


def _publier_octets(cible: Path, contenu: bytes | None) -> None:
    """Publie atomiquement des octets, ou supprime le fichier si absent."""
    import uuid

    if contenu is None:
        cible.unlink(missing_ok=True)
        return
    temporaire = cible.with_name(f".{cible.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        temporaire.write_bytes(contenu)
        temporaire.replace(cible)
    finally:
        temporaire.unlink(missing_ok=True)


def ecrire_dossier_stockage(chemin: str, *, reglages: dict | None = None,
                            configuration_initiale: bool = False) -> None:
    """Change le dossier des sorties ; un chemin vide revient au défaut.

    Rien n'est déplacé : les fichiers déjà produits restent où ils sont, les
    suivants iront dans le nouveau dossier. L'état (session, réglages) ne le
    suit plus, il reste dans app_dir(). Le dossier est créé d'abord : un
    emplacement inutilisable (lecteur absent, droits) est refusé avant
    d'être enregistré. Sauf le dossier déjà choisi s'il est absent : la page
    renvoie ce chemin à chaque enregistrement, et changer un autre réglage
    disque démonté ne doit pas le recréer (issue #134).
    """
    chemin = chemin.strip()
    valeur = str(Path(chemin).expanduser().resolve()) if chemin else ""
    cible = Path(valeur) if valeur else _sorties_par_defaut()
    if cible != dossier_sorties_manquant():
        cible.mkdir(parents=True, exist_ok=True)

    # Le parent start surveille le marqueur initial pour lancer les workers.
    # Garder les réglages exacts permet de les rétablir si cette dernière
    # écriture échoue.
    fichier = app_dir() / REGLAGES
    precedents = None
    if configuration_initiale:
        try:
            precedents = fichier.read_bytes()
        except FileNotFoundError:
            pass

    ecrire_reglages(**{**(lire_reglages() if reglages is None else reglages),
                       "dossier_sorties": valeur})
    if configuration_initiale:
        try:
            marquer_configuration_initiale()
        except OSError as erreur:
            try:
                _publier_octets(fichier, precedents)
            except OSError as restauration:
                raise OSError(_msg("echec_marqueur_restauration",
                                   detail=restauration)) from erreur
            raise


def resource_dir() -> Path:
    """Dossier des ressources embarquées dans le bundle."""
    if frozen():
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent)).resolve()
    return Path(__file__).resolve().parent


def build_windows7() -> bool:
    """Vrai uniquement dans le bundle legacy marqué au moment du build."""
    return frozen() and (resource_dir() / WINDOWS7_BUILD_MARKER).is_file()


def version_affichee() -> str:
    """Version numérique stable, complétée par la saveur du bundle legacy."""
    suffixe = " (Windows 7 legacy)" if build_windows7() else ""
    return VERSION + suffixe


def est_relatif_a(chemin: Path, racine: Path) -> bool:
    """Équivalent de Path.is_relative_to, absent avant Python 3.9 (build
    Windows 7, Python 3.8 : voir build-win7.yml)."""
    try:
        chemin.relative_to(racine)
    except ValueError:
        return False
    return True


# Une fiche par instance en cours, nommée d'après le processus qui la tient.
# Un fichier unique aurait suffi tant qu'une seule instance tourne, mais rien ne
# l'interdit : celle du démarrage automatique et une autre lancée à la main
# coexistent très bien, et « stop » doit pouvoir les arrêter toutes.
INSTANCES = Path(".blink_run")
INSTANCE_PID_ENV = "BLINK_INSTANCE_PID"


def _dossier_controle() -> Path:
    """Racine des fichiers qui pilotent les processus en cours : fiches
    ``.blink_run``, demande d'arrêt, marqueurs du parcours initial.

    Jusqu'à 0.13, l'ancre de l'installation : le dossier des données pouvait
    changer depuis la page, et des fiches rangées avec lui devenaient
    invisibles à ``stop`` au moment même du basculement. Depuis 0.14, seul
    le dossier des sorties change, et l'état est commun à toutes les
    installations de l'utilisateur, session Blink comprise : les fiches y
    vivent aussi, pour qu'un seul serveur à la fois s'en serve, qu'il soit
    lancé depuis les sources ou depuis l'exécutable.

    ``BLINK_CONTROL_HOME`` n'est posé que par la mise à jour : son
    finaliseur doit retrouver les fiches de la version qu'il remplace, là où
    elle les a rangées.
    """
    force = os.environ.get("BLINK_CONTROL_HOME") or os.environ.get("BLINK_HOME")
    if force:
        return Path(force).expanduser().resolve()
    return app_dir()


def _ecrire_marqueur_configuration(nom: str) -> None:
    """Écrit atomiquement un petit marqueur dans la racine de contrôle.

    Changer le dossier des sorties vers une destination vide ne doit jamais
    être confondu avec une nouvelle installation : le marqueur reste avec
    l'état, qui ne suit pas les sorties.
    """
    dossier = _dossier_controle()
    dossier.mkdir(parents=True, exist_ok=True)
    _ecrire_texte_atomique(dossier / nom, VERSION)


def _traces_installation_existante() -> bool:
    """Détecte une installation antérieure dépourvue de notre marqueur.

    Le marqueur est nouveau ; sans migration, toute mise à jour ouvrirait le
    parcours initial à des utilisateurs déjà installés. Une session, des
    réglages, un pointeur de stockage ou un dossier de données non vide sont
    des preuves suffisantes d'un usage antérieur. Cette détection ne sert
    qu'une fois : elle est aussitôt matérialisée par le marqueur définitif.
    Les sorties sont aussi cherchées dans l'ancien dossier d'une version
    ≤ 0.13, au cas où sa reprise (voir preparer_etat()) n'aurait pas pu se
    faire.
    """
    racine = app_dir()
    if (racine / REGLAGES).is_file() or (racine / "blink_auth.json").is_file():
        return True
    ancre = _dossier_ancre()
    if (ancre / POINTEUR_STOCKAGE).is_file():
        return True
    bases = [dossier_sorties()]
    if not os.environ.get("BLINK_HOME"):
        bases.append(app_dir_depuis(ancre))
    for base in dict.fromkeys(bases):
        for nom in DOSSIERS_SORTIES:
            dossier = base / nom
            try:
                if dossier.is_dir() and next(dossier.iterdir(), None) is not None:
                    return True
            except OSError:
                # Une racine momentanément indisponible ne prouve ni une
                # nouvelle installation ni une ancienne. Les autres traces
                # peuvent encore trancher ; à défaut, le parcours initial
                # reste le choix sûr.
                continue
    return False


def configuration_initiale_effectuee() -> bool:
    """Vrai après validation explicite du premier panneau de réglages."""
    return (_dossier_controle() / MARQUEUR_CONFIGURATION_INITIALE).is_file()


def configuration_initiale_requise() -> bool:
    """Vrai uniquement pour une installation réellement neuve.

    Un marqueur « en attente » est posé avant même la connexion Blink. Ainsi,
    fermer la fenêtre après s'être connecté mais avant d'avoir appliqué les
    réglages ne transforme pas cette session fraîche en fausse installation
    historique au lancement suivant.
    """
    if configuration_initiale_effectuee():
        return False
    attente = _dossier_controle() / MARQUEUR_CONFIGURATION_EN_ATTENTE
    if attente.is_file():
        return True
    if _traces_installation_existante():
        try:
            marquer_configuration_initiale()
        except OSError:
            # La migration est une optimisation de compatibilité. Les traces
            # resteront présentes au prochain démarrage et éviteront toujours
            # d'imposer le parcours initial, même si le marqueur est refusé.
            pass
        return False
    try:
        _ecrire_marqueur_configuration(MARQUEUR_CONFIGURATION_EN_ATTENTE)
    except OSError:
        # Ne jamais lancer les téléchargements pour la seule raison qu'un
        # marqueur n'a pas pu s'écrire : le panneau permettra d'expliquer le
        # vrai problème de permissions lors de l'enregistrement.
        pass
    return True


def marquer_configuration_initiale() -> None:
    """Valide définitivement le parcours initial, indépendamment du stockage."""
    _ecrire_marqueur_configuration(MARQUEUR_CONFIGURATION_INITIALE)
    try:
        (_dossier_controle() / MARQUEUR_CONFIGURATION_EN_ATTENTE).unlink(missing_ok=True)
    except OSError:
        # Le marqueur définitif est le commit et il est testé en premier. Un
        # antivirus qui tient encore l'ancien petit fichier ne doit donc pas
        # transformer une validation réussie en erreur ni bloquer le démarrage.
        pass


# En tête des identités POSIX au format actuel. Sans l'un d'eux, l'identité
# vient d'une version antérieure à la 0.31.7 : la sortie brute de `ps`.
_IDENTITE_LINUX = "linux:"
_IDENTITE_PS = "utc:"


def _identite_linux(pid: int, proc: Path = Path("/proc")) -> str | None:
    """Instant de départ en battements depuis le démarrage de la machine
    (champ 22 de /proc/<pid>/stat), et numéro de ce démarrage. Ni l'horloge
    murale, ni la langue, ni le fuseau n'y entrent (issue #187)."""
    try:
        etat = (proc / str(pid) / "stat").read_bytes()
        # Le champ 2, le nom entre parenthèses, peut contenir des espaces et
        # des parenthèses : compter à partir de la dernière.
        depart = etat[etat.rindex(b")") + 1:].split()[19].decode("ascii")
        demarrage = (proc / "sys/kernel/random/boot_id").read_text(
            encoding="ascii").strip()
    except (OSError, ValueError, IndexError):
        return None
    return f"{_IDENTITE_LINUX}{demarrage}:{depart}"


def identite_processus(pid: int, reference: str | None = None) -> str | None:
    """Identité stable d'un processus vivant : sa vraie date de démarrage
    aupres de l'OS, jamais réattribuée contrairement au pid seul.

    Un verrou ou une marque d'avancement (AUDIT-2026-08-13, 28.82/28.84)
    n'enregistrait que le pid de son propriétaire : après un redémarrage,
    Windows réattribue vite les numéros de pid à d'autres processus, sans
    rapport avec le nôtre. `processus_vivant(pid)` répondait alors « oui »
    à tort, pour toujours (aucun garde-fou sur l'âge, volontairement, pour
    ne jamais voler le verrou d'un processus réellement vivant) : le verrou
    restait bloqué indéfiniment, tenu par un fantôme. Comparer cette
    identité à l'ouverture puis à chaque relecture distingue « même
    processus, toujours vivant » de « pid recyclé par quelqu'un d'autre ».

    `reference` est l'identité enregistrée à laquelle comparer : le résultat
    est rendu dans son format. Une mise à jour lit les fiches et les verrous
    de la version qu'elle remplace ; comparés dans le nouveau format, tous ses
    processus vivants passeraient pour morts."""
    if pid <= 0:
        return None
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            kernel32 = ctypes.windll.kernel32
            # ctypes suppose sinon qu'une fonction C renvoie un int 32 bits ;
            # un HANDLE 64 bits pourrait être tronqué sur Windows x64.
            kernel32.OpenProcess.argtypes = (
                wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
            kernel32.OpenProcess.restype = wintypes.HANDLE
            kernel32.GetProcessTimes.argtypes = (
                wintypes.HANDLE, ctypes.POINTER(wintypes.FILETIME),
                ctypes.POINTER(wintypes.FILETIME), ctypes.POINTER(wintypes.FILETIME),
                ctypes.POINTER(wintypes.FILETIME))
            kernel32.GetProcessTimes.restype = wintypes.BOOL
            kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
            kernel32.CloseHandle.restype = wintypes.BOOL
            handle = kernel32.OpenProcess(
                PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not handle:
                return None
            try:
                creation, exit_t, kernel_t, user_t = (
                    wintypes.FILETIME(), wintypes.FILETIME(),
                    wintypes.FILETIME(), wintypes.FILETIME(),
                )
                ok = kernel32.GetProcessTimes(
                    handle, ctypes.byref(creation), ctypes.byref(exit_t),
                    ctypes.byref(kernel_t), ctypes.byref(user_t))
                if not ok:
                    return None
                return f"{creation.dwLowDateTime}:{creation.dwHighDateTime}"
            finally:
                kernel32.CloseHandle(handle)
        except OSError:
            return None
    ancienne = reference is not None and not str(reference).startswith(
        (_IDENTITE_LINUX, _IDENTITE_PS))
    # Sous Linux, `ps` recalcule lstart depuis l'heure murale : une horloge
    # réglée après le démarrage décalait l'identité de tous les processus
    # vivants, et « stop » ne trouvait plus rien à arrêter (issue #187).
    if (not ancienne and sys.platform.startswith("linux")
            and Path("/proc/self/stat").exists()):
        return _identite_linux(pid)
    # Ailleurs (macOS), l'heure de départ est fixe, mais son écriture suit la
    # langue et le fuseau de l'appelant : les imposer.
    options = {} if ancienne else {"env": dict(os.environ, LC_ALL="C", TZ="UTC")}
    try:
        resultat = lancer(["ps", "-o", "lstart=", "-p", str(pid)],
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, text=True, errors="replace",
                          check=False, **options)
    except OSError:
        # `ps` absent (constate en reel : l'image python:3.12-slim ne
        # l'installe pas par defaut, contrairement a une distribution
        # complete) : aucune comparaison possible, pas une raison de planter
        # l'appli entiere. `verrou()` retombe alors sur l'ancien
        # comportement (identite None = rien a comparer), moins protege
        # contre un pid recycle mais fonctionnel.
        return None
    valeur = (resultat.stdout or "").strip()
    if not valeur:
        return None
    return valeur if ancienne else _IDENTITE_PS + valeur


def processus_vivant(pid: int) -> bool:
    """Vrai si ce numéro désigne un processus existant.

    Un numéro est réattribué après un certain temps : la fiche porte donc aussi
    l'heure de départ, et une fiche dont le processus a disparu est effacée à la
    première lecture."""
    if pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        # Un processus tué reste « zombie » jusqu'à ce que son parent le
        # récupère, et le signal zéro lui parvient encore : sans ce second
        # examen, « stop » annonce que sa cible a survécu alors qu'elle est
        # morte, ce qu'un runner a montré aussitôt.
        try:
            etat = lancer(["ps", "-o", "state=", "-p", str(pid)],
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, text=True, errors="replace",
                          check=False)
        except OSError:
            # `ps` absent (ex. python:3.12-slim, constate en reel via
            # identite_processus - AUDIT-2026-08-13, 28.85) : le signal 0 a
            # deja confirme que le pid existe, on ne peut juste pas trancher
            # zombie ou non. On le traite comme vivant, comme avant l'ajout
            # de cette verification.
            return True
        return not (etat.stdout or "").strip().startswith("Z")
    # Interroge l'OS directement via l'API Win32 (OpenProcess +
    # GetExitCodeProcess), sans passer par un sous-processus tasklist : un
    # lancement de processus coûte des dizaines à centaines de ms, ce qui
    # s'accumule vite pendant l'attente d'arrêt (arreter() vérifie plusieurs
    # membres chaque seconde) et rend le délai dépendant de la charge de la
    # machine plutôt que de l'état réel des processus. Même API que
    # identite_processus() ci-dessus.
    try:
        import ctypes
        from ctypes import wintypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        ERROR_ACCESS_DENIED = 5
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32
        kernel32.OpenProcess.argtypes = (
            wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetExitCodeProcess.argtypes = (
            wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.GetLastError.restype = wintypes.DWORD
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel32.CloseHandle.restype = wintypes.BOOL
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            erreur = kernel32.GetLastError()
            if erreur == ERROR_ACCESS_DENIED:
                # Le pid existe (sinon l'erreur serait "paramètre invalide"),
                # mais son ouverture nous est refusée : ça ne prouve rien sur
                # son état, seulement que la question n'a pas pu être posée.
                # Trancher "mort" ici volerait le verrou d'un propriétaire
                # pourtant vivant (même principe qu'avec tasklist avant lui).
                return True
            return False
        try:
            code_sortie = wintypes.DWORD()
            ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code_sortie))
        finally:
            kernel32.CloseHandle(handle)
        return (code_sortie.value == STILL_ACTIVE) if ok else True
    except OSError:
        # kernel32 est le coeur de l'OS : ceci ne devrait jamais se produire,
        # mais si ça arrivait, même principe que la branche POSIX ci-dessus.
        return True


def ligne_de_commande(pid: int) -> str:
    """Ligne de commande du processus, ou chaîne vide si illisible.

    Un nom d'image seul ne suffit pas à confirmer une identité : deux
    python.exe peuvent coexister sans aucun rapport entre eux. La ligne de
    commande, elle, porte le chemin du script lancé."""
    if pid <= 0:
        return ""
    if os.name != "nt":
        resultat = lancer(["ps", "-o", "args=", "-p", str(pid)],
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, text=True, errors="replace",
                          check=False)
        return (resultat.stdout or "").strip()
    # Les nouvelles fiches n'empruntent plus ce chemin : elles comparent
    # l'heure de création native via GetProcessTimes. Il reste uniquement pour
    # lire les fiches de l'ancienne version. Windows 7 est livré avec
    # PowerShell 2, sans Get-CimInstance (apparu en PowerShell 3) : choisir
    # dynamiquement Get-WmiObject sur cet ancien environnement évite que la
    # migration conclue « processus absent » faute de cmdlet.
    resultat = lancer(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command",
         f"if (Get-Command Get-CimInstance -ErrorAction SilentlyContinue) {{ "
         f"(Get-CimInstance Win32_Process -Filter 'ProcessId={pid}' "
         f"-ErrorAction SilentlyContinue).CommandLine }} else {{ "
         f"(Get-WmiObject Win32_Process -Filter 'ProcessId={pid}' "
         f"-ErrorAction SilentlyContinue).CommandLine }}"],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, text=True, errors="replace", check=False,
    )
    return (resultat.stdout or "").strip()


def _empreintes_attendues() -> list:
    """Ce qu'on doit retrouver dans la ligne de commande d'un vrai processus
    de ce projet — le point d'entrée lui-même, ou l'un de ses sous-verbes
    (serve.py, watch.py, merge_daily.py...).

    Deux marqueurs, pas un seul : le point d'entrée porte le nom du projet
    dans sa ligne de commande quelle que soit la façon dont l'utilisateur l'a
    tapée (chemin relatif, absolu, bundle), mais les sous-verbes lancés
    depuis les sources sont des scripts différents (voir self_command) qui ne
    portent pas ce nom ; seul leur dossier commun l'est, de façon fiable,
    puisqu'ils se relancent eux-mêmes avec un chemin absolu."""
    if frozen():
        return ["blink2video"]
    return ["blink2video", str(Path(__file__).resolve().parent)]


def processus_correspond(pid: int, marqueurs: list | None = None,
                         identite: str | None = None) -> bool:
    """Vrai si ce PID désigne bien un processus de ce projet.

    Un numéro de processus fini par être réattribué à un logiciel sans
    aucun rapport ; le confondre avec l'instance qu'on croit suivre a déjà
    fait « arrêter » un service HP, un terminal et une messagerie sur la
    machine d'un utilisateur, simplement parce qu'un numéro coïncidait.
    Vérifier l'existence du PID ne suffit pas : il faut vérifier son
    identité avant d'y toucher, *a fortiori* avant de le tuer."""
    if not processus_vivant(pid):
        return False
    if identite is not None:
        # Pour toute fiche au nouveau format, PID + heure de création donnée
        # par l'OS est l'identité. Aucun PowerShell/WMI, donc même comportement
        # sur Windows 7 d'origine et sur Windows actuel. Si l'OS refuse de
        # répondre, ne jamais tuer au jugé : False est le choix sûr.
        actuelle = identite_processus(pid, identite)
        return actuelle is not None and actuelle == identite
    ligne = ligne_de_commande(pid)
    return any(m in ligne for m in (marqueurs or _empreintes_attendues()))


def _ecrire_fiche(fiche: Path, donnees: dict) -> None:
    """Écrit une fiche de processus (instance ou travailleurs), atomiquement.

    Une écriture directe pouvait laisser une lecture concurrente voir du
    JSON tronqué en cours d'écriture ; lire_instances() traitait alors ça
    comme une fiche périmée et la supprimait, faisant perdre à stop la
    trace d'un processus pourtant vivant (revue du 27/08, bug 8). Même
    motif que _ecrire_registre() (blink_registre.py)."""
    _ecrire_texte_atomique(fiche, json.dumps(donnees, ensure_ascii=False))


def _verrou_fiche(fiche: Path, attente: int = 5):
    """Sérialise les mises à jour parent/enfant d'une même fiche d'instance."""
    return verrou(f"instance-{fiche.stem}", f"fiche-{os.getpid()}",
                   stale_after=120, attente=attente, racine=_dossier_controle())


def inscrire_instance(entrees: list, enfants=None) -> Path:
    """Dépose la fiche de l'instance courante, et la retire à sa mort.

    Sans elle, arrêter une instance lancée sans console reviendrait à chercher
    des numéros de processus à la main, puis à tuer un arbre en espérant
    n'oublier personne. Purge aussi au passage les fiches d'instances mortes
    sans passage par « stop »."""
    import atexit
    import datetime as dt

    # Écrase aussi une valeur héritée d'un éventuel ancien superviseur lors
    # d'un redémarrage. Tous les enfants lancés ensuite sauront ainsi quelle
    # fiche enrichir lorsqu'ils inscrivent un ffmpeg.
    os.environ[INSTANCE_PID_ENV] = str(os.getpid())

    # Purge les fiches mortes sans passage par « stop » (kill externe,
    # plantage, coupure de courant) : lire_instances() les nettoie déjà comme
    # effet de bord de sa lecture, mais rien ne le lui demandait plus une fois
    # une session lancée, qui peut ensuite tourner des jours sans jamais
    # rappeler cette fonction (constaté en réel, 2026-09-01 : fiches vieilles
    # de plusieurs jours toujours dans .blink_run). Chaque lancement est
    # l'occasion de balayer les restes du précédent.
    instances_vivantes = lire_instances(journal=print)

    # Ne jamais effacer la demande d'un arrêt réellement en cours. Une nouvelle
    # instance lancée au même instant annulait sinon le signal sous les pieds
    # des anciennes boucles. Seul un drapeau orphelin, sans aucune instance
    # encore reconnue, appartient forcément à une session précédente.
    if arret_demande():
        if instances_vivantes:
            raise BusyError(_msg("arret_en_cours"))
        effacer_arret_demande()

    dossier = _dossier_controle() / INSTANCES
    dossier.mkdir(parents=True, exist_ok=True)
    fiche = dossier / f"{os.getpid()}.json"
    membres = [os.getpid(), *(enfants or [])]
    identites = {}
    for pid in membres:
        identite = identite_processus(int(pid))
        if identite is not None:
            identites[str(pid)] = identite

    # Le second appel, juste après le lancement des enfants, complète la même
    # fiche. Le verrou ferme la course avec un enfant très rapide qui inscrirait
    # déjà ffmpeg : sans lui, les deux read-modify-replace pouvaient s'écraser.
    with _verrou_fiche(fiche):
        travailleurs = []
        try:
            precedente = json.loads(fiche.read_text(encoding="utf-8"))
            travailleurs = list(precedente.get("travailleurs") or [])
            anciennes_identites = precedente.get("identites") or {}
            if isinstance(anciennes_identites, dict):
                anciennes_identites = dict(anciennes_identites)
                anciennes_identites.update(identites)
                identites = anciennes_identites
        except (OSError, json.JSONDecodeError, AttributeError):
            pass

        _ecrire_fiche(fiche, {
            "pid": os.getpid(),
            "depuis": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
            "verbes": entrees,
            # Les enfants sont notés pour pouvoir vérifier, après l'arrêt, qu'aucun
            # n'a survécu : c'est précisément ce qui se produisait avant.
            "enfants": list(enfants or []),
            "travailleurs": travailleurs,
            "identites": identites,
        })
    def nettoyer_fiche() -> None:
        """Retire la fiche seulement si aucun enfant suivi ne lui survit."""
        try:
            donnees = json.loads(fiche.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        identites_lues = donnees.get("identites") or {}
        if not isinstance(identites_lues, dict):
            identites_lues = {}
        autres = [*(donnees.get("enfants") or []),
                  *(donnees.get("travailleurs") or [])]
        for autre in autres:
            pid = int(autre or 0)
            attendue = identites_lues.get(str(pid))
            if attendue is not None:
                actuelle = identite_processus(pid, attendue)
                if actuelle is None and processus_vivant(pid):
                    return
                if actuelle == attendue:
                    return
            elif processus_correspond(pid):
                return
        fiche.unlink(missing_ok=True)

    atexit.register(nettoyer_fiche)
    return fiche


def lire_instances(journal=None) -> list:
    """Fiches des instances réellement en cours, les périmées étant effacées.

    I-13 : un parent mort ne suffit pas à dire l'instance terminée. Un enfant
    persistant peut lui survivre (le parent supervise, mais ne fait pas
    partie du même groupe de processus que ses enfants sous POSIX), et
    « stop » a besoin de la fiche pour retrouver ce survivant. On n'efface
    donc que les fiches dont ni le parent, ni aucun enfant, ne vivent plus.

    L'identité (PID + heure de création native, voir `identite_processus`)
    décide seule qui est encore « nous » : plus fort qu'un rapprochement sur
    la ligne de commande, déjà responsable d'avoir arrêté par erreur un
    service HP, un terminal et une messagerie sur la machine d'un utilisateur
    (voir `processus_correspond`). `journal`, optionnel, reçoit une ligne
    lisible (PID et verbes d'origine) pour chaque fiche périmée retirée : de
    quoi vérifier après coup *quelle* instance a été jugée morte, sans pour
    autant fonder la décision elle-même sur ce texte."""
    dossier = _dossier_controle() / INSTANCES
    vivantes = []
    for fiche in sorted(dossier.glob("*.json")) if dossier.is_dir() else []:
        try:
            donnees = json.loads(fiche.read_text(encoding="utf-8"))
        except OSError:
            # Disparue entre le glob() et la lecture : un autre processus
            # (son propre atexit, par exemple) l'a déjà nettoyée, rien à
            # purger ici.
            continue
        except json.JSONDecodeError:
            # Présente mais illisible. _ecrire_fiche() étant atomique
            # (temp + replace), ce n'est plus une fenêtre d'écriture
            # concurrente qu'on pourrait croiser ici, seulement une vraie
            # corruption : la supprimer ferait perdre à stop la trace d'un
            # processus peut-être toujours vivant (revue du 27/08, bug 8).
            # On la laisse plutôt en l'état pour cette lecture.
            continue
        membres = [donnees.get("pid"), *(donnees.get("enfants") or []),
                   *(donnees.get("travailleurs") or [])]
        identites = donnees.get("identites") or {}
        if not isinstance(identites, dict):
            identites = {}

        def encore_notre_processus(membre) -> bool:
            pid = int(membre or 0)
            attendue = identites.get(str(pid))
            if attendue is None:
                # Ancienne fiche : repli temporaire sur la ligne de commande.
                return processus_correspond(pid)
            actuelle = identite_processus(pid, attendue)
            if actuelle is None:
                # Distinguer « mort » de « vivant mais impossible à interroger ».
                # Dans le second cas, conserver la fiche : la supprimer ferait
                # perdre la seule piste sans avoir prouvé qu'elle est périmée.
                return processus_vivant(pid)
            return actuelle == attendue

        if any(encore_notre_processus(membre) for membre in membres):
            donnees["fiche"] = fiche
            vivantes.append(donnees)
        else:
            if journal:
                commande = " ".join(" ".join(g) for g in donnees.get("verbes") or [])
                journal(f"fiche perimee retiree : PID {donnees.get('pid')} "
                        f"({commande or '?'}), depuis {donnees.get('depuis', '?')}")
            fiche.unlink(missing_ok=True)
    return vivantes


def _fiche_courante() -> Path:
    # Les verbes tournent dans des processus enfants du superviseur qui porte
    # la fiche. Celui-ci transmet son PID par l'environnement : sans cela un
    # merge enfant cherchait « <son propre pid>.json », inexistant, et ffmpeg
    # n'était jamais réellement inscrit malgré le code prévu à cet effet.
    proprietaire = os.environ.get(INSTANCE_PID_ENV) or str(os.getpid())
    return _dossier_controle() / INSTANCES / f"{proprietaire}.json"


def inscrire_travailleur(pid: int) -> None:
    """Ajoute un PID de travailleur (ffmpeg en cours de fusion) à la fiche du
    processus courant.

    Un ffmpeg lancé en fusion est un vrai enfant de ce processus, mais
    `arreter()` ne lui applique jamais taskkill /T sur son propre PID (voir
    arreter_processus) : cette protection, ajoutée pour ne pas emporter un
    navigateur adopté par erreur, laissait aussi ffmpeg orphelin et tournant
    jusqu'à sa fin après un « stop ». L'inscrire ici lui donne une entrée que
    « stop » sait tuer directement, sans dépendre du taskkill du parent.

    Silencieux si la fiche n'existe pas encore : un appel direct aux
    fonctions de fusion hors supervision de blink_cli (tests, script) n'a
    simplement rien à enregistrer."""
    fiche = _fiche_courante()
    try:
        with _verrou_fiche(fiche):
            try:
                donnees = json.loads(fiche.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                return
            travailleurs = set(donnees.get("travailleurs") or [])
            travailleurs.add(pid)
            donnees["travailleurs"] = sorted(travailleurs)
            identite = identite_processus(pid)
            if identite is not None:
                identites = dict(donnees.get("identites") or {})
                identites[str(pid)] = identite
                donnees["identites"] = identites
            _ecrire_fiche(fiche, donnees)
    except BusyError:
        # L'inscription est best-effort : le kill /T du processus merge reste
        # le repli si sa fiche est exceptionnellement restée occupée 5 secondes.
        return


def retirer_travailleur(pid: int) -> None:
    """Symétrique d'inscrire_travailleur : à appeler que le lot ait réussi,
    échoué, ou ait été tué par le chien de garde silence de run_ffmpeg_batch."""
    fiche = _fiche_courante()
    try:
        with _verrou_fiche(fiche):
            try:
                donnees = json.loads(fiche.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                return
            travailleurs = set(donnees.get("travailleurs") or [])
            travailleurs.discard(pid)
            donnees["travailleurs"] = sorted(travailleurs)
            identites = dict(donnees.get("identites") or {})
            identites.pop(str(pid), None)
            donnees["identites"] = identites
            _ecrire_fiche(fiche, donnees)
    except BusyError:
        return


def arreter_processus(pid: int, avec_descendance: bool = False) -> None:
    """Arrête un processus, et sa descendance si on le demande.

    La distinction est vitale hors Windows : un verbe lancé côte à côte reçoit
    sa propre session (voir flags_enfant), on peut donc tuer son groupe entier,
    ffmpeg compris. Le parent, lui, partage le groupe du terminal qui l'a lancé
    : lui appliquer le même traitement tuerait ce terminal. C'est arrivé, et la
    victime a été la suite de tests elle-même, sur les runners.

    Sous Windows la distinction compte tout autant : « taskkill /T » descend
    l'arbre du PID donné tel que Windows le voit, ce qui inclut n'importe quel
    processus qui s'est retrouvé enfant du nôtre sans être un de nos workers,
    par exemple le navigateur ouvert par webbrowser.open() quand aucune
    fenêtre n'existait encore. Un « stop »/« restart » sur le processus
    principal (avec_descendance=False) a fermé Chrome en entier de cette
    façon : /T ne doit s'appliquer qu'à un enfant qu'on sait être un des
    nôtres (avec_descendance=True)."""
    if os.name == "nt":
        commande = ["taskkill", "/F", "/PID", str(pid)]
        if avec_descendance:
            commande.insert(2, "/T")
        lancer(commande, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
               stderr=subprocess.DEVNULL, check=False)
        return
    import signal

    def envoyer(signal_) -> bool:
        try:
            if avec_descendance:
                os.killpg(os.getpgid(pid), signal_)
            else:
                os.kill(pid, signal_)
        except (ProcessLookupError, PermissionError, OSError):
            return False
        return True

    if not envoyer(signal.SIGTERM):
        return
    for _ in range(20):
        if not processus_vivant(pid):
            return
        time.sleep(0.25)
    envoyer(signal.SIGKILL)


# Sous Windows, tout programme lancé depuis une application sans console en
# ouvre une le temps de son exécution : une fenêtre noire qui apparaît et
# disparaît à chaque vignette, à chaque analyse de vidéo, à chaque notification.
# Ce drapeau l'en empêche. Ailleurs il n'existe pas et vaut zéro.
SANS_FENETRE = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def console_disponible() -> bool:
    """Vrai si ce processus a une console où écrire.

    Faux sous pythonw.exe, c'est-à-dire quand blink est lancé par l'entrée de
    démarrage automatique."""
    if os.name != "nt":
        return True
    import ctypes

    return bool(ctypes.windll.kernel32.GetConsoleWindow())


def flags_enfant() -> int:
    """Drapeaux pour un verbe lancé côte à côte avec d'autres.

    Il doit parler dans la console de son parent quand il y en a une, sans quoi
    ses erreurs se perdent : « serve » refusant un port déjà pris ne disait
    rien, et l'échec restait incompréhensible. Quand il n'y en a pas, on garde
    CREATE_NO_WINDOW, faute de quoi Windows en ouvre une par verbe, ces
    fenêtres noires qui clignotent."""
    return 0 if console_disponible() else SANS_FENETRE


def debloquer_sigterm() -> None:
    """Lève un blocage de SIGTERM hérité du processus qui nous a lancé.

    Le superviseur de « start » bloque SIGTERM pour l'attendre dans un fil
    dédié (voir blink_cli._sortie_propre_sur_sigterm), et un masque de
    signaux se transmet aux processus lancés : sans cette levée, un processus
    né de lui, par exemple via le « Redémarrer » de l'icône, ignorerait le
    SIGTERM de « stop » jusqu'au SIGKILL de repli. Sans effet sous Windows."""
    if hasattr(signal, "pthread_sigmask"):
        signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGTERM})


if frozen():
    # LD_LIBRARY_PATH rendu aux programmes du système (issue #23) : voir
    # nico579_commons.environnement. Importé seulement ici : depuis les sources,
    # le commun n'est installé qu'après ce module (bootstrap des dépendances),
    # et la fonction ne fait de toute façon rien hors bundle.
    from nico579_commons import environnement
    environnement.retablir_environnement_systeme()
debloquer_sigterm()


def lancer(commande, **options):
    """subprocess.run, sans jamais faire clignoter de fenêtre sous Windows."""
    options.setdefault("creationflags", SANS_FENETRE)
    return subprocess.run(commande, **options)


def demarrer(commande, **options):
    """subprocess.Popen, même précaution."""
    options.setdefault("creationflags", SANS_FENETRE)
    return subprocess.Popen(commande, **options)


def _applescript(texte: str) -> str:
    """Encode une chaîne pour AppleScript, dont l'échappement n'est pas celui
    d'un shell : seules les guillemets et la barre oblique inverse comptent."""
    return '"' + texte.replace("\\", "\\\\").replace('"', '\\"') + '"'



def _declarer_identite() -> None:
    """Déclare l'identité applicative auprès de Windows, une fois pour toutes.

    Sans elle, la notification est acceptée par l'API et jetée par le
    système, sans erreur ni trace. La clé vit dans la ruche de
    l'utilisateur, ne concerne que les notifications, et se retire en la
    supprimant :

        HKCU\\SOFTWARE\\Classes\\AppUserModelId\\blink2video
    """
    if sys.platform != "win32":
        return
    try:
        import winreg
    except ImportError:
        return
    chemin = 'SOFTWARE\\Classes\\AppUserModelId' + '\\' + APP_ID
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, chemin) as cle:
            if winreg.QueryValueEx(cle, "DisplayName")[0] == APP_ID:
                return
    except OSError:
        pass
    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, chemin) as cle:
            winreg.SetValueEx(cle, "DisplayName", 0, winreg.REG_SZ, APP_ID)
    except OSError:
        # Registre en lecture seule : la notification échouera peut-être,
        # ce n'est pas une raison d'interrompre le travail en cours.
        pass


def toast(titre: str, corps: str, url: str = "") -> None:
    """Notification Windows non bloquante, sans rien installer.

    Distincte du popup à dessein : une coupure est rare et doit être vue, donc
    elle bloque jusqu'à acquittement ; l'arrivée d'un clip est fréquente et
    banale, une fenêtre modale à chaque fois serait insupportable.

    Passe par PowerShell, qui expose l'API de notification de Windows 10. Ça
    évite d'ajouter une dépendance pour une dizaine de lignes, et de réécrire
    à la main un icône de zone de notification en Win32."""
    if sys.platform == "darwin":
        lancer(
            ["osascript", "-e",
             f"display notification {_applescript(corps)} with title {_applescript(titre)}"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, check=False, timeout=20,
        )
        return
    if sys.platform.startswith("linux"):
        if shutil.which("notify-send"):
            lancer(["notify-send", titre, corps],
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, check=False, timeout=20)
            return
    if sys.platform != "win32":
        print(f"{titre} : {corps}")
        return
    _declarer_identite()

    def echappe(valeur: str) -> str:
        return (valeur.replace("&", "&amp;").replace("<", "&lt;")
                      .replace(">", "&gt;").replace("'", "&apos;"))

    lancement = (f' activationType="protocol" launch="{echappe(url)}"') if url else ""
    script = (
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications,"
        " ContentType = WindowsRuntime] | Out-Null;"
        "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom,"
        " ContentType = WindowsRuntime] | Out-Null;"
        "$x = [Windows.Data.Xml.Dom.XmlDocument]::new();"
        # activationType=protocol : Windows ouvre l'URL au clic, sans qu'on ait
        # à enregistrer un gestionnaire d'activation. C'est ce qui permet de
        # passer directement du « nouveau clip » à la page qui l'affiche.
        f"$x.LoadXml('<toast{lancement}><visual><binding template=\"ToastGeneric\">"
        f"<text>{echappe(titre)}</text><text>{echappe(corps)}</text>"
        "</binding></visual></toast>');"
        "$n = [Windows.UI.Notifications.ToastNotification]::new($x);"
        # Une notification doit être émise au nom d'une application déclarée
        # auprès de Windows. Plutôt que d'en enregistrer une, on emprunte
        # l'identité de PowerShell, déjà déclarée sur toute installation.
        "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("
        + repr(APP_ID) +
        ").Show($n)"
    )
    lancer(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, check=False, timeout=20,
    )


def notifier_nouveau_media(camera: str, chemin: Path, type_media: str,
                           ai: "dict | None" = None) -> None:
    """Webhook sortant (issue GitHub #11) : un POST JSON par clip ou photo
    prêt, une fois le fichier réellement écrit, jamais avant.

    ``ai`` porte la description IA de Blink quand le clip cloud en a une
    (issue #181), sinon ``null`` : la clé est toujours là, pour qu'une règle
    domotique puisse la tester sans d'abord vérifier qu'elle existe.

    Synchrone comme toast() ci-dessus, appelée telle quelle depuis le
    téléchargement (async, mais un clip à la fois, jamais en parallèle) et
    depuis serve.py (déjà synchrone) : un bref POST ne pèse rien face au
    téléchargement qui vient de prendre plusieurs secondes, pas de quoi
    justifier une passerelle vers l'event loop pour cette seule notification.

    Au mieux, sans nouvelle tentative, et n'importe quelle défaillance
    absorbée ici plutôt que remontée : une URL mal configurée, un serveur
    distant en panne ou une simple coupure réseau ne doivent jamais faire
    échouer le téléchargement qui vient pourtant de réussir, ni empêcher le
    fichier suivant d'être traité."""
    url = lire_reglages().get("webhook_notif_url", "")
    if not url:
        return
    try:
        charge = json.dumps(
            {"camera": camera, "chemin": str(chemin), "type": type_media,
             "ai": ai}).encode("utf-8")
        requete = urllib.request.Request(
            url, data=charge, headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(requete, timeout=10):
            pass
    except Exception:
        # Volontairement large (voir docstring) : construire la requête peut
        # lever pour une URL syntaxiquement acceptée par le validateur des
        # réglages (schéma correct) mais malformée plus loin (hôte absent,
        # caractère interdit) - un bug trouvé en audit avant tout incident
        # réel, la première version ne protégeait que l'appel réseau
        # lui-même, pas la construction de la requête juste avant.
        pass


class BusyError(RuntimeError):
    """La ressource est déjà réservée par une autre opération."""


def _lire_verrou(fichier: Path):
    """Contenu du fichier de verrou, ou None s'il est absent/illisible.

    Illisible couvre aussi bien la corruption que la fenêtre, très brève, où un
    autre processus vient de créer le fichier sans avoir fini d'y écrire : dans
    les deux cas on ne peut rien affirmer sur son propriétaire, donc on
    retente plutôt que de trancher à tort."""
    try:
        return json.loads(fichier.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _supprimer_verrou(fichier: Path) -> None:
    """Supprime un fichier de verrou qu'on sait nous appartenir, en absorbant
    un refus Windows transitoire.

    Un antivirus ou l'indexeur peut brièvement rouvrir un fichier qui vient
    d'être lu ou écrit ; sur Windows, ça suffit à faire échouer unlink() avec
    PermissionError (WinError 32) alors que plus aucun propriétaire légitime
    ne le détient. Quelques tentatives rapprochées suffisent, l'ouverture
    concurrente n'étant jamais longue."""
    for tentative in range(10):
        try:
            fichier.unlink(missing_ok=True)
            return
        except PermissionError:
            if tentative == 9:
                raise
            time.sleep(0.05)


# Âge au-delà duquel une marque de verrou encore illisible est abandonnée :
# l'écriture qui suit sa création exclusive dure quelques microsecondes.
VERROU_ILLISIBLE_ABANDONNE_S = 30


def _purger_verrou_illisible(fichier: Path) -> bool:
    """Efface une marque illisible depuis plus de VERROU_ILLISIBLE_ABANDONNE_S.

    Vrai si elle a été effacée (l'appelant retente aussitôt). Le mutex
    ``.purge`` est celui de la purge d'un propriétaire mort : un seul
    processus à la fois tranche, et il revérifie que la marque est toujours
    la même, illisible, avant de l'effacer."""
    try:
        avant = fichier.stat()
    except OSError:
        return False
    if time.time() - avant.st_mtime < VERROU_ILLISIBLE_ABANDONNE_S:
        return False
    purge = fichier.with_name(fichier.name + ".purge")
    try:
        os.close(os.open(purge, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
    except OSError:
        return False
    try:
        try:
            apres = fichier.stat()
        except OSError:
            return False
        if ((apres.st_mtime_ns, apres.st_size) != (avant.st_mtime_ns, avant.st_size)
                or _lire_verrou(fichier) is not None):
            return False
        _supprimer_verrou(fichier)
        return True
    finally:
        _supprimer_verrou(purge)


@contextlib.contextmanager
def verrou(nom: str, owner: str, stale_after: int = 600, attente: int = 0,
           racine: Path | None = None):
    """Réserve une ressource entre processus, le temps d'une opération.

    Deux ressources ne se partagent pas : le Sync Module, qui ne traite qu'une
    commande à la fois et répond « System is busy » à la seconde, et
    l'assemblage, qui écrirait deux fois les mêmes fichiers. Les verbes tournant
    dans des processus séparés, un verrou mémoire ne suffit pas : il faut une
    marque sur disque.

    L'acquisition passe par une création exclusive du fichier
    (``O_CREAT | O_EXCL``) : deux processus qui la tentent en même temps ne
    peuvent pas réussir tous les deux, l'OS le garantit. L'ancien protocole
    lisait le fichier, concluait qu'il était libre, puis l'écrivait : rien
    n'empêchait deux processus de franchir les deux premières étapes ensemble
    (B-05). Un jeton d'acquisition propre à cet appel accompagne owner/pid : il
    sert à ne jamais libérer, à la sortie, un verrou qu'un autre processus
    aurait entre-temps re-acquis sous le même PID recyclé.

    Un seul garde-fou reste appliqué contre une marque oubliée après un
    plantage : on ignore celle dont le processus n'existe plus. `stale_after`
    n'est PLUS lu du tout par cette fonction (trouvé en auditant ce fichier :
    paramètre fantôme, jamais consulté dans le corps ci-dessous) - il ne vole
    donc jamais le verrou d'un processus vivant sur le seul critère de son âge
    (B-05, un passage de téléchargement peut légitimement dépasser dix
    minutes sur un gros clip, et un âge à lui seul ne prouve rien), pour la
    raison la plus radicale possible : l'âge n'entre plus en jeu, seule
    compte l'identité du processus (voir plus bas). Conservé dans la
    signature pour ne pas casser les appelants existants, qui continuent de
    documenter une durée réfléchie à cet endroit (7200 s pour l'assemblage,
    600 s par défaut...) même si elle ne change plus rien ici.

    Le cas d'un PID recyclé par un processus non lié pendant que le vrai
    propriétaire est mort - longtemps documenté comme non couvert ici, et
    constaté en réel (AUDIT-2026-08-13, 28.82/28.84 : la boucle merge est
    restée bloquée plus de 15h après un redémarrage Windows qui a dû
    réattribuer le pid) - est désormais tranché via `identite_processus()` :
    la date de démarrage réelle du processus, donnée par l'OS, est comparée
    à celle enregistrée dans le verrou. Un pid vivant dont l'identité ne
    correspond plus n'est pas le même processus : le verrou est traité comme
    abandonné, purgé comme n'importe quelle marque périmée.

    `attente` donne le temps pendant lequel on réessaie avant de renoncer. Un
    direct dure quelques minutes ; sans attente, une boucle qui tombe dessus
    perdrait son tour entier, alors que la ressource se libère souvent en
    quelques secondes."""
    import uuid

    dossier_verrou = Path(racine) if racine is not None else app_dir()
    dossier_verrou.mkdir(parents=True, exist_ok=True)
    fichier = dossier_verrou / f".blink_{nom}.lock"
    jeton = uuid.uuid4().hex
    # monotonic, pas time.time() : une correction NTP/DST pendant l'attente
    # ne doit pas raccourcir ni rallonger le délai promis par `attente` (même
    # correctif déjà appliqué à verrou_controle() plus bas dans ce fichier,
    # et à nettoyer_lances() dans blink_cli.py - juste pas encore ici).
    # "at" ci-dessous reste time.time() à dessein : c'est un horodatage réel
    # à comparer à d'autres time.time() (age = time.time() - presente["at"]),
    # pas un délai à mesurer.
    limite = time.monotonic() + max(attente, 0)
    contenu = json.dumps(
        {"owner": owner, "pid": os.getpid(), "jeton": jeton, "at": time.time(),
         "identite": identite_processus(os.getpid())}
    ).encode("utf-8")

    while True:
        try:
            descripteur = os.open(fichier, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            pass
        except PermissionError as erreur:
            # Sous Windows, un verrou que son propriétaire vient de supprimer
            # reste « en attente de suppression » tant qu'un antivirus ou
            # l'indexeur le tient encore ouvert : le recréer est alors refusé
            # (accès refusé), ni succès ni FileExistsError. Le verrou se
            # libère, simplement pas encore : on réessaie dans la même
            # fenêtre d'attente, comme filelock le fait pour ce même cas.
            # L'erreur traversait jusqu'ici verrou(), et l'exclusion lancée en
            # arrière-plan mourait sans rien appliquer (CI Windows des 25 et
            # 26/09/2026). Ailleurs, ce refus est un vrai manque de droits.
            if os.name != "nt":
                raise
            if time.monotonic() >= limite:
                raise BusyError(_msg("verrou_inaccessible", fichier=fichier)) from erreur
            time.sleep(0.05)
            continue
        else:
            # La création a réussi : le verrou nous appartient, personne
            # d'autre n'a pu obtenir le même fichier au même instant.
            with os.fdopen(descripteur, "wb") as flux:
                flux.write(contenu)
            break

        presente = _lire_verrou(fichier)
        if presente is None:
            try:
                existe = fichier.exists()
            except PermissionError:
                # Windows, Python 3.8 : un verrou que son propriétaire vient
                # de supprimer reste « en attente de suppression » et son
                # stat() est refusé (CI Win7 du 29/09/2026, le test de
                # `stop`). Comme pour la création plus haut, il n'est pas
                # encore libre : on le traite en marque présente, l'attente
                # (`attente`) et la limite s'appliquent.
                if os.name != "nt":
                    raise
                existe = True
            if existe:
                # Présent mais illisible : corrompu, ou fenêtre d'écriture
                # d'un autre processus pas encore terminée. Les deux se
                # confondent ici (même limite documentée que pour B-05), mais
                # doivent quand même respecter `attente` - une marque restée
                # corrompue (écriture interrompue, disque en cause) tournait
                # sinon en boucle active, sans jamais lever BusyError ni
                # rendre la main (revue de code du 0eab463, bug #3).
                # Une écriture en cours ne laisse la marque illisible que
                # quelques microsecondes. Restée illisible au-delà, elle est
                # abandonnée : un disque plein (Errno 28) laissait des verrous
                # de 0 octet, et plus rien ne démarrait sans les effacer à la
                # main (issue #165). Même purge sous mutex que pour un
                # propriétaire mort, si la marque n'a pas bougé entre-temps.
                if _purger_verrou_illisible(fichier):
                    continue
                if time.monotonic() >= limite:
                    raise BusyError(f"verrou illisible ou corrompu : {fichier}")
                time.sleep(0.05)
                continue
            # Fichier réellement absent entre l'échec de la création et la
            # lecture (son propriétaire vient de le libérer) : retenter tout
            # de suite, rien à attendre.
            continue
        pid_verrou = int(presente.get("pid") or 0)
        identite_enregistree = presente.get("identite")
        identite_actuelle = identite_processus(pid_verrou, identite_enregistree)
        # Vivant ET la même identité : un pid recyclé par un autre processus
        # après la mort du vrai propriétaire ne doit pas passer pour lui
        # (AUDIT-2026-08-13, 28.82/28.84). Une marque sans "identite" vient
        # d'un ancien format (avant ce correctif) : on ne peut alors rien
        # comparer, on retombe sur l'ancien comportement plutôt que de purger
        # à tort un verrou légitime. Même logique si identite_processus()
        # échoue à interroger le pid actuel (OpenProcess refusé, par exemple) :
        # un None ici ne prouve pas une identité différente, seulement qu'on
        # n'a pas pu la lire, donc on ne tranche pas "différent" sur cette
        # seule base (revue du 27/08, bug 1).
        # Exception, constatée en réel le 29/09/2026 : la marque porte une
        # identité mais le pid actuel est illisible. Un propriétaire de notre
        # compte reste toujours lisible ; un pid refusé (accès refusé) est un
        # processus protégé ou d'un autre compte, donc un pid recyclé (ici
        # AggregatorHost.exe) : le verrou d'avant le redémarrage bloquait le
        # démarrage automatique, à jamais.
        meme_processus = (
            identite_enregistree is None
            or (identite_actuelle is not None
                and identite_actuelle == identite_enregistree)
        )
        if not (processus_vivant(pid_verrou) and meme_processus):
            # Propriétaire mort, ou pid recyclé par quelqu'un d'autre : purge
            # sous mutex, pas par un unlink direct.
            # L'ancien protocole (lire, conclure « mort », supprimer) laissait
            # une fenêtre entre la lecture et la suppression : un second
            # processus arrivé au même verdict pouvait y supprimer, à la
            # place de la marque périmée qu'il croyait viser, celle qu'un
            # premier processus venait de recréer entre-temps - les deux se
            # croyaient alors propriétaires (revue de code du 0eab463, bug
            # #3). Le fichier `.purge` sert exactement le même rôle que
            # O_CREAT|O_EXCL sur le verrou lui-même : un seul processus à la
            # fois entre dans la section suivante, et celui qui y entre
            # revérifie que le jeton lu n'a pas changé avant de supprimer.
            purge = fichier.with_name(fichier.name + ".purge")
            try:
                os.close(os.open(purge, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            except (FileExistsError, PermissionError) as erreur:
                # PermissionError : même refus Windows qu'à la création du
                # verrou plus haut, la marque de purge étant elle aussi créée
                # puis supprimée à chaque passage.
                if isinstance(erreur, PermissionError) and os.name != "nt":
                    raise
                # Un autre processus est dans cette même section (ou, très
                # rarement, y est mort avant son finally) : `limite` reste le
                # seul garde-fou contre une attente indéfinie, même ici.
                if time.monotonic() >= limite:
                    raise BusyError(_msg("purge_verrou_en_cours",
                                         owner=presente.get("owner")))
                time.sleep(0.05)
                continue
            try:
                encore = _lire_verrou(fichier)
                if encore is not None and encore.get("jeton") == presente.get("jeton"):
                    _supprimer_verrou(fichier)
            finally:
                _supprimer_verrou(purge)
            continue

        if time.monotonic() >= limite:
            age = time.time() - float(presente.get("at") or 0)
            raise BusyError(_msg("verrou_reserve", owner=presente.get("owner"),
                                 pid=presente.get("pid"), age=int(age)))
        time.sleep(1)

    try:
        yield
    finally:
        courante = _lire_verrou(fichier)
        if courante is not None and courante.get("jeton") == jeton:
            _supprimer_verrou(fichier)


def verrou_controle(owner: str, attente: int = 0):
    """Verrou global des transitions stop/restart, indépendant du stockage."""
    return verrou("controle", owner, stale_after=120, attente=attente,
                   racine=_dossier_controle())


def verrou_configuration(owner: str = "reglages", attente: int = 0):
    """Sérialise les bascules du pointeur et l'écriture de leurs réglages."""
    return verrou("configuration", owner, stale_after=120, attente=attente,
                   racine=_dossier_controle())


# Identité applicative sous laquelle les notifications Windows sont émises.
# Windows jette en silence, en rendant zéro, toute notification dont
# l'identité n'est pas déclarée : emprunter celle de PowerShell marchait sur
# certaines installations et pas sur d'autres, sans jamais dire pourquoi. On
# déclare donc la nôtre, comme le font Firefox ou Acrobat.
APP_ID = "blink2video"


ARRET_DEMANDE = Path(".blink_arret")


def demander_arret() -> None:
    """Pose le drapeau d'arrêt coopératif.

    repeter() (tous les verbes --loop) et le serveur web le relisent à
    chaque tour/à intervalle court : un verbe termine son tour en cours
    (fichier entamé, page en cours de service) puis s'arrête de lui-même,
    plutôt que d'être tué en plein milieu (revue du 27/08 : un arrêt externe,
    tray ou stop, tuait directement sans laisser le travail en cours se
    terminer proprement). Seul ffmpeg reste tué directement : processus
    tiers, on n'a aucune prise sur son propre nettoyage (voir arreter(),
    blink_cli.py)."""
    (_dossier_controle() / ARRET_DEMANDE).write_text(
        str(time.time()), encoding="utf-8")


def arret_demande() -> bool:
    return (_dossier_controle() / ARRET_DEMANDE).exists()


def effacer_arret_demande() -> None:
    """À appeler au début d'une nouvelle session (le drapeau d'une session
    précédente ne doit jamais empêcher une nouvelle de tourner) et à la fin
    d'une séquence d'arrêt réussie."""
    (_dossier_controle() / ARRET_DEMANDE).unlink(missing_ok=True)


PASSAGES = Path(".blink_passages.json")


def marquer(verbe: str) -> None:
    """Note l'heure à laquelle un verbe vient de finir son travail.

    L'interface affiche ces heures, ce qui rend visible d'un coup d'œil une
    boucle qui ne tourne plus."""
    import datetime as dt

    fichier = app_dir() / PASSAGES
    passages = {}
    try:
        passages = json.loads(fichier.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        passages = {}
    passages[verbe] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    try:
        fichier.write_text(json.dumps(passages, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def passages() -> dict:
    """Heure du dernier passage de chaque verbe."""
    try:
        return json.loads((app_dir() / PASSAGES).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


TRAVAIL = Path(".blink_travail.json")
TRAVAIL_TERMINE_VISIBLE = 10


def _fichier_travail(pid: int | None = None) -> Path:
    """Fiche propre à un worker, pour que deux progressions ne s'écrasent pas."""
    pid = os.getpid() if pid is None else int(pid)
    return app_dir() / f"{TRAVAIL.stem}.{pid}{TRAVAIL.suffix}"


@contextlib.contextmanager
def _verrou_travail(cible: Path, attente: float = 0.25):
    """Courte exclusion entre publication et purge, sans sondage de processus.

    Verrou de nico579_commons.atomique, sur le fichier voisin
    « .blink_travail.lock » : il reste en place (le supprimer après
    déverrouillage permettrait à deux processus de verrouiller deux fichiers
    différents au même chemin), et l'OS le libère même si son détenteur
    s'arrête brutalement. BusyError si un autre le tient plus de `attente`.
    """
    from nico579_commons import atomique

    pile = contextlib.ExitStack()
    try:
        pile.enter_context(atomique.verrou_inter_processus(
            cible.parent / TRAVAIL.stem, delai_s=max(0, attente)))
    except TimeoutError as exc:
        raise BusyError(_msg("publication_en_cours")) from exc
    with pile:
        yield


def _ecrire_fiche_travail(cible: Path, etat: dict) -> bool:
    """Remplace une fiche atomiquement, y compris sous antivirus Windows."""
    from nico579_commons import atomique

    temporaire = atomique.chemin_part(cible)
    reussi = False
    try:
        temporaire.write_text(json.dumps(etat, ensure_ascii=False), encoding="utf-8")
        with _verrou_travail(cible):
            atomique.remplacer(temporaire, cible)
        reussi = True
    except (OSError, BusyError):
        pass
    finally:
        try:
            temporaire.unlink(missing_ok=True)
        except OSError:
            pass
    return reussi


def _lire_fiche_travail(cible: Path) -> dict:
    try:
        etat = json.loads(cible.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return etat if isinstance(etat, dict) else {}


def _supprimer_fiche_travail(cible: Path, attendu: dict, attente: float = 0) -> bool:
    """Ne retire que la publication lue, sans pouvoir effacer le tick suivant."""
    try:
        with _verrou_travail(cible, attente=attente):
            if _lire_fiche_travail(cible) == attendu:
                cible.unlink(missing_ok=True)
        return True
    except (OSError, BusyError):
        # La purge peut attendre le prochain polling. Une fiche active ne
        # doit jamais être sacrifiée pour faire disparaître une ancienne fin.
        return False


def travail(quoi: str, fait: float = 0, total: int = 0, cle: str | None = None) -> None:
    """Publie l'avancement du travail en cours, pour qui voudrait le montrer.

    Les verbes tournent dans leurs propres processus : quand l'assemblage part
    d'une boucle de fond, l'interface ne voit rien de sa sortie. Ce fichier est
    le seul point où elle peut apprendre qu'un calcul occupe la machine, et où
    il en est. Écrit à chaque clip, effacé à la fin.

    `quoi` arrive déjà traduit par l'appelant (msg(), langue de la page au
    moment de l'écriture), pour qui le lit sans dictionnaire : serveur,
    journaux, terminal (issue #121, il restait en français). `cle` est
    une étiquette stable, optionnelle, que la page web utilise pour retrouver
    l'équivalent anglais dans son propre dictionnaire (I18N) sans que ce
    fichier n'ait besoin d'en connaître la traduction lui-même - un texte
    inconnu (clé absente, ou clé que la page ne reconnaît pas) reste affiché
    tel quel, jamais une chaîne vide."""
    import datetime as dt
    etat = {"quoi": quoi, "cle": cle, "fait": round(fait, 3), "total": total,
            "pid": os.getpid(),
            "depuis": dt.datetime.now().astimezone().isoformat(timespec="seconds")}
    # Une fiche par PID : download et merge peuvent réellement se chevaucher.
    # Un fichier unique faisait disparaître la barre de téléchargement dès que
    # l'assemblage publiait son propre tick, et fin_travail() de l'un pouvait
    # supprimer la publication fraîche de l'autre entre sa lecture et unlink.
    _ecrire_fiche_travail(_fichier_travail(), etat)


def fin_travail(conserver: float = 0) -> None:
    """Retire notre fiche, ou conserve brièvement son état final affichable.

    Une fin conservée porte ``termine`` : elle n'est donc jamais rendue par
    :func:`travail_en_cours` et ne bloque ni le bouton Actualiser ni un nouveau
    calcul. Elle permet seulement à la sonde web de ne pas manquer un petit
    téléchargement entièrement terminé entre deux interrogations.
    """
    import datetime as dt

    cible = _fichier_travail()
    etat = _lire_fiche_travail(cible)
    if not etat or etat.get("pid") != os.getpid():
        return
    total = etat.get("total") or 0
    fait = etat.get("fait") or 0
    if conserver and total > 0 and fait >= total:
        final = dict(etat, termine=dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                     visible_secondes=max(0, float(conserver)))
        if _ecrire_fiche_travail(cible, final):
            return
        # Sous Windows, un antivirus peut exceptionnellement refuser le
        # replace. Ne surtout pas laisser alors l'ancienne fiche « active »
        # pendant que le worker dort : mieux vaut perdre le N/N terminal que
        # bloquer Actualiser jusqu'à la péremption de quinze minutes.
    _supprimer_fiche_travail(cible, etat, attente=0.25)


def _etats_travail(retirer_conclusion: str | None = None) -> tuple:
    """Renvoie (actifs, terminés encore affichables), en purgeant les périmés."""
    import datetime as dt

    maintenant = dt.datetime.now().astimezone()
    racine = app_dir()
    fichiers = list(racine.glob(f"{TRAVAIL.stem}.*{TRAVAIL.suffix}"))
    # Compatibilité avec une fiche laissée par une version antérieure pendant
    # une mise à jour en place. Les nouvelles écritures utilisent toutes le PID.
    ancienne = racine / TRAVAIL
    if ancienne.exists():
        fichiers.append(ancienne)

    actifs, termines = [], []
    for fichier in fichiers:
        etat = _lire_fiche_travail(fichier)
        perime = not etat
        termine = etat.get("termine") if etat else None
        a_retirer = bool(termine and retirer_conclusion is not None
                        and etat.get("cle") == retirer_conclusion)
        if termine:
            try:
                fini = dt.datetime.fromisoformat(str(termine))
                duree = float(etat.get("visible_secondes", TRAVAIL_TERMINE_VISIBLE))
                perime = (maintenant - fini).total_seconds() > duree or a_retirer
            except (TypeError, ValueError):
                perime = True
            if not perime:
                termines.append(etat)
        elif etat:
            try:
                depuis = dt.datetime.fromisoformat(str(etat.get("depuis")))
                age = (maintenant - depuis).total_seconds()
                pid = int(etat.get("pid") or 0)
            except (TypeError, ValueError):
                perime = True
            else:
                perime = age > 900 or not processus_vivant(pid)
            if not perime:
                actifs.append(etat)
        if perime:
            supprime = _supprimer_fiche_travail(fichier, etat, attente=0.25 if a_retirer else 0)
            if a_retirer and not supprime:
                termines.append(etat)
    return actifs, termines


def effacer_conclusion_travail(cle: str) -> bool:
    _, termines = _etats_travail(retirer_conclusion=cle)
    return not any(etat.get("cle") == cle for etat in termines)


def _priorite_travail(etat: dict, actif: bool) -> tuple:
    """Conclusion de mise à jour, puis téléchargement, puis assemblage."""
    cle = str(etat.get("cle") or "")
    telechargement = cle in ("phase.inventory_clips", "phase.download_clips")
    # actif download > fin download > actif autre > fin autre
    categorie = (4 if actif else 3) if telechargement else (2 if actif else 1)
    if cle == "phase.update_noop":
        categorie = 5
    return categorie, str(etat.get("termine") or etat.get("depuis") or "")


def travail_en_cours() -> dict:
    """Le travail en cours, ou un dictionnaire vide.

    Mêmes garde-fous que les verrous : une marque laissée par un processus mort
    ou trop vieille ne doit pas faire croire à un calcul éternel."""
    actifs, _ = _etats_travail()
    return max(actifs, key=lambda etat: _priorite_travail(etat, True)) if actifs else {}


def travail_affichable() -> dict:
    """Travail actif, ou dernière fin N/N retenue pour la prochaine sonde web."""
    actifs, termines = _etats_travail()
    candidats = [(etat, True) for etat in actifs] + [
        (etat, False) for etat in termines
    ]
    if not candidats:
        return {}
    choisi = dict(max(candidats, key=lambda item: _priorite_travail(*item))[0])
    # Le travail montré peut être un N/N terminal prioritaire alors qu'un
    # assemblage tourne encore derrière. Le navigateur doit distinguer
    # « visible » de « actif » pour ne pas réactiver son bouton à tort.
    choisi["actif"] = bool(actifs)
    return choisi


# I-11 : liste des options qui attendent une valeur, pour ne jamais confondre
# cette valeur avec le début d'un nouveau groupe même si elle porte le même
# texte qu'un verbe (« download --camera watch », « download --camera
# update »...). Tenue ici plutôt que déduite des analyseurs de chaque
# programme : ceux-ci vivent dans des fichiers séparés (blink2video.py,
# merge_daily.py, serve.py, watch.py), que ce découpage précède et ne peut
# pas encore interroger.
_OPTIONS_VALEUR_UNIQUE = frozenset((
    "--hub", "--camera", "--since", "--output", "--from", "--port",
    "--input", "--weekly-output", "--monthly-output", "--normalized-output",
    "--excluded-output", "--timezone", "--date", "--font", "--preset",
    "--crf", "--thumbs", "--usb-loop", "--cloud-loop",
    # Écrit par standard() dans chaque « start » : un hôte de confiance
    # nommé comme un verbe (« watch », « list »...) ouvrait sinon un nouveau
    # groupe, et serve refusait de démarrer faute de valeur (audit du
    # 2026-09-24).
    "--trusted-host",
))
# Options « nargs=+ » : consomment tous les mots qui suivent tant qu'aucun
# ne ressemble à une option (« watch --ignore serve jardin » cible deux
# caméras, dont une nommée comme un verbe).
_OPTIONS_VALEURS_MULTIPLES = frozenset(("--exclude", "--include", "--ignore", "--unignore"))


def _hote_vide_perdu(arguments: list, indice: int) -> bool:
    """Vrai si la valeur vide de --trusted-host manque devant `arguments[indice]`.

    L'assistant de mise à jour de nico579-commons 0.5.0 (blink2video 0.23.0 à
    0.24.0) perd les arguments vides en relançant : « --trusted-host "" watch
    --loop 10 » revenait « --trusted-host watch --loop 10 », et la relève
    devenait l'hôte de serve (vu en vrai le 2026-10-17). Un nom d'hôte ne
    commence jamais par un tiret ; et un hôte nommé comme un verbe (audit I-11)
    est suivi du verbe que standard() place après lui, ou de rien, alors que
    dans la ligne abîmée le verbe est suivi de ses propres options."""
    suivant = arguments[indice]
    if suivant.startswith("-"):
        return True
    return (suivant in VERBES and indice + 1 < len(arguments)
            and arguments[indice + 1] not in VERBES)


def decouper_verbes(arguments) -> list:
    """Découpe « watch --loop download --loop merge » en groupes.

    Chaque nom de verbe connu ouvre un groupe, qui court jusqu'au verbe
    suivant : les options appartiennent donc au verbe qui les précède. C'est ce
    qui permet d'en citer autant qu'on veut, chacun réglé à sa façon.

    Un même verbe peut être cité plusieurs fois, avec des options différentes :
    « download --from usb --loop 10 download --from cloud --loop 1 » suit deux
    sources à deux cadences. La règle inverse, un verbe une seule fois, visait
    des réglages contradictoires ; ceux-là sont complémentaires.

    Lève ValueError si le premier élément n'est pas un verbe, faute de quoi on
    ne saurait pas à qui rattacher les premières options."""
    arguments = list(arguments)
    groupes = []
    indice, total = 0, len(arguments)
    while indice < total:
        element = arguments[indice]
        if element in VERBES:
            groupes.append([element])
            indice += 1
            continue
        if not groupes:
            raise ValueError(_msg("pas_un_verbe", element=element))
        groupes[-1].append(element)
        indice += 1
        if (element == "--trusted-host" and indice < total
                and _hote_vide_perdu(arguments, indice)):
            groupes[-1].append("")
        elif element in _OPTIONS_VALEUR_UNIQUE and indice < total:
            groupes[-1].append(arguments[indice])
            indice += 1
        elif element in _OPTIONS_VALEURS_MULTIPLES:
            while indice < total and not arguments[indice].startswith("-"):
                groupes[-1].append(arguments[indice])
                indice += 1
        elif (element == "--loop" and indice < total
              and arguments[indice].lstrip("-").isdigit()):
            # nargs="?" : --loop seul est valide (cadence par défaut), donc sa
            # valeur n'est consommée que si le mot suivant est bien un nombre.
            groupes[-1].append(arguments[indice])
            indice += 1
    return groupes


def cadence_positive(valeur: str) -> int:
    """Convertit une cadence CLI en entier strictement positif."""
    try:
        minutes = int(valeur)
    except (TypeError, ValueError) as exc:
        raise argparse.ArgumentTypeError(
            _msg("cadence_entiere")
        ) from exc
    if minutes <= 0:
        raise argparse.ArgumentTypeError(
            _msg("cadence_positive")
        )
    return minutes


def jours_non_negatifs(valeur: str) -> int:
    """Convertit un nombre de jours CLI et autorise explicitement zéro."""
    try:
        jours = int(valeur)
    except (TypeError, ValueError) as exc:
        raise argparse.ArgumentTypeError(
            _msg("jours_entier")
        ) from exc
    if jours < 0:
        raise argparse.ArgumentTypeError(
            _msg("jours_positifs")
        )
    return jours


def port_valide(valeur: str) -> int:
    """Convertit un port CLI et refuse les valeurs hors plage TCP/UDP."""
    try:
        port = int(valeur)
    except (TypeError, ValueError) as exc:
        raise argparse.ArgumentTypeError(
            _msg("port_entier")
        ) from exc
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError(
            _msg("port_plage")
        )
    return port


def ajouter_boucle(parser) -> None:
    """Ajoute --loop à un analyseur d'arguments.

    La répétition est une manière de travailler, pas un travail : elle
    s'applique donc à n'importe quel verbe plutôt que d'en constituer un. Écrite
    une seule fois ici, elle se comporte pareil partout."""
    parser.add_argument(
        "--loop", type=cadence_positive, nargs="?", const=10, default=None,
        metavar="MINUTES",
        help=_msg("aide_loop"),
    )


def repeter(travail, minutes, journal=None) -> int:
    """Exécute `travail` une fois, ou indéfiniment si `minutes` est donné.

    Deux défauts de la boucle de fond sont corrigés ici, pour tous les verbes
    qui partagent cette fonction :

    - une erreur transitoire (réseau, ffmpeg, JSON) ne doit pas tuer
      définitivement le worker : seul Ctrl+C doit l'arrêter (I-17) ;
    - l'échéance du prochain tour se calcule depuis l'heure de départ du tour
      courant, sur time.monotonic(), plutôt que de dormir après le travail :
      un tour qui dure plus longtemps que la cadence ne doit pas décaler tous
      les suivants d'autant (O-05)."""
    import time

    if not minutes:
        return int(travail() or 0)
    print(_msg("repetition", minutes=minutes))
    if journal:
        journal(_msg("journal_repetition", minutes=minutes))
    periode = minutes * 60
    try:
        while not arret_demande():
            echeance = time.monotonic() + periode
            try:
                travail()
            except Exception as erreur:
                # Console traduite, journal (fichier de diagnostic) figé dans
                # sa forme technique habituelle comme ses autres entrées ici.
                print(_msg("tour_interrompu", erreur=erreur))
                if journal:
                    journal(_msg("journal_tour_interrompu", erreur=erreur))
            # Sommeil scindé en tranches courtes : sans ça, un arrêt demandé
            # pendant l'attente entre deux tours ne serait vu qu'à l'échéance
            # complète (jusqu'à `minutes` d'attente), pas dans la seconde
            # (revue du 27/08 : arrêt coopératif plutôt qu'un kill externe).
            while not arret_demande():
                reste = echeance - time.monotonic()
                if reste <= 0:
                    break
                time.sleep(min(1.0, reste))
    except KeyboardInterrupt:
        if journal:
            journal(_msg("journal_arret_repetition"))
        print(_msg("arret"))
    else:
        if journal:
            journal("arret demande, sortie propre")
    return 0


def commande_composee(arguments) -> list:
    """Ligne complète passant par le point d'entrée, verbes compris.

    Distincte de self_command, qui vise le programme d'un seul verbe : ici on
    veut que blink lui-même reçoive la suite, puisque c'est lui qui sait lancer
    plusieurs verbes côte à côte."""
    if frozen():
        return [sys.executable, *arguments]
    return [sys.executable, "-u",
            str(Path(__file__).resolve().parent / "blink2video.py"), *arguments]


def self_command(verb: str, *arguments: str) -> list:
    """Ligne de commande pour se relancer sur un autre verbe.

    Le seul endroit du programme qui connaisse la différence entre les deux
    modes d'exécution. Tout le reste appelle self_command et ignore s'il tourne
    depuis des sources ou depuis un exécutable."""
    if frozen():
        return [sys.executable, verb, *arguments]
    if verb not in VERBES:
        raise ValueError(_msg("verbe_inconnu", verbe=verb))
    module = VERBES[verb].module
    base = [sys.executable, "-u",
            str(Path(__file__).resolve().parent / f"{module}.py")]
    # Le point d'entrée attend son verbe comme premier argument positionnel ;
    # les autres programmes sont appelés directement, sans verbe.
    return base + ([verb] if module == ENTREE else []) + list(arguments)
