"""Moteur de téléchargement : un passage USB puis cloud, en boucle ou une fois.

Extrait de blink2video.py à l'étape 8 (AUDIT-2026-08-13.md, section 20, 8.4).
Compose les modèles (blink_models) et le registre (blink_registre) ; ne
connaît rien de la CLI ni de la session, qui lui sont fournies toutes faites."""

import asyncio
import contextlib
import copy
import datetime as dt
import functools
import io
import os
import time
from pathlib import Path
from typing import NamedTuple

import runtime

from aiohttp import ClientError
from blinkpy.blinkpy import Blink
from blinkpy import livestream as _blinkpy_livestream

import merge_daily as md

import blink_models
import blink_registre


async def _recv_corrige(self):
    """Remplace BlinkLiveStream.recv (blinkpy/livestream.py) : lit les trames
    avec `readexactly` plutôt que `read`.

    `StreamReader.read(n)` rend dès que la moindre donnée est disponible, pas
    forcément les `n` octets demandés. Un paquet vidéo coupé entre deux
    segments TCP (fréquent, surtout sur les gros paquets) se lit alors en
    plusieurs morceaux ; le code amont traite le premier morceau incomplet
    comme une connexion morte et referme une session parfaitement saine,
    d'où les directs qui s'arrêtent après une poignée de secondes sans
    aucune erreur réseau réelle. `readexactly` attend la taille demandée et
    ne lève que sur une vraie fin de connexion.

    Correctif amont proposé mais pas encore publié sur PyPI :
    https://github.com/fronzbot/blinkpy/pull/1232 (confirmé avec un test de
    régression qui reproduit exactement ce symptôme). À retirer dès qu'une
    version de blinkpy l'intègre."""
    try:
        _blinkpy_livestream._LOGGER.debug("Starting copy from target to clients")
        premier_video = True
        while not self.target_reader.at_eof():
            try:
                data = await self.target_reader.readexactly(9)
            except asyncio.IncompleteReadError:
                _blinkpy_livestream._LOGGER.debug(
                    "Target closed before a full 9-byte header"
                )
                break

            msgtype = data[0]
            sequence = int.from_bytes(data[1:5], byteorder="big")
            payload_length = int.from_bytes(data[5:9], byteorder="big")
            _blinkpy_livestream._LOGGER.debug(
                "Received packet: msgtype=%d, sequence=%d, payload_length=%d",
                msgtype, sequence, payload_length,
            )

            if payload_length <= 0:
                _blinkpy_livestream._LOGGER.debug(
                    "Invalid payload length: %d", payload_length
                )
                continue

            try:
                data = await self.target_reader.readexactly(payload_length)
            except asyncio.IncompleteReadError:
                _blinkpy_livestream._LOGGER.debug(
                    "Target closed before a full payload"
                )
                break

            if msgtype != 0x00:
                _blinkpy_livestream._LOGGER.debug(
                    "Skipping unsupported msgtype %d", msgtype
                )
                continue

            if data[0] != 0x47:
                _blinkpy_livestream._LOGGER.debug(
                    "Skipping video payload missing 0x47 at start"
                )
                continue

            if premier_video:
                premier_video = False
                # Diagnostic seul, jamais critique : un test unitaire de ce
                # recv() (test_blink2video_audit.py) construit un
                # BlinkLiveStream nu via __new__, sans `camera` - une
                # exception ici (AttributeError sur self.camera, ou
                # n'importe quoi d'autre) ne doit surtout pas remonter au
                # except englobant, qui couperait alors tout le flux vidéo
                # juste après la première image (constaté en vrai : ce bloc
                # non protégé faisait échouer client.write() en silence).
                # Marque la fin de la part hors de portée de blink2video
                # (ticket cloud, réveil radio de la caméra, poignée de main
                # du relais). À comparer aux horodatages de
                # _journal_direct (serve.py, meme prefixe "[direct]" pour
                # le seul délai qui nous appartient (proxy local +
                # spawn/analyse/remux ffmpeg). Écrit aussi dans direct.log
                # (runtime.ajouter_ligne) : sous pythonw, un print() seul ne
                # va nulle part d'observable.
                try:
                    horodatage = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
                    ligne = msg("direct_premier_octet", horodatage=horodatage,
                               camera=self.camera.name)
                    print(ligne, flush=True)
                    runtime.ajouter_ligne("direct.log", ligne)
                except Exception:
                    pass

            _blinkpy_livestream._LOGGER.debug("Sending %d bytes to clients", len(data))
            for writer in self.clients:
                if not writer.is_closing():
                    # Une déconnexion d'UN client pendant drain() ne doit pas
                    # remonter jusqu'au except/finally de recv() : ça fermerait
                    # target_writer et couperait le direct pour tous les autres
                    # clients encore là. join() (blinkpy/livestream.py) reste
                    # seul responsable de retirer ce writer de self.clients.
                    try:
                        writer.write(data)
                        await writer.drain()
                    except OSError:
                        _blinkpy_livestream._LOGGER.debug(
                            "Client disconnected during drain, skipping it"
                        )

            await asyncio.sleep(0)
    except _blinkpy_livestream.ssl.SSLError as e:
        if e.reason != "APPLICATION_DATA_AFTER_CLOSE_NOTIFY":
            _blinkpy_livestream._LOGGER.exception("SSL error while receiving data")
    except Exception:
        _blinkpy_livestream._LOGGER.exception("Error while receiving data")
    finally:
        self.target_writer.close()
        _blinkpy_livestream._LOGGER.debug("Receiving was aborted, aborting sending")


_blinkpy_livestream.BlinkLiveStream.recv = _recv_corrige

# Ne pas remplacer BlinkLiveStream.auth : le relais vidéo Blink présente un
# certificat auto-signé, et blinkpy lui applique donc un contexte TLS CERT_NONE
# limité à cette connexion. Une validation CA classique a été tentée dans
# v0.10.6 ; elle a cassé tous les directs avec CERTIFICATE_VERIFY_FAILED avant
# le premier octet. Les appels API Blink ordinaires restent, eux, strictement
# validés par blink_auth.contexte_tls().


