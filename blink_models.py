"""Modèles et adaptateurs : clips locaux et cloud, identité, chemins.

Extrait de blink2video.py à l'étape 8 (AUDIT-2026-08-13.md, section 20, 8.2).
Ce fichier ne connaît ni le registre (persistance), ni la session (auth) :
il transforme les objets de blinkpy et du cloud en une forme commune que le
reste du programme manipule sans se soucier de la source."""

from __future__ import annotations

import bisect
import collections
import contextlib
import datetime as dt
import hashlib
import json
import math
import re
import unicodedata
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlencode

import runtime

# O-06/8.7/8.8 : blink_registre.py importe ce module pour ses seules fonctions
# de corrélation, y compris pour des verbes (stop, open) qui n'ont besoin ni
# de blinkpy ni d'aiohttp. `Blink` n'est utilisé ici qu'en annotation de type
# (jamais instancié) : le report sous TYPE_CHECKING, combiné à
# `from __future__ import annotations`, évite d'exiger blinkpy installé
# seulement pour importer ce fichier.
if TYPE_CHECKING:
    from blinkpy.blinkpy import Blink

# I-15 : réutilise la même vérification de boîte ftyp que merge_daily plutôt
# que d'en écrire une seconde copie qui dériverait tôt ou tard.
import merge_daily as md

LIBELLES = {
    "fr": {
        "stockage_non_active": "le stockage local n'est pas activé sur ce hub",
        "stockage_non_actif":
            "le stockage local n'est pas actif (clé USB ou carte microSD "
            "absente/non reconnue, ou clips enregistrés dans le cloud)",
        "lecture_manifeste_local": "  Lecture du manifeste du stockage local...",
        "module_occupe_attente":
            "  Module occupé, nouvelle tentative dans {delay} s ({attempt}/{total})...",
        "manifeste_local_absent":
            "Blink n'a pas renvoyé le manifeste du stockage local après "
            "{tentatives} tentatives (module resté occupé)",
        "clips_nom_inconnu":
            "  ! {nombre} clip(s) du stockage local ignoré(s) : nom de caméra "
            "inconnu de blink2video : {noms}.",
        "jours_negatifs": "le nombre de jours doit être positif ou nul",
        "cloud_plafond_securite":
            "  ! [données] Manifeste cloud proche du plafond de sécurité "
            "({plafond} pages) : des clips plus anciens dans la fenêtre "
            "demandée ont peut-être été omis.",
        "cloud_racine_inattendue":
            "  ! [données] Manifeste cloud ignoré : racine JSON inattendue.",
        "cloud_entrees_invalides":
            "  ! [données] {invalides} entrée(s) cloud invalide(s) ignorée(s).",
        "cloud_v4_indisponible":
            "  ! [réseau] Inventaire cloud v4 sans réponse : repli sur l'ancien "
            "manifeste, qui ne liste plus les enregistrements récents "
            "(issue #155).",
        "cloud_v4_plafond":
            "  ! [données] Inventaire cloud v4 arrêté au plafond de sécurité "
            "({pages} pages) : des clips plus anciens de la fenêtre demandée "
            "ont peut-être été omis.",
        "registre_entrees_invalides":
            "  ! [données] {ignores} entrée(s) de registre invalide(s) ignorée(s).",
        "resume_volume": "  {n} clip(s), volume annoncé : environ {volume}",
        "resume_periode": "  Période : {debut} -> {fin}",
        "resume_cameras": "  Caméra(s) : {cameras}",
        "aucun": "aucun",
        "sync_module_introuvable":
            "Sync Module introuvable : {demande!r}. Disponible(s) : {disponibles}.",
        "cat_donnees": "données",
        "cat_reseau": "réseau",
        "cat_http": "HTTP",
        "cat_ecriture": "écriture",
        "cat_media": "média",
        "contenu_indisponible": "contenu indisponible",
        "media_absent": "adresse du média absente",
        "aucune_reponse": "aucune réponse du service Blink",
        "statut_http": "statut HTTP {statut}",
        "statut_http_absent": "statut HTTP absent",
        "reponse_refusee": "réponse refusée ({detail})",
        "reponse_vide": "réponse vide",
        "reponse_tronquee": "réponse tronquée ({recus} octets reçus sur {attendu})",
        "mp4_invalide": "corps reçu, mais MP4 incomplet ou invalide",
        "unite_octet": "o",
        "unite_kibioctet": "Kio",
        "unite_mebioctet": "Mio",
        "unite_gibioctet": "Gio",
        "registre_racine_objet": "la racine JSON doit être un objet",
        "registre_categorie_donnees": "données JSON",
        "registre_categorie_schema": "schéma JSON",
        "registre_illisible": "  ! État incrémental illisible [{categorie}] ; les fichiers existants seront vérifiés.",
        "registre_migration_annulee": "migration v2 annulée : sauvegarde du registre v1 impossible",
        "registre_sauvegarde_non_verifiable": "sauvegarde v1 non vérifiable",
        "registre_format_inconnu": "format inconnu",
        "registre_sauvegarde_invalide": "sauvegarde v1 invalide",
    },
    "en": {
        "stockage_non_active": "local storage is not enabled on this hub",
        "stockage_non_actif":
            "local storage is not active (USB drive or microSD card "
            "missing/not recognized, or clips are stored in the cloud)",
        "lecture_manifeste_local": "  Reading the local storage manifest...",
        "module_occupe_attente":
            "  Module busy, retrying in {delay}s ({attempt}/{total})...",
        "manifeste_local_absent":
            "Blink did not return the local storage manifest after "
            "{tentatives} attempts (module stayed busy)",
        "clips_nom_inconnu":
            "  ! {nombre} local storage clip(s) ignored: camera name "
            "unknown to blink2video: {noms}.",
        "jours_negatifs": "the number of days must be zero or positive",
        "cloud_plafond_securite":
            "  ! [data] Cloud manifest close to the safety cap "
            "({plafond} pages): older clips in the requested window may "
            "have been omitted.",
        "cloud_racine_inattendue":
            "  ! [data] Cloud manifest ignored: unexpected JSON root.",
        "cloud_entrees_invalides":
            "  ! [data] {invalides} invalid cloud entrie(s) ignored.",
        "cloud_v4_indisponible":
            "  ! [network] Cloud v4 inventory gave no answer: falling back to "
            "the old manifest, which no longer lists recent recordings "
            "(issue #155).",
        "cloud_v4_plafond":
            "  ! [data] Cloud v4 inventory stopped at the safety ceiling "
            "({pages} pages): older clips in the requested window may have "
            "been omitted.",
        "registre_entrees_invalides":
            "  ! [data] {ignores} invalid registry entrie(s) ignored.",
        "resume_volume": "  {n} clip(s), reported size: about {volume}",
        "resume_periode": "  Period: {debut} -> {fin}",
        "resume_cameras": "  Camera(s): {cameras}",
        "aucun": "none",
        "sync_module_introuvable":
            "Sync Module not found: {demande!r}. Available: {disponibles}.",
        "cat_donnees": "data",
        "cat_reseau": "network",
        "cat_http": "HTTP",
        "cat_ecriture": "write",
        "cat_media": "media",
        "contenu_indisponible": "unavailable content",
        "media_absent": "missing media address",
        "aucune_reponse": "no response from the Blink service",
        "statut_http": "HTTP status {statut}",
        "statut_http_absent": "no HTTP status",
        "reponse_refusee": "response refused ({detail})",
        "reponse_vide": "empty response",
        "reponse_tronquee": "truncated response ({recus} bytes received out of {attendu})",
        "mp4_invalide": "body received, but MP4 incomplete or invalid",
        "unite_octet": "B",
        "unite_kibioctet": "KiB",
        "unite_mebioctet": "MiB",
        "unite_gibioctet": "GiB",
        "registre_racine_objet": "the JSON root must be an object",
        "registre_categorie_donnees": "JSON data",
        "registre_categorie_schema": "JSON schema",
        "registre_illisible": "  ! Download history unreadable [{categorie}]; existing files will be checked.",
        "registre_migration_annulee": "v2 migration cancelled: could not back up the v1 history",
        "registre_sauvegarde_non_verifiable": "v1 backup could not be verified",
        "registre_format_inconnu": "unknown format",
        "registre_sauvegarde_invalide": "invalid v1 backup",
    },
    "de": {
        "stockage_non_active": "der lokale Speicher ist auf diesem Hub nicht aktiviert",
        "stockage_non_actif": "der lokale Speicher ist nicht aktiv (USB-Stick oder microSD-Karte fehlt oder wird nicht erkannt, oder die Clips liegen in der Cloud)",
        "lecture_manifeste_local": "  Manifest des lokalen Speichers wird gelesen...",
        "module_occupe_attente": "  Modul beschäftigt, neuer Versuch in {delay} s ({attempt}/{total})...",
        "manifeste_local_absent": "Blink hat das Manifest des lokalen Speichers nach {tentatives} Versuchen nicht geliefert (Modul blieb beschäftigt)",
        "clips_nom_inconnu": "  ! {nombre} Clip(s) des lokalen Speichers ignoriert: Kameraname blink2video unbekannt: {noms}.",
        "jours_negatifs": "die Anzahl der Tage muss null oder positiv sein",
        "cloud_plafond_securite": "  ! [Daten] Cloud-Manifest nahe der Sicherheitsgrenze ({plafond} Seiten): ältere Clips im angefragten Zeitraum fehlen möglicherweise.",
        "cloud_racine_inattendue": "  ! [Daten] Cloud-Manifest ignoriert: unerwartete JSON-Wurzel.",
        "cloud_entrees_invalides": "  ! [Daten] {invalides} ungültige(r) Cloud-Eintrag/Einträge ignoriert.",
        "cloud_v4_indisponible": "  ! [Netzwerk] Der Cloud-v4-Bestand hat nicht geantwortet: Rückfall auf das alte Manifest, das neue Aufnahmen nicht mehr auflistet (Issue #155).",
        "cloud_v4_plafond": "  ! [Daten] Cloud-v4-Bestand an der Sicherheitsgrenze angehalten ({pages} Seiten): ältere Clips im angefragten Zeitraum fehlen möglicherweise.",
        "registre_entrees_invalides": "  ! [Daten] {ignores} ungültige(r) Registereintrag/-einträge ignoriert.",
        "resume_volume": "  {n} Clip(s), gemeldete Größe: etwa {volume}",
        "resume_periode": "  Zeitraum: {debut} -> {fin}",
        "resume_cameras": "  Kamera(s): {cameras}",
        "aucun": "keine",
        "sync_module_introuvable": "Sync-Modul nicht gefunden: {demande!r}. Verfügbar: {disponibles}.",
        "cat_donnees": "Daten",
        "cat_reseau": "Netzwerk",
        "cat_http": "HTTP",
        "cat_ecriture": "Schreiben",
        "cat_media": "Medien",
        "contenu_indisponible": "Inhalt nicht verfügbar",
        "media_absent": "Medienadresse fehlt",
        "aucune_reponse": "keine Antwort vom Blink-Dienst",
        "statut_http": "HTTP-Status {statut}",
        "statut_http_absent": "kein HTTP-Status",
        "reponse_refusee": "Antwort abgelehnt ({detail})",
        "reponse_vide": "leere Antwort",
        "reponse_tronquee": "abgeschnittene Antwort ({recus} Bytes von {attendu} empfangen)",
        "mp4_invalide": "Inhalt empfangen, aber MP4 unvollständig oder ungültig",
        "unite_octet": "B",
        "unite_kibioctet": "KiB",
        "unite_mebioctet": "MiB",
        "unite_gibioctet": "GiB",
        "registre_racine_objet": "die JSON-Wurzel muss ein Objekt sein",
        "registre_categorie_donnees": "JSON-Daten",
        "registre_categorie_schema": "JSON-Schema",
        "registre_illisible": "  ! Download-Verlauf nicht lesbar [{categorie}]; vorhandene Dateien werden geprüft.",
        "registre_migration_annulee": "v2-Migration abgebrochen: der v1-Verlauf konnte nicht gesichert werden",
        "registre_sauvegarde_non_verifiable": "v1-Sicherung konnte nicht geprüft werden",
        "registre_format_inconnu": "unbekanntes Format",
        "registre_sauvegarde_invalide": "ungültige v1-Sicherung",
    },
}


