"""Issue GitHub #176 : l'interface en allemand, troisième langue après le
français et l'anglais.

Une traduction incomplète ne se voit pas : la clé manquante retombe sur
l'anglais, et la page reste utilisable. Ces tests empêchent donc qu'une
nouvelle phrase arrive en français et en anglais sans son allemand, ou avec
un paramètre {…} perdu en route (qui ferait lever KeyError au formatage).
"""
import ast
import json
import os
import re
import shutil
import string
import subprocess
import tempfile
import unittest
from pathlib import Path

import blink_cli
import maj
import runtime

RACINE = Path(__file__).resolve().parent


def _tables_trilingues():
    """(module, table) pour chaque dictionnaire littéral {"fr", "en", "de"}."""
    for chemin in sorted(RACINE.glob("*.py")):
        if chemin.name.startswith("test_"):
            continue
        arbre = ast.parse(chemin.read_text(encoding="utf-8"))
        for noeud in ast.walk(arbre):
            if not isinstance(noeud, ast.Dict):
                continue
            cles = [c.value for c in noeud.keys if isinstance(c, ast.Constant)]
            if (len(cles) == len(noeud.keys) and set(cles) == set(runtime.LANGUES)
                    and all(isinstance(v, ast.Dict) for v in noeud.values)):
                yield chemin.name, {cle: ast.literal_eval(valeur)
                                    for cle, valeur in zip(cles, noeud.values)}


def _parametres(texte: str) -> list:
    return sorted((nom, conversion or "", format_ or "")
                  for _, nom, format_, conversion in string.Formatter().parse(texte)
                  if nom is not None)


class TablesPython(unittest.TestCase):
    def test_les_modules_traduits_le_sont_en_entier(self):
        modules = {module for module, _ in _tables_trilingues()}
        attendus = {"autostart.py", "blink_auth.py", "blink_cli.py", "blink_engine.py",
                    "blink_models.py", "blink_webrtc.py", "maj.py", "merge_daily.py",
                    "runtime.py", "serve.py", "smoketest.py", "watch.py"}
        self.assertEqual(modules, attendus)

    def test_memes_cles_et_memes_parametres_qu_en_anglais(self):
        for module, table in _tables_trilingues():
            with self.subTest(module=module):
                self.assertEqual(set(table["de"]), set(table["en"]))
                self.assertEqual(set(table["fr"]), set(table["en"]))
                for cle, texte in table["en"].items():
                    self.assertEqual(_parametres(table["de"][cle]), _parametres(texte),
                                     f"{module} {cle}")

    def test_verbes_decrits_en_allemand(self):
        for nom, verbe in runtime.VERBES.items():
            self.assertTrue(verbe.de and verbe.de not in (verbe.fr, verbe.en), nom)


class LangueChoisie(unittest.TestCase):
    def setUp(self):
        self._dossier = tempfile.TemporaryDirectory(prefix="blink_de_test_")
        self._ancien_home = os.environ.get("BLINK_HOME")
        os.environ["BLINK_HOME"] = self._dossier.name

    def tearDown(self):
        if self._ancien_home is None:
            os.environ.pop("BLINK_HOME", None)
        else:
            os.environ["BLINK_HOME"] = self._ancien_home
        self._dossier.cleanup()

    def test_la_page_en_allemand_passe_aux_commandes(self):
        runtime.ecrire_langue("de")
        self.assertEqual(runtime.lire_langue(), "de")
        self.assertEqual(blink_cli.msg("arrete"), "Beendet.")

    def test_code_inconnu_retombe_sur_le_francais(self):
        runtime.ecrire_langue("xx")
        self.assertEqual(runtime.lire_langue(), "fr")

    def test_cle_absente_de_l_allemand_rendue_en_anglais(self):
        runtime.ecrire_langue("de")
        table = {"fr": {"a": "bonjour {n}"}, "en": {"a": "hello {n}"}, "de": {}}
        self.assertEqual(runtime.traduire(table, "a", n=2), "hello 2")

    def test_message_du_commun_sans_allemand_rendu_en_anglais(self):
        # Les messages de permutation viennent du commun, qui ne connaît que
        # le français et l'anglais : en allemand, ils s'affichent en anglais.
        if maj.maj_install is None:
            self.skipTest("nico579-commons absent")
        runtime.ecrire_langue("de")
        cle = next(iter(maj.maj_install.LIBELLES_PERMUTATION["en"]))
        self.assertNotIn(cle, maj.LIBELLES["de"])
        modele = maj.LIBELLES["en"][cle]
        valeurs = {nom: "x" for _, nom, _, _ in string.Formatter().parse(modele) if nom}
        self.assertEqual(maj.msg(cle, **valeurs), modele.format(**valeurs))