LIBELLES = {
    "fr": {
        "direct_premier_octet": "[direct] {horodatage} {camera} : premier octet vidéo du relais",
        "mp4_tronque": "MP4 tronqué ou illisible après téléchargement",
        "cloud_inventaire_titre": "\n--- Inventaire du cloud de l'abonnement ---",
        "cloud_inventaire_resume":
            "  {total} clip(s) dans le cloud, {doublons} déjà acquis par "
            "ailleurs, {inedits} à rapatrier.",
        "cloud_section_titre": "\n=== CLOUD DE L'ABONNEMENT ===",
        "cloud_supprime_auto": "    Supprimé du cloud (caméra en suppression automatique).",
        "cloud_suppression_echec": "    ! Échec de la suppression sur le cloud (clip conservé là-bas).",
        "echec_categorie": "    Échec [{categorie}] : {detail}.",
        "dossier_sorties_retrouve": "Dossier des vidéos de retour : reprise.",
        "cloud_termine":
            "  Terminé : {downloaded} téléchargé(s), {adopted} adopté(s), "
            "{skipped} ignoré(s), {failed} échec(s).",
        "telechargement_deja_en_cours": "Téléchargement déjà en cours ({erreur}).",
        "tour_interrompu":
            "Tour de téléchargement interrompu par une erreur, on réessaie "
            "au prochain : {erreur}",
        "stockage_local_titre": "\n=== STOCKAGE LOCAL : {nom} ===",
        "v4_rattaches":
            "  Inventaire v4 : {n} clip(s) déjà acquis reconnus sous leur "
            "nouvel identifiant (issue #159).",
        "v4_en_attente":
            "  Inventaire v4 : {n} clip(s) remis au prochain tour, taille "
            "illisible pour l'instant (issue #159).",
        "v4_doublons":
            "  Inventaire v4 : {n} copie(s) en double de la 0.30.2 écartée(s) "
            "dans Blink_Excluded (issue #159).",
        "v4_mesure":
            "  Inventaire v4 : rapprochement avec les clips déjà acquis...",
        "preparation_occupee":
            "    Module occupé (enregistrement en cours ?), nouvelle demande "
            "dans {delai} s ({tentative}/{total})...",
        "module_occupe": "  Module occupé (direct ou actualisation en cours) : {erreur}.",
        "indisponible": "  Indisponible : {erreur}.",
        "stockage_local_inventaire_titre": "\n--- Inventaire du stockage local : {nom} ---",
        "destination": "  Destination : {output}",
        "incremental": "  Incrémental : {nouveaux} nouveau(x), {deja} déjà acquis.",
        "manifeste_doublons":
            "  Manifeste local : {doublons} copie(s) du même clip sous des ID "
            "différents, écartée(s) (module en cours de réindexation).",
        "cloud_indisponible": "  Cloud indisponible : {type}: {erreur}",
        "usb_echec": "    Échec de l’acquisition (exception : {type}).",
        "usb_echec_etape": "    Échec de l’acquisition : étape={etape}, statut HTTP={statut}.",
        "usb_echec_raison": "    Raison du refus de la validation : {raison}.",
        "sync_suppression_impossible":
            "    ! Suppression impossible sur le Sync Module ({type}) ; "
            "clip conservé là-bas.",
        "sync_supprime_auto": "    Supprimé du Sync Module (caméra en suppression automatique).",
        "sync_suppression_echec":
            "    ! Échec de la suppression sur le Sync Module (clip conservé là-bas).",
        "usb_echec_final": "    Échec du téléchargement.",
        "usb_detail_occupe": "module occupé",
        "usb_abandonnes": "  {n} clip(s) USB abîmé(s), refusé(s) {essais} fois à l'identique : plus redemandé(s) avant le prochain démarrage.",
        "journal_abandon_usb": "abandon  usb : {nom}, reçu {essais} fois à l'identique et refusé, plus redemandé avant le prochain démarrage",
        "usb_termine":
            "  Terminé : {downloaded} téléchargé(s), {skipped} déjà présent(s), "
            "{failed} échec(s).",
        "nouveaux_clips": "\nNouveaux clips : {n}",
        "notif_corps_singulier": "{n} nouveau clip récupéré. Cliquez pour ouvrir.",
        "notif_corps_pluriel": "{n} nouveaux clips récupérés. Cliquez pour ouvrir.",
        "travail_telechargement_clips": "Téléchargement des clips",
        "travail_inventaire_clips": "Inventaire des clips",
        "journal_clips_annonces": "{n} clip(s) annoncé(s)",
        "journal_inventaire": "inventaire  {source} : registre {connus}, nouveaux {nouveaux}, déjà acquis {deja}",
        "journal_liste_vide": "inventaire  {source} : liste vide (registre {connus})",
        "journal_liste_revenue": "inventaire  {source} : liste revenue, {lus} clip(s)",
        "journal_echecs": "échecs  {source} : {n} clip(s) [{categorie}] {detail}, dont {exemple}",
    },
    "en": {
        "direct_premier_octet": "[direct] {horodatage} {camera}: first video byte from the relay",
        "mp4_tronque": "MP4 truncated or unreadable after download",
        "cloud_inventaire_titre": "\n--- Cloud subscription inventory ---",
        "cloud_inventaire_resume":
            "  {total} clip(s) in the cloud, {doublons} already acquired "
            "elsewhere, {inedits} to fetch.",
        "cloud_section_titre": "\n=== SUBSCRIPTION CLOUD ===",
        "cloud_supprime_auto": "    Deleted from the cloud (camera set to auto-delete).",
        "cloud_suppression_echec": "    ! Failed to delete from the cloud (clip kept there).",
        "echec_categorie": "    Failed [{categorie}]: {detail}.",
        "dossier_sorties_retrouve": "Videos folder is back: resuming.",
        "cloud_termine":
            "  Done: {downloaded} downloaded, {adopted} adopted, "
            "{skipped} skipped, {failed} failed.",
        "telechargement_deja_en_cours": "Download already in progress ({erreur}).",
        "tour_interrompu":
            "Download round interrupted by an error, retrying next round: {erreur}",
        "stockage_local_titre": "\n=== LOCAL STORAGE: {nom} ===",
        "v4_rattaches":
            "  v4 inventory: {n} already acquired clip(s) recognised under "
            "their new ID (issue #159).",
        "v4_en_attente":
            "  v4 inventory: {n} clip(s) postponed to the next round, size "
            "not readable yet (issue #159).",
        "v4_doublons":
            "  v4 inventory: {n} duplicate cop(ies) from 0.30.2 moved to "
            "Blink_Excluded (issue #159).",
        "v4_mesure":
            "  v4 inventory: matching with already acquired clips...",
        "preparation_occupee":
            "    Module busy (recording in progress?), asking again in "
            "{delai}s ({tentative}/{total})...",
        "module_occupe": "  Module busy (live view or refresh in progress): {erreur}.",
        "indisponible": "  Unavailable: {erreur}.",
        "stockage_local_inventaire_titre": "\n--- Local storage inventory: {nom} ---",
        "destination": "  Destination: {output}",
        "incremental": "  Incremental: {nouveaux} new, {deja} already acquired.",
        "manifeste_doublons":
            "  Local manifest: {doublons} duplicate copy(ies) of the same clip "
            "under different IDs, dropped (module reindexing).",
        "cloud_indisponible": "  Cloud unavailable: {type}: {erreur}",
        "usb_echec": "    Acquisition failed (exception: {type}).",
        "usb_echec_etape": "    Acquisition failed: stage={etape}, HTTP status={statut}.",
        "usb_echec_raison": "    Why validation refused the file: {raison}.",
        "sync_suppression_impossible":
            "    ! Could not delete from the Sync Module ({type}); "
            "clip kept there.",
        "sync_supprime_auto": "    Deleted from the Sync Module (camera set to auto-delete).",
        "sync_suppression_echec":
            "    ! Failed to delete from the Sync Module (clip kept there).",
        "usb_echec_final": "    Download failed.",
        "usb_detail_occupe": "module busy",
        "usb_abandonnes": "  {n} damaged USB clip(s), refused {essais} times with identical content: not requested again until the next start.",
        "journal_abandon_usb": "given up  usb: {nom}, received {essais} times with identical content and refused, not requested again until the next start",
        "usb_termine":
            "  Done: {downloaded} downloaded, {skipped} already present, "
            "{failed} failed.",
        "nouveaux_clips": "\nNew clips: {n}",
        "notif_corps_singulier": "{n} new clip downloaded. Click to open.",
        "notif_corps_pluriel": "{n} new clips downloaded. Click to open.",
        "travail_telechargement_clips": "Downloading clips",
        "travail_inventaire_clips": "Listing clips",
        "journal_clips_annonces": "{n} clip(s) announced",
        "journal_inventaire": "inventory  {source}: registry {connus}, new {nouveaux}, already acquired {deja}",
        "journal_liste_vide": "inventory  {source}: empty listing (registry {connus})",
        "journal_liste_revenue": "inventory  {source}: listing back, {lus} clip(s)",
        "journal_echecs": "failures  {source}: {n} clip(s) [{categorie}] {detail}, including {exemple}",
    },
    "de": {
        "direct_premier_octet": "[direct] {horodatage} {camera}: erstes Videobyte vom Relais",
        "mp4_tronque": "MP4 nach dem Download abgeschnitten oder nicht lesbar",
        "cloud_inventaire_titre": "\n--- Bestand des Cloud-Abos ---",
        "cloud_inventaire_resume": "  {total} Clip(s) in der Cloud, {doublons} bereits anderweitig erfasst, {inedits} abzuholen.",
        "cloud_section_titre": "\n=== CLOUD-ABO ===",
        "cloud_supprime_auto": "    Aus der Cloud gelöscht (Kamera auf automatisches Löschen eingestellt).",
        "cloud_suppression_echec": "    ! Löschen aus der Cloud fehlgeschlagen (Clip dort behalten).",
        "echec_categorie": "    Fehlgeschlagen [{categorie}]: {detail}.",
        "dossier_sorties_retrouve": "Videoordner ist wieder da: es geht weiter.",
        "cloud_termine": "  Fertig: {downloaded} heruntergeladen, {adopted} übernommen, {skipped} übersprungen, {failed} fehlgeschlagen.",
        "telechargement_deja_en_cours": "Download läuft bereits ({erreur}).",
        "tour_interrompu": "Download-Durchlauf durch einen Fehler unterbrochen, neuer Versuch beim nächsten: {erreur}",
        "stockage_local_titre": "\n=== LOKALER SPEICHER: {nom} ===",
        "v4_rattaches": "  v4-Bestand: {n} bereits erfasste(r) Clip(s) unter ihrer neuen ID erkannt (Issue #159).",
        "v4_en_attente": "  v4-Bestand: {n} Clip(s) auf den nächsten Durchlauf verschoben, Größe noch nicht lesbar (Issue #159).",
        "v4_doublons": "  v4-Bestand: {n} doppelte Kopie(n) aus 0.30.2 nach Blink_Excluded verschoben (Issue #159).",
        "v4_mesure": "  v4-Bestand: Abgleich mit den bereits erfassten Clips...",
        "preparation_occupee": "    Modul beschäftigt (Aufnahme läuft?), erneute Anfrage in {delai} s ({tentative}/{total})...",
        "module_occupe": "  Modul beschäftigt (Live-Ansicht oder Aktualisierung läuft): {erreur}.",
        "indisponible": "  Nicht verfügbar: {erreur}.",
        "stockage_local_inventaire_titre": "\n--- Bestand des lokalen Speichers: {nom} ---",
        "destination": "  Ziel: {output}",
        "incremental": "  Inkrementell: {nouveaux} neu, {deja} bereits erfasst.",
        "manifeste_doublons": "  Lokales Manifest: {doublons} doppelte Kopie(n) desselben Clips unter verschiedenen IDs verworfen (Neuindizierung des Moduls).",
        "cloud_indisponible": "  Cloud nicht verfügbar: {type}: {erreur}",
        "usb_echec": "    Erfassung fehlgeschlagen (Ausnahme: {type}).",
        "usb_echec_etape": "    Erfassung fehlgeschlagen: Schritt={etape}, HTTP-Status={statut}.",
        "usb_echec_raison": "    Warum die Prüfung die Datei abgelehnt hat: {raison}.",
        "sync_suppression_impossible": "    ! Löschen aus dem Sync-Modul nicht möglich ({type}); Clip dort behalten.",
        "sync_supprime_auto": "    Aus dem Sync-Modul gelöscht (Kamera auf automatisches Löschen eingestellt).",
        "sync_suppression_echec": "    ! Löschen aus dem Sync-Modul fehlgeschlagen (Clip dort behalten).",
        "usb_echec_final": "    Download fehlgeschlagen.",
        "usb_detail_occupe": "Modul beschäftigt",
        "usb_abandonnes": "  {n} beschädigte(r) USB-Clip(s), {essais} Mal mit identischem Inhalt abgelehnt: bis zum nächsten Start nicht mehr angefordert.",
        "journal_abandon_usb": "aufgegeben  usb: {nom}, {essais} Mal mit identischem Inhalt empfangen und abgelehnt, bis zum nächsten Start nicht mehr angefordert",
        "usb_termine": "  Fertig: {downloaded} heruntergeladen, {skipped} bereits vorhanden, {failed} fehlgeschlagen.",
        "nouveaux_clips": "\nNeue Clips: {n}",
        "notif_corps_singulier": "{n} neuer Clip heruntergeladen. Zum Öffnen klicken.",
        "notif_corps_pluriel": "{n} neue Clips heruntergeladen. Zum Öffnen klicken.",
        "travail_telechargement_clips": "Clips werden heruntergeladen",
        "travail_inventaire_clips": "Clips werden aufgelistet",
        "journal_clips_annonces": "{n} Clip(s) angekündigt",
        "journal_inventaire": "Bestand  {source}: Register {connus}, neu {nouveaux}, bereits erfasst {deja}",
        "journal_liste_vide": "Bestand  {source}: leere Liste (Register {connus})",
        "journal_liste_revenue": "Bestand  {source}: Liste wieder da, {lus} Clip(s)",
        "journal_echecs": "Fehler  {source}: {n} Clip(s) [{categorie}] {detail}, darunter {exemple}",
    },
}


