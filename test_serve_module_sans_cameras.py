"""Issue #172 : un module resté sans caméra après le démarrage du serveur.

blinkpy ne remplit sync.cameras qu'une fois, dans SyncModule.start(), et
seulement si le module a répondu juste avant ; refresh() ne reconstruit
jamais la liste. Chez le rapporteur, après une mise à jour, le module
« Innen » (des caméras hors ligne à ce moment-là) est resté vide : « Unknown
camera » pour toutes ses caméras jusqu'à un redémarrage manuel.

Exécution :

    python -B -m unittest -v test_serve_module_sans_cameras.py
"""

from __future__ import annotations

import contextlib
import io
import os
import tempfile
import unittest

os.environ["BLINK_BOOTSTRAP"] = "none"
_TEST_HOME = tempfile.TemporaryDirectory(prefix="blink-172-")
os.environ["BLINK_HOME"] = _TEST_HOME.name

import serve  # noqa: E402 - environnement isolé avant import


class FauxModule:
    """Un module tel que blinkpy le laisse : camera_list connue dès la
    connexion, cameras remplie par start() seulement quand il réussit."""

    def __init__(self, cameras_annoncees, *, deja_demarre=False, echecs=0):
        self.camera_list = [{"name": nom, "id": i} for i, nom in enumerate(cameras_annoncees)]
        self.cameras = ({nom: object() for nom in cameras_annoncees}
                        if deja_demarre else {})
        self.network_id = "7"
        self.echecs = echecs
        self.demarrages = 0

    async def start(self):
        self.demarrages += 1
        if self.echecs:
            self.echecs -= 1
            return False
        self.cameras = {c["name"]: object() for c in self.camera_list}
        return True


class FauxBlink:
    def __init__(self, **modules):
        self.sync = modules
        self.cameras = {}

    def merge_cameras(self):
        fusion = {}
        for sync in self.sync.values():
            fusion.update(sync.cameras)
        return fusion


class ModuleSansCameras(unittest.TestCase):
    def setUp(self):
        self.session = serve.BlinkSession()

    def tearDown(self):
        if self.session.loop is not None:
            self.session.loop.call_soon_threadsafe(self.session.loop.stop)

    def appeler(self, blink):
        self.session.blink = blink

        async def trouver(_blink):
            return serve.BLINK.find_camera(_blink, "Qidi")

        with contextlib.redirect_stdout(io.StringIO()):
            return self.session.call(trouver, timeout=10)

    def test_module_vide_repris_et_camera_trouvee(self):
        innen = FauxModule(["Qidi", "Keller"])
        aussen = FauxModule(["Hof"], deja_demarre=True)
        blink = FauxBlink(Innen=innen, Aussen=aussen)

        sync, _camera = self.appeler(blink)

        self.assertIs(sync, innen)
        self.assertEqual(innen.demarrages, 1)
        self.assertEqual(aussen.demarrages, 0, "un module complet n'est jamais relancé")
        self.assertEqual(set(blink.cameras), {"Qidi", "Keller", "Hof"})

    def test_une_reprise_par_minute_au_plus(self):
        innen = FauxModule(["Qidi"], echecs=5)
        blink = FauxBlink(Innen=innen)

        for _ in range(3):
            with self.assertRaises(RuntimeError):
                self.appeler(blink)
        self.assertEqual(innen.demarrages, 1)

        # Une minute plus tard : nouvel essai.
        self.session.reprises["Innen"] -= serve.BlinkSession.REPRISE_MODULE_S
        with self.assertRaises(RuntimeError):
            self.appeler(blink)
        self.assertEqual(innen.demarrages, 2)

    def test_module_reellement_vide_jamais_relance(self):
        vide = FauxModule([])
        blink = FauxBlink(Test=vide, Innen=FauxModule(["Qidi"], deja_demarre=True))

        self.appeler(blink)

        self.assertEqual(vide.demarrages, 0)

    def test_echec_de_reprise_ne_casse_pas_la_demande(self):
        class Capricieux(FauxModule):
            async def start(self):
                self.demarrages += 1
                raise OSError("réseau")

        innen = Capricieux(["Hof"])
        blink = FauxBlink(Innen=innen, Aussen=FauxModule(["Qidi"], deja_demarre=True))

        sync, _camera = self.appeler(blink)

        self.assertIs(sync, blink.sync["Aussen"])
        self.assertEqual(innen.demarrages, 1)


if __name__ == "__main__":
    unittest.main()
