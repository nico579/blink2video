"""Issue #160 : ce qui pouvait occuper ffmpeg sans fin, avec le vrai ffmpeg."""
from __future__ import annotations

import contextlib
import datetime as dt
import io
import json
import random
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import merge_daily as md
import runtime


def _mp4(ffmpeg: str, cible: Path, *, cadence=15, duree=1) -> None:
    cible.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
         f"testsrc2=s=320x180:r={cadence}:d={duree}", "-c:v", "libx264", "-preset",
         "ultrafast", "-pix_fmt", "yuv420p", str(cible)], check=True)


def _brouiller(chemin: Path) -> None:
    """Images illisibles dans un conteneur sain."""
    donnees = bytearray(chemin.read_bytes())
    hasard, position = random.Random(1), 0
    while position < len(donnees):
        taille, genre = struct.unpack(">I4s", donnees[position:position + 8])
        if genre == b"mdat":
            donnees[position + 8:position + taille] = bytes(
                hasard.getrandbits(8) for _ in range(taille - 8))
        position += taille
    chemin.write_bytes(donnees)


class TestsPassages(unittest.TestCase):
    def setUp(self):
        temporaire = tempfile.TemporaryDirectory(prefix="blink_160_")
        self.addCleanup(temporaire.cleanup)
        self.racine = Path(temporaire.name)
        self.clips = self.racine / "clips"
        self.ffmpeg = md.find_ffmpeg()
        self.registre = {}
        for nom in ("a", "b"):
            self._ajouter(nom)
        for memoire in (md._ECHECS_ENCODAGE, md._ILLISIBLES):
            memoire.clear()
            self.addCleanup(memoire.clear)
        for cible in (mock.patch.object(runtime, "travail"), mock.patch.object(md, "journal")):
            cible.start()
            self.addCleanup(cible.stop)

    def _ajouter(self, nom, **options):
        _mp4(self.ffmpeg, self.clips / "Porch" / f"{nom}.mp4", **options)
        self.registre[nom] = {"path": f"Porch/{nom}.mp4", "camera": "Porch",
                              "created_at": f"2026-12-01T12:0{len(self.registre)}:00+00:00"}
        (self.clips / md.DOWNLOAD_STATE).write_text(
            json.dumps({"clips": self.registre}), encoding="utf-8")

    def _passe(self, *options, fuseau="Europe/Paris"):
        """Rend (code de sortie, clips confiés à l'encodeur)."""
        arguments = ["merge_daily.py", "--input", str(self.clips), "--timezone", fuseau]
        for option in ("output", "normalized-output", "excluded-output",
                       "weekly-output", "monthly-output"):
            arguments += [f"--{option}", str(self.racine / option)]
        encodes, vrai = [], md.run_ffmpeg_batch

        def espion(ffmpeg, lot, *reste, **nommes):
            encodes.extend(clip.source.stem for clip in lot)
            return vrai(ffmpeg, lot, *reste, **nommes)

        with mock.patch.object(sys, "argv", arguments + ["--no-weekly", "--no-monthly", *options]), \
                mock.patch.object(md, "run_ffmpeg_batch", espion), \
                contextlib.redirect_stdout(io.StringIO()):
            return md._executer(md.parse_args()), encodes

    def _journalieres(self):
        return list((self.racine / "output").rglob("*_Porch.mp4"))

    def test_changer_de_fuseau_sans_heure_incrustee_ne_reencode_rien(self):
        self.assertEqual(self._passe("--no-timestamp"), (0, ["a", "b"]))
        for fuseau in ("America/Anchorage", "Asia/Kathmandu", "Pacific/Kiritimati", "Europe/Paris"):
            with self.subTest(fuseau):
                self.assertEqual(self._passe("--no-timestamp", fuseau=fuseau), (0, []))

    def test_reconnaitre_un_ancien_fuseau_ne_relit_pas_les_fichiers(self):
        # Dossier sur un NAS : chaque essai de décalage relisait la fiche du brut.
        self._passe("--no-timestamp")
        with mock.patch.object(md, "stat_tag", wraps=md.stat_tag) as meme_fuseau:
            self._passe("--no-timestamp")
        with mock.patch.object(md, "stat_tag", wraps=md.stat_tag) as autre_fuseau, \
                mock.patch.object(md, "render_key", wraps=md.render_key) as essais:
            self.assertEqual(self._passe("--no-timestamp", fuseau="America/Anchorage"), (0, []))
        self.assertEqual(autre_fuseau.call_count, meme_fuseau.call_count)
        # -10 h : 80 essais au plus pour le premier clip, un seul pour le second.
        self.assertLessEqual(essais.call_count, 1 + 80 + 2)

    def test_les_autres_reglages_reencodent_toujours(self):
        self._passe("--no-timestamp")
        self.assertEqual(self._passe("--no-timestamp", "--crf", "30"), (0, ["a", "b"]))

    def test_avec_heure_incrustee_le_fuseau_reencode(self):
        # Seule l'empreinte compte ici : l'incrustation est neutralisée, les
        # machines Ubuntu de la CI n'ont aucune police à lui donner.
        with mock.patch.object(md, "check_drawtext_available"), \
                mock.patch.object(md, "check_timestamp_rendering"), \
                mock.patch.object(md, "find_font", return_value=Path("police.ttf")), \
                mock.patch.object(md, "drawtext_chain", return_value="null"):
            self.assertEqual(self._passe(), (0, ["a", "b"]))
            self.assertEqual(self._passe(), (0, []))
            self.assertEqual(self._passe(fuseau="America/Anchorage"), (0, ["a", "b"]))

    def test_un_clip_illisible_est_laisse_de_cote_et_sa_journee_assemblee(self):
        _brouiller(self.clips / "Porch" / "b.mp4")
        self.assertEqual(self._passe("--no-timestamp"), (1, ["a", "b"]))
        for _ in range(2):
            self.assertEqual(self._passe("--no-timestamp"), (1, ["b"]))
            self.assertEqual(self._journalieres(), [])
        for _ in range(2):
            self.assertEqual(self._passe("--no-timestamp"), (0, []))
            self.assertEqual(len(self._journalieres()), 1)

        # Remplacé par un fichier sain, il reprend sa place.
        _mp4(self.ffmpeg, self.clips / "Porch" / "b.mp4", duree=2)
        self.assertEqual(self._passe("--no-timestamp"), (0, ["b"]))

    def test_une_panne_d_ecriture_ne_condamne_pas_un_clip_sain(self):
        with mock.patch.object(md, "normalize_clip", return_value=(False, "disque plein", False)):
            for _ in range(7):
                self.assertEqual(self._passe("--no-timestamp")[0], 1)
        self.assertEqual(md._ILLISIBLES, {})
        self.assertEqual(self._passe("--no-timestamp"), (0, ["a", "b"]))

    def test_une_cadence_aberrante_ne_touche_pas_les_autres_clips(self):
        self._passe("--no-timestamp")
        self._ajouter("court", cadence=500, duree=0.01)
        self.assertEqual(self._passe("--no-timestamp"), (0, ["court"]))