def msg(cle: str, **valeurs) -> str:
    return runtime.traduire(LIBELLES, cle, **valeurs)


class CloudResult(NamedTuple):
    """Bilan stable d'un passage cloud, sans confondre ses quatre issues."""

    downloaded: int = 0
    adopted: int = 0
    skipped: int = 0
    failed: int = 0

    @property
    def had_error(self) -> bool:
        return self.failed > 0

    @property
    def new_downloads(self) -> int:
        return self.downloaded


def hub_lock(owner: str, stale_after: int = 600, attente: int = 0):
    """Réserve le Sync Module. Conservé ici pour les appelants existants.

    `attente` (0 par défaut, comme avant) : transmis tel quel à
    runtime.verrou(), voir sa docstring pour la raison d'être de ce
    paramètre."""
    return runtime.verrou("hub", owner, stale_after, attente)


BusyError = runtime.BusyError


class _HubCloud:
    """Module de substitution, quand seul le cloud répond."""

    def __init__(self, network_id):
        self.sync_id = network_id or ""
        self.network_id = network_id or ""


class _ProgressionTelechargement:
    """Compteur unique d'un passage, partagé par tous ses modules et sources.

    Un élément représente un clip logique. Quand le même événement existe sur
    l'USB et dans le cloud, le téléchargement cloud est son repli et ne gonfle
    donc pas le total. Les lignes ``[n/total]`` alimentent le flux SSE de
    l'interface ; le fichier de travail couvre les téléchargements automatiques.
    """

    def __init__(self, total: int):
        self.total = max(0, int(total))
        self.fait = 0
        self._publier()
        if self.total:
            # État déterminé avant le premier transfert. INNER, dans serve.py,
            # interprète cette ligne comme exactement 0/total.
            print(f"  [1/{self.total}] 0%", flush=True)

    def _publier(self) -> None:
        runtime.travail(
            msg("travail_telechargement_clips"), self.fait, self.total,
            cle="phase.download_clips",
        )

    def commencer(self, nom: str) -> None:
        if self.total:
            position = min(self.fait + 1, self.total)
            print(f"  [{position}/{self.total}] {nom}", flush=True)
        self._publier()

    def terminer(self) -> None:
        if self.fait < self.total:
            self.fait += 1
        self._publier()
        if self.total:
            # Publication explicite après le résultat : auparavant le dernier
            # état restait à N-1/N, puis le fichier disparaissait aussitôt.
            print(f"  [{self.fait}/{self.total}] 100%", flush=True)

    def finir(self) -> None:
        """Garantit un dernier état N/N, même après une branche d'erreur."""
        self.fait = self.total
        self._publier()


class _PlanUSB:
    def __init__(self, nom, sync, clips, pending, adopted):
        self.nom = nom
        self.sync = sync
        self.clips = clips
        self.pending = pending
        self.adopted = adopted
        self.jobs = []


class _PlanCloud:
    def __init__(self, clips=None, pending=None, adopted=0, skipped=0,
                 consommees=None):
        self.clips = clips or []
        self.pending = pending or []
        self.adopted = adopted
        self.skipped = skipped
        # Clés du registre déjà associées à un clip par l'inventaire, ou
        # adoptées : la revalidation ne les réattribue à aucun autre clip.
        self.consommees = set(consommees or ())


class _DownloadJob:
    """Un clip logique, avec une source USB prioritaire et un repli cloud."""

    def __init__(self, usb=None, cloud=None):
        self.usb = usb
        self.cloud = cloud
        self.done = False


class _ResultatPassage(NamedTuple):
    code: int
    execute: bool


def _signaler_echec_acquisition(etape: str, erreur=None) -> None:
    try:
        statut = getattr(erreur, "status", None)
        if not isinstance(statut, int) or not 100 <= statut <= 599:
            statut = "unknown"
        print(msg("usb_echec_etape", etape=etape, statut=statut), flush=True)
    except Exception:
        pass


def _signaler_raison_validation(chemin: Path) -> str:
    """Dit POURQUOI la validation d'un clip a échoué (issue #49).

    Sans cela, « étape=validation » ne distingue pas un fichier tronqué d'une
    sonde absente ou d'une ligne que ffprobe refuse. La raison est nettoyée de
    tout chemin et nom de clip (voir merge_daily.raison_refus_mp4) : ce
    journal finit collé dans des issues publiques. Rend cette raison, pour
    telechargements.log."""
    raison = msg("mp4_tronque")
    try:
        raison = md.raison_refus_mp4(chemin)
        print(msg("usb_echec_raison", raison=raison), flush=True)
    except Exception:
        pass
    return raison


# Un clip abîmé sur la clé du module l'est pour toujours : au troisième
# exemplaire identique refusé, on cesse de le redemander. Vu en décembre 2026 :
# un clip d'une seule image illisible, remonté toutes les dix minutes pendant
# des jours. En mémoire seulement, jamais au registre : un démarrage, donc une
# mise à jour, redonne sa chance à un clip qu'une version trop sévère aurait
# refusé à tort (issue #49).
MAX_REFUS_IDENTIQUES = 3
_REFUS_USB: dict = {}


def _noter_refus_usb(cle: str, empreinte) -> bool:
    """Compte un refus de contenu ; vrai quand le clip vient d'être abandonné.

    ``empreinte`` vaut None quand l'échec ne dit rien du clip lui-même. Un
    contenu différent du précédent repart de un : c'était le transfert."""
    if empreinte is None:
        return False
    connue, nombre = _REFUS_USB.get(cle, (None, 0))
    nombre = nombre + 1 if connue == empreinte else 1
    _REFUS_USB[cle] = (empreinte, nombre)
    return nombre == MAX_REFUS_IDENTIQUES


def _usb_abandonne(cle: str) -> bool:
    return _REFUS_USB.get(cle, (None, 0))[1] >= MAX_REFUS_IDENTIQUES


# Attentes avant de redemander la remontée d'un clip USB refusée par un module
# occupé (issue #161). Un clip de 45 s, puis sa mise en ligne, tiennent le
# module environ 90 s : l'ensemble couvre ce temps, au-delà le tour suivant
# reprend le clip comme avant.
DELAIS_PREPARATION_OCCUPEE = (5, 15, 30, 45)


def _reponse_module_occupe(reponse) -> bool:
    """Vrai si le Sync Module a refusé la commande parce qu'il est occupé.

    blinkpy rend tel quel le corps de la demande de remontée :
    ``{"message": "System is busy, please wait", "code": 307}`` pendant un
    enregistrement. Ce dictionnaire non vide passait pour un succès ; le
    transfert réclamait alors un fichier jamais envoyé et échouait à l'étape
    « transfer » (issue #161)."""
    if not isinstance(reponse, dict) or reponse.get("id"):
        return False
    message = str(reponse.get("message") or "").casefold()
    return reponse.get("code") == 307 or "busy" in message


