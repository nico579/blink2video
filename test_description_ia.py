"""Issue #181 : la description IA de Blink (``ai_vd``), les objets reconnus
(``cv_detection``) et le signalement d'un événement inhabituel
(``unusual_activity``), de l'inventaire v4 jusqu'au registre, au webhook et à
la page.

Aucune socket, aucun dossier réel : ``Auth.query`` et ``urlopen`` sont des
doubles, et chaque test écrit sous un dossier temporaire.

    python -B -m unittest -v test_description_ia.py
"""

from __future__ import annotations

import contextlib
import datetime as dt
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import blink_engine
import blink_models
import blink_registre
import runtime
from test_blink_models_manifeste_cloud_v4 import FauxBlinkV4, entree


AVEC_IA = {
    "ai_vd": {
        "full_description": "A person is walking in the yard near the gate.",
        "short_description": "A person is walking in the yard.",
    },
    "cv_detection": ["person"],
    "unusual_activity": {"is_unusual": False, "description": "This is a usual event."},
}


def clip_v4(identifiant=1, **extra):
    clip = blink_models.CloudClip(entree(identifiant, **extra))
    clip.inventaire = "v4"
    return clip


class DescriptionIA(unittest.TestCase):
    def test_lit_les_trois_champs(self):
        self.assertEqual(blink_models.description_ia(clip_v4(**AVEC_IA)), {
            "short": "A person is walking in the yard.",
            "full": "A person is walking in the yard near the gate.",
            "detections": ["person"],
            "unusual": False,
            "unusual_description": "This is a usual event.",
        })

    def test_sans_forfait_ia_rien(self):
        self.assertIsNone(blink_models.description_ia(clip_v4()))
        self.assertIsNone(blink_models.description_ia(clip_v4(
            ai_vd={}, cv_detection=[], unusual_activity={})))

    def test_clip_usb_sans_entree_brute(self):
        self.assertIsNone(blink_models.description_ia(SimpleNamespace(name="x")))

    def test_une_forme_inattendue_n_emporte_pas_les_autres(self):
        ia = blink_models.description_ia(clip_v4(
            ai_vd="texte au lieu d'un objet", cv_detection=["car", 3, " "],
            unusual_activity={"is_unusual": "yes", "description": 12}))
        self.assertEqual(ia, {"short": "", "full": "", "detections": ["car"],
                              "unusual": None, "unusual_description": ""})

    def test_une_seule_description_sert_aux_deux(self):
        ia = blink_models.description_ia(clip_v4(ai_vd={"full_description": "Ein Auto."}))
        self.assertEqual((ia["short"], ia["full"]), ("Ein Auto.", "Ein Auto."))

    def test_texte_borne(self):
        ia = blink_models.description_ia(clip_v4(ai_vd={"short_description": "a" * 10000}))
        self.assertEqual(len(ia["short"]), blink_models.LONGUEUR_MAX_TEXTE_IA)


class LangueDemandee(unittest.IsolatedAsyncioTestCase):
    async def _requete(self, langue):
        blink = FauxBlinkV4([{"media": [entree(1)], "pagination_key": 0}])
        with mock.patch.object(runtime, "lire_langue", return_value=langue), \
                contextlib.redirect_stdout(io.StringIO()):
            await blink_models.read_cloud_manifest(blink, None)
        return blink, blink.requetes[0]["headers"]

    async def test_langue_de_la_page(self):
        _, entetes = await self._requete("de")
        self.assertEqual(entetes["Accept-Language"], "de-DE,de;q=0.9")
        self.assertEqual(entetes["Authorization"], "Bearer t")

    async def test_l_en_tete_de_session_reste_intact(self):
        blink, _ = await self._requete("fr")
        self.assertEqual(blink.auth.header, {"Authorization": "Bearer t"})


