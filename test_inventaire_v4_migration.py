"""Issue #159 : la 0.30.2 retéléchargeait toute l'archive cloud.

L'inventaire v4 donne à chaque enregistrement un nouvel identifiant et un
``created_at`` qui marque le début de l'enregistrement, là où l'ancien
manifeste donnait la fin de sa mise en ligne (15 s d'écart en médiane, 299 s
au plus sur le compte du rapporteur). Aucune entrée du registre n'était donc
reconnue. Ces tests jouent un passage cloud complet sur un registre réel,
dans un dossier temporaire, avec un manifeste et des transferts simulés :
aucune socket, aucun compte.

Exécution :

    python -B -m unittest -v test_inventaire_v4_migration.py
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ["BLINK_BOOTSTRAP"] = "none"

import blink2video  # noqa: E402,F401 - bootstrap neutralisé avant import
import blink_engine  # noqa: E402
import blink_models  # noqa: E402
import blink_registre  # noqa: E402

DEBUT = dt.datetime(2026, 11, 20, 12, 0, tzinfo=dt.timezone.utc)


def _boite(nom: bytes, contenu: bytes = b"") -> bytes:
    return (len(contenu) + 8).to_bytes(4, "big") + nom + contenu


def mp4(marque: bytes) -> bytes:
    """MP4 structurel ; ``marque`` en change le contenu, donc l'empreinte."""
    return (_boite(b"ftyp", b"isom\x00\x00\x02\x00isomiso2") + _boite(b"moov")
            + _boite(b"mdat", marque))


class Clip:
    """Surface d'un ``CloudClip`` suffisante pour l'inventaire et le registre."""

    def __init__(self, identifiant, instant, *, inventaire="v4",
                 device_id="cam-7", network_id="7", nom="jardin"):
        self.id = identifiant
        self.name = nom
        self.created_at = instant
        self.device_id = device_id
        self.network_id = network_id
        self.address = f"https://rest-test.invalid/media/{identifiant}"
        self.inventaire = inventaire
        self.download_issue = None


def arguments(output: Path, **changements):
    valeurs = dict(since=None, camera=None, command="download", output=output,
                   hub=None, overwrite=False, source="cloud", loop=None)
    valeurs.update(changements)
    return argparse.Namespace(**valeurs)