async def download_clip(blink: Blink, clip, target: Path, overwrite: bool) -> str:
    """Prépare puis télécharge un clip, sans jamais le supprimer du hub.

    La suppression éventuelle (issue GitHub #1) est décidée par l'appelant,
    après coup : voir un_passage() et runtime.lire_suppression_auto().

    Un échec laisse sur le clip ``download_issue``, (étape, détail), comme le
    chemin cloud, et ``empreinte_refusee`` si le contenu reçu est en cause."""
    clip.download_issue = clip.empreinte_refusee = None
    # Un fichier non inscrit trouvé au chemin attendu doit subir la même
    # validation approfondie qu'un nouveau transfert avant d'être adopté.
    etape = "local"
    try:
        if target.exists():
            etape = "validation"
            if md.valid_mp4_complet(target) and not overwrite:
                return "skipped"
        etape = "local"
        runtime.creer_sous_sorties(target.parent)
        partial = target.with_suffix(target.suffix + ".part")
        partial.unlink(missing_ok=True)
    except Exception as error:
        clip.download_issue = (etape, type(error).__name__)
        _signaler_echec_acquisition(etape, error)
        raise

    etape = "preparation"
    try:
        prepared = await clip.prepare_download(blink)
        for tentative, delai in enumerate(DELAIS_PREPARATION_OCCUPEE, start=1):
            if not _reponse_module_occupe(prepared):
                break
            print(msg("preparation_occupee", delai=delai, tentative=tentative,
                      total=len(DELAIS_PREPARATION_OCCUPEE)), flush=True)
            await asyncio.sleep(delai)
            prepared = await clip.prepare_download(blink)
        if not prepared or _reponse_module_occupe(prepared):
            clip.download_issue = (etape, msg("usb_detail_occupe") if prepared
                                   else blink_models.msg("contenu_indisponible"))
            _signaler_echec_acquisition(etape)
            return "failed"
        etape = "transfer"
        if not await clip.download_video(blink, str(partial)):
            clip.download_issue = (etape, blink_models.msg("contenu_indisponible"))
            _signaler_echec_acquisition(etape)
            return "failed"
        etape = "validation"
        # La sonde parcourt les paquets du .part avant son renommage : un
        # ftyp/moov intact ne suffit pas si mdat a été écourté en transit.
        if not partial.exists() or not md.valid_mp4_complet(partial):
            clip.download_issue = (etape, blink_models.msg("contenu_indisponible"))
            _signaler_echec_acquisition(etape)
            if partial.exists():
                raison = _signaler_raison_validation(partial)
                clip.download_issue = (etape, raison)
                if md.refus_du_contenu(partial, raison):
                    clip.empreinte_refusee = blink_registre._empreinte_fichier(partial)
            return "failed"
        etape = "local"
        partial.replace(target)
        return "downloaded"
    except Exception as error:
        clip.download_issue = (etape, type(error).__name__)
        _signaler_echec_acquisition(etape, error)
        raise
    finally:
        try:
            partial.unlink(missing_ok=True)
        except Exception as error:
            clip.download_issue = ("local", type(error).__name__)
            _signaler_echec_acquisition("local", error)
            raise


# Tailles v4 déjà lues dans ce processus (issue #159) : un clip mesuré mais
# dont le transfert échoue n'est pas remesuré à chaque tour.
_TAILLES_V4: dict = {}


async def _migrer_inventaire_v4(blink: Blink, output: Path, state: dict,
                                clips: list) -> set:
    """Rattache le registre v1 à l'inventaire v4 avant toute décision (#159).

    Deux temps, du plus sûr au plus coûteux. D'abord les copies que la 0.30.2
    a déjà téléchargées une seconde fois : contenu identique octet pour octet
    au fichier v1, l'entrée v1 reçoit l'alias et la copie est écartée par le
    chemin ordinaire de l'exclusion (déplacée dans Blink_Excluded, réversible
    depuis la page, retirée des journalières). Ensuite les clips v4 encore
    inconnus : leur taille annoncée, comparée à celle du fichier inscrit,
    désigne l'entrée v1 qui les a déjà acquis.

    Retourne les identifiants v4 à remettre au tour suivant."""
    clips_v4 = [c for c in clips if getattr(c, "inventaire", "") == "v4"]
    if not clips_v4:
        return set()
    ids_v4 = {str(c.id) for c in clips_v4 if getattr(c, "id", None) not in (None, "")}
    exclus = output.parent / "Blink_Excluded"
    moment = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    paires = blink_registre.doublons_v4_locaux(state, output, ids_v4, exclus)
    if paires:
        registre = state["clips"]
        for cle_v1, cle_v4 in paires:
            registre[cle_v1]["v4_id"] = str(registre[cle_v4]["remote_id"])
        blink_registre._invalider_index_registre(state)
        # L'alias d'abord : s'il manquait après l'exclusion de la copie, le
        # clip v4 reviendrait au tour suivant.
        blink_registre.save_download_state(output, state)
        chemins = [str(output / registre[cle_v4]["path"]) for _, cle_v4 in paires]
        with contextlib.redirect_stdout(io.StringIO()):
            md.set_excluded(output, output.parent / "Blink_Normalized", exclus,
                            chemins, True)
        relu = blink_registre.load_download_state(output)
        state["clips"] = relu["clips"]
        blink_registre._invalider_index_registre(state)
        print(msg("v4_doublons", n=len(paires)))
        runtime.ajouter_ligne(JOURNAL_TELECHARGEMENTS,
                              f"{moment}  " + msg("v4_doublons", n=len(paires)).strip())

    annonce = []

    async def mesurer(clip):
        cle = str(clip.id)
        if cle not in _TAILLES_V4:
            if not annonce:
                print(msg("v4_mesure"), flush=True)
                annonce.append(True)
            taille = await blink_models.taille_media_cloud(blink, clip.address)
            if taille is None:
                return None
            _TAILLES_V4[cle] = taille
        return _TAILLES_V4[cle]

    rattaches, en_attente = await blink_registre.rattacher_inventaire_v4(
        state, clips_v4, mesurer)
    if rattaches:
        blink_registre.save_download_state(output, state)
        print(msg("v4_rattaches", n=rattaches))
        runtime.ajouter_ligne(JOURNAL_TELECHARGEMENTS,
                              f"{moment}  " + msg("v4_rattaches", n=rattaches).strip())
    if en_attente:
        print(msg("v4_en_attente", n=len(en_attente)))
    return en_attente


def _completer_descriptions_ia(output: Path, state: dict, couples: list) -> None:
    """Note la description IA des clips déjà acquis qui n'en avaient pas.

    Blink peut rédiger le texte après avoir publié le clip (issue #181) : le
    clip est alors téléchargé sans, et c'est l'inventaire suivant qui le
    rattrape. Une seule écriture du registre, et aucune si rien n'a changé."""
    modifie = False
    for entree, clip in couples:
        if isinstance(entree, dict):
            modifie |= blink_registre.completer_description_ia(entree, clip)
    if modifie:
        blink_registre.save_download_state(output, state)