def msg(cle: str, **valeurs) -> str:
    return runtime.traduire(LIBELLES, cle, **valeurs)


def _premiere_valeur(*valeurs):
    """Première valeur API présente, sans confondre ``False`` et l'absence."""
    return next((valeur for valeur in valeurs if valeur not in (None, "")), None)


def _booleen_api(valeur) -> bool:
    """Normalise les booléens JSON et leurs rares formes textuelles."""
    if isinstance(valeur, str):
        return valeur.casefold().strip() in {
            "1", "true", "yes", "active", "enabled",
        }
    return bool(valeur)


def _objet_emballe(entree, cle: str) -> tuple[dict, dict]:
    """Retourne l'objet homescreen et son enveloppe éventuelle."""
    enveloppe = entree if isinstance(entree, dict) else {}
    objet = enveloppe.get(cle)
    return (objet if isinstance(objet, dict) else enveloppe), enveloppe


def _noms_reseaux(homescreen: dict) -> dict[str, str]:
    noms = {}
    for entree in homescreen.get("networks") or []:
        reseau, enveloppe = _objet_emballe(entree, "network")
        identifiant = _premiere_valeur(
            reseau.get("id"), reseau.get("network_id"),
            enveloppe.get("id"), enveloppe.get("network_id"),
        )
        nom = _premiere_valeur(reseau.get("name"), enveloppe.get("name"))
        if identifiant is not None and nom is not None:
            noms[str(identifiant)] = str(nom).strip()
    return noms


def _noms_cameras(homescreen: dict, network_id) -> list[str]:
    """Noms du réseau, nécessaires au parseur de manifeste de blinkpy."""
    noms = []
    for groupe in ("cameras", "owls", "doorbells"):
        for entree in homescreen.get(groupe) or []:
            appareil, enveloppe = _objet_emballe(entree, "device")
            reseau = _premiere_valeur(
                appareil.get("network_id"), appareil.get("network"),
                enveloppe.get("network_id"), enveloppe.get("network"),
            )
            nom = _premiere_valeur(appareil.get("name"), enveloppe.get("name"))
            if nom is not None and str(reseau) == str(network_id):
                noms.append(str(nom).strip())
    return noms


