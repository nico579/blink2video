"""Issue #183 : « Failed to set remote video description send parameters ».

aiortc retient, pour chaque codec de l'offre, le premier codec local de même
profil H.264 (niveau ignoré), puis exige qu'il soit strictement identique, niveau
compris, au codec préféré. Une source dont le profil était déjà dans la table à un
autre niveau (Baseline, ou une seconde caméra High) n'avait donc plus aucun codec
commun, alors que le navigateur savait la lire.

La vraie négociation est jouée ici, sans caméra : flux MPEG-TS de ffmpeg, offre
d'un pair aiortc dont on réécrit seulement les profils annoncés.
"""

import asyncio
import importlib.util
import subprocess
import unittest

import blink_webrtc
import runtime
from test_webrtc_roundtrip import trouver_ffmpeg


def flux_ts(ffmpeg, profil, niveau):
    return subprocess.run(
        [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
         "-f", "lavfi", "-i", "testsrc2=size=160x96:rate=10", "-t", "1", "-an",
         "-c:v", "libx264", "-preset", "veryfast", "-profile:v", profil,
         "-level:v", niveau, "-pix_fmt", "yuv420p",
         "-x264-params", "aud=1:keyint=10:scenecut=0:bframes=0",
         "-f", "mpegts", "pipe:1"],
        stdout=subprocess.PIPE, check=True, timeout=60,
        creationflags=runtime.SANS_FENETRE,
    ).stdout


@unittest.skipUnless(importlib.util.find_spec("aiortc"), "aiortc non installé")
class TestsNiveauxH264(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ffmpeg = trouver_ffmpeg()
        if self.ffmpeg is None:
            self.skipTest("ffmpeg non installé")
        codecs = list(blink_webrtc.CODECS["video"])
        profils = set(blink_webrtc._PROFILS_ENREGISTRES)

        def restaurer():
            blink_webrtc.CODECS["video"][:] = codecs
            blink_webrtc._PROFILS_ENREGISTRES.clear()
            blink_webrtc._PROFILS_ENREGISTRES.update(profils)
        self.addCleanup(restaurer)

    async def negocier(self, profil, niveau, high_annonce="64001f"):
        """Renvoie la réponse SDP ; l'offre annonce 42e01f et high_annonce."""
        from aiortc import RTCConfiguration, RTCPeerConnection
        donnees = flux_ts(self.ffmpeg, profil, niveau)
        connexions = []

        async def servir(reader, writer):
            connexions.append(writer)
            writer.write(donnees)
            await writer.drain()

        async def on_close():
            pass

        serveur = await asyncio.start_server(servir, "127.0.0.1", 0)
        client = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        pc = None
        try:
            client.addTransceiver("video", direction="recvonly")
            await client.setLocalDescription(await client.createOffer())
            # Seuls les 42001f/42e01f d'origine d'aiortc doivent rester : les
            # profils ajoutés par une négociation précédente fausseraient l'offre.
            offre = client.localDescription.sdp
            for ajoute in blink_webrtc._PROFILS_ENREGISTRES:
                offre = offre.replace(f"profile-level-id={ajoute}", "profile-level-id=42001f")
            offre = offre.replace("profile-level-id=42001f",
                                  f"profile-level-id={high_annonce}")
            port = serveur.sockets[0].getsockname()[1]
            pc, reponse, _ = await blink_webrtc.negocier(
                f"tcp://127.0.0.1:{port}", offre, "offer", on_close)
            return reponse
        finally:
            if pc is not None:
                await blink_webrtc.fermer_connexion(pc)
            await client.close()
            for writer in connexions:
                writer.close()
            serveur.close()

    async def test_deux_cameras_high_de_niveaux_differents(self):
        for niveau, attendu in (("4.0", "640028"), ("5.1", "640033"), ("4.0", "640028")):
            with self.subTest(niveau=niveau):
                self.assertIn(f"profile-level-id={attendu}",
                              await self.negocier("high", niveau))

    async def test_deux_niveaux_par_decodeur_high444(self):
        for niveau, attendu in (("4.0", "f40028"), ("5.1", "f40033")):
            with self.subTest(niveau=niveau):
                self.assertIn(f"profile-level-id={attendu}",
                              await self.negocier("high", niveau, "f4001f"))

    async def test_source_baseline(self):
        self.assertIn("profile-level-id=42c028", await self.negocier("baseline", "4.0"))

    async def test_navigateur_sans_high_message_explicite(self):
        with self.assertRaises(blink_webrtc.H264Incompatible) as erreur:
            await self.negocier("high", "4.0", "42001f")
        self.assertIn("640028", str(erreur.exception))
        self.assertIn("MSE", str(erreur.exception))


if __name__ == "__main__":
    unittest.main()