async def _inventorier_cloud(blink: Blink, args, output: Path,
                             state: dict, modules: list) -> _PlanCloud:
    """Construit le plan cloud sans commencer le moindre transfert."""
    clips = await blink_models.read_cloud_manifest(blink, args.since)
    _noter_liste_cloud(len(clips), len(state["clips"]))
    if args.camera:
        clips = [c for c in clips if c.name.casefold() == args.camera.casefold()]
    if args.hub:
        # --hub filtre déjà les modules USB (blink_cli.py, select_sync_modules) ;
        # sans ce filtre, le cloud d'un AUTRE réseau restait dans le plan
        # (téléchargé, puis enregistré avec le nom du hub demandé dans son
        # champ "hub" alors qu'il n'en vient pas). modules est déjà réduit au
        # hub sélectionné à ce stade : ne garder que les clips dont le
        # network_id correspond à l'un de ces modules revient à filtrer par
        # hub, sans qu'un clip cloud connaisse lui-même de nom de hub.
        reseaux_autorises = {
            str(getattr(sync, "network_id", "") or "") for _, sync in modules
        }
        clips = [c for c in clips
                if str(getattr(c, "network_id", "") or "") in reseaux_autorises]
    if not clips:
        return _PlanCloud()

    print(msg("cloud_inventaire_titre"))
    tous_les_clips = clips
    reportes = set()
    if args.command == "download":
        reportes = await _migrer_inventaire_v4(blink, output, state, clips)
    # Un clip v4 dont l'identifiant est l'alias d'une entrée v1 est déjà
    # acquis, ou déjà écarté : ni l'instant, décalé, ni l'identifiant, changé,
    # ne le diraient au rapprochement ordinaire (issue #159).
    alias = blink_registre.alias_v4(state)
    par_alias = [
        c for c in clips
        if getattr(c, "inventaire", "") == "v4" and str(getattr(c, "id", "")) in alias
    ]
    clips = [
        c for c in clips
        if c not in par_alias and str(getattr(c, "id", "")) not in reportes
    ]
    # Le rapprochement se fait avec ce qui est déjà au registre, et non avec le
    # manifeste USB : celui-ci ne montre que ce que la clé contient encore,
    # alors que le registre garde la trace de tout ce qui a été rapatrié.
    acquises = [
        (cle, entree) for cle, entree in state["clips"].items()
        if blink_registre._entree_deja_traitee(entree)
    ]
    connus = [blink_registre._ClipConnu(entree) for _, entree in acquises]
    tombstones = [
        blink_registre._ClipConnu(entree)
        for entree in state["clips"].values()
        if isinstance(entree, dict) and entree.get("excluded")
    ]
    # Deux identifiants cloud différents ne sont jamais le même événement,
    # même à une seconde d'écart (audit du 26/09/2026, B01) : la tolérance
    # rapproche des sources différentes, ou de vieilles entrées sans
    # identifiant.
    meme_evenement = blink_registre.meme_evenement_cloud
    sans_tombstone = (
        blink_models.rapprocher(tombstones, clips, compatibles=meme_evenement)[0]
        if tombstones else list(clips)
    )
    # `sans_tombstone` contient les clips sans exclusion ; une décision explicite
    # reste donc prioritaire même lors d'un retéléchargement forcé.
    clips_autorises = sans_tombstone
    ignores_exclus = len(clips) - len(clips_autorises)
    if args.overwrite:
        inedits, doublons, consommees = clips_autorises, [], set()
        paires = []
    else:
        inedits, doublons, paires = blink_models.rapprocher_paires(
            connus, clips_autorises, compatibles=meme_evenement,
        )
        # Chaque entrée associée par le plan l'est une fois pour toutes :
        # la revalidation ne la réattribue pas à un clip voisin.
        consommees = {acquises[indice][0] for indice, _ in paires}
    if args.command == "download":
        _completer_descriptions_ia(output, state, [
            (acquises[i][1], clips_autorises[j]) for i, j in paires
        ] + [
            (state["clips"].get(alias[str(c.id)]), c) for c in par_alias
        ])
    deja = len(doublons) + len(par_alias)
    print(msg("cloud_inventaire_resume", total=len(tous_les_clips), doublons=deja,
              inedits=len(inedits)))
    if args.command != "download" or not inedits:
        return _PlanCloud(
            clips=tous_les_clips,
            skipped=deja + ignores_exclus,
        )
    _journaliser_inventaire("cloud", len(state["clips"]), len(inedits), deja)

    pending = []
    adopted = 0
    for clip in sorted(inedits, key=blink_models.clip_datetime_utc):
        sync = _HubCloud(clip.network_id)
        target = blink_models.target_path(output, clip, sync=sync, source="cloud")
        _, entree_connue = blink_registre._trouver_entree(
            state, sync, clip, consumed=consommees, source="cloud",
        )
        if (
            entree_connue is None
            and target.exists()
            and target.is_file()
            and md.valid_mp4_complet(target)
            and not args.overwrite
        ):
            blink_registre.remember_download(state, sync, args.hub or "", clip, output,
                              target, source="cloud")
            blink_registre.save_download_state(output, state)
            consommees.add(blink_registre.state_key(sync, clip, source="cloud"))
            adopted += 1
            continue
        pending.append(clip)

    return _PlanCloud(
        clips=tous_les_clips,
        pending=pending,
        adopted=adopted,
        skipped=deja + ignores_exclus,
        consommees=consommees,
    )


JOURNAL_TELECHARGEMENTS = "telechargements.log"

# Vignettes à fabriquer à l'arrivée des clips (voir _preparer_vignettes) : au
# plus ce nombre par passage ; le reste, par exemple un premier téléchargement
# de plusieurs centaines de clips, se fabrique à la demande de la page comme
# avant, sans retarder la notification.
MAX_VIGNETTES_PAR_PASSAGE = 40
_VIGNETTES_EN_ATTENTE: list = []


@functools.lru_cache(maxsize=1)
def _ffmpeg_pour_vignettes():
    try:
        return md.find_ffmpeg()
    except RuntimeError:
        return None


def _journaliser_telechargement(source: str, target: Path, output: Path) -> None:
    """Une ligne par clip téléchargé : de quoi dire, après coup, ce qu'une
    notification « N nouveaux clips » annonçait vraiment.

    Heure, source (usb ou cloud), chemin relatif au dossier des clips et taille :
    ni URL ni identifiant de compte. Jamais fatal (runtime.ajouter_ligne)."""
    try:
        nom = target.relative_to(output).as_posix()
    except ValueError:
        nom = target.name
    try:
        taille = target.stat().st_size
    except OSError:
        taille = 0
    moment = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    runtime.ajouter_ligne(JOURNAL_TELECHARGEMENTS, f"{moment}  {source}  {nom}  {taille} o")
    _VIGNETTES_EN_ATTENTE.append((target, output))


def _journaliser_inventaire(source: str, connus: int, nouveaux: int, deja: int) -> None:
    """Ce que la passe a lu avant de décider, s'il y a du neuf à rapatrier.

    Sans cette ligne, une rafale de clips déjà acquis ne dit pas après coup si
    le registre a été lu vide : un « registre 0 » devant vingt clips le prouve.
    Lignes de clips inchangées, elles restent lisibles par le même motif."""
    moment = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    runtime.ajouter_ligne(
        JOURNAL_TELECHARGEMENTS,
        f"{moment}  " + msg("journal_inventaire", source=source, connus=connus,
                            nouveaux=nouveaux, deja=deja))


# Vide ou non au tour précédent de ce processus ; None avant le premier tour.
_liste_cloud_vide = None


def _noter_liste_cloud(lus: int, connus: int) -> None:
    """Trace le passage de la liste cloud à vide, puis son retour (#139).

    blinkpy rend une liste vide, sans erreur, quand la requête de la première
    page échoue. Un tel tour ressemble alors à un tour sans nouveauté : aucune
    ligne. Une nuit de listes ratées ne se distinguait pas d'une nuit calme.
    Seuls les changements d'état sont écrits, pour qu'une boucle de cinq
    minutes ne remplisse pas le journal."""
    global _liste_cloud_vide
    vide = lus == 0
    if vide == _liste_cloud_vide or (_liste_cloud_vide is None and not vide):
        _liste_cloud_vide = vide
        return
    _liste_cloud_vide = vide
    moment = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    cle = "journal_liste_vide" if vide else "journal_liste_revenue"
    runtime.ajouter_ligne(
        JOURNAL_TELECHARGEMENTS,
        f"{moment}  " + msg(cle, source="cloud", connus=connus, lus=lus))


def _journaliser_echecs(source: str, echecs: dict) -> None:
    """Ce qui a empêché des clips d'arriver, une ligne par motif et par tour.

    Un clip refusé n'est pas inscrit au registre : il revient à chaque tour,
    fait défiler la barre comme un succès et ne produit rien (issue #139).
    Sans cette ligne, seule la sortie du passage en gardait la raison. Groupée
    par motif, car ce fichier n'est pas borné et la boucle cloud tourne chaque
    minute. ``echecs`` associe (catégorie, détail) à [nombre, nom d'un clip] :
    ni URL ni identifiant de compte, comme le reste du journal."""
    moment = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    for (categorie, detail), (nombre, exemple) in echecs.items():
        runtime.ajouter_ligne(
            JOURNAL_TELECHARGEMENTS,
            f"{moment}  " + msg("journal_echecs", source=source, n=nombre,
                                categorie=categorie, detail=detail, exemple=exemple))


def _preparer_vignettes() -> None:
    """Fabrique la vignette des clips qui viennent d'arriver, au même endroit et
    sous le même nom que serve.py : la page les trouve déjà prêtes au lieu de
    lancer un ffmpeg par clip à l'ouverture de la galerie (test à froid de
    Joël, PR #59 : 2 672 lancements pour 2 672 clips).

    Jamais fatale : une vignette manquante se fabrique à la demande, comme
    avant. Le dossier est celui de serve.py par défaut (à côté du dossier des
    clips) ; avec une option --thumbs personnalisée, la vignette faite ici est
    simplement inutilisée. Une vignette plus ancienne que la version normalisée
    du clip, faite plus tard, est refaite par serve.py."""
    en_attente = _VIGNETTES_EN_ATTENTE[:MAX_VIGNETTES_PAR_PASSAGE]
    del _VIGNETTES_EN_ATTENTE[:]
    ffmpeg = _ffmpeg_pour_vignettes() if en_attente else None
    if not ffmpeg:
        return
    for target, output in en_attente:
        try:
            identite = md.clip_identity(output, target)
            vignette = (output.parent / ".blink_thumbs" / "clip" / identite).with_suffix(".jpg")
            runtime.creer_sous_sorties(vignette.parent)
            provisoire = vignette.with_name(f"{vignette.stem}.{os.getpid()}.tmp.jpg")
            try:
                if md.extraire_vignette(ffmpeg, target, provisoire, timeout=60):
                    provisoire.replace(vignette)
            finally:
                provisoire.unlink(missing_ok=True)
        except Exception:
            continue