class Registre(unittest.TestCase):
    def setUp(self):
        self.dossier = tempfile.TemporaryDirectory(prefix="blink-ia-")
        self.output = Path(self.dossier.name) / "Blink_Clips"
        self.output.mkdir()
        self.target = self.output / "jardin" / "clip.mp4"
        self.target.parent.mkdir()
        self.target.write_bytes(b"x")
        self.sync = SimpleNamespace(sync_id=7, network_id=7)

    def tearDown(self):
        self.dossier.cleanup()

    def _retenir(self, clip):
        state = {"clips": {}}
        blink_registre.remember_download(
            state, self.sync, "", clip, self.output, self.target, source="cloud")
        return state, next(iter(state["clips"].values()))

    def test_retenue_au_telechargement(self):
        _, entree_registre = self._retenir(clip_v4(**AVEC_IA))
        self.assertEqual(entree_registre["ai"]["short"], "A person is walking in the yard.")

    def test_absente_sans_forfait(self):
        _, entree_registre = self._retenir(clip_v4())
        self.assertNotIn("ai", entree_registre)

    def test_completee_puis_stable(self):
        _, entree_registre = self._retenir(clip_v4())
        self.assertTrue(blink_registre.completer_description_ia(
            entree_registre, clip_v4(**AVEC_IA)))
        self.assertFalse(blink_registre.completer_description_ia(
            entree_registre, clip_v4(**AVEC_IA)))
        # Ce que Blink ne dit plus n'efface pas ce qui est noté.
        self.assertFalse(blink_registre.completer_description_ia(entree_registre, clip_v4()))
        self.assertEqual(entree_registre["ai"]["detections"], ["person"])

    def test_une_copie_ancienne_ne_l_efface_pas(self):
        state, _ = self._retenir(clip_v4(**AVEC_IA))
        blink_registre.save_download_state(self.output, state)
        ancienne = json.loads(json.dumps(state))
        for valeur in ancienne["clips"].values():
            valeur.pop("ai")
        blink_registre.save_download_state(self.output, ancienne)
        relu = blink_registre.load_download_state(self.output)
        self.assertEqual(next(iter(relu["clips"].values()))["ai"]["detections"], ["person"])


class RattrapageParLInventaire(unittest.IsolatedAsyncioTestCase):
    """Le texte arrive après le clip : l'inventaire suivant le rattrape."""

    async def test_clip_deja_acquis_complete(self):
        with tempfile.TemporaryDirectory(prefix="blink-ia-inv-") as dossier:
            racine = Path(dossier)
            output = racine / "Blink_Clips"
            target = output / "jardin" / "clip.mp4"
            target.parent.mkdir(parents=True)
            target.write_bytes(b"x")
            sans = clip_v4(42)
            state = {"clips": {}}
            blink_registre.remember_download(
                state, blink_engine._HubCloud(7), "", sans, output, target, source="cloud")
            blink_registre.save_download_state(output, state)

            avec = blink_models.CloudClip(dict(sans.raw, **AVEC_IA))
            avec.inventaire = "v4"
            arguments = SimpleNamespace(
                camera=None, hub=None, command="download", overwrite=False, since=None)
            with mock.patch.object(runtime, "app_dir", return_value=racine), \
                    mock.patch.object(blink_models, "read_cloud_manifest",
                                      new=mock.AsyncMock(return_value=[avec])), \
                    mock.patch.object(blink_engine, "_migrer_inventaire_v4",
                                      new=mock.AsyncMock(return_value=set())), \
                    contextlib.redirect_stdout(io.StringIO()):
                plan = await blink_engine._inventorier_cloud(
                    object(), arguments, output, state, [])
            self.assertEqual(plan.pending, [])
            relu = blink_registre.load_download_state(output)
            self.assertEqual(next(iter(relu["clips"].values()))["ai"]["short"],
                             "A person is walking in the yard.")


class Webhook(unittest.TestCase):
    def _charge(self, **options):
        envoyees = []

        class Reponse:
            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

        def ouvrir(requete, timeout):
            envoyees.append(json.loads(requete.data))
            return Reponse()

        with mock.patch.object(runtime, "lire_reglages",
                               return_value={"webhook_notif_url": "http://domotique.invalid/x"}), \
                mock.patch.object(runtime.urllib.request, "urlopen", side_effect=ouvrir):
            runtime.notifier_nouveau_media("Jardin", Path("clip.mp4"), "clip", **options)
        return envoyees[0]

    def test_description_transmise(self):
        ia = blink_models.description_ia(clip_v4(**AVEC_IA))
        self.assertEqual(self._charge(ai=ia)["ai"], ia)

    def test_cle_toujours_presente(self):
        self.assertIn("ai", self._charge())
        self.assertIsNone(self._charge()["ai"])


if __name__ == "__main__":
    unittest.main()