def _modules_homescreen(blink: Blink) -> list:
    """Adapte les vrais Sync Modules annoncés par le homescreen.

    blinkpy 0.25.9 découvre encore les réseaux et modules avec deux endpoints
    historiques. Un appareil autonome (Mini/Doorbell) peut alors occuper
    ``blink.sync`` avec son propre identifiant, tandis que le véritable module
    de stockage est pourtant présent dans ``homescreen["sync_modules"]``. Le
    manifeste exige l'ID de ce dernier. On construit donc, sans appel réseau,
    la même surface ``BlinkSyncModule`` à partir de la réponse déjà reçue.
    """
    homescreen = getattr(blink, "homescreen", None)
    if not isinstance(homescreen, dict):
        return []
    entrees = homescreen.get("sync_modules")
    if not isinstance(entrees, (list, tuple)):
        return []

    existants = list((getattr(blink, "sync", None) or {}).items())
    noms_reseaux = _noms_reseaux(homescreen)
    modules = []
    identites_vues = set()

    for entree in entrees:
        module, enveloppe = _objet_emballe(entree, "sync_module")
        sync_id = _premiere_valeur(
            module.get("id"), module.get("sync_module_id"),
            enveloppe.get("id"), enveloppe.get("sync_module_id"),
        )
        network_id = _premiere_valeur(
            module.get("network_id"), module.get("network"),
            enveloppe.get("network_id"), enveloppe.get("network"),
        )
        identite = (str(network_id), str(sync_id))
        if sync_id is None or network_id is None or identite in identites_vues:
            continue
        identites_vues.add(identite)

        nom_module = _premiere_valeur(module.get("name"), enveloppe.get("name"))
        nom = noms_reseaux.get(str(network_id)) or str(
            nom_module or network_id
        ).strip()

        # Réutiliser l'objet normal de blinkpy quand il porte déjà le bon ID.
        # Un objet sans ID est aussi le BlinkSyncModule créé avant l'échec de
        # l'ancien endpoint. En revanche, un ID différent sur le même réseau
        # appartient à une Mini/Doorbell : ne jamais le transformer en XR.
        sync = next(
            (objet for _cle, objet in existants
             if str(getattr(objet, "network_id", "")) == str(network_id)
             and str(getattr(objet, "sync_id", "")) == str(sync_id)),
            None,
        )
        if sync is None:
            sync = next(
                (objet for _cle, objet in existants
                 if str(getattr(objet, "network_id", "")) == str(network_id)
                 and getattr(objet, "sync_id", None) in (None, "")),
                None,
            )
        if sync is None:
            # Import tardif : les commandes hors-ligne (stop/open/merge) doivent
            # continuer à importer blink_models sans exiger blinkpy.
            from blinkpy.sync_module import BlinkSyncModule

            sync = BlinkSyncModule(blink, nom, str(network_id), [])

        sync.sync_id = sync_id
        sync.network_id = str(network_id)
        sync.name = nom
        sync.summary = module
        sync.serial = _premiere_valeur(
            module.get("serial"), enveloppe.get("serial"),
            getattr(sync, "serial", None),
        )
        sync.status = _premiere_valeur(
            module.get("status"), enveloppe.get("status"),
            getattr(sync, "status", None),
        )
        sync._version = _premiere_valeur(
            module.get("fw_version"), enveloppe.get("fw_version"),
            getattr(sync, "_version", None),
        )

        stockage = sync._local_storage
        enabled = _premiere_valeur(
            module.get("local_storage_enabled"),
            enveloppe.get("local_storage_enabled"),
        )
        compatible = _premiere_valeur(
            module.get("local_storage_compatible"),
            enveloppe.get("local_storage_compatible"),
        )
        status = _premiere_valeur(
            module.get("local_storage_status"),
            enveloppe.get("local_storage_status"),
        )
        if enabled is not None:
            stockage["enabled"] = _booleen_api(enabled)
        if status is not None:
            stockage["status"] = _booleen_api(status)
        if compatible is not None:
            stockage["compatible"] = _booleen_api(compatible)
        elif stockage.get("enabled") or stockage.get("status"):
            # Un stockage déclaré actif établit sa compatibilité même si la
            # réponse API a omis le champ redondant ``compatible``.
            stockage["compatible"] = True

        from blinkpy.helpers.util import to_alphanumeric

        camera_names = set(_noms_cameras(homescreen, network_id))
        # Replis pour les variantes de homescreen qui omettent un groupe mais
        # que blinkpy a déjà réussi à instancier par une autre route.
        for camera_name, camera in (getattr(blink, "cameras", None) or {}).items():
            camera_network = getattr(camera, "network_id", None)
            if camera_network is None:
                camera_network = getattr(
                    getattr(camera, "sync", None), "network_id", None,
                )
            if str(camera_network) == str(network_id):
                camera_names.add(str(camera_name).strip())
        for _existing_name, existing in existants:
            if str(getattr(existing, "network_id", "")) != str(network_id):
                continue
            camera_names.update(
                str(camera_name).strip()
                for camera_name in (getattr(existing, "cameras", None) or {})
            )

        for camera_name in camera_names:
            sync._names_table[to_alphanumeric(camera_name)] = camera_name

        alias = {nom}
        if nom_module is not None:
            alias.add(str(nom_module).strip())
        sync._blink2video_hub_names = alias
        modules.append((nom, sync))

    return modules


def select_sync_modules(blink: Blink, requested_name: str | None):
    """Sélectionne tous les hubs, ou celui demandé par son nom."""
    # Le homescreen est l'inventaire moderne et contient l'ID matériel requis
    # par l'API de stockage local. Repli sur blink.sync pour les anciennes
    # réponses et pour conserver le comportement historique des tests/clients.
    modules = _modules_homescreen(blink) or list(
        (getattr(blink, "sync", None) or {}).items()
    )
    if not requested_name:
        return modules

    demande = requested_name.casefold().strip()
    selected = [
        (name, sync)
        for name, sync in modules
        if demande in {
            str(alias).casefold().strip()
            for alias in getattr(sync, "_blink2video_hub_names", {name})
        }
    ]
    if not selected:
        available = ", ".join(name for name, _ in modules) or msg("aucun")
        raise ValueError(msg("sync_module_introuvable", demande=requested_name,
                             disponibles=available))
    return selected


# Le Sync Module écrit le nom de chaque caméra en ASCII dans son manifeste et
# sur la clé USB : « 1-Haustür » devient « 1Haustr » (issue #55, noms de
# fichiers relevés sur une vraie clé). blinkpy cherche ce nom dans une table
# construite avec ``re.sub(r"\W+", "", nom)``, où ``\W`` de Python 3 garde les
# lettres accentuées (« 1Haustür ») : aucune correspondance, et le clip est
# jeté sans une ligne de journal. Les caméras dont le nom a un accent ou un
# umlaut (« Séjour », « Bébé », « Küche ») ne voyaient jamais leurs clips USB.
_TRANSLITTERATION = str.maketrans({
    "ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss", "Ä": "Ae", "Ö": "Oe", "Ü": "Ue",
    "æ": "ae", "Æ": "Ae", "œ": "oe", "Œ": "Oe", "ø": "o", "Ø": "O",
})