def _suppression_auto_autorisee(sync, clip) -> bool:
    """Relit le choix après la copie locale, juste avant l'appel distant.

    Ne pas figer ce choix au début du lot : une désactivation pendant un
    transfert doit protéger ce clip et les suivants. Aucun verrou de réglages
    n'est maintenu pendant l'API ; une requête déjà partie peut encore aboutir.
    """
    return (blink_registre.camera_setting_key(sync, clip)
            in runtime.lire_suppression_auto())


# Pause entre le dernier téléchargement d'un module et ses suppressions
# (issue #167) : le module finit de traiter la dernière remontée.
PAUSE_AVANT_SUPPRESSIONS_S = 5


async def _supprimer_du_module(blink: Blink, sync, clips: list, state: dict,
                               output: Path) -> None:
    """Supprime du Sync Module, d'un seul trait, les clips téléchargés du tour.

    Supprimer chaque clip juste après son téléchargement intercalait une
    commande entre deux remontées : le module, encore occupé par la
    suppression, refusait la remontée suivante (« System is busy »), qui
    attendait alors 5 s ou plus. Mesuré dans l'issue #167 : 3 min 20 au lieu
    de 2 min 10 pour dix clips. Toutes les remontées d'abord, puis toutes les
    suppressions, sous le même verrou du module.

    La copie locale est déjà valide et inscrite : une panne de l'API de
    suppression ne doit ni annuler ce succès, ni arrêter les suppressions
    suivantes. Le choix est relu juste avant chaque appel distant
    (_suppression_auto_autorisee) : une désactivation entre-temps protège
    les clips restants."""
    if not clips:
        return
    await asyncio.sleep(PAUSE_AVANT_SUPPRESSIONS_S)
    for clip in clips:
        if not _suppression_auto_autorisee(sync, clip):
            continue
        try:
            supprime = await clip.delete_video(blink)
        except Exception as error:
            print(msg("sync_suppression_impossible", type=type(error).__name__))
            continue
        if supprime:
            print(msg("sync_supprime_auto"))
            state["clips"][blink_registre.state_key(sync, clip)]["source_deleted"] = True
            blink_registre.save_download_state(output, state)
        else:
            print(msg("sync_suppression_echec"))


async def _telecharger_cloud(blink: Blink, args, output: Path, state: dict,
                             plan: _PlanCloud, jobs: list,
                             progression: _ProgressionTelechargement) -> CloudResult:
    """Exécute les jobs cloud seuls ou les replis d'un job USB en échec."""
    if not plan.clips:
        return CloudResult()

    downloaded = failed = adopted_execution = skipped_execution = 0
    echecs = {}
    # Un job déjà terminé a réussi par l'USB : son équivalent cloud est bien
    # un doublon, jamais un second clip à faire avancer dans la barre.
    skipped_usb = sum(1 for job in jobs if job.cloud is not None and job.done)
    jobs_a_executer = [
        job for job in jobs if job.cloud is not None and not job.done
    ]
    # Un titre de phase remet la barre SSE en mode indéterminé. Ne l'émettre
    # que si une vraie opération cloud va donc produire les ticks suivants ;
    # lorsque tous ses clips sont déjà venus de l'USB, la barre doit rester à
    # N/N au lieu de finir visuellement sur un spinner.
    if jobs_a_executer:
        print(msg("cloud_section_titre"))

    # Entrées déjà associées à un clip (audit du 26/09/2026, B01) : celles du
    # plan d'inventaire, puis celles que ce passage associe au fil de l'eau.
    # Un job terminé par l'USB a lié sa nouvelle entrée USB à son clip cloud :
    # elle ne peut pas absorber un clip cloud voisin que le plan a séparé.
    consommees = set(plan.consommees)
    for job in jobs:
        if job.cloud is not None and job.done and job.usb is not None:
            plan_usb, clip_usb = job.usb
            consommees.add(blink_registre.state_key(plan_usb.sync, clip_usb))

    for job in jobs_a_executer:
        clip = job.cloud
        sync = _HubCloud(clip.network_id)
        cle_cloud = blink_registre.state_key(sync, clip, source="cloud")
        target = blink_models.target_path(output, clip, sync=sync, source="cloud")
        progression.commencer(target.name)
        resultat = "failed"
        echec = (blink_models.msg("cat_media"), blink_models.msg("contenu_indisponible"))
        partiel = target.with_suffix(target.suffix + ".part")
        partiel.unlink(missing_ok=True)
        try:
            # Revalidation au dernier moment : un autre chemin du même passage
            # peut avoir acquis le média depuis la phase d'inventaire.
            cle_connue, entree_connue = blink_registre._trouver_entree(
                state, sync, clip, consumed=consommees, source="cloud",
            )
            if (
                isinstance(entree_connue, dict)
                and blink_registre._entree_deja_traitee(entree_connue)
                and not args.overwrite
            ):
                consommees.add(cle_connue)
                resultat = "skipped"
            elif (
                entree_connue is None
                and target.exists()
                and target.is_file()
                and md.valid_mp4_complet(target)
                and not args.overwrite
            ):
                blink_registre.remember_download(
                    state, sync, args.hub or "", clip, output, target,
                    source="cloud",
                )
                blink_registre.save_download_state(output, state)
                consommees.add(cle_cloud)
                adopted_execution += 1
                resultat = "adopted"
            else:
                runtime.creer_sous_sorties(target.parent)
                telecharge = await clip.download_to(blink, partiel)
                if telecharge and md.valid_mp4_complet(partiel):
                    partiel.replace(target)
                    blink_registre.remember_download(
                        state, sync, args.hub or "", clip, output, target,
                        source="cloud",
                    )
                    blink_registre.save_download_state(output, state)
                    consommees.add(cle_cloud)
                    downloaded += 1
                    resultat = "downloaded"
                    _journaliser_telechargement("cloud", target, output)
                    runtime.notifier_nouveau_media(
                        clip.name, target, "clip",
                        ai=blink_models.description_ia(clip))
                    if _suppression_auto_autorisee(sync, clip):
                        if await clip.delete_video(blink):
                            print(msg("cloud_supprime_auto"))
                            state["clips"][
                                blink_registre.state_key(sync, clip, source="cloud")
                            ]["source_deleted"] = True
                            blink_registre.save_download_state(output, state)
                        else:
                            print(msg("cloud_suppression_echec"))
                else:
                    if telecharge:
                        # Même raison nettoyée que l'USB (issue #49) : le .part
                        # existe encore, le finally ne l'efface qu'ensuite.
                        clip.download_issue = (
                            blink_models.msg("cat_donnees"),
                            f"{msg('mp4_tronque')} ({md.raison_refus_mp4(partiel)})",
                        )
                    echec = getattr(clip, "download_issue", None) or echec
                    print(msg("echec_categorie", categorie=echec[0], detail=echec[1]))
        except (ClientError, OSError, asyncio.TimeoutError) as erreur:
            echec = (blink_models.msg("cat_reseau"), type(erreur).__name__)
            print(msg("echec_categorie", categorie=echec[0], detail=echec[1]))
        except Exception as erreur:  # Isoler un clip invalide des suivants.
            echec = (blink_models.msg("cat_donnees"), type(erreur).__name__)
            print(msg("echec_categorie", categorie=echec[0], detail=echec[1]))
        finally:
            partiel.unlink(missing_ok=True)

        if resultat == "failed":
            failed += 1
            echecs.setdefault(echec, [0, target.name])[0] += 1
        elif resultat == "skipped":
            skipped_execution += 1
        job.done = True
        progression.terminer()

    _journaliser_echecs("cloud", echecs)
    resultat = CloudResult(
        downloaded=downloaded,
        adopted=plan.adopted + adopted_execution,
        skipped=plan.skipped + skipped_usb + skipped_execution,
        failed=failed,
    )
    print(msg("cloud_termine", downloaded=resultat.downloaded, adopted=resultat.adopted,
              skipped=resultat.skipped, failed=resultat.failed))
    return resultat


async def traiter_cloud(blink: Blink, args, modules: list) -> CloudResult:
    """Inventorie puis télécharge le cloud avec un compteur complet 0/N–N/N.

    ``un_passage`` utilise les mêmes briques avec les jobs USB pour former un
    total global. Cette enveloppe reste disponible aux tests et aux appelants
    cloud-only historiques.
    """
    output = args.output.resolve()
    state = blink_registre.load_download_state(output)
    if args.command == "download":
        runtime.travail(
            msg("travail_inventaire_clips"), 0, 0, cle="phase.inventory_clips",
        )
    plan = await _inventorier_cloud(blink, args, output, state, modules)
    if args.command != "download":
        return CloudResult(skipped=plan.skipped)
    jobs = [_DownloadJob(cloud=clip) for clip in plan.pending]
    progression = _ProgressionTelechargement(len(jobs))
    resultat = await _telecharger_cloud(
        blink, args, output, state, plan, jobs, progression,
    )
    progression.finir()
    return resultat


ATTENTE_DOSSIER_SORTIES = 5  # secondes entre deux regards sur le dossier


