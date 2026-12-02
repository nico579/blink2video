"""Issue #160 : l'heure des clips dans la page suit le « Format de l'heure ».

Le réglage ne réglait que l'heure incrustée dans les vidéos, et il était grisé
tant que l'incrustation était désactivée : un utilisateur qui voulait l'heure
sur 12 h dans la page n'avait aucun moyen de l'obtenir. Exécute la VRAIE
fonction heureAffichee() de serve_app.js par Node ; sauté sans node.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path


class HeureDesClips(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.node = shutil.which("node")
        if cls.node is None:
            raise unittest.SkipTest("node introuvable")
        source = (Path(__file__).parent / "serve_app.js").read_text(encoding="utf-8")
        trouve = re.search(r"function heureAffichee\(hms\) \{.*?\n\}", source, re.DOTALL)
        if trouve is None:
            raise AssertionError("heureAffichee() introuvable dans serve_app.js")
        cls.fonction = trouve.group(0)

    def _afficher(self, horloge, *heures):
        script = (
            "let data = { clock: JSON.parse(process.argv[1]) };\n" + self.fonction
            + "\nprocess.stdout.write(JSON.stringify("
            "JSON.parse(process.argv[2]).map(heureAffichee)));"
        )
        resultat = subprocess.run(
            [self.node, "-e", script, json.dumps(horloge), json.dumps(heures)],
            capture_output=True, text=True, check=True, timeout=60,
        )
        return json.loads(resultat.stdout)

    def test_douze_heures_comme_l_exemple_du_reglage(self):
        self.assertEqual(
            self._afficher("12h", "14:05:09", "00:00:00", "12:30:00", "09:07:05", "23:59:59"),
            ["02:05:09 PM", "12:00:00 AM", "12:30:00 PM", "09:07:05 AM", "11:59:59 PM"])

    def test_vingt_quatre_heures_inchange(self):
        self.assertEqual(self._afficher("24h", "14:05:09"), ["14:05:09"])

    def test_sans_reglage_ou_valeur_inattendue_inchange(self):
        self.assertEqual(self._afficher(None, "14:05:09"), ["14:05:09"])
        self.assertEqual(self._afficher("12h", "", "soon"), ["", "soon"])


class ReglageToujoursModifiable(unittest.TestCase):
    def test_le_format_de_l_heure_n_est_plus_grise(self):
        source = (Path(__file__).parent / "serve_app.js").read_text(encoding="utf-8")
        trouve = re.search(r"function appliquerDependanceTimestamp\(\) \{.*?\n\}",
                           source, re.DOTALL)
        self.assertIsNotNone(trouve)
        self.assertNotIn('$("clock")', trouve.group(0))


if __name__ == "__main__":
    unittest.main()