def _formes_nom_manifeste(nom: str) -> set:
    """Formes ASCII sous lesquelles le Sync Module peut écrire ce nom.

    Règle exacte du module inconnue (la seule observation est la suppression
    de « ü ») : on garde les trois transformations plausibles, lettre
    supprimée, lettre sans accent (NFKD) et translittération allemande."""
    formes = set()
    for variante in (
        nom,
        unicodedata.normalize("NFKD", nom),
        nom.translate(_TRANSLITTERATION),
    ):
        # « _ » reste : ``\W`` de blinkpy le garde aussi, comme pour tout nom
        # déjà ASCII (la clé d'origine ne change pas).
        forme = re.sub(r"[^A-Za-z0-9_]+", "", variante)
        if forme:
            formes.add(forme)
    return formes


def _completer_table_noms(sync) -> None:
    """Ajoute à la table de blinkpy les formes ASCII des noms de caméras.

    Une forme qui désignerait deux caméras différentes n'est jamais ajoutée :
    mieux vaut un clip signalé comme inconnu qu'attribué à la mauvaise caméra
    (son nom en fait le dossier). Une clé déjà présente n'est jamais écrasée."""
    table = sync._names_table
    candidats = collections.defaultdict(set)
    for nom in {str(propre).strip() for propre in table.values()}:
        for forme in _formes_nom_manifeste(nom):
            candidats[forme].add(nom)
    for forme, noms in candidats.items():
        if len(noms) == 1 and forme not in table:
            table[forme] = next(iter(noms))


async def read_local_manifest(sync) -> list:
    """Demande au Sync Module la liste à jour de ses clips locaux."""
    import asyncio

    storage = sync._local_storage  # blinkpy n'expose pas encore d'accesseur public.
    # Un vrai Sync Module XR avec microSD active annonce
    # ``compatible=false, enabled=true, status=active``. Le premier drapeau
    # décrit donc une compatibilité historique (notamment USB), pas la capacité
    # opérationnelle à lire le manifeste XR. blinkpy ne bloque lui-même que sur
    # ``status`` : un stockage actif est la preuve la plus forte et doit primer.
    if not sync.local_storage and not storage.get("enabled"):
        raise RuntimeError(msg("stockage_non_active"))
    if not sync.local_storage:
        raise RuntimeError(msg("stockage_non_actif"))

    print(msg("lecture_manifeste_local"))
    # Le Sync Module ne traite qu'une commande à la fois et répond « System is
    # busy » (code 307) tant qu'il n'a pas fini la précédente : un direct qui
    # vient de se fermer, ou une autre demande de manifeste, suffisent. Ce
    # refus est temporaire, pas une panne, d'où la reprise avec une attente qui
    # s'allonge plutôt qu'un abandon immédiat.
    delays = (3, 8, 15, 25)
    _completer_table_noms(sync)
    inconnus = collections.Counter()
    # blinkpy jette sans rien dire un clip dont le nom de caméra n'est pas dans
    # sa table : on relève ces noms au passage de la réponse brute, pour les
    # signaler. Attribut d'instance posé puis retiré, la classe reste intacte.
    avait = "poll_local_storage_manifest" in vars(sync)
    original = sync.poll_local_storage_manifest

    async def sonder(*args, **kwargs):
        reponse = await original(*args, **kwargs)
        try:
            for clip in reponse.get("clips") or []:
                nom = clip.get("camera_name")
                if nom not in sync._names_table:
                    inconnus[str(nom)] += 1
        except (AttributeError, TypeError):
            pass
        return reponse

    sync.poll_local_storage_manifest = sonder
    try:
        for attempt, delay in enumerate((*delays, None), start=1):
            inconnus.clear()
            if await sync.update_local_storage_manifest():
                if inconnus:
                    print(msg("clips_nom_inconnu", nombre=sum(inconnus.values()),
                              noms=", ".join(f"« {n} »" for n in sorted(inconnus))))
                return list(storage["manifest"])
            if delay is None:
                break
            print(msg("module_occupe_attente", delay=delay, attempt=attempt,
                      total=len(delays)))
            await asyncio.sleep(delay)
    finally:
        if avait:
            sync.poll_local_storage_manifest = original
        else:
            del sync.poll_local_storage_manifest

    raise RuntimeError(msg("manifeste_local_absent", tentatives=len(delays) + 1))


# Silence toléré pendant un transfert de média cloud, en secondes. On borne le
# silence et non la durée totale : un clip lourd sur une ligne lente doit aller
# au bout tant que les octets arrivent, une connexion figée doit tomber.
SILENCE_MEDIA_CLOUD = 60


async def demander_media_cloud(blink: Blink, adresse: str):
    """GET d'un média cloud avec un délai adapté au transfert (issue #139).

    ``Blink.do_http_get`` de blinkpy 0.25.9 demande ``TIMEOUT_MEDIA`` (90 s),
    mais ``api.http_get`` ne transmet pas ce paramètre : la requête part avec
    le délai total des appels JSON, 10 s. aiohttp applique ce délai total à la
    lecture du corps : tout clip dont le transfert dépasse 10 s était coupé en
    ``TimeoutError``, puis retenté à chaque tour. On passe donc par
    ``Auth.query``, le même chemin que blinkpy (rafraîchissement du jeton
    compris), en lui donnant enfin un délai.

    L'inventaire v4 donne déjà une URL absolue, orientée vers le centre de
    données du compte (``https://rest-<tier>.immedia-semi.com/api/v4/...``) :
    la préfixer par l'hôte de l'API produirait une adresse invalide. Seul
    l'ancien manifeste, lui, fournit un chemin relatif (issue #155)."""
    from aiohttp import ClientTimeout

    delai = ClientTimeout(
        total=None, sock_connect=SILENCE_MEDIA_CLOUD, sock_read=SILENCE_MEDIA_CLOUD,
    )
    adresse = str(adresse)
    url = (
        adresse if adresse.startswith(("http://", "https://"))
        else f"{blink.urls.base_url}{adresse}"
    )
    return await blink.auth.query(
        url=url, headers=blink.auth.header,
        reqtype="get", stream=True, json_resp=False, timeout=delai,
    )


async def taille_media_cloud(blink: Blink, adresse) -> int | None:
    """Taille annoncée d'un média cloud, sans en lire le corps (issue #159).

    blinkpy ne sait pas faire de requête HEAD : on ouvre le média en flux,
    comme pour le télécharger, on lit ``Content-Length`` puis on ferme la
    connexion. ``None`` pour toute réponse qui ne donne pas une taille sûre."""
    if not adresse:
        return None
    try:
        reponse = await demander_media_cloud(blink, adresse)
    except Exception:
        return None
    if reponse is None:
        return None
    try:
        statut = getattr(reponse, "status", None)
        if not isinstance(statut, int) or not 200 <= statut < 300:
            return None
        taille = getattr(reponse, "content_length", None)
        if taille is None:
            entetes = getattr(reponse, "headers", None) or {}
            taille = entetes.get("Content-Length")
        taille = int(taille)
        return taille if taille > 0 else None
    except (TypeError, ValueError):
        return None
    finally:
        fermer = getattr(reponse, "close", None)
        if callable(fermer):
            with contextlib.suppress(Exception):
                fermer()