async def _attendre_dossier_sorties(output: Path) -> bool:
    """Patiente tant que le dossier choisi est absent (issue #134).

    Un disque monté en retard : le passage part dès qu'il arrive, sans attendre
    la prochaine échéance. Signalé une seule fois, le journal ne se remplit
    pas pendant une nuit de panne. False si l'arrêt est demandé entre-temps."""
    signale = False
    while not runtime.arret_demande():
        try:
            runtime.exiger_dossier_sorties(output)
        except runtime.DossierSortiesAbsent as erreur:
            if not signale:
                print(erreur, flush=True)
                signale = True
            await asyncio.sleep(ATTENTE_DOSSIER_SORTIES)
            continue
        if signale:
            print(msg("dossier_sorties_retrouve"), flush=True)
        return True
    return False


async def _faire_passage(blink: Blink, args, modules: list,
                         repetition: bool) -> _ResultatPassage:
    """Exécute un passage sous son verrou et nettoie toujours sa publication."""
    execute = False
    try:
        # « list » n'écrit rien : seul le rapatriement a besoin du dossier. Une
        # boucle l'attend ; un passage unique échoue, pour le dire à qui l'a
        # demandé.
        if args.command == "download":
            if repetition and not await _attendre_dossier_sorties(args.output):
                return _ResultatPassage(0, False)
            runtime.exiger_dossier_sorties(args.output)
        # Un seul rapatriement à la fois, quelle que soit la source : deux
        # processus qui prennent le même clip écriraient le même fichier
        # partiel, et le premier renommage laisserait l'autre dans le vide.
        with runtime.verrou("download", "download", attente=30):
            execute = True
            try:
                code = await un_passage(blink, args, modules)
            finally:
                # Le dernier N/N reste brièvement consultable par la sonde web,
                # sans être considéré comme un travail encore actif.
                runtime.fin_travail(conserver=10)
            return _ResultatPassage(code, True)
    except runtime.BusyError as erreur:
        print(msg("telechargement_deja_en_cours", erreur=erreur))
        # Dans une boucle, l'autre worker fait déjà le travail et le prochain
        # tour réessaiera. Pour un clic manuel, répondre succès ferait lancer
        # la fusion puis afficher « terminé » alors qu'aucun téléchargement de
        # ce clic n'a eu lieu.
        return _ResultatPassage(0 if repetition else 1, False)
    except Exception as erreur:
        print(msg("tour_interrompu", erreur=erreur))
        return _ResultatPassage(1, execute)


async def _attendre_echeance(echeance: float) -> bool:
    """Attend une échéance en restant sensible à « stop » chaque seconde."""
    while not runtime.arret_demande():
        reste = echeance - time.monotonic()
        if reste <= 0:
            return True
        await asyncio.sleep(min(1.0, reste))
    return False


async def _boucler_sources(blink: Blink, args, modules: list,
                           usb_minutes: int, cloud_minutes: int) -> int:
    """Planifie USB et cloud ensemble, avec deux cadences indépendantes.

    Le premier tour porte toujours sur ``all`` : après un changement de
    stockage, l'inventaire connaît donc tous les clips avant le premier octet
    transféré et publie un dénominateur unique. Les tours suivants ne réveillent
    chaque source qu'à sa propre cadence ; si les deux échéances coïncident, un
    nouveau passage global conserve la même propriété.
    """
    periode_usb = usb_minutes * 60
    periode_cloud = cloud_minutes * 60
    # Tant que le verrou n'a pas réellement été obtenu, le bootstrap global
    # n'est pas accompli. Une actualisation manuelle présente au démarrage ne
    # doit pas transformer le prochain vrai tour en cloud-only.
    while not runtime.arret_demande():
        debut = time.monotonic()
        premier = copy.copy(args)
        premier.source = "all"
        resultat = await _faire_passage(blink, premier, modules, repetition=True)
        if resultat.execute:
            break
        if not await _attendre_echeance(time.monotonic() + 1):
            return 0
    else:
        return 0
    echeance_usb = debut + periode_usb
    echeance_cloud = debut + periode_cloud
    if not modules:
        echeance_usb = float("inf")

    while not runtime.arret_demande():
        prochaine = min(echeance_usb, echeance_cloud)
        if not await _attendre_echeance(prochaine):
            break

        maintenant = time.monotonic()
        usb_du = maintenant >= echeance_usb
        cloud_du = maintenant >= echeance_cloud
        tour = copy.copy(args)
        tour.source = "all" if usb_du and cloud_du else ("usb" if usb_du else "cloud")
        await _faire_passage(blink, tour, modules, repetition=True)

        # Échéances ancrées au début, jamais à la fin du passage : un tour long
        # saute ses créneaux dépassés sans décaler définitivement les suivants.
        maintenant = time.monotonic()
        if usb_du:
            while echeance_usb <= maintenant:
                echeance_usb += periode_usb
        if cloud_du:
            while echeance_cloud <= maintenant:
                echeance_cloud += periode_cloud
    return 0


async def boucler(blink: Blink, args, modules: list) -> int:
    """Répète les passages demandés en gardant la session Blink ouverte.

    La session est ouverte une fois pour toutes : à cadence rapide, se
    reconnecter à chaque tour coûterait plus cher que le travail lui-même, et
    multiplierait les authentifications sans raison.

    Seul BusyError était intercepté auparavant : une panne HTTP, une erreur
    d'authentification ou un schéma Blink inattendu remontait alors hors de la
    boucle et tuait définitivement ce worker de fond (I-17). On élargit donc la
    capture à toute erreur du tour, en la journalisant, pour qu'un incident
    transitoire attende simplement le prochain passage au lieu d'exiger un
    redémarrage manuel. Ctrl+C (KeyboardInterrupt) et l'annulation de la tâche
    restent hors de `Exception` : ils continuent d'arrêter la boucle."""
    usb_minutes = getattr(args, "usb_loop", None)
    cloud_minutes = getattr(args, "cloud_loop", None)
    if usb_minutes is not None and cloud_minutes is not None:
        return await _boucler_sources(
            blink, args, modules, usb_minutes, cloud_minutes,
        )

    while not runtime.arret_demande():
        echeance = time.monotonic() + (args.loop or 0) * 60
        resultat = await _faire_passage(
            blink, args, modules, repetition=bool(args.loop),
        )
        code = resultat.code
        if not args.loop:
            return code
        # Échéance calculée depuis le début du tour, pas depuis sa fin : un
        # tour plus lent que la cadence ne doit pas décaler tous les suivants
        # d'autant (O-05). Un tour trop lent saute simplement son repos.
        if not await _attendre_echeance(echeance):
            break
    return 0