class TestsCadence(unittest.TestCase):
    def test_une_cible_aberrante_memorisee_se_repare(self):
        registre = {"cameras": {"Porch": {"width": 320, "height": 180, "fps": 500.0}}}
        info = md.ClipInfo(None, Path("x.mp4"), 1.0, 320, 180, 15.0, False)
        self.assertEqual(md.camera_target(registre, "Porch", [info]), (320, 180, 15.0))

    def test_sans_aucune_cadence_plausible_repli(self):
        for cadence in (500.0, 0.4):
            with self.subTest(cadence):
                info = md.ClipInfo(None, Path("x.mp4"), 1.0, 320, 180, cadence, False)
                self.assertEqual(md.camera_target({"cameras": {}}, "Porch", [info])[2],
                                 md.CADENCE_REPLI)


class TestsChienDeGarde(unittest.TestCase):
    """Un faux ffmpeg qui écrit sans cesse, compteurs figés ou non."""

    def _lancer(self, corps: str):
        with tempfile.TemporaryDirectory(prefix="blink_160_") as dossier:
            script = Path(dossier) / "faux.py"
            script.write_text("import time\n" + corps, encoding="utf-8")
            clip = md.ClipInfo(dt.datetime(2026, 12, 1, tzinfo=dt.timezone.utc),
                               Path("x.mp4"), 1.0, 320, 180, 15.0, False)
            vrai_demarrer, attente = runtime.demarrer, threading.Event.wait
            with mock.patch.object(md, "SILENCE_MAX", 1.5), \
                    mock.patch.object(runtime, "inscrire_travailleur"), \
                    mock.patch.object(runtime, "retirer_travailleur"), \
                    mock.patch.object(threading.Event, "wait", lambda soi, delai=None: attente(
                        soi, 0.1 if delai == 10 else delai)), \
                    mock.patch.object(runtime, "demarrer", lambda commande, **options: vrai_demarrer(
                        [sys.executable, "-u", str(script)], **options)):
                return md.run_ffmpeg_batch("ffmpeg", [clip], 320, 180, 15.0, md.ZoneInfo("UTC"),
                                           None, "veryfast", 21, Path(dossier) / "o.mp4")

    def test_compteurs_figes_malgre_les_lignes_processus_tue(self):
        ok, erreur = self._lancer(
            "for i in range(80):\n"
            "    print(f'frame=12\\nout_time_us=800000\\ntotal_size=48\\nspeed={i}x\\nprogress=continue')\n"
            "    time.sleep(0.1)\n")
        self.assertFalse(ok)
        self.assertEqual(erreur, md.msg("ffmpeg_silencieux", secondes=1))

    def test_compteurs_qui_avancent_processus_epargne(self):
        ok, erreur = self._lancer(
            "for i in range(30):\n"
            "    print(f'frame={i}\\nprogress=continue')\n"
            "    time.sleep(0.1)\n")
        # Aucun MP4 écrit : l'échec attendu est celui-là, pas le chien de garde.
        self.assertEqual((ok, erreur), (False, md.msg("mp4_invalide")))


if __name__ == "__main__":
    unittest.main()
