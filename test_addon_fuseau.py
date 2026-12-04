"""Issue #178, côté add-on Home Assistant : le fuseau horaire.

L'add-on imposait son option « timezone », Europe/Paris par défaut, à chaque
démarrage : un utilisateur qui choisissait son fuseau dans la page le
retrouvait remis à Paris au redémarrage suivant. Désormais l'option est
facultative. Vide, le premier démarrage prend le fuseau de Home Assistant
(le Supervisor le donne dans TZ), puis la page le règle librement ;
renseignée, elle fait foi comme avant.

Exécute le VRAI bloc Python de run.sh, sur un fichier de réglages jetable.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ADDON = Path(__file__).resolve().parent / "blink2video-addon"


def _bloc_reglages() -> str:
    script = (ADDON / "run.sh").read_text(encoding="utf-8")
    trouve = re.search(r'FUSEAU="\$\(python - [^\n]*<<\'PY\'\n(.*?)\nPY\n\)"', script, re.DOTALL)
    if trouve is None:
        raise AssertionError("bloc des réglages introuvable dans run.sh")
    return trouve.group(1)


class FuseauDeLAddOn(unittest.TestCase):
    def setUp(self):
        self._dossier = tempfile.TemporaryDirectory(prefix="blink_addon_tz_")
        self.chemin = Path(self._dossier.name) / "blink_reglages.json"

    def tearDown(self):
        self._dossier.cleanup()

    def _demarrer(self, option="", fuseau_ha="", reglages=None, brut=None):
        if brut is not None:
            self.chemin.write_text(brut, encoding="utf-8")
        elif reglages is not None:
            self.chemin.write_text(json.dumps(reglages), encoding="utf-8")
        resultat = subprocess.run(
            [sys.executable, "-", option, fuseau_ha, "homeassistant.local",
             "/media/blink2video", str(self.chemin)],
            input=_bloc_reglages(), capture_output=True, text=True, encoding="utf-8",
            check=True, timeout=60)
        return resultat.stdout.strip()

    def _relire(self):
        return json.loads(self.chemin.read_text(encoding="utf-8"))

    def test_premier_demarrage_prend_le_fuseau_de_home_assistant(self):
        self.assertEqual(self._demarrer(fuseau_ha="Europe/London"), "Europe/London")
        reglages = self._relire()
        self.assertEqual(reglages["timezone"], "Europe/London")
        self.assertEqual(reglages["dossier_sorties"], "/media/blink2video")
        self.assertEqual(reglages["trusted_host"], "homeassistant.local")

    def test_option_vide_garde_le_choix_fait_dans_la_page(self):
        fuseau = self._demarrer(fuseau_ha="Europe/London",
                                reglages={"timezone": "America/New_York"})
        self.assertEqual(fuseau, "America/New_York")
        self.assertEqual(self._relire()["timezone"], "America/New_York")

    def test_option_renseignee_l_emporte_a_chaque_demarrage(self):
        fuseau = self._demarrer(option="Asia/Tokyo", fuseau_ha="Europe/London",
                                reglages={"timezone": "America/New_York"})
        self.assertEqual(fuseau, "Asia/Tokyo")
        self.assertEqual(self._relire()["timezone"], "Asia/Tokyo")

    def test_sans_aucun_fuseau_repli_sur_paris(self):
        self.assertEqual(self._demarrer(), "Europe/Paris")

    def test_reglages_illisibles_jamais_ecrases(self):
        fuseau = self._demarrer(fuseau_ha="Europe/London", brut="{pas du json")
        self.assertEqual(fuseau, "Europe/London")
        self.assertEqual(self.chemin.read_text(encoding="utf-8"), "{pas du json")


class SousDash(unittest.TestCase):
    """L'image part de python:3.12-slim (Debian), dont /bin/sh est dash :
    le heredoc dans une substitution $(...) doit y passer, et TZ suivre le
    fuseau retenu. Sauté sans dash (Windows) ; les runners Ubuntu l'ont."""

    def test_fragment_de_run_sh_exporte_le_fuseau_retenu(self):
        dash = shutil.which("dash")
        if dash is None:
            self.skipTest("dash introuvable")
        if os.name == "nt":
            # Le dash de MSYS (livré avec Git) transcode les octets non ASCII
            # d'un heredoc ; celui de Debian, dans l'image, les passe tels quels.
            self.skipTest("dash de MSYS : heredoc non fidèle sous Windows")
        script = (ADDON / "run.sh").read_text(encoding="utf-8")
        debut = script.index('FUSEAU="$(python - ')
        fin = script.index("\n", script.index('export TZ="${FUSEAU'))
        with tempfile.TemporaryDirectory(prefix="blink_addon_dash_") as dossier:
            chemin = Path(dossier) / "blink_reglages.json"
            fragment = (script[debut:fin]
                        .replace("/data/blink_reglages.json", chemin.as_posix())
                        .replace('FUSEAU="$(python - ',
                                 f'FUSEAU="$("{Path(sys.executable).as_posix()}" - '))
            essai = ("TZ_VAL=''\nTRUSTED_HOSTS='homeassistant.local'\nCLIPS='/media/b'\n"
                     "TZ_HA='Europe/London'\n" + fragment + '\nprintf %s "$TZ"\n')
            # Un fichier plutôt que « dash -c » : en argument, Windows abîme les
            # accents des commentaires du heredoc.
            fichier = Path(dossier) / "essai.sh"
            fichier.write_bytes(essai.encode("utf-8"))
            resultat = subprocess.run([dash, fichier.as_posix()], capture_output=True,
                                      text=True, encoding="utf-8", check=True, timeout=60)
            # Un Python introuvable laisserait FUSEAU vide et TZ sur le repli :
            # le test passerait pour une mauvaise raison sans ce contrôle.
            self.assertEqual(resultat.stderr, "")
            self.assertEqual(resultat.stdout, "Europe/London")
            self.assertEqual(json.loads(chemin.read_text(encoding="utf-8"))["timezone"],
                             "Europe/London")


class OptionFacultative(unittest.TestCase):
    def test_timezone_facultatif_et_absent_des_options_par_defaut(self):
        config = (ADDON / "config.yaml").read_text(encoding="utf-8")
        options = config.split("\noptions:\n", 1)[1].split("\nschema:\n", 1)
        self.assertNotIn("timezone", options[0])
        self.assertRegex(options[1], r"(?m)^  timezone: str\?$")


if __name__ == "__main__":
    unittest.main()
