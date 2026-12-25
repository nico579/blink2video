"""Un clip abîmé sur la clé USB du module était redemandé sans fin, et le
journal n'en disait rien : « nouveaux 2 » toutes les dix minutes, sans raison
(décembre 2026). Vrais un_passage() et download_clip(), module simulé.

Exécution :

    python -B -m unittest -v test_usb_clip_abime
"""

import contextlib
import datetime as dt
import io
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ["BLINK_BOOTSTRAP"] = "none"

import blink2video  # noqa: E402,F401 - bootstrap neutralisé avant import
import blink_engine  # noqa: E402
import blink_models  # noqa: E402
import merge_daily as md  # noqa: E402
import runtime  # noqa: E402
from test_usb_occupe_et_niveau_h264 import ACCEPTE, MP4  # noqa: E402

ABIME = MP4 + b"abime"
RAISON = "outil=ffprobe ligne=error while decoding MB 32 47"


class ClipAbimeUsb(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporaire = tempfile.TemporaryDirectory(prefix="blink_abime_")
        self.addCleanup(temporaire.cleanup)
        self.racine = Path(temporaire.name)
        self.raison = RAISON
        self.transferts = 0
        blink_engine._REFUS_USB.clear()
        self.addCleanup(blink_engine._REFUS_USB.clear)

    def _clip(self, contenu, erreur=None):
        async def preparer(_blink):
            return ACCEPTE

        async def transferer(_blink, chemin):
            self.transferts += 1
            if erreur:
                raise erreur
            Path(chemin).write_bytes(contenu)
            return True

        # Neuf à chaque tour, comme le manifeste relu par blinkpy.
        return SimpleNamespace(
            id="1", name="Jardin", size=1,
            created_at=dt.datetime(2026, 12, 12, 11, 39, 35, tzinfo=dt.timezone.utc),
            prepare_download=preparer, download_video=transferer)

    async def _tour(self, contenu=ABIME, erreur=None, overwrite=False):
        arguments = SimpleNamespace(
            since=None, camera=None, command="download", hub=None, loop=None,
            output=self.racine / "clips", overwrite=overwrite, source="usb")
        with contextlib.ExitStack() as pile:
            for cible, nom, options in (
                    (runtime, "app_dir", {"return_value": self.racine}),
                    (runtime, "lire_langue", {"return_value": "fr"}),
                    (runtime, "lire_reglages", {"return_value": {"port": 8765}}),
                    (runtime, "lire_suppression_auto", {"return_value": set()}),
                    (runtime, "travail", {}), (runtime, "marquer", {}),
                    (runtime, "toast", {}), (runtime, "notifier_nouveau_media", {}),
                    (blink_engine, "_preparer_vignettes", {}),
                    (blink_engine, "hub_lock",
                     {"side_effect": lambda *_a: contextlib.nullcontext()}),
                    (blink_models, "read_local_manifest",
                     {"new": mock.AsyncMock(return_value=[self._clip(contenu, erreur)])}),
                    (md, "valid_mp4_complet",
                     {"side_effect": lambda p: Path(p).read_bytes() == MP4}),
                    (md, "raison_refus_mp4", {"side_effect": lambda _p: self.raison})):
                pile.enter_context(mock.patch.object(cible, nom, **options))
            pile.enter_context(contextlib.redirect_stdout(io.StringIO()))
            return await blink_engine.un_passage(
                object(), arguments, [("Maison", SimpleNamespace(sync_id=10, network_id=7))])

    def _journal(self):
        chemin = self.racine / blink_engine.JOURNAL_TELECHARGEMENTS
        return chemin.read_text(encoding="utf-8").splitlines()

    async def test_le_journal_dit_pourquoi_puis_le_clip_n_est_plus_redemande(self):
        codes = [await self._tour() for _ in range(5)]
        self.assertEqual(self.transferts, 3)
        self.assertEqual(codes, [1, 1, 1, 0, 0])
        journal = self._journal()
        echecs = [ligne for ligne in journal if "échecs  usb" in ligne]
        self.assertEqual(len(echecs), 3, journal)
        self.assertIn(f"[validation] {RAISON}", echecs[0])
        self.assertEqual(sum("abandon  usb" in ligne for ligne in journal), 1, journal)
        self.assertEqual(sum("nouveaux 1" in ligne for ligne in journal), 3, journal)

    async def test_overwrite_redemande_un_clip_abandonne(self):
        for _ in range(3):
            await self._tour()
        await self._tour(overwrite=True)
        self.assertEqual(self.transferts, 4)

    async def test_un_contenu_different_a_chaque_fois_n_est_pas_abandonne(self):
        for n in range(5):
            await self._tour(ABIME + bytes([n]))
        self.assertEqual(self.transferts, 5)

    async def test_un_clip_finalement_intact_est_acquis(self):
        await self._tour()
        await self._tour()
        self.assertEqual(await self._tour(MP4), 0)
        await self._tour(MP4)
        self.assertEqual(self.transferts, 3)

    async def test_sonde_absente_ou_page_d_erreur_ne_condamnent_pas_le_clip(self):
        for raison, contenu in (
                (md.msg("motif_outil_absent"), ABIME),
                ("outil=ffprobe lancement=TimeoutExpired", ABIME),
                (md.msg("motif_structure_mp4"), b"<html>occupe</html>")):
            with self.subTest(raison=raison):
                self.transferts, self.raison = 0, raison
                for _ in range(5):
                    await self._tour(contenu)
                self.assertEqual(self.transferts, 5)

    async def test_erreur_reseau_journalisee_sans_son_texte_ni_abandon(self):
        for _ in range(4):
            await self._tour(erreur=OSError("https://prive.invalid/compte/42"))
        self.assertEqual(self.transferts, 4)
        journal = "\n".join(self._journal())
        self.assertIn("[transfer] OSError", journal)
        self.assertNotIn("prive.invalid", journal)


if __name__ == "__main__":
    unittest.main()