# ── La page web ───────────────────────────────────────────────────────────
SOURCE_JS = (RACINE / "serve_app.js").read_text(encoding="utf-8")


def _extrait(debut: str) -> str:
    """Le texte de `debut` à l'accolade qui le referme (chaînes comprises)."""
    i = SOURCE_JS.index(debut)
    j = SOURCE_JS.index("{", i)
    profondeur, chaine = 0, None
    while True:
        c = SOURCE_JS[j]
        if chaine:
            if c == "\\":
                j += 1
            elif c == chaine:
                chaine = None
        elif c in "\"'`":
            chaine = c
        elif c == "{":
            profondeur += 1
        elif c == "}":
            profondeur -= 1
            if profondeur == 0:
                return SOURCE_JS[i:j + 1]
        j += 1


def _node(scenario: str) -> dict:
    node = shutil.which("node")
    if node is None:
        raise unittest.SkipTest("node introuvable")
    script = "\n".join([
        "let navigator = { language: 'fr-FR' };",
        _extrait("const I18N = {") + ";",
        "let _lang = 'fr';",
        _extrait("function t(k)"),
        _extrait("function langueConnue("),
        _extrait("function detectLang("),
        "const sortie = {};", scenario, "console.log(JSON.stringify(sortie));",
    ])
    resultat = subprocess.run([node, "-"], input=script, capture_output=True, text=True,
                              encoding="utf-8", timeout=60)
    assert resultat.returncode == 0, resultat.stderr
    return json.loads(resultat.stdout)


class PageWeb(unittest.TestCase):
    def test_trois_langues_memes_cles_memes_parametres(self):
        sortie = _node("sortie.I18N = I18N;")
        i18n = sortie["I18N"]
        self.assertEqual(sorted(i18n), sorted(runtime.LANGUES))
        for langue in runtime.LANGUES:
            self.assertEqual(set(i18n[langue]), set(i18n["en"]), langue)
        parametre = re.compile(r"\{(\w+)\}")
        for cle, texte in i18n["en"].items():
            self.assertEqual(sorted(parametre.findall(i18n["de"][cle])),
                             sorted(parametre.findall(texte)), cle)

    def test_langue_du_navigateur(self):
        sortie = _node("""
sortie.langues = ["de-AT", "de", "fr-CA", "en-US", "es-ES", "", "to"].map((l) => {
  navigator = { language: l };
  return detectLang();
});
sortie.inherite = langueConnue("toString");
""")
        self.assertEqual(sortie["langues"], ["de", "de", "fr", "en", "en", "en", "en"])
        self.assertFalse(sortie["inherite"])

    def test_cle_absente_rendue_en_anglais(self):
        sortie = _node("""
_lang = "de";
delete I18N.de["clips.next"];
sortie.texte = t("clips.next");
""")
        self.assertEqual(sortie["texte"], "Next")

    def test_bouton_de_dans_les_deux_selecteurs(self):
        page = (RACINE / "serve.py").read_text(encoding="utf-8")
        self.assertEqual(page.count('data-lang-btn="de">DE</button>'), 2)


class AddOnHomeAssistant(unittest.TestCase):
    def test_traduction_allemande_aux_memes_options(self):
        dossier = RACINE / "blink2video-addon" / "translations"

        def options(nom):
            texte = (dossier / nom).read_text(encoding="utf-8")
            return re.findall(r"^  (\S+):", texte, re.M)

        self.assertEqual(options("de.yaml"), options("en.yaml"))


if __name__ == "__main__":
    unittest.main()
