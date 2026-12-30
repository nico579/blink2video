"""L'interface tombée seule est relancée, et un double-clic sans issue s'explique.

Signalé sur Reddit (décembre 2026) : ERR_CONNECTION_REFUSED dans l'onglet, et
plus rien au double-clic sur blink2video.exe. L'interface morte n'était jamais
relancée, le superviseur gardait le verrou « start » pour ses autres boucles,
et le message du second lancement se perdait faute de console.
"""

from __future__ import annotations

import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import blink_cli
import runtime
import tray


class _Processus:
    def __init__(self, pid, code=None):
        self.pid, self.code = pid, code

    def poll(self):
        return self.code


class _Horloge:
    """Temps simulé : sleep() l'avance, et joue les événements échus."""

    def __init__(self):
        self.t, self.evenements = 1000.0, []

    def monotonic(self):
        return self.t

    def sleep(self, duree):
        self.t += duree
        for prevu in [e for e in self.evenements if e[0] <= self.t]:
            self.evenements.remove(prevu)
            prevu[1]()


class TestsRelanceInterface(unittest.TestCase):
    def setUp(self):
        dossier = tempfile.TemporaryDirectory()
        self.addCleanup(dossier.cleanup)
        self.home = Path(dossier.name)
        self.horloge = _Horloge()
        self.arret = False
        self.lances = []
        self.watch = _Processus(900)

        def demander_arret():
            self.arret = True
            for processus in [self.watch, *self.lances]:
                if processus.code is None:
                    processus.code = 0

        self.demander_arret = demander_arret

        def poser(contexte):
            self.addCleanup(contexte.__exit__, None, None, None)
            return contexte.__enter__()

        for cible, options in (
            ("verrou_controle", {"side_effect": lambda *a, **k: contextlib.nullcontext()}),
            ("self_command", {"side_effect": lambda *a: list(a)}),
            ("flags_enfant", {"return_value": 0}),
            ("lire_reglages", {"return_value": {"port": 8765}}),
            ("arret_demande", {"side_effect": lambda: self.arret}),
            ("demander_arret", {"side_effect": demander_arret}),
            ("effacer_arret_demande", {}),
            ("lire_instances", {"return_value": []}),
            ("app_dir", {"return_value": self.home}),
        ):
            poser(mock.patch.object(runtime, cible, **options))
        self.inscrire = poser(mock.patch.object(runtime, "inscrire_instance"))
        self.toast = poser(mock.patch.object(runtime, "toast"))
        poser(mock.patch.dict(os.environ, {"BLINK_NO_BROWSER": "0"}))
        poser(mock.patch.object(tray, "disponible", return_value=False))
        poser(mock.patch.object(blink_cli, "time", self.horloge))
        poser(contextlib.redirect_stdout(io.StringIO()))

    def _executer(self, codes_serve):
        """serve prend tour à tour ces codes de sortie ; None : il tient."""
        codes = iter(codes_serve)

        def demarrer(commande, **_):
            if commande[0] == "watch":
                return self.watch
            processus = _Processus(100 + len(self.lances), next(codes))
            self.lances.append(processus)
            return processus

        with mock.patch.object(runtime, "demarrer", side_effect=demarrer):
            return blink_cli.executer([["serve", "--port", "8765"],
                                       ["watch", "--loop", "10"]])

    def test_interface_tombee_relancee_et_inscrite(self):
        self.horloge.evenements.append((1060, self.demander_arret))
        code = self._executer([1, None])
        self.assertEqual(len(self.lances), 2)
        self.assertEqual(self.inscrire.call_args[0][1], [101, 900])
        # L'échec réparé ne fait pas passer l'arrêt voulu pour un plantage,
        # que launchd relancerait aussitôt.
        self.assertEqual(code, 0)
        self.assertIn("5 s", (self.home / "demarrage.log").read_text(encoding="utf-8"))
        self.toast.assert_not_called()

    def test_delais_croissants_et_une_seule_notification(self):
        self.horloge.evenements.append((2200, self.demander_arret))
        self._executer([1] * 50)
        # 5, 30, 120 puis 300 s : relances vers 5, 35, 155, 455, 755, 1055.
        self.assertEqual(len(self.lances), 7)
        self.toast.assert_called_once()

    def test_fin_normale_ou_arret_demande_ne_relance_pas(self):
        self.horloge.evenements.append((1100, self.demander_arret))
        self._executer([0])
        self.assertEqual(len(self.lances), 1)

    def test_arret_pendant_l_attente_ne_relance_pas(self):
        def arret_externe():
            self.arret = True
        self.horloge.evenements += [(1003, arret_externe), (1100, self.demander_arret)]
        self._executer([1, None])
        self.assertEqual(len(self.lances), 1)


class TestsSecondDemarrage(unittest.TestCase):
    def _start(self, ports):
        horloge = _Horloge()
        occupe = mock.Mock(side_effect=runtime.BusyError("occupé"))
        with mock.patch.object(runtime, "verrou", occupe), \
             mock.patch.object(blink_cli, "time", horloge), \
             mock.patch.object(blink_cli, "_port_ouvert", side_effect=ports), \
             mock.patch.object(blink_cli, "_signaler_interface_muette") as signaler, \
             mock.patch.object(blink_cli, "ouvrir",
                               side_effect=lambda _: 0 if horloge.t < 1030 else 1), \
             contextlib.redirect_stdout(io.StringIO()):
            return blink_cli.executer([["start", "--port", "9555"]]), signaler

    def test_attend_l_interface_qui_demarre_encore(self):
        code, signaler = self._start([False, False, True])
        self.assertEqual(code, 0)
        signaler.assert_not_called()

    def test_interface_muette_signalee(self):
        code, signaler = self._start(lambda port: False)
        self.assertEqual(code, 1)
        signaler.assert_called_once_with(9555)


class TestsRaisonConsignee(unittest.TestCase):
    def test_exception_de_serve_consignee_sans_remonter(self):
        module = mock.Mock()
        module.main.side_effect = RuntimeError("panne simulée")
        with mock.patch("importlib.import_module", return_value=module), \
             mock.patch.object(runtime, "journal_demarrage") as journal, \
             mock.patch("sys.argv", ["blink2video"]), \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(blink_cli.deleguer("serve", []), 1)
        self.assertIn("panne simulée", journal.call_args[0][0])


if __name__ == "__main__":
    unittest.main()
