"""Issues #161 et #162.

#161 : pendant un enregistrement, le Sync Module répond à la demande de
remontée d'un clip par ``{"message": "System is busy, please wait", "code":
307}``. blinkpy rend ce corps tel quel ; ce dictionnaire non vide passait pour
un succès, et le transfert échouait ensuite faute de fichier.

#162 : la commande de normalisation déclare sa cadence à l'encodeur. Sans
elle, le ffmpeg de Debian (image Docker) annonce le niveau H.264 6.2, que iOS
refuse de lire.

Exécution :

    python -B -m unittest -v test_usb_occupe_et_niveau_h264.py
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

os.environ["BLINK_BOOTSTRAP"] = "none"

import blink2video  # noqa: E402,F401 - bootstrap neutralisé avant import
import blink_engine  # noqa: E402
import merge_daily as md  # noqa: E402

OCCUPE = {"message": "System is busy, please wait", "error": None, "code": 307}
ACCEPTE = {"id": 991, "network_id": 7, "state": "new"}


def _boite(nom: bytes, contenu: bytes = b"") -> bytes:
    return (len(contenu) + 8).to_bytes(4, "big") + nom + contenu


MP4 = (_boite(b"ftyp", b"isom\x00\x00\x02\x00isomiso2") + _boite(b"moov")
       + _boite(b"mdat", b"paquet"))


class ClipUsb:
    """Clip USB dont la demande de remontée répond selon ``reponses``."""

    def __init__(self, reponses):
        self.reponses = list(reponses)
        self.demandes = 0
        self.transferts = 0

    async def prepare_download(self, _blink):
        self.demandes += 1
        return self.reponses.pop(0)

    async def download_video(self, _blink, chemin):
        self.transferts += 1
        Path(chemin).write_bytes(MP4)
        return True


class PreparationModuleOccupe(unittest.TestCase):
    def setUp(self):
        self.temporaire = tempfile.TemporaryDirectory(prefix="blink_161_")
        self.cible = Path(self.temporaire.name) / "jardin" / "clip.mp4"
        self.attentes = []

        async def attendre(delai):
            self.attentes.append(delai)

        self.correctifs = contextlib.ExitStack()
        self.correctifs.enter_context(
            mock.patch.object(blink_engine.asyncio, "sleep", new=attendre))
        self.correctifs.enter_context(mock.patch.object(
            blink_engine.md, "valid_mp4_complet", side_effect=blink_engine.md.valid_mp4))

    def tearDown(self):
        self.correctifs.close()
        self.temporaire.cleanup()

    def telecharger(self, clip):
        with contextlib.redirect_stdout(io.StringIO()) as sortie:
            resultat = asyncio.run(
                blink_engine.download_clip(object(), clip, self.cible, False))
        return resultat, sortie.getvalue()

    def test_module_occupe_puis_libre_le_clip_arrive(self):
        clip = ClipUsb([OCCUPE, OCCUPE, ACCEPTE])

        resultat, sortie = self.telecharger(clip)

        self.assertEqual(resultat, "downloaded")
        self.assertEqual((clip.demandes, clip.transferts), (3, 1))
        self.assertEqual(self.attentes, list(blink_engine.DELAIS_PREPARATION_OCCUPEE[:2]))
        self.assertIn("(1/4)", sortie)

    def test_module_toujours_occupe_echoue_sans_transfert(self):
        tentatives = len(blink_engine.DELAIS_PREPARATION_OCCUPEE)
        clip = ClipUsb([OCCUPE] * (tentatives + 1))

        resultat, sortie = self.telecharger(clip)

        self.assertEqual(resultat, "failed")
        self.assertEqual((clip.demandes, clip.transferts), (tentatives + 1, 0))
        self.assertIn("stage=preparation", sortie.replace("étape", "stage"))

    def test_reponse_acceptee_ne_fait_pas_attendre(self):
        clip = ClipUsb([ACCEPTE])

        resultat, _ = self.telecharger(clip)

        self.assertEqual((resultat, self.attentes), ("downloaded", []))

    def test_reconnaissance_du_refus(self):
        occupe = blink_engine._reponse_module_occupe
        self.assertTrue(occupe(OCCUPE))
        self.assertTrue(occupe({"message": "System is busy"}))
        self.assertFalse(occupe(ACCEPTE))
        self.assertFalse(occupe(True))
        self.assertFalse(occupe(None))


class CadenceDeclareeALEncodeur(unittest.TestCase):
    def test_normalisation_passe_r_a_libx264(self):
        commandes = []

        def demarrer(commande, **_options):
            commandes.append(commande)
            raise OSError("arrêt de l'essai avant ffmpeg")

        clip = md.ClipInfo(dt.datetime(2026, 11, 20, tzinfo=dt.timezone.utc),
                           Path("clip.mp4"), 45.0, 1440, 1440, 15.0, True)
        with mock.patch.object(md.runtime, "demarrer", side_effect=demarrer), \
                contextlib.suppress(OSError):
            md.run_ffmpeg_batch("ffmpeg", [clip], 1920, 1920, 30.0,
                                ZoneInfo("UTC"), None, "veryfast", 23,
                                Path("sortie.mp4"))

        commande = commandes[0]
        self.assertEqual(commande[commande.index("-r") + 1], "30")
        self.assertLess(commande.index("-c:v"), commande.index("-r"))


if __name__ == "__main__":
    unittest.main()
