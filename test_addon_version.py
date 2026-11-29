"""Garde-fous de l'add-on Home Assistant (dossier blink2video-addon/).

Issue #154 : l'add-on n'est qu'une enveloppe autour de l'image Docker publiée.
Rien dans le code de l'application ne remarque qu'il pointe vers une autre
version, ni qu'un poste Windows a converti son point d'entrée en CRLF. Ces
vérifications tiennent ensemble runtime.VERSION, config.yaml et build.yaml, et
relisent les fichiers que le Supervisor attend.
"""
import re
import unittest
from pathlib import Path

import runtime

RACINE = Path(__file__).resolve().parent
ADDON = RACINE / "blink2video-addon"
DEPOT = "https://github.com/nico579/blink2video"


def lire(nom: str) -> str:
    return (ADDON / nom).read_text(encoding="utf-8")


def scalaire(texte: str, cle: str) -> str:
    """Valeur de « cle: valeur » en tête de ligne.

    PyYAML n'est pas dans le verrou d'exécution : ces fichiers sont plats, une
    expression régulière suffit et évite une dépendance de test de plus."""
    trouve = re.search(rf"^{re.escape(cle)}:\s*[\"']?([^\"'\n]+?)[\"']?\s*$",
                       texte, re.MULTILINE)
    if trouve is None:
        raise AssertionError(f"clé {cle!r} absente")
    return trouve.group(1).strip()


class AddonTests(unittest.TestCase):
    def test_version_de_l_addon_suit_l_application(self):
        self.assertEqual(scalaire(lire("config.yaml"), "version"), runtime.VERSION)

    def test_image_de_base_epinglee_sur_la_meme_version(self):
        images = re.findall(r"^\s+(?:amd64|aarch64):\s*(\S+)\s*$",
                            lire("build.yaml"), re.MULTILINE)
        self.assertEqual(len(images), 2)
        for image in images:
            self.assertEqual(image, f"nico579dock/blink2video:{runtime.VERSION}")

    def test_manifeste_du_depot(self):
        texte = (RACINE / "repository.yaml").read_text(encoding="utf-8")
        self.assertEqual(scalaire(texte, "name"), "blink2video")
        self.assertEqual(scalaire(texte, "url"), DEPOT)
        self.assertIn("@", scalaire(texte, "maintainer"))

    def test_config_declare_architectures_port_et_media(self):
        texte = lire("config.yaml")
        for attendu in ("  - amd64", "  - aarch64", "  - media:rw",
                        "8765/tcp: 8765", "init: false",
                        'webui: "http://[HOST]:[PORT:8765]"'):
            self.assertIn(attendu, texte)
        self.assertEqual(scalaire(texte, "url"), DEPOT)

    def test_entree_executable_en_lf(self):
        brut = (ADDON / "run.sh").read_bytes()
        self.assertTrue(brut.startswith(b"#!/bin/sh\n"))
        self.assertNotIn(b"\r\n", brut)

    def test_dockerfile_part_de_l_image_du_superviseur(self):
        texte = lire("Dockerfile")
        self.assertIn("ARG BUILD_FROM", texte)
        self.assertIn("FROM ${BUILD_FROM}", texte)
        self.assertIn('CMD ["/run.sh"]', texte)

    def test_run_sh_lit_les_options_et_le_dossier_media(self):
        texte = lire("run.sh")
        for attendu in ("/data/options.json", "/media/blink2video",
                        "trusted_host", "setpriv"):
            self.assertIn(attendu, texte)

    def test_traductions_des_options(self):
        for langue in ("en", "fr"):
            texte = (ADDON / "translations" / f"{langue}.yaml").read_text(
                encoding="utf-8")
            for option in ("timezone", "trusted_hosts"):
                self.assertIn(f"  {option}:", texte)


if __name__ == "__main__":
    unittest.main()