# Langue demandée pour les descriptions IA de Blink (issue #181) : sans
# en-tête, Blink répond en anglais ; avec « de-DE,de;q=0.9 », en allemand
# (essai de MarkusKress). Même forme pour chaque langue de la page.
LANGUES_DESCRIPTION_IA = {
    "fr": "fr-FR,fr;q=0.9",
    "en": "en-US,en;q=0.9",
    "de": "de-DE,de;q=0.9",
}

# Un texte sans fin venu du serveur ne doit pas gonfler le registre ni la page.
LONGUEUR_MAX_TEXTE_IA = 2000


def _texte_ia(valeur) -> str:
    return valeur.strip()[:LONGUEUR_MAX_TEXTE_IA] if isinstance(valeur, str) else ""


def description_ia(clip) -> dict | None:
    """Ce que l'IA de Blink dit d'un clip cloud, ou None s'il n'en dit rien.

    Lu dans l'entrée v4 brute (``clip.raw``) : ``ai_vd`` porte la description
    courte et complète, ``cv_detection`` les objets reconnus, et
    ``unusual_activity`` le signalement d'un événement inhabituel. Sans
    forfait IA, ces champs manquent ou sont vides ; un clip USB n'a pas
    d'entrée brute du tout. Chaque champ est vérifié à part : une forme
    inattendue en écarte un sans faire perdre les autres (issue #181)."""
    brut = getattr(clip, "raw", None)
    if not isinstance(brut, dict):
        return None
    vd = brut.get("ai_vd") if isinstance(brut.get("ai_vd"), dict) else {}
    courte = _texte_ia(vd.get("short_description"))
    complete = _texte_ia(vd.get("full_description"))
    detections = brut.get("cv_detection")
    detections = [
        d.strip() for d in detections if isinstance(d, str) and d.strip()
    ] if isinstance(detections, list) else []
    inhabituel = brut.get("unusual_activity")
    inhabituel = inhabituel if isinstance(inhabituel, dict) else {}
    drapeau = inhabituel.get("is_unusual")
    drapeau = drapeau if isinstance(drapeau, bool) else None
    if not (courte or complete or detections or drapeau is not None):
        return None
    return {
        "short": courte or complete,
        "full": complete or courte,
        "detections": detections,
        "unusual": drapeau,
        "unusual_description": _texte_ia(inhabituel.get("description")),
    }


class CloudClip:
    """Un clip du cloud, présenté comme ceux du stockage local.

    Même surface que les objets de blinkpy : un nom de caméra, un instant, un
    identifiant. Le reste de la chaîne, identité, nom de fichier, registre,
    normalisation, ignore donc d'où vient l'enregistrement, et c'est le but :
    une seule archive, quelle que soit la source."""

    # Inventaire d'origine : « v4 » pour /api/v4/.../media, dont les
    # identifiants diffèrent de ceux de l'ancien manifeste (issue #159).
    inventaire = "v1"

    def __init__(self, entree: dict):
        self.raw = entree
        self.name = str(entree.get("device_name") or "").strip() or "camera"
        self.id = entree.get("id")
        self.created_at = dt.datetime.fromisoformat(str(entree["created_at"]))
        self.address = entree.get("media")
        self.network_id = entree.get("network_id")
        self.device_id = (
            entree.get("device_id") or entree.get("camera_id")
        )
        self.download_issue = None

    async def download_to(self, blink: Blink, target: Path) -> bool:
        """Diffuse le média vers le fichier temporaire choisi par l'appelant."""
        self.download_issue = None
        target.unlink(missing_ok=True)
        if not self.address:
            self.download_issue = (msg("cat_donnees"), msg("media_absent"))
            return False
        try:
            reponse = await demander_media_cloud(blink, self.address)
            if reponse is None:
                self.download_issue = (msg("cat_reseau"), msg("aucune_reponse"))
                return False
            statut = getattr(reponse, "status", None)
            if not isinstance(statut, int) or not 200 <= statut < 300:
                detail = (msg("statut_http", statut=statut) if isinstance(statut, int)
                          else msg("statut_http_absent"))
                self.download_issue = (msg("cat_http"), msg("reponse_refusee", detail=detail))
                with contextlib.suppress(Exception):
                    await reponse.read()
                return False

            runtime.creer_sous_sorties(target.parent)
            recus = 0
            flux = getattr(reponse, "content", None)
            iter_chunked = getattr(flux, "iter_chunked", None)
            if callable(iter_chunked):
                # aiohttp décompresse éventuellement à la volée ; la taille
                # du bloc borne donc la mémoire sans présumer du Content-Length.
                with target.open("wb") as destination:
                    async for bloc in iter_chunked(256 * 1024):
                        if bloc:
                            destination.write(bloc)
                            recus += len(bloc)
            else:
                # Compatibilité avec les réponses minimales de blinkpy et les
                # doubles de tests qui n'exposent que ``read()``.
                contenu = await reponse.read()
                with target.open("wb") as destination:
                    destination.write(contenu)
                recus = len(contenu)

            if recus == 0:
                self.download_issue = (msg("cat_http"), msg("reponse_vide"))
                return False

            entetes = getattr(reponse, "headers", None)
            encodage = entetes.get("Content-Encoding") if entetes is not None else None
            longueur = entetes.get("Content-Length") if entetes is not None else None
            if not encodage and longueur is not None:
                try:
                    attendu = int(longueur)
                except (TypeError, ValueError):
                    attendu = None
                if attendu is not None and attendu >= 0 and recus != attendu:
                    self.download_issue = (
                        msg("cat_donnees"),
                        msg("reponse_tronquee", recus=recus, attendu=attendu),
                    )
                    return False

            # Contrôle structurel peu coûteux ici ; l'appelant effectue la
            # lecture approfondie avant le renommage atomique et la suppression.
            if not md.valid_mp4(target):
                self.download_issue = (msg("cat_donnees"), msg("mp4_invalide"))
                return False
            return True
        except Exception as erreur:
            from aiohttp import ClientError

            # Depuis Python 3.10, TimeoutError hérite d'OSError, comme les
            # erreurs de connexion d'aiohttp : un délai dépassé s'affichait
            # « écriture » alors que le disque n'y était pour rien (#139).
            disque = isinstance(erreur, OSError) and not isinstance(
                erreur, (TimeoutError, ConnectionError, ClientError))
            categorie = msg("cat_ecriture") if disque else msg("cat_reseau")
            self.download_issue = (categorie, type(erreur).__name__)
            return False
        finally:
            if self.download_issue is not None:
                with contextlib.suppress(OSError):
                    target.unlink(missing_ok=True)

    async def delete_video(self, blink: Blink) -> bool:
        """Supprime ce clip du cloud de l'abonnement (issue GitHub #1).

        Endpoint non documenté par blinkpy (aucune méthode équivalente côté
        cloud), identifié et vérifié manuellement contre le compte réel :
        POST /api/v1/accounts/{account_id}/media/delete avec la liste des
        identifiants à supprimer. Le code de retour 711 est la confirmation
        du service ; tout le reste (erreur réseau, code différent) compte
        comme un échec plutôt qu'un succès supposé."""
        url = f"{blink.urls.base_url}/api/v1/accounts/{blink.account_id}/media/delete"
        try:
            resultat = await blink.auth.query(
                url=url, headers=blink.auth.header, reqtype="post",
                data=json.dumps({"media_list": [self.id]}),
            )
        except Exception:
            return False
        return isinstance(resultat, dict) and resultat.get("code") == 711