async def un_passage(blink: Blink, args, modules: list) -> int:
    """Un tour : inventorie tout, puis exécute un plan global et dédupliqué."""
    had_error = False
    neufs_total = 0

    # ``list`` n'a rien à transférer : conserver son chemin léger et ses
    # sorties par source, sans créer un faux travail dans l'interface.
    if args.command != "download":
        for name, sync in ([] if args.source == "cloud" else modules):
            print(msg("stockage_local_titre", nom=name))
            try:
                with hub_lock(name):
                    clips = await blink_models.read_local_manifest(sync)
            except runtime.BusyError as error:
                print(msg("module_occupe", erreur=error))
                had_error = True
                continue
            except RuntimeError as error:
                print(msg("indisponible", erreur=error))
                had_error = True
                continue
            clips = blink_models.filter_clips(clips, args.camera, args.since)
            clips, doublons = blink_registre.dedupliquer_manifeste_usb(sync, clips)
            if doublons:
                print(msg("manifeste_doublons", doublons=doublons))
            blink_models.print_clip_summary(clips)
        if args.source != "usb":
            resultat_cloud = await traiter_cloud(blink, args, modules)
            had_error = resultat_cloud.had_error or had_error
        return 1 if had_error else 0

    output = args.output.resolve()
    state = blink_registre.load_download_state(output)
    runtime.travail(msg("travail_inventaire_clips"), 0, 0,
                    cle="phase.inventory_clips")

    # Phase 1 : tous les manifestes et tous les filtres avant le premier octet
    # transféré. C'est la seule manière de connaître un vrai total global.
    plans_usb = []
    for name, sync in ([] if args.source == "cloud" else modules):
        print(msg("stockage_local_inventaire_titre", nom=name))
        runtime.travail(msg("travail_inventaire_clips"), 0, 0,
                        cle="phase.inventory_clips")
        try:
            with hub_lock(name):
                clips = await blink_models.read_local_manifest(sync)
        except runtime.BusyError as error:
            print(msg("module_occupe", erreur=error))
            had_error = True
            continue
        except RuntimeError as error:
            print(msg("indisponible", erreur=error))
            had_error = True
            continue

        clips = blink_models.filter_clips(clips, args.camera, args.since)
        clips, doublons = blink_registre.dedupliquer_manifeste_usb(sync, clips)
        if doublons:
            print(msg("manifeste_doublons", doublons=doublons))
        blink_models.print_clip_summary(clips)
        print(msg("destination", output=output))
        pending = []
        adopted = abandonnes = 0
        index_registre = blink_registre._index_registre(state)
        correspondances = blink_registre._apparier_registre(
            state, sync, clips, index_registre,
        )
        for indice_clip, clip in enumerate(clips):
            target = blink_models.target_path(
                output, clip, sync=sync, source="usb",
            )
            _, entree_connue = correspondances.get(indice_clip, (None, None))
            if isinstance(entree_connue, dict) and entree_connue.get("excluded"):
                continue
            if (
                isinstance(entree_connue, dict)
                and blink_registre._entree_deja_traitee(entree_connue)
                and not args.overwrite
            ):
                continue
            if (
                entree_connue is None
                and target.exists()
                and target.is_file()
                and md.valid_mp4_complet(target)
                and not args.overwrite
            ):
                blink_registre.remember_download(
                    state, sync, name, clip, output, target,
                )
                adopted += 1
                continue
            if (_usb_abandonne(blink_registre.state_key(sync, clip))
                    and not args.overwrite):
                abandonnes += 1
                continue
            pending.append(clip)

        blink_registre.save_download_state(output, state)
        deja = len(clips) - len(pending) - abandonnes
        if abandonnes:
            print(msg("usb_abandonnes", n=abandonnes, essais=MAX_REFUS_IDENTIQUES))
        print(msg("incremental", nouveaux=len(pending), deja=deja))
        if pending:
            _journaliser_inventaire("usb", len(state["clips"]), len(pending), deja)
        plans_usb.append(_PlanUSB(name, sync, clips, pending, adopted))

    plan_cloud = _PlanCloud()
    if args.source != "usb":
        runtime.travail(msg("travail_inventaire_clips"), 0, 0,
                        cle="phase.inventory_clips")
        try:
            plan_cloud = await _inventorier_cloud(blink, args, output, state, modules)
        except Exception as error:
            # Un cloud momentanément indisponible ne doit pas jeter le plan USB
            # déjà inventorié : il sera retenté au prochain passage.
            print(msg("cloud_indisponible", type=type(error).__name__, erreur=error))
            had_error = True

    # Un job par clip USB ; un clip cloud corrélé devient son repli. Les clips
    # cloud sans pendant USB forment leurs propres jobs. ``--overwrite`` garde
    # volontairement les deux téléchargements, comme auparavant.
    jobs = []
    clips_usb = []
    sync_par_clip = {}
    for plan in plans_usb:
        for clip in plan.pending:
            job = _DownloadJob(usb=(plan, clip))
            plan.jobs.append(job)
            jobs.append(job)
            clips_usb.append(clip)
            sync_par_clip[id(clip)] = plan.sync

    cloud_apparies = set()
    if clips_usb and plan_cloud.pending and not args.overwrite:
        paires = blink_models._apparier_evenements(
            clips_usb,
            plan_cloud.pending,
            compatibles=lambda local, distant: blink_models._meme_camera(
                local, distant, sync_gauche=sync_par_clip.get(id(local)),
            ),
        )
        for indice_usb, indice_cloud in paires:
            jobs[indice_usb].cloud = plan_cloud.pending[indice_cloud]
            cloud_apparies.add(indice_cloud)
    for indice, clip in enumerate(plan_cloud.pending):
        if indice not in cloud_apparies:
            jobs.append(_DownloadJob(cloud=clip))

    progression = _ProgressionTelechargement(len(jobs))

    # Phase 2a : USB, regroupé par module pour n'occuper qu'une source à la
    # fois. Un échec ayant un équivalent cloud garde le même job inachevé : le
    # repli le terminera sans modifier le dénominateur.
    for plan in plans_usb:
        if not plan.jobs:
            continue
        print(msg("stockage_local_titre", nom=plan.nom))
        downloaded = skipped = failed = echecs_sans_repli = 0
        a_supprimer = []
        echecs = {}
        abandons = []
        try:
            with hub_lock(plan.nom):
                for job in plan.jobs:
                    clip = job.usb[1]
                    target = blink_models.target_path(
                        output, clip, sync=plan.sync, source="usb",
                    )
                    progression.commencer(target.name)
                    try:
                        resultat = await download_clip(
                            blink, clip, target, args.overwrite,
                        )
                    except Exception as error:
                        # Le nom de la classe seulement : c'est du code, pas
                        # une donnée. Le texte de l'exception peut contenir
                        # une URL privée (identifiants de compte et de réseau),
                        # jamais imprimée (PR #53).
                        print(msg("usb_echec", type=type(error).__name__))
                        resultat = "failed"

                    if resultat == "downloaded":
                        downloaded += 1
                        blink_registre.remember_download(
                            state, plan.sync, plan.nom, clip, output, target,
                        )
                        blink_registre.save_download_state(output, state)
                        _journaliser_telechargement("usb", target, output)
                        runtime.notifier_nouveau_media(clip.name, target, "clip")
                        if _suppression_auto_autorisee(plan.sync, clip):
                            # Supprimée après le dernier téléchargement du
                            # module, pas tout de suite (issue #167).
                            a_supprimer.append(clip)
                    elif resultat == "skipped":
                        skipped += 1
                        if target.exists() and md.valid_mp4(target):
                            blink_registre.remember_download(
                                state, plan.sync, plan.nom, clip, output, target,
                            )
                            blink_registre.save_download_state(output, state)
                    else:
                        failed += 1
                        if job.cloud is None:
                            echecs_sans_repli += 1
                        print(msg("usb_echec_final"))
                        motif = getattr(clip, "download_issue", None) or (
                            blink_models.msg("cat_media"),
                            blink_models.msg("contenu_indisponible"))
                        echecs.setdefault(motif, [0, target.name])[0] += 1
                        if _noter_refus_usb(
                                blink_registre.state_key(plan.sync, clip),
                                getattr(clip, "empreinte_refusee", None)):
                            abandons.append(target.name)

                    if resultat != "failed" or job.cloud is None:
                        job.done = True
                        progression.terminer()
                await _supprimer_du_module(blink, plan.sync, a_supprimer, state, output)
        except runtime.BusyError as error:
            print(msg("module_occupe", erreur=error))
            failed = len(plan.jobs)
            for job in plan.jobs:
                if job.done:
                    continue
                clip = job.usb[1]
                target = blink_models.target_path(
                    output, clip, sync=plan.sync, source="usb",
                )
                progression.commencer(target.name)
                if job.cloud is None:
                    echecs_sans_repli += 1
                    job.done = True
                    progression.terminer()

        _journaliser_echecs("usb", echecs)
        for nom in abandons:
            moment = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            runtime.ajouter_ligne(
                JOURNAL_TELECHARGEMENTS,
                f"{moment}  " + msg("journal_abandon_usb", nom=nom,
                                    essais=MAX_REFUS_IDENTIQUES))
        print(msg("usb_termine", downloaded=downloaded, skipped=skipped, failed=failed))
        # Un échec USB corrélé au cloud n'est pas encore définitif : le même job
        # sera tenté juste après par cette seconde source. Seul l'échec du repli
        # (compté par resultat_cloud) doit alors rendre le passage non nul.
        had_error = had_error or echecs_sans_repli > 0
        neufs_total += downloaded

    # Phase 2b : cloud seul ou repli d'un USB en échec.
    if args.source != "usb":
        resultat_cloud = await _telecharger_cloud(
            blink, args, output, state, plan_cloud, jobs, progression,
        )
        had_error = resultat_cloud.had_error or had_error
        neufs_total += resultat_cloud.new_downloads

    progression.finir()

    if args.command == "download":
        # Les vignettes avant la notification : le clic sur le toast ouvre la
        # page, qui doit les trouver prêtes. Hors du fil de la boucle (ffmpeg
        # bloque) ; run_in_executor plutôt que asyncio.to_thread, absent de
        # Python 3.8 (édition Windows 7).
        await asyncio.get_running_loop().run_in_executor(None, _preparer_vignettes)
        # Ligne de synthèse, toutes sources confondues.
        print(msg("nouveaux_clips", n=neufs_total))
        runtime.marquer("download")
        if neufs_total:
            # Le verbe qui ramène est celui qui annonce : « watch » regarde les
            # caméras, il n'a pas à parler des clips.
            # Suit la langue de la page (runtime.lire_langue(), voir tray.py) :
            # une notification système reste visible même fenêtre fermée, elle
            # doit parler la même langue que ce que l'utilisateur a choisi.
            cle = "notif_corps_singulier" if neufs_total == 1 else "notif_corps_pluriel"
            corps = msg(cle, n=neufs_total)
            runtime.ajouter_ligne(
                JOURNAL_TELECHARGEMENTS,
                f"{dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}  notification  "
                + msg("journal_clips_annonces", n=neufs_total),
            )
            # Le port configuré, pas 8765 en dur : sans ça, la notification
            # pointait vers la mauvaise page dès que l'utilisateur changeait
            # de port dans les réglages (revue du 27/08, bug 5).
            port = runtime.lire_reglages()["port"]
            runtime.toast("Blink", corps, url=f"http://127.0.0.1:{port}/")

    return 1 if had_error else 0
