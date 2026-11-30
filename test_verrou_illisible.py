"""Issue #165 : un verrou laissé vide par un disque plein bloquait tout.

Le disque plein (Errno 28) laissait des marques de verrou de 0 octet ; chaque
tour échouait ensuite sur « verrou illisible ou corrompu », et le service ne
repartait qu'après leur suppression à la main. Une marque restée illisible
au-delà de quelques secondes est abandonnée : l'écriture qui suit sa création
dure quelques microsecondes.

Exécution :

    python -B -m unittest -v test_verrou_illisible.py
"""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path

import runtime


class VerrouIllisible(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="blink-verrou-")
        self.addCleanup(tmp.cleanup)
        self.racine = Path(tmp.name)
        self.marque = self.racine / ".blink_merge.lock"

    def poser(self, contenu: bytes, age_s: float) -> None:
        self.marque.write_bytes(contenu)
        instant = time.time() - age_s
        os.utime(self.marque, (instant, instant))

    def test_marque_vide_ancienne_reprise(self):
        self.poser(b"", runtime.VERROU_ILLISIBLE_ABANDONNE_S + 60)
        with runtime.verrou("merge", "essai", racine=self.racine):
            self.assertIsNotNone(runtime._lire_verrou(self.marque))
        self.assertFalse(self.marque.exists())
        self.assertFalse(self.marque.with_name(self.marque.name + ".purge").exists())

    def test_marque_tronquee_ancienne_reprise(self):
        self.poser(b'{"owner": "merge", "pi', runtime.VERROU_ILLISIBLE_ABANDONNE_S + 60)
        with runtime.verrou("merge", "essai", racine=self.racine):
            pass

    def test_marque_vide_toute_fraiche_reste_respectee(self):
        # Peut-être un autre processus entre la création et l'écriture.
        self.poser(b"", 0)
        with self.assertRaises(runtime.BusyError):
            with runtime.verrou("merge", "essai", racine=self.racine):
                pass
        self.assertTrue(self.marque.exists())


if __name__ == "__main__":
    unittest.main()