# get_videos_metadata (blinkpy) boucle `for page in range(1, stop)` et
# s'arrête déjà de lui-même dès qu'une page revient vide - `stop` n'est donc
# qu'un plafond de sécurité, pas la pagination réelle. Fixé à 20 (19 pages,
# ~25 éléments chacune, soit environ 475 clips), il agissait en pratique
# comme une troncature silencieuse : un compte actif multi-caméras peut
# dépasser ce volume en 30 jours, les clips les plus anciens de la fenêtre
# n'étant alors jamais vus (revue de code du 0eab463, bug #6). 400 laisse une
# marge considérable (~10 000 clips) pour un usage réel quelconque, tout en
# restant une valeur finie plutôt que de retirer toute protection.
PLAFOND_PAGES_CLOUD = 400
# Même garde-fou pour la pagination v4, dont une page porte 200 entrées
# (60 pages ≈ 12 000 clips). La fenêtre demandée borne déjà la lecture ; ce
# plafond n'existe que pour le cas où Blink renverrait sans fin la même page.
PLAFOND_PAGES_CLOUD_V4 = 60


async def read_cloud_manifest(blink: Blink, since_days: int | None) -> list:
    """Inventaire des clips conservés dans le cloud de l'abonnement Blink.

    Distinct du manifeste local, et indépendant du Sync Module : c'est le compte
    qui répond, pas le module. Un abonnement ne couvrant qu'une partie des
    caméras, les deux inventaires ne se recouvrent que partiellement, d'où le
    rapprochement fait plus loin plutôt qu'un choix de source.

    Depuis le 23/11/2026, ``/api/v1/accounts/<compte>/media/changed`` répond
    toujours HTTP 200 mais ne liste plus les enregistrements récents (issues
    GitHub blinkpy #1354 et blink2video #155) : l'inventaire v4 est la source.
    L'ancien manifeste reste le repli quand v4 n'a pas répondu du tout - un
    compte plus ancien, ou un blinkpy plus ancien, peut ne pas le servir."""
    jours = 30 if since_days is None else since_days
    if jours < 0:
        raise ValueError(msg("jours_negatifs"))
    depuis = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=jours)
    brutes = await read_cloud_manifest_v4(blink, depuis)
    if brutes is None:
        print(msg("cloud_v4_indisponible"))
        return await read_cloud_manifest_v1(blink, jours)
    clips = []
    invalides = 0
    for entree in brutes:
        if not isinstance(entree, dict):
            invalides += 1
            continue
        instant = _instant_entree(entree)
        if instant is None:
            invalides += 1
            continue
        # Une page v4 est gardée tant qu'un de ses clips est dans la fenêtre
        # (la pagination n'est pas strictement triée à ses frontières) ; ses
        # clips trop anciens, eux, sont écartés ici.
        if instant < depuis:
            continue
        # Un média supprimé reste listé, marqué comme tel ; un média partiel est
        # un enregistrement encore en cours d'écriture côté Blink.
        if entree.get("deleted") or entree.get("partial"):
            continue
        if str(entree.get("type") or "video") != "video":
            continue
        # Sans URL de média, rien à télécharger : blinkpy écarte aussi ces
        # entrées de la réponse POST (``_request_clip_page``).
        if not entree.get("media"):
            continue
        try:
            clip = CloudClip(entree)
        except (KeyError, TypeError, ValueError):
            invalides += 1
            continue
        clip.inventaire = "v4"
        clips.append(clip)
    if invalides:
        print(msg("cloud_entrees_invalides", invalides=invalides))
    return clips


async def read_cloud_manifest_v4(blink: Blink, depuis: dt.datetime) -> list | None:
    """Inventaire v4, seul à renvoyer encore les enregistrements récents.

    ``/api/v4/accounts/<compte>/media`` liste du plus récent au plus ancien,
    paginé par ``pagination_key`` (200 entrées par page). Les entrées gardent
    les champs connus (``created_at``, ``device_name``, ``deleted``, ``type``,
    ``media``), avec un ``id`` désormais 64 bits et une URL de média absolue
    (voir ``demander_media_cloud``).

    Retourne ``None`` quand aucune page exploitable n'a été lue : l'appelant
    sait alors qu'il n'a rien vu, et non qu'il a tout vu. Une page perdue en
    cours de route laisse la liste partielle - la passe suivante reprendra ce
    qui manque, comme pour tout inventaire interrompu."""
    requete = getattr(getattr(blink, "auth", None), "query", None)
    base = getattr(getattr(blink, "urls", None), "base_url", None)
    compte = getattr(blink, "account_id", None)
    if not callable(requete) or not base or compte in (None, ""):
        # Un objet Blink qui ne peut pas encore parler v4 (double de test,
        # blinkpy plus ancien) : le demandant saura qu'il n'a rien vu.
        return None
    url = f"{base}/api/v4/accounts/{compte}/media"
    # Une copie : l'en-tête de la session blinkpy sert à tous ses autres
    # appels, il ne doit pas hériter de la langue de celui-ci.
    entetes = dict(getattr(blink.auth, "header", None) or {})
    entetes["Accept-Language"] = LANGUES_DESCRIPTION_IA.get(
        runtime.lire_langue(), LANGUES_DESCRIPTION_IA["en"])
    # Un POST avec ``start_time``, comme ``_request_media_page`` de blinkpy
    # 0.26.0 : Blink ne joint la description IA (``ai_vd``) et le signalement
    # ``unusual_activity`` qu'à cette forme. Le GET sans ``start_time`` rendait
    # les mêmes clips, ``cv_detection`` compris, mais aucun texte (issue #181).
    debut = depuis.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S%z")
    brutes = []
    cle = None
    cles_vues = set()
    for _ in range(PLAFOND_PAGES_CLOUD_V4):
        parametres = {"start_time": debut}
        if cle is not None:
            parametres["pagination_key"] = cle
        page = await requete(
            url=f"{url}?{urlencode(parametres)}",
            headers=entetes, reqtype="post",
        )
        if not isinstance(page, dict):
            return brutes or None
        medias = page.get("media")
        if not isinstance(medias, list):
            # Réponse sans liste (corps d'erreur rendu en JSON, schéma
            # inattendu) : sur la première page, c'est une absence de réponse
            # et le repli v1 s'applique ; plus loin, on garde ce qui est lu.
            return brutes or None
        if not medias:
            return brutes
        brutes += [m for m in medias if isinstance(m, dict)]
        instants = [_instant_entree(m) for m in medias]
        if all(instant is not None and instant < depuis for instant in instants):
            # Page entière hors fenêtre : les suivantes sont plus anciennes.
            return brutes
        suivante = page.get("pagination_key")
        if not suivante or suivante in cles_vues:
            # Garde-fou : une clé absente ou qui se répéterait bouclerait.
            return brutes
        cles_vues.add(suivante)
        cle = suivante
    print(msg("cloud_v4_plafond", pages=PLAFOND_PAGES_CLOUD_V4))
    return brutes