class PassageCloudV4(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temporaire = tempfile.TemporaryDirectory(prefix="blink_159_")
        racine = Path(self.temporaire.name)
        self.home = racine / "home"
        self.sortie = racine / "Blink_Clips"
        self.exclus = racine / "Blink_Excluded"
        self.home.mkdir()
        self.sortie.mkdir()
        self.ancien_home = os.environ.get("BLINK_HOME")
        os.environ["BLINK_HOME"] = str(self.home)
        blink_engine._TAILLES_V4.clear()

    async def asyncTearDown(self):
        if self.ancien_home is None:
            os.environ.pop("BLINK_HOME", None)
        else:
            os.environ["BLINK_HOME"] = self.ancien_home
        blink_engine._TAILLES_V4.clear()
        self.temporaire.cleanup()

    def acquerir(self, clip, contenu: bytes, **champs) -> tuple:
        """Entrée cloud déjà rapatriée, fichier présent, comme après un tour."""
        etat = blink_registre.load_download_state(self.sortie)
        sync = blink_engine._HubCloud(clip.network_id)
        cible = blink_models.target_path(self.sortie, clip, sync=sync, source="cloud")
        cible.parent.mkdir(parents=True, exist_ok=True)
        cible.write_bytes(contenu)
        blink_registre.remember_download(etat, sync, "", clip, self.sortie, cible,
                                         source="cloud")
        cle = blink_registre.state_key(sync, clip, source="cloud")
        etat["clips"][cle].update(champs)
        blink_registre.save_download_state(self.sortie, etat)
        return cle, cible

    async def passage(self, manifeste, tailles=None):
        """Un tour cloud ; ``tailles`` : {id v4: Content-Length ou None}."""
        tailles = tailles or {}
        telecharges, mesures = [], []

        def telechargeur(clip):
            async def telecharger(_blink, cible):
                telecharges.append(clip.id)
                cible.write_bytes(mp4(b"neuf-%d" % clip.id))
                return True
            return telecharger

        async def mesurer(_blink, adresse):
            identifiant = int(str(adresse).rsplit("/", 1)[1])
            mesures.append(identifiant)
            return tailles.get(identifiant)

        for clip in manifeste:
            clip.download_to = telechargeur(clip)
        with mock.patch.object(
            blink_models, "read_cloud_manifest",
            new=mock.AsyncMock(return_value=list(manifeste)),
        ), mock.patch.object(
            blink_models, "taille_media_cloud", new=mesurer,
        ), mock.patch.object(
            blink_engine.md, "valid_mp4_complet", side_effect=blink_engine.md.valid_mp4,
        ), contextlib.redirect_stdout(io.StringIO()) as sortie:
            resultat = await blink_engine.traiter_cloud(
                object(), arguments(self.sortie), [])
        self.journal = sortie.getvalue()
        return resultat, telecharges, mesures

    def registre(self) -> dict:
        return blink_registre.load_download_state(self.sortie)["clips"]

    # --- migration : clips déjà acquis par l'ancien manifeste -------------

    async def test_clip_v1_reconnu_par_sa_taille_n_est_pas_retelecharge(self):
        contenu = mp4(b"ancien")
        cle, _ = self.acquerir(Clip(111, DEBUT + dt.timedelta(seconds=15),
                                    inventaire="v1"), contenu)
        clip_v4 = Clip(9_000_000_001, DEBUT)

        resultat, telecharges, mesures = await self.passage(
            [clip_v4], {9_000_000_001: len(contenu)})

        self.assertEqual(telecharges, [])
        self.assertEqual(mesures, [9_000_000_001])
        self.assertEqual((resultat.downloaded, resultat.skipped), (0, 1))
        self.assertEqual(self.registre()[cle]["v4_id"], "9000000001")
        # La clé, l'instant et le chemin de l'entrée ne bougent pas.
        self.assertEqual(self.registre()[cle]["remote_id"], "111")

        # Le tour suivant reconnaît l'alias sans rien remesurer.
        blink_engine._TAILLES_V4.clear()
        resultat, telecharges, mesures = await self.passage([clip_v4])
        self.assertEqual((telecharges, mesures), ([], []))
        self.assertEqual(resultat.skipped, 1)

    async def test_ecart_de_299_s_reste_dans_la_fenetre(self):
        contenu = mp4(b"ancien")
        self.acquerir(Clip(111, DEBUT + dt.timedelta(seconds=299), inventaire="v1"),
                      contenu)
        _, telecharges, _ = await self.passage(
            [Clip(9_000_000_001, DEBUT)], {9_000_000_001: len(contenu)})
        self.assertEqual(telecharges, [])

    async def test_taille_differente_telecharge_comme_avant(self):
        contenu = mp4(b"ancien")
        cle, _ = self.acquerir(Clip(111, DEBUT + dt.timedelta(seconds=15),
                                    inventaire="v1"), contenu)

        resultat, telecharges, _ = await self.passage(
            [Clip(9_000_000_001, DEBUT)], {9_000_000_001: len(contenu) + 1})

        self.assertEqual(telecharges, [9_000_000_001])
        self.assertNotIn("v4_id", self.registre()[cle])

    async def test_hors_fenetre_ou_autre_camera_ne_mesure_rien(self):
        contenu = mp4(b"ancien")
        self.acquerir(Clip(111, DEBUT + dt.timedelta(seconds=601), inventaire="v1"),
                      contenu)
        self.acquerir(Clip(112, DEBUT + dt.timedelta(seconds=10), inventaire="v1",
                           device_id="cam-8"), contenu)

        _, telecharges, mesures = await self.passage(
            [Clip(9_000_000_001, DEBUT)], {9_000_000_001: len(contenu)})

        self.assertEqual(mesures, [])
        self.assertEqual(telecharges, [9_000_000_001])

    async def test_mesure_impossible_remet_le_clip_au_tour_suivant(self):
        contenu = mp4(b"ancien")
        self.acquerir(Clip(111, DEBUT + dt.timedelta(seconds=15), inventaire="v1"),
                      contenu)

        resultat, telecharges, _ = await self.passage(
            [Clip(9_000_000_001, DEBUT)], {9_000_000_001: None})

        self.assertEqual(telecharges, [])
        self.assertEqual(resultat.downloaded, 0)
        self.assertIn("issue #159", self.journal)

    async def test_deux_clips_rapproches_departages_par_la_taille(self):
        # Écarts croisés : au plus proche, chaque clip irait à la mauvaise
        # entrée. La taille, elle, désigne la bonne.
        petit, grand = mp4(b"a"), mp4(b"bbbbbbbb")
        cle_a, _ = self.acquerir(Clip(111, DEBUT + dt.timedelta(seconds=40),
                                      inventaire="v1"), petit)
        cle_b, _ = self.acquerir(Clip(112, DEBUT + dt.timedelta(seconds=25),
                                      inventaire="v1"), grand)
        clip_a = Clip(9_000_000_001, DEBUT)
        clip_b = Clip(9_000_000_002, DEBUT + dt.timedelta(seconds=20))

        _, telecharges, _ = await self.passage(
            [clip_a, clip_b],
            {9_000_000_001: len(petit), 9_000_000_002: len(grand)})

        self.assertEqual(telecharges, [])
        self.assertEqual(self.registre()[cle_a]["v4_id"], "9000000001")
        self.assertEqual(self.registre()[cle_b]["v4_id"], "9000000002")

    async def test_clip_exclu_par_l_utilisateur_ne_revient_pas(self):
        contenu = mp4(b"ancien")
        _, cible = self.acquerir(Clip(111, DEBUT + dt.timedelta(seconds=15),
                                      inventaire="v1"), contenu,
                                 excluded=True, excluded_at=DEBUT.isoformat())
        cible.unlink()

        _, telecharges, _ = await self.passage(
            [Clip(9_000_000_001, DEBUT)], {9_000_000_001: len(contenu)})

        self.assertEqual(telecharges, [])

    async def test_repli_v1_ne_mesure_rien(self):
        contenu = mp4(b"ancien")
        clip = Clip(111, DEBUT, inventaire="v1")
        self.acquerir(clip, contenu)

        _, telecharges, mesures = await self.passage([clip])

        self.assertEqual((telecharges, mesures), ([], []))

    # --- copies déjà téléchargées en double par la 0.30.2 -----------------

    async def test_copie_identique_de_la_0302_est_ecartee(self):
        contenu = mp4(b"meme-video")
        cle_v1, fichier_v1 = self.acquerir(
            Clip(111, DEBUT + dt.timedelta(seconds=15), inventaire="v1"), contenu)
        clip_v4 = Clip(9_000_000_001, DEBUT)
        cle_v4, fichier_v4 = self.acquerir(clip_v4, contenu)

        _, telecharges, mesures = await self.passage([clip_v4])

        registre = self.registre()
        self.assertEqual((telecharges, mesures), ([], []))
        self.assertEqual(registre[cle_v1]["v4_id"], "9000000001")
        self.assertFalse(registre[cle_v1].get("excluded"))
        self.assertTrue(fichier_v1.is_file())
        self.assertTrue(registre[cle_v4]["excluded"])
        self.assertFalse(fichier_v4.exists())
        # Rien n'est détruit : la copie attend dans Blink_Excluded.
        self.assertEqual(
            (self.exclus / registre[cle_v4]["path"]).read_bytes(), contenu)
        self.assertIn("Blink_Excluded", self.journal)

    async def test_meme_taille_contenu_different_reste_en_place(self):
        cle_v1, _ = self.acquerir(
            Clip(111, DEBUT + dt.timedelta(seconds=15), inventaire="v1"),
            mp4(b"video-1"))
        clip_v4 = Clip(9_000_000_001, DEBUT)
        cle_v4, fichier_v4 = self.acquerir(clip_v4, mp4(b"video-2"))

        await self.passage([clip_v4])

        registre = self.registre()
        self.assertNotIn("v4_id", registre[cle_v1])
        self.assertFalse(registre[cle_v4].get("excluded"))
        self.assertTrue(fichier_v4.is_file())


class TailleMediaCloud(unittest.IsolatedAsyncioTestCase):
    """La mesure lit l'en-tête puis ferme, sans jamais lire le corps."""

    class Reponse:
        def __init__(self, status=200, content_length=1234, headers=None):
            self.status = status
            self.content_length = content_length
            self.headers = headers or {}
            self.fermee = False

        def close(self):
            self.fermee = True

        async def read(self):  # pragma: no cover - ne doit jamais servir
            raise AssertionError("corps lu")

    async def _mesurer(self, reponse):
        with mock.patch.object(blink_models, "demander_media_cloud",
                               new=mock.AsyncMock(return_value=reponse)):
            return await blink_models.taille_media_cloud(object(), "https://x/m")

    async def test_content_length(self):
        reponse = self.Reponse()
        self.assertEqual(await self._mesurer(reponse), 1234)
        self.assertTrue(reponse.fermee)

    async def test_en_tete_brut_si_attribut_absent(self):
        reponse = self.Reponse(content_length=None, headers={"Content-Length": "77"})
        self.assertEqual(await self._mesurer(reponse), 77)

    async def test_refus_http_ou_sans_reponse(self):
        reponse = self.Reponse(status=400)
        self.assertIsNone(await self._mesurer(reponse))
        self.assertTrue(reponse.fermee)
        self.assertIsNone(await self._mesurer(None))


class InventaireV4MarqueSesClips(unittest.IsolatedAsyncioTestCase):
    async def test_clips_v4_marques_repli_v1_non(self):
        from test_blink_models_manifeste_cloud_v4 import FauxBlinkV4, entree

        blink = FauxBlinkV4(pages=[{"media": [entree(5)]}])
        with contextlib.redirect_stdout(io.StringIO()):
            clips = await blink_models.read_cloud_manifest(blink, 7)
        self.assertEqual([c.inventaire for c in clips], ["v4"])
        self.assertEqual(blink_models.CloudClip(entree(6)).inventaire, "v1")


if __name__ == "__main__":
    unittest.main()
