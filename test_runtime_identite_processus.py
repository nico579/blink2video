"""Issue #187 (MarkusKress) : sous Linux, `ps -o lstart=` est recalculé depuis
l'heure murale. Une horloge réglée après le démarrage changeait l'identité de
processus bien vivants : leurs fiches étaient effacées, « stop » annonçait
« Rien ne tourne » et la mise à jour ne redémarrait rien."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import runtime

LINUX = sys.platform.startswith("linux")


class TestsIdentiteLinux(unittest.TestCase):
    def _proc(self, nom="python3", depart=4242, demarrage="aaaa-bbbb"):
        proc = Path(tempfile.mkdtemp())
        (proc / "77").mkdir()
        champs = ["S"] + ["0"] * 18 + [str(depart)] + ["9"] * 30
        (proc / "77/stat").write_text(f"77 ({nom}) {' '.join(champs)}\n", encoding="utf-8")
        (proc / "sys/kernel/random").mkdir(parents=True)
        (proc / "sys/kernel/random/boot_id").write_text(demarrage + "\n", encoding="ascii")
        return proc

    def test_depart_et_demarrage_de_la_machine(self):
        self.assertEqual(runtime._identite_linux(77, self._proc()), "linux:aaaa-bbbb:4242")

    def test_nom_avec_espaces_et_parentheses(self):
        self.assertEqual(runtime._identite_linux(77, self._proc(nom="a) R 1 (b é")),
                         "linux:aaaa-bbbb:4242")

    def test_un_redemarrage_change_l_identite(self):
        self.assertNotEqual(runtime._identite_linux(77, self._proc()),
                            runtime._identite_linux(77, self._proc(demarrage="cccc")))

    def test_processus_absent(self):
        self.assertIsNone(runtime._identite_linux(78, self._proc()))

    @unittest.skipUnless(LINUX, "vrai /proc")
    def test_vrai_processus_sans_lancer_ps(self):
        with mock.patch.object(runtime, "lancer", side_effect=AssertionError("ps lancé")):
            identite = runtime.identite_processus(os.getpid())
        self.assertRegex(identite, r"^linux:[0-9a-f-]{36}:\d+$")


class TestsFormats(unittest.TestCase):
    """`ps` simulé : son texte dépend de l'environnement reçu."""

    def _identite(self, reference=None, plateforme="darwin"):
        appels = []

        def ps(commande, **options):
            appels.append(options.get("env"))
            texte = "Thu Dec 24 13:49:00 2026" if options.get("env") else "Do Dez 24 14:49:00 2026"
            return types.SimpleNamespace(stdout=texte + "\n")
        with mock.patch.object(runtime.os, "name", "posix"), \
                mock.patch.object(runtime.sys, "platform", plateforme), \
                mock.patch.object(runtime, "lancer", side_effect=ps):
            return runtime.identite_processus(77, reference), appels

    def test_macos_langue_et_fuseau_imposes(self):
        identite, appels = self._identite()
        self.assertEqual(identite, "utc:Thu Dec 24 13:49:00 2026")
        self.assertEqual((appels[0]["LC_ALL"], appels[0]["TZ"]), ("C", "UTC"))
        self.assertEqual(self._identite(reference=identite)[0], identite)

    def test_identite_d_une_ancienne_version_relue_dans_son_format(self):
        ancienne = "Do Dez 24 14:49:00 2026"
        for plateforme in ("darwin", "linux"):
            with self.subTest(plateforme=plateforme):
                self.assertEqual(self._identite(ancienne, plateforme)[0], ancienne)


class TestsFicheDUneAncienneVersion(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "format POSIX")
    def test_la_nouvelle_version_voit_encore_l_ancienne(self):
        """Le finaliseur de la mise à jour lit les fiches de la version qu'il
        remplace : les effacer reviendrait au défaut même de l'issue."""
        racine = Path(tempfile.mkdtemp())
        dossier = racine / runtime.INSTANCES
        dossier.mkdir()
        pid = os.getpid()
        brute = runtime.identite_processus(pid, "ancienne")
        self.assertNotIn(brute.split(":")[0], ("linux", "utc"))
        for nom, identite, attendu in (("ancienne", brute, 1),
                                       ("actuelle", runtime.identite_processus(pid), 1),
                                       ("autre", "linux:autre-demarrage:1", 0)):
            with self.subTest(nom), mock.patch.object(
                    runtime, "_dossier_controle", return_value=racine):
                (dossier / f"{pid}.json").write_text(json.dumps(
                    {"pid": pid, "verbes": [["start"]], "identites": {str(pid): identite}}),
                    encoding="utf-8")
                self.assertEqual(len(runtime.lire_instances()), attendu)


if __name__ == "__main__":
    unittest.main()