def _instant_entree(entree: dict) -> dt.datetime | None:
    """Horodatage UTC d'une entrée de manifeste, ``None`` si illisible."""
    try:
        instant = dt.datetime.fromisoformat(str(entree["created_at"]))
    except (KeyError, TypeError, ValueError):
        return None
    return instant if instant.tzinfo else instant.replace(tzinfo=dt.timezone.utc)


async def read_cloud_manifest_v1(blink: Blink, jours: int) -> list:
    """Ancien inventaire ``media/changed``, conservé comme repli (issue #155)."""
    depuis = dt.datetime.now() - dt.timedelta(days=jours)
    entrees = await blink.get_videos_metadata(
        since=depuis.strftime("%Y/%m/%d %H:%M:%S"), stop=PLAFOND_PAGES_CLOUD
    )
    if isinstance(entrees, (list, tuple)) and len(entrees) >= (PLAFOND_PAGES_CLOUD - 3) * 20:
        # Compte proche du plafond : impossible de savoir depuis ici si la
        # dernière page était vide (fin réelle) ou si le plafond a coupé une
        # pagination encore active - signalé plutôt que tranché en silence.
        print(msg("cloud_plafond_securite", plafond=PLAFOND_PAGES_CLOUD))
    if entrees is None:
        return []
    if not isinstance(entrees, (list, tuple)):
        print(msg("cloud_racine_inattendue"))
        return []
    clips = []
    invalides = 0
    for entree in entrees:
        if not isinstance(entree, dict):
            invalides += 1
            continue
        # Un média supprimé reste listé, marqué comme tel ; un média partiel est
        # un enregistrement encore en cours d'écriture côté Blink.
        if entree.get("deleted") or entree.get("partial"):
            continue
        if str(entree.get("type") or "video") != "video":
            continue
        try:
            clips.append(CloudClip(entree))
        except (KeyError, TypeError, ValueError):
            invalides += 1
    if invalides:
        print(msg("cloud_entrees_invalides", invalides=invalides))
    return clips


def _identifiant_reseau(clip, sync=None) -> str:
    """Retourne le réseau immuable quand l'API l'expose."""
    valeur = getattr(clip, "network_id", None)
    if valeur in (None, "") and sync is not None:
        valeur = getattr(sync, "network_id", None)
    return str(valeur or "")


def _identifiant_camera(clip) -> str:
    """Retourne l'identifiant matériel, absent des objets USB blinkpy 0.25."""
    for attribut in ("device_id", "camera_id"):
        valeur = getattr(clip, attribut, None)
        if valeur not in (None, ""):
            return str(valeur)
    brut = getattr(clip, "raw", None)
    if isinstance(brut, dict):
        for cle in ("device_id", "camera_id"):
            if brut.get(cle) not in (None, ""):
                return str(brut[cle])
    return ""


def _meme_camera(gauche, droite, sync_gauche=None, sync_droite=None) -> bool:
    """Compare deux caméras sans confondre deux réseaux explicites."""
    reseau_gauche = _identifiant_reseau(gauche, sync_gauche)
    reseau_droite = _identifiant_reseau(droite, sync_droite)
    if reseau_gauche and reseau_droite and reseau_gauche != reseau_droite:
        return False

    camera_gauche = _identifiant_camera(gauche)
    camera_droite = _identifiant_camera(droite)
    if camera_gauche and camera_droite:
        return camera_gauche == camera_droite

    # blinkpy 0.25 n'expose ni device_id ni network_id sur certains objets USB.
    # Dans ce seul cas, le nom API original (jamais le nom de chemin assaini)
    # reste le meilleur signal disponible pour rapprocher USB et cloud.
    # .strip() : un objet USB peut porter un espace parasite en tête/fin
    # (CloudClip.__init__ le fait déjà pour son propre côté) - sans lui, cet
    # espace suffit à faire échouer l'appariement USB/cloud d'un même clip.
    return str(gauche.name).strip().casefold() == str(droite.name).strip().casefold()


def _apparier_evenements(locaux: list, distants: list, tolerance: int = 2, *,
                         priorites_locaux=None, compatibles=None) -> list:
    """Retourne un appariement maximal ``(local, distant)`` déterministe."""
    if tolerance < 0 or not locaux or not distants:
        return []

    # L'index temporel réduit le graphe aux seuls voisins dans la fenêtre. Les
    # listes d'adjacence sont ensuite ordonnées par écart puis par index afin
    # que deux exécutions sur les mêmes manifestes rendent les mêmes paires.
    marge = dt.timedelta(seconds=tolerance)
    locaux_ordonnes = sorted(
        (clip_datetime_utc(local), indice)
        for indice, local in enumerate(locaux)
    )
    instants_locaux = [instant for instant, _ in locaux_ordonnes]
    priorites = priorites_locaux or [0] * len(locaux)
    meme_camera = compatibles or _meme_camera
    voisinages = [[] for _ in distants]
    for indice_distant, distant in enumerate(distants):
        instant_cloud = clip_datetime_utc(distant)
        debut = bisect.bisect_left(instants_locaux, instant_cloud - marge)
        fin = bisect.bisect_right(instants_locaux, instant_cloud + marge)
        for position in range(debut, fin):
            instant_local, indice_local = locaux_ordonnes[position]
            local = locaux[indice_local]
            if not meme_camera(local, distant):
                continue
            ecart = abs((instant_local - instant_cloud).total_seconds())
            voisinages[indice_distant].append(
                (priorites[indice_local], ecart, indice_local)
            )
        voisinages[indice_distant].sort()

    infini = len(locaux) + len(distants) + 1
    ordre_distants = sorted(
        range(len(distants)),
        key=lambda indice: (
            voisinages[indice][0][:2] if voisinages[indice]
            else (math.inf, math.inf),
            indice,
        ),
    )
    paire_distante = [-1] * len(distants)
    paire_locale = [-1] * len(locaux)

    def niveaux():
        distances = [infini] * len(distants)
        file = []
        for indice_distant in ordre_distants:
            if paire_distante[indice_distant] < 0:
                distances[indice_distant] = 0
                file.append(indice_distant)

        profondeur_libre = infini
        position = 0
        while position < len(file):
            indice_distant = file[position]
            position += 1
            profondeur_suivante = distances[indice_distant] + 1
            if profondeur_suivante > profondeur_libre:
                continue
            for _, _, indice_local in voisinages[indice_distant]:
                autre_distant = paire_locale[indice_local]
                if autre_distant < 0:
                    profondeur_libre = min(profondeur_libre, profondeur_suivante)
                elif (
                    profondeur_suivante < profondeur_libre
                    and distances[autre_distant] == infini
                ):
                    distances[autre_distant] = profondeur_suivante
                    file.append(autre_distant)
        return distances, profondeur_libre

    def augmenter(racine, distances, profondeur_libre, positions):
        # Version itérative du parcours de Hopcroft-Karp : aucun risque de
        # dépasser la profondeur de récursion sur un grand registre.
        pile = [racine]
        parents = {}
        while pile:
            indice_distant = pile[-1]
            avance = False
            while positions[indice_distant] < len(voisinages[indice_distant]):
                _, _, indice_local = voisinages[indice_distant][
                    positions[indice_distant]
                ]
                positions[indice_distant] += 1
                autre_distant = paire_locale[indice_local]
                if autre_distant < 0:
                    if distances[indice_distant] + 1 != profondeur_libre:
                        continue
                    courant, local_libre = indice_distant, indice_local
                    while True:
                        paire_distante[courant] = local_libre
                        paire_locale[local_libre] = courant
                        if courant == racine:
                            return True
                        courant, local_libre = parents[courant]
                elif (
                    distances[autre_distant] == distances[indice_distant] + 1
                    and autre_distant not in parents
                ):
                    parents[autre_distant] = (indice_distant, indice_local)
                    pile.append(autre_distant)
                    avance = True
                    break
            if not avance:
                distances[indice_distant] = infini
                pile.pop()
        return False

    while True:
        distances, profondeur_libre = niveaux()
        if profondeur_libre == infini:
            break
        positions = [0] * len(distants)
        for indice_distant in ordre_distants:
            if paire_distante[indice_distant] < 0:
                augmenter(indice_distant, distances, profondeur_libre, positions)

    return sorted(
        (indice_local, indice_distant)
        for indice_distant, indice_local in enumerate(paire_distante)
        if indice_local >= 0
    )


def rapprocher(locaux: list, cloud: list, tolerance: int = 2,
               compatibles=None) -> tuple:
    """Sépare les clips cloud inédits de ceux déjà offerts localement.

    Une même détection peut être écrite des deux côtés lorsque l'abonnement
    couvre une caméra dont le stockage local fonctionne aussi. L'identité reste
    la caméra et l'instant, mais les deux sources horodatent l'événement
    séparément : quelques secondes d'écart sont possibles, d'où la tolérance.
    Sans elle, le même enregistrement serait rapatrié deux fois et apparaîtrait
    en double dans la journalière.

    Fonction pure, éprouvée par la suite dédiée sans compte Blink."""
    inedits, doublons, _ = rapprocher_paires(locaux, cloud, tolerance, compatibles)
    return inedits, doublons


def rapprocher_paires(locaux: list, cloud: list, tolerance: int = 2,
                      compatibles=None) -> tuple:
    """Comme rapprocher(), en rendant aussi les paires (indice local, indice
    cloud) retenues : l'appelant sait ainsi quelles entrées locales le plan a
    déjà associées, et ne les réattribue pas à un autre clip."""
    paires = _apparier_evenements(locaux, cloud, tolerance, compatibles=compatibles)
    cloud_pris = {indice_cloud for _, indice_cloud in paires}

    doublons = [clip for indice, clip in enumerate(cloud) if indice in cloud_pris]
    inedits = [clip for indice, clip in enumerate(cloud) if indice not in cloud_pris]
    return inedits, doublons, paires


def clip_datetime_utc(clip) -> dt.datetime:
    """Normalise l'horodatage Blink en UTC."""
    created = clip.created_at
    if created.tzinfo is None:
        return created.replace(tzinfo=dt.timezone.utc)
    return created.astimezone(dt.timezone.utc)


def filter_clips(clips: list, camera: str | None, since_days: int | None) -> list:
    """Applique les filtres demandés, puis trie du plus ancien au plus récent."""
    selected = clips
    if camera:
        # .strip() des deux côtés : un nom USB peut porter un espace
        # parasite (voir _meme_camera juste au-dessus) - sans lui,
        # --camera "jardin" raterait un clip dont le nom source est
        # "jardin " (espace final), silencieusement.
        cible = camera.strip().casefold()
        selected = [clip for clip in selected if clip.name.strip().casefold() == cible]
    if since_days is not None:
        cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=since_days)
        selected = [clip for clip in selected if clip_datetime_utc(clip) >= cutoff]
    return sorted(selected, key=clip_datetime_utc)


def reported_bytes(value) -> int:
    """Convertit en octets la taille du manifeste Blink, exprimée en Kio."""
    try:
        return int(value) * 1024
    except (TypeError, ValueError):
        return 0


def human_size(size: int) -> str:
    """Affiche une taille lisible, dans les unités de la langue affichée."""
    unites = (msg("unite_octet"), msg("unite_kibioctet"),
              msg("unite_mebioctet"), msg("unite_gibioctet"))
    amount = float(size)
    for unit in unites:
        if amount < 1024 or unit == unites[-1]:
            return f"{amount:.0f} {unit}" if unit == unites[0] else f"{amount:.1f} {unit}"
        amount /= 1024
    return f"{size} {unites[0]}"


# Alias, pas une copie : trois versions quasi identiques de ce nettoyage
# avaient dérivé (revue de code du 0eab463, bug #5). md.safe_name (celle-ci
# à l'origine) reste la référence unique - voir sa docstring.
safe_name = md.safe_name


def target_path(output: Path, clip, sync=None, source: str | None = None) -> Path:
    """Construit un chemin sûr ; ce chemin n'est jamais l'identité métier.

    Le suffixe porte une courte empreinte des valeurs API avant assainissement.
    Ainsi deux noms/identifiants qui deviennent le même composant de chemin, ou
    deux hubs qui réemploient le même numéro de manifeste, restent distincts.
    ``sync_id`` ne concerne que l'USB : dans le cloud, ``network_id`` désigne la
    source et le pseudo-module utilisé par l'appelant ne doit pas modifier le
    chemin.
    """
    created = clip_datetime_utc(clip)
    camera = safe_name(clip.name)
    month = created.strftime("%Y-%m")
    identifiant = safe_name(str(clip.id))[:40]
    provenance = source or (
        "cloud" if isinstance(clip, CloudClip) or hasattr(clip, "download_to")
        else "usb"
    )
    empreinte = json.dumps(
        [
            provenance,
            _identifiant_reseau(clip, sync),
            str(getattr(sync, "sync_id", "")) if provenance == "usb" else "",
            str(clip.name),
            str(getattr(clip, "id", "")),
            created.isoformat(),
        ],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    suffixe = hashlib.sha256(empreinte.encode("utf-8")).hexdigest()[:12]
    filename = (
        f"{created:%Y-%m-%d_%H-%M-%SZ}_{camera}_{identifiant}_{suffixe}.mp4"
    )
    return output / camera / month / filename


def print_clip_summary(clips: list) -> None:
    """Affiche un résumé du manifeste, sans URL ni donnée sensible."""
    total_size = sum(reported_bytes(clip.size) for clip in clips)
    print(msg("resume_volume", n=len(clips), volume=human_size(total_size)))
    if clips:
        first = clip_datetime_utc(clips[0]).astimezone()
        last = clip_datetime_utc(clips[-1]).astimezone()
        print(msg("resume_periode", debut=f"{first:%Y-%m-%d %H:%M:%S %Z}",
                  fin=f"{last:%Y-%m-%d %H:%M:%S %Z}"))
        cameras = sorted({clip.name for clip in clips}, key=str.casefold)
        print(msg("resume_cameras", cameras=", ".join(cameras)))
