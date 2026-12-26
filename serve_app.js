// Jeton anti-CSRF (voir Handler.jeton_valide côté serveur, 28.60) : posé sur
// toute requête qui modifie quelque chose. Fait une fois ici, avant tout
// autre script, pour qu'aucun fetch() plus bas n'ait à s'en soucier.
const BLINK_TOKEN = "__TOKEN__";
const BLINK_PID = "__PID__";
const _fetchNatif = window.fetch;
window.fetch = (entree, options) => {
  options = options || {};
  const headers = new Headers(options.headers || {});
  headers.set("X-Blink-Token", BLINK_TOKEN);
  options = { ...options, headers };
  return _fetchNatif(entree, options);
};

// Le navigateur peut fermer sa connexion sans qu'aiortc le remarque tout de
// suite. Signaler explicitement les sessions de CET onglet, y compris une
// offre encore en cours : une page sans direct ne doit jamais couper celui
// d'un autre onglet. pagehide couvre aussi les rechargements et le bfcache.
window.addEventListener("pagehide", () => {
  for (const name of nomsDirectsActifs()) stopWatch(name, true);
});

// Toute valeur reçue de Blink ou lue dans un nom de fichier est une donnée,
// jamais du balisage. Les quelques vues rendues par gabarits HTML passent
// toutes par cette fonction ; les actions utilisent des data-* et une
// délégation d'événements, aucun nom n'est réinjecté dans du JavaScript.
const h = (value) => String(value ?? "").replace(/[&<>"']/g, (char) => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
})[char]);
const avecJeton = (url) => `${url}${url.includes("?") ? "&" : "?"}token=${encodeURIComponent(BLINK_TOKEN)}`;

// Si le serveur a redémarré hors des trois transitions suivies plus bas
// (réinstallation manuelle pendant que l'onglet restait ouvert, crash...),
// le jeton posé par cette page est périmé : toute route protégée retombe
// sur le send_error() par défaut de http.server, qui répond en HTML
// (DOCTYPE), jamais en JSON. .json() y échoue avec un SyntaxError précis,
// jamais levé par une vraie erreur JSON (send_json() reste toujours du
// JSON valide, même à 500). La seule récupération sensée est un
// rechargement complet, qui obtient une page et un jeton frais (signalé
// par cutthin sur Reddit, 2026-08-31).
// Exception : 502/503/504. Un mandataire (Caddy, nginx...) répond ainsi à la
// place du serveur tant qu'il redémarre, avec un corps vide ou HTML : ce
// n'est pas un jeton périmé, le serveur est simplement absent. Recharger
// alors ramenait la page d'erreur du navigateur, sans script pour la
// relancer (issue #35, Caddy) ; c'est sonderRelance() qui recharge au retour.
async function lireJSON(reponse) {
  try {
    return await reponse.json();
  } catch (erreur) {
    const absent = reponse.status >= 502 && reponse.status <= 504;
    if (erreur instanceof SyntaxError && !absent) location.reload();
    throw erreur;
  }
}

let data = { clips: [], cameras: [], days: [] };
let videos = { daily: [], weekly: [], monthly: [] };
let snapshots = [];
const $ = (id) => document.getElementById(id);

// ── audio direct (Live View) ───────────────────────────────────────────────
const videosAudioInitialises = new WeakSet();

function actualiserBoutonAudio(video) {
  const bouton = video.closest?.(".live")?.querySelector('[data-action="toggle-audio"]');
  if (!bouton) return;
  const disponible = video.blinkAudioDisponible;
  const ecouteActive = disponible === true && !video.muted && video.volume > 0;
  const cle = disponible === true
    ? (ecouteActive ? "live.audio.mute" : "live.audio.listen")
    : (disponible === false ? "live.audio.unavailable" : "live.audio.waiting");
  bouton.disabled = disponible !== true;
  bouton.classList?.toggle?.("active", ecouteActive);
  bouton.textContent = t(cle);
  bouton.title = t(cle);
  bouton.setAttribute("aria-label", t(cle));
}

function preparerAudioVideo(video) {
  if (!videosAudioInitialises.has(video)) {
    videosAudioInitialises.add(video);
    video.addEventListener("volumechange", () => actualiserBoutonAudio(video));
  }
  video.defaultMuted = true;
  video.muted = true;
  video.volume = 1;
  actualiserBoutonAudio(video);
}

async function lireVideo(video) {
  try {
    await video.play();
  } catch (error) {
    if (error.name !== "NotAllowedError" || video.muted) throw error;
    // Une politique d'autoplay ne doit pas être traitée comme une panne Blink.
    video.muted = true;
    actualiserBoutonAudio(video);
    await video.play();
  }
}

function audioBtn(name) {
  if (!system?.camera_audio_enabled) return "";
  return `<button class="watch audio" data-action="toggle-audio" data-name="${h(name)}" disabled>${h(t("live.audio.waiting"))}</button>`;
}

function toggleAudio(name) {
  const video = $("live-" + cssId(name))?.querySelector("video");
  if (!video || video.blinkAudioDisponible !== true) return;
  const ecouter = video.muted || video.volume === 0;
  video.muted = !ecouter;
  if (ecouter && video.volume === 0) video.volume = 1;
  actualiserBoutonAudio(video);
}

// ── fin audio direct (Live View) ──────────────────────────────────────────

// ── i18n ─────────────────────────────────────────────────────────────────
// Même pattern que gui/app.js de lidar2map : dico inline par locale + attribut
// data-i18n sur les nœuds statiques, t()/tf() appelés directement dans le
// texte généré en JS. Zéro dépendance. Le FR en dur dans le HTML reste le
// repli si une clé manque : pas de page cassée. Détection : navigator.language
// au premier chargement ; override manuel persisté en localStorage (page web
// ordinaire servie par serve.py, pas de webview packagée à contourner ici).
const I18N = {
  fr: {
    "view.live": "Directs Vues", "view.direct": "Directs Enregistrements",
    "view.clips": "Détections Enregistrements", "view.daily": "Détections Journalières",
    "view.weekly": "Détections Hebdomadaires", "view.monthly": "Détections Mensuelles",
    "view.pictures": "Photos",
    "filter.allcameras": "toutes caméras",
    "btn.refresh": "↻ Actualiser", "btn.reglages": "⚙ Réglages…", "btn.reglages.title": "Réglages",
    "entete.pid": "PID serveur {pid}",
    "update.installing": "Installer {version}",
    "update.title": "Version {version} publiée. Le téléchargement, l'arrêt et la relance sont automatiques.",
    "update.updating": "Mise à jour…",
    "update.progress": "Mise à jour vers {version} : téléchargement, puis relance…",
    "update.failed": "La mise à jour n'a pas pu être lancée : {erreur}",
    "passages.updated": "actualisé {heure}",
    "passages.new.one": " · {n} nouveau clip, cliquez sur Actualiser",
    "passages.new.many": " · {n} nouveaux clips, cliquez sur Actualiser",
    "auth.title": "Connexion Blink", "auth.title.2fa": "Vérification en deux étapes",
    "auth.hint": "Le mot de passe sert uniquement à ouvrir la session ; seuls les jetons sont enregistrés, jamais le mot de passe.",
    "auth.hint.2fa": "Blink vient d'envoyer un code. Saisissez-le pour terminer la connexion.",
    "auth.email": "Adresse e-mail", "auth.password": "Mot de passe",
    "auth.show": "Afficher", "auth.hide": "Masquer",
    "auth.show.aria": "Afficher le mot de passe", "auth.hide.aria": "Masquer le mot de passe",
    "auth.code": "Code reçu par SMS ou e-mail",
    "auth.cancel": "Annuler", "auth.ok": "Se connecter", "auth.validate": "Valider",
    "auth.connecting": "Connexion en cours…", "auth.failed": "Échec de la connexion.",
    "reglages.title": "Réglages",
    "reglages.tab.general": "Général", "reglages.tab.video": "Vidéo",
    "reglages.tab.acces": "Accès et automatisation", "reglages.tab.alertes": "Alertes",
    "reglages.initial.hint": "Vérifiez notamment le dossier des données et le fuseau horaire. Aucun clip ne sera téléchargé avant que vous ayez appliqué ces réglages.",
    "reglages.autostart": "Démarrage automatique de la surveillance",
    "reglages.autostart.title": "Démarre le serveur web et le traitement des clips en arrière-plan, à l'ouverture de session (au démarrage de la machine pour un service Linux avec lingering) ; n'ouvre pas cette page toute seule",
    "reglages.auto": "Actualisation automatique de la page",
    "reglages.auto.title": "Recharger la liste dès que des clips arrivent",
    "reglages.showOut": "Voir les clips écartés",
    "reglages.serveur": "Port du serveur",
    "dossier.absent": "Dossier des vidéos introuvable : {dossier}. Rien n'est écrit ailleurs en attendant son retour. Montez son disque, ou choisissez un autre dossier dans les réglages.",
    "reglages.storageDir": "Dossier des vidéos",
    "reglages.storageDir.placeholder": "C:/chemin/vers/le/dossier",
    "reglages.storageDir.hint": "Clips, vidéos assemblées, directs et captures. Ne déplace pas ceux déjà enregistrés à l'ancien emplacement : à faire vous-même si vous changez ce chemin. Vide = emplacement par défaut, Documents/blink2video.",
    "reglages.storageDir.browse": "Parcourir…",
    "reglages.storageDir.browse.unavailable": "Sélecteur de dossier indisponible sur cette machine : saisissez le chemin directement.",
    "reglages.accesDistant": "Accès distant par VPN maillé",
    "reglages.accesDistant.hint": "Pour joindre cette instance directement depuis un VPN maillé (Tailscale, WireGuard), sans reverse proxy devant.",
    "reglages.accesDistant.hint.text": "À utiliser avec la variable d'environnement BLINK_BIND réglée sur l'adresse d'écoute (voir le README, section « Reaching it remotely ») : ce réglage seul, sans elle, ne change rien à qui peut atteindre l'interface. Plusieurs valeurs possibles, séparées par des virgules : noms d'hôte, adresses IP ou sous-réseaux (192.168.1.0/24). Seuls les noms et adresses exacts autorisent aussi l'intégration de la page dans une iframe.",
    "reglages.trustedHost": "Hôte de confiance",
    "reglages.cadence": "Cadence de lecture des caméras",
    "reglages.usb": "Stockage local (minutes)", "reglages.cloud": "Cloud (minutes)",
    "reglages.video": "Vidéo", "reglages.timestamp": "Incruster la date et l'heure dans l'image",
    "reglages.timestamp.style.hint": "Vide = taille automatique selon la hauteur de la vidéo. Couleur : nom (white, yellow…) ou hexadécimal, éventuellement avec une transparence (ex. white@0.8).",
    "reglages.fontSize": "Taille de police", "reglages.fontColor": "Couleur",
    "reglages.boxOpacity": "Opacité du bandeau",
    "reglages.clock": "Format de l'heure",
    "reglages.clock.24h": "24 h (14:05:09)", "reglages.clock.12h": "12 h (02:05:09 PM)",
    "reglages.timezone": "Fuseau horaire",
    "reglages.timezone.browser": "Ce navigateur est à l'heure de {zone}.",
    "reglages.timezone.use": "Utiliser ce fuseau",
    "reglages.cameraAudio.title": "Audio de la caméra",
    "reglages.cameraAudio": "Inclure le son de la caméra dans le direct et les enregistrements",
    "reglages.cameraAudio.hint": "Avec le son, les directs utilisent le mode compatible MSE et peuvent démarrer plus lentement. La lecture commence en sourdine ; écouter le son ne change pas l'enregistrement.",
    "reglages.cameraAudio.track": "Canal audio",
    "reglages.cameraAudio.primary": "Principal",
    "reglages.cameraAudio.alternate": "Alternatif (si le principal reste silencieux)",
    "live.audio.listen": "🔇 Écouter", "live.audio.mute": "🔊 Couper le son",
    "live.audio.unavailable": "🔇 Audio indisponible", "live.audio.waiting": "🔇 Attente du son",
    "reglages.liveProtocol": "Protocole du direct",
    "reglages.liveProtocol.webrtc": "WebRTC (rapide)",
    "reglages.liveProtocol.mse": "MSE (compatible)",
    "reglages.liveAutoStop": "Arrêt auto du direct (s)",
    "reglages.liveAutoStop.hint": "Arrête le direct tout seul après ce délai, jusqu'à 420 s, même en direct continu. Vide ou 0 : pas d'arrêt automatique ; Blink ferme de lui-même chaque direct au bout d'environ 6 minutes, et la case « Direct continu » d'une caméra le relance.",
    "reglages.archivage": "Création des vidéos temporelles par caméra",
    "reglages.downloadAuto": "Télécharger les clips automatiquement",
    "reglages.downloadAuto.hint": "Décochée, aucun clip n'est plus récupéré ni stocké : utile pour ne garder que le direct. Les cadences ci-dessous n'ont alors plus d'effet.",
    "reglages.mergeJour": "Quotidienne",
    "reglages.mergeSemaine": "Hebdomadaire", "reglages.mergeMois": "Mensuelle",
    "reglages.conservation": "Conservation (jours, 0 = toujours)",
    "reglages.conservation.hint": "Une vidéo assemblée est refaite tant que ce dont elle est faite existe : les clips bruts s'effacent par journée entière une fois la journalière faite, une journalière une fois ses bruts effacés, une hebdomadaire ou une mensuelle une fois ses journalières effacées. Chaque durée doit donc être au moins celle de sa source.",
    "reglages.conservation.clips": "Clips bruts", "reglages.conservation.jour": "Journalières",
    "reglages.conservation.semaine": "Hebdomadaires", "reglages.conservation.mois": "Mensuelles",
    "reglages.conservation.directs": "Directs", "reglages.conservation.photos": "Photos",
    "reglages.archivage.hint": "Hebdomadaire et mensuelle sont assemblées à partir de la quotidienne : décocher « Quotidienne » désactive aussi les deux autres.",
    "reglages.alertes": "Mise en sourdine des alertes",
    "reglages.suppressionAuto": "Suppression automatique après téléchargement",
    "reglages.webhook": "Photo par webhook",
    "reglages.webhook.hint": "Déclenche une photo à distance (domotique, automatisation) sans ouvrir cette page.",
    "reglages.webhook.hint.text": "Appelez cette URL en GET, en remplaçant NOM_CAMERA par le nom exact d'une caméra, pour déclencher une photo à distance. Le secret fait partie de l'URL : gardez-la privée.",
    "reglages.webhook.url": "URL",
    "reglages.webhook.regenerer": "Régénérer le secret",
    "reglages.webhook.regenerer.confirm": "Régénérer invalidera l'URL actuelle : toute automatisation existante devra être mise à jour avec la nouvelle. Continuer ?",
    "reglages.webhookNotif": "Notification par webhook",
    "reglages.webhookNotif.hint": "Appelle cette URL en POST à chaque nouveau clip ou photo, une fois le fichier bien écrit sur disque.",
    "reglages.webhookNotif.hint.text": "Envoie un POST JSON (caméra, chemin, type) à l'URL ci-dessous chaque fois qu'un clip ou une photo est prêt. Au mieux, sans nouvelle tentative : une notification manquée n'interrompt jamais le téléchargement.",
    "reglages.webhookNotifUrl": "URL de notification",
    "reglages.entete": "En-tête de la page",
    "reglages.entete.hint": "Pour reconnaître cette installation d'une autre : le titre et l'icône s'affichent en haut de la page et dans l'onglet, sur tous les navigateurs. Vides : blink2video.",
    "reglages.entete.titre": "Titre",
    "reglages.entete.icone": "Icône (un émoji)",
    "reglages.hint": "Les réglages ne prennent effet qu'au redémarrage : « Appliquer » enregistre et redémarre. Changer le port redirige cette page vers la nouvelle adresse.",
    "reglages.apply": "Appliquer", "reglages.restarting": "Redémarrage…",
    "reglages.restart": "Redémarrer",
    "reglages.restart.hint": "Redémarre sans rien changer aux réglages, par exemple pour reprendre une mise à jour déjà en place.",
    "reglages.checkUpdates": "Vérifier les mises à jour",
    "reglages.checkUpdates.hint": "Demande tout de suite à GitHub si une version plus récente est publiée. Sans ce bouton, blink2video vérifie de lui-même toutes les heures.",
    "reglages.checkUpdates.running": "Vérification…",
    "reglages.checkUpdates.none": "blink2video {version} est à jour.",
    "reglages.checkUpdates.found": "La version {version} est publiée : le bouton « Installer {version} » est en haut de la page.",
    "reglages.checkUpdates.offline": "GitHub n'a pas répondu. Réessayez dans un moment.",
    "reglages.restarting.settings": "Redémarrage avec les nouveaux réglages…",
    "reglages.portchange": "Port changé : redirection vers {url} dès l'arrêt confirmé…",
    "reglages.stop": "Arrêter la surveillance des caméras", "reglages.close": "Fermer",
    "reglages.error.cadence": "Les cadences doivent valoir au moins 1 minute.",
    "reglages.error.port": "Le port doit être compris entre 1 et 65535.",
    "reglages.error.timezone": "Le fuseau horaire ne peut pas être vide.",
    "stop.stopping": "Arrêt…",
    "stop.stopped": "Arrêt demandé. Cette page va devenir indisponible.",
    "stop.failed": "L'arrêt n'a pas abouti ; blink2video répond toujours.",
    "reglages.restartFailed": "Le redémarrage n'a pas commencé. Vérifiez les journaux puis réessayez.",
    "sourdine.loading": "Chargement…", "sourdine.unavailable": "Liste des caméras indisponible.",
    "sourdine.none": "Aucune caméra connue pour l'instant.",
    "suppressionAuto.loading": "Chargement…",
    "suppressionAuto.unavailable": "Liste des caméras indisponible.",
    "suppressionAuto.none": "Aucune caméra connue pour l'instant.",
    "suppressionAuto.hint": "Une fois un clip téléchargé avec succès, il est supprimé de sa source (stockage local USB/microSD ou cloud de l'abonnement selon la caméra).",
    "phase.inventory_clips": "Inventaire des clips à télécharger",
    "phase.download_clips": "Téléchargement des clips",
    "phase.prepare_clips": "Préparation des clips",
    "phase.assemble_videos": "Assemblage des vidéos",
    "phase.update_download": "Téléchargement de la mise à jour ({mo} Mo)",
    "phase.update_install": "Installation de la mise à jour",
    "phase.step_download": "Téléchargement", "phase.step_merge": "Fusion",
    "phase.cloud_section": "Cloud de l'abonnement",
    "phase.usb_section": "Stockage local : {hub}",
    "live.querying": "Interrogation du système Blink…",
    "live.count": "{n} caméra(s) · {m} avec détection active",
    "system.armed": "Système armé", "system.disarmed": "Système désarmé",
    "camera.offline": "HORS LIGNE", "camera.noeffect": "sans effet, système désarmé",
    "camera.detection.on": "Détection active", "camera.detection.off": "Détection coupée",
    "camera.wake": "Réveiller", "camera.waking": "Réveil…",
    "camera.wake.title": "Réveille la caméra maintenant (prend une photo). Consomme un peu de batterie, jusqu'à 2 minutes.",
    "camera.snapshot": "Photo", "camera.snapshotting": "Photo…",
    "camera.snapshot.saved": "Photo enregistrée ✓",
    "camera.snapshot.title": "Prend une photo maintenant et la garde dans Photos. Consomme un peu de batterie, jusqu'à 2 minutes.",
    "camera.continuous": "Direct continu",
    "camera.continuous.title": "Relance le direct chaque fois que Blink le ferme, au bout d'environ 6 minutes, jusqu'à ce que vous cliquiez sur Arrêter. Une pause d'une dizaine de secondes marque chaque relance.",
    "camera.continuous.title.battery": "Relance le direct chaque fois que Blink le ferme, au bout d'environ 6 minutes, jusqu'à ce que vous cliquiez sur Arrêter. Une pause d'une dizaine de secondes marque chaque relance. Sur cette caméra à batterie, un direct sans fin la vide vite.",
    "camera.battery": "batterie {v}", "camera.wifi": "Wi-Fi {v} dBm",
    "camera.lfr": "liaison module {v}", "camera.measured.at": "relevé à {v}",
    "camera.measured.on": "relevé du {d} à {h}", "camera.firmware": "micrologiciel {v}",
    "camera.noclips": "aucun clip récupéré", "camera.clipssource": "clips : {v}",
    "camera.none": "—",
    "watch.live": "Voir en direct", "watch.retry": "Réessayer", "watch.stop": "Arrêter",
    "watch.repliMse": "MSE : ce navigateur ne lit pas cette caméra en WebRTC",
    "watch.waking": "Réveil de la caméra…", "watch.waking.seconds": "Réveil de la caméra… {s} s",
    "watch.waking.slow": "Réveil de la caméra… {s} s (une caméra sur batterie est plus lente)",
    "watch.reconnecting": "Reconnexion…",
    "live.fullscreen.title": "Agrandir en plein écran",
    "live.fullscreen.title.exit": "Quitter le plein écran",
    "live.record.start": "Enregistrer", "live.record.stop": "Arrêter l'enregistrement",
    "live.record.title": "Enregistre ce direct sur le disque (dossier Blink_Direct)",
    "ronde.button": "▶ Ronde…", "ronde.button.title": "Les directs en plein écran, une caméra après l'autre",
    "ronde.titre": "Ronde des directs",
    "ronde.explication": "Plein écran, une caméra après l'autre : chacune reste à l'écran le temps choisi, compté à partir de sa première image.",
    "ronde.cameras": "Caméras de la ronde", "ronde.secondes": "Secondes par caméra",
    "ronde.plage": "Seulement de", "ronde.plage.a": "à",
    "ronde.plage.aide": "Laissez les heures vides pour toute la journée.",
    "ronde.batterie": "Chaque passage réveille la caméra : sur batterie, la ronde l'use vite. Tant qu'elle tourne, la relève du stockage local (clé USB) attend sa pause ou son arrêt.",
    "ronde.demarrer": "Démarrer", "ronde.suivante": "Suivante ⏭", "ronde.arreter": "■ Arrêter",
    "ronde.pause": "Ronde en pause jusqu'à {debut}.",
    "ronde.aucune": "Aucune caméra en ligne dans la ronde.",
    "ronde.waiting": "En attente de connexion",
    "watch.noimage": "Aucune image reçue. La caméra n'a pas répondu.",
    "watch.interrupted": "Le direct s'est interrompu. Vous pouvez le relancer.",
    "watch.refused": "Le flux a été refusé par le serveur.",
    "watch.refused.code": "Le flux a été refusé par le serveur ({code}).",
    "watch.refused.retry": "Flux refusé. Un direct précédent finit peut-être de se fermer : réessayez dans quelques secondes.",
    "watch.codec.unsupported": "Codec non supporté par ce navigateur : {codec}",
    "command.sending": "Envoi de la commande…",
    "clips.none.filtered": "Aucun clip ne correspond à ce filtre.",
    "clips.none.ever": "Aucun clip récupéré pour l'instant.<br>Le téléchargement tourne déjà en arrière-plan (clé USB toutes les 10 min, cloud toutes les minutes) : les clips apparaîtront ici sans rien faire. Vérifiez qu'une clé USB est branchée sur le module : sans elle, les enregistrements ne vont que dans le cloud de l'abonnement Blink, que cet outil ne lit pas.",
    "direct.none.ever": "Aucun enregistrement du direct pour l'instant.<br>Ouvrez Direct, cliquez sur Enregistrer pendant qu'une caméra joue : il apparaîtra ici.",
    "clips.window": "{m}/{total} clips",
    "clips.previous": "Précédent", "clips.next": "Suivant",
    "clips.first": "Première", "clips.last": "Dernière",
    "clips.go.page": "Aller à la page", "clips.go": "Aller",
    "clips.per.page": "Clips par page", "clips.all": "Tous",
    "clips.page": "Page {page}/{pages} · {total} clips",
    "filtre.showHidden": "Afficher les caméras masquées",
    "filtre.ia.search": "Description",
    "filtre.ia.search.placeholder": "personne, voiture, chat…",
    "filtre.ia.unusual": "Seulement les événements inhabituels",
    "filtre.ia.actif": "recherche « {texte} »",
    "filtre.ia.inhabituels": "inhabituels seulement",
    "clip.ia.unusual": "Inhabituel",
    "reglages.tailleCartes": "Taille des vignettes",
    "reglages.tailleCartes.petites": "Petites", "reglages.tailleCartes.moyennes": "Moyennes",
    "reglages.tailleCartes.grandes": "Grandes", "reglages.tailleCartes.tres_grandes": "Très grandes",
    "reglages.uniteTemperature": "Unité de température",
    "reglages.uniteTemperature.C": "Celsius (°C)", "reglages.uniteTemperature.F": "Fahrenheit (°F)",
    "reglages.barrePagination": "Afficher la barre de pagination en haut de la liste",
    "reglages.barrePagination.title": "Masquée, la barre du bas de la liste reste disponible pour changer de page. Propre à ce navigateur.",
    "reglages.masquees": "Caméras masquées",
    "reglages.masquees.hint": "Une caméra masquée disparaît des listes de cette page (clips, vidéos, photos, direct) mais continue d'enregistrer et de télécharger. Réglage propre à ce navigateur.",
    "masquees.none": "Aucune caméra connue pour l'instant.",
    "live.toutesMasquees": "Toutes les caméras de ce système sont masquées.",
    "range.title": "Période",
    "range.today": "Aujourd'hui (24 h)", "range.week": "Cette semaine (7 j)",
    "range.month": "Ce mois-ci", "range.2months": "2 derniers mois",
    "range.all": "Tout l'historique", "range.custom": "Période personnalisée",
    "range.custom.depuis": "depuis {v}", "range.custom.jusqua": "jusqu'au {v}",
    "range.custom.hint": "Ou une plage précise, à l'heure près :",
    "filtre.button": "🔍 Filtre", "filtre.button.title": "Filtrer",
    "filtre.title": "Filtre", "filtre.camera": "Caméra",
    "filtre.groupBy": "Grouper par", "filtre.groupBy.camera": "Caméra",
    "filtre.groupBy.day": "Jour",
    "range.from": "Du", "range.to": "au", "range.apply": "Filtrer",
    "videos.count": "{n} vidéo(s) · {duree} au total",
    "videos.none": "Aucune vidéo assemblée. Lancez une actualisation.",
    "videos.download": "Télécharger",
    "pictures.count": "{n} photo(s)",
    "pictures.none": "Aucune photo pour l'instant. Prenez-en une depuis Direct, ou via le webhook.",
    "pictures.delete": "Supprimer",
    "pictures.delete.title": "Supprimer cette photo du disque.",
    "pictures.delete.confirm": "Supprimer cette photo ?",
    "clip.resume": "Reprendre", "clip.discard": "Écarter",
    "clip.discard.title": "Retirer ce clip des vidéos assemblées (quotidienne, hebdomadaire, mensuelle). La copie téléchargée reste sur le disque.",
    "clip.resume.title": "Réinclure ce clip dans les prochains assemblages.",
    "clip.deleteSource": "Supprimer",
    "clip.deleteSource.pending": "Suppression…",
    "clip.deleteSource.title": "Supprimer ce clip de sa source (stockage local ou cloud de l'abonnement). La copie déjà téléchargée ici n'est pas touchée. Peut prendre jusqu'à une minute pour le stockage local.",
    "selection.apply": "✓ Appliquer ({n})",
    "selection.page": "Cette page :",
    "selection.page.discard": "Tout écarter",
    "selection.page.discard.title": "Cocher (ou décocher) « Écarter » sur tous les clips de cette page. Rien n'est fait avant Appliquer.",
    "selection.page.delete": "Tout supprimer",
    "selection.page.delete.title": "Cocher (ou décocher) « Supprimer » sur tous les clips de cette page. Rien n'est supprimé avant Appliquer et sa confirmation.",
    "selection.confirm.suppression": "{n} clip(s) vont être supprimés de leur source (stockage local USB/microSD ou cloud de l'abonnement). Les copies déjà téléchargées ne sont pas touchées. Continuer ?",
    "selection.partial": "{n} suppression(s) ont échoué ou n'ont rien trouvé à supprimer (déjà retiré ailleurs). Le reste de la sélection a été appliqué.",
    "refresh.starting": "Démarrage…", "refresh.errors": "Terminé avec des erreurs",
    "refresh.disconnected": "\\nConnexion interrompue.\\n",
  },
  en: {
    "view.live": "Live Views", "view.direct": "Live Recordings",
    "view.clips": "Detection Recordings", "view.daily": "Detection Daily",
    "view.weekly": "Detection Weekly", "view.monthly": "Detection Monthly",
    "view.pictures": "Pictures",
    "filter.allcameras": "all cameras",
    "btn.refresh": "↻ Refresh", "btn.reglages": "⚙ Settings…", "btn.reglages.title": "Settings",
    "entete.pid": "Server PID {pid}",
    "update.installing": "Install {version}",
    "update.title": "Version {version} published. Download, stop and restart are automatic.",
    "update.updating": "Updating…",
    "update.progress": "Updating to {version}: downloading, then restarting…",
    "update.failed": "The update could not be started: {erreur}",
    "passages.updated": "updated {heure}",
    "passages.new.one": " · {n} new clip, click Refresh",
    "passages.new.many": " · {n} new clips, click Refresh",
    "auth.title": "Blink login", "auth.title.2fa": "Two-step verification",
    "auth.hint": "The password is only used to open the session; only the tokens are stored, never the password.",
    "auth.hint.2fa": "Blink just sent a code. Enter it to finish logging in.",
    "auth.email": "Email address", "auth.password": "Password",
    "auth.show": "Show", "auth.hide": "Hide",
    "auth.show.aria": "Show password", "auth.hide.aria": "Hide password",
    "auth.code": "Code received by SMS or email",
    "auth.cancel": "Cancel", "auth.ok": "Log in", "auth.validate": "Confirm",
    "auth.connecting": "Signing in…", "auth.failed": "Login failed.",
    "reglages.title": "Settings",
    "reglages.tab.general": "General", "reglages.tab.video": "Video",
    "reglages.tab.acces": "Access & automation", "reglages.tab.alertes": "Alerts",
    "reglages.initial.hint": "Check the data folder and time zone in particular. No clip will be downloaded until you apply these settings.",
    "reglages.autostart": "Start monitoring automatically",
    "reglages.autostart.title": "Starts the web server and clip processing in the background when your session opens (at boot for a Linux service with lingering); does not open this page by itself",
    "reglages.auto": "Automatic page refresh",
    "reglages.auto.title": "Reload the list as soon as clips arrive",
    "reglages.showOut": "Show discarded clips",
    "reglages.serveur": "Server port",
    "dossier.absent": "Videos folder not found: {dossier}. Nothing is written elsewhere while waiting for it. Mount its disk, or choose another folder in Settings.",
    "reglages.storageDir": "Videos folder",
    "reglages.storageDir.placeholder": "C:/path/to/the/folder",
    "reglages.storageDir.hint": "Clips, assembled videos, lives and snapshots. Does not move those already saved at the old location: do it yourself if you change this path. Empty = default location, Documents/blink2video.",
    "reglages.storageDir.browse": "Browse…",
    "reglages.storageDir.browse.unavailable": "Folder picker unavailable on this machine: type the path directly.",
    "reglages.accesDistant": "Remote access over a mesh VPN",
    "reglages.accesDistant.hint": "To reach this instance directly from a mesh VPN (Tailscale, WireGuard), no reverse proxy in front.",
    "reglages.accesDistant.hint.text": "Use together with the BLINK_BIND environment variable set to the listening address (see the README, \"Reaching it remotely\" section): this setting alone, without it, changes nothing about who can reach the interface. Several values allowed, comma-separated: hostnames, IP addresses or subnets (192.168.1.0/24). Only exact names and addresses also allow embedding the page in an iframe.",
    "reglages.trustedHost": "Trusted host",
    "reglages.cadence": "Camera polling interval",
    "reglages.usb": "Local storage (minutes)", "reglages.cloud": "Cloud (minutes)",
    "reglages.video": "Video", "reglages.timestamp": "Burn the date and time into the image",
    "reglages.timestamp.style.hint": "Empty = size automatically scaled to the video's height. Color: a name (white, yellow…) or hex code, optionally with transparency (e.g. white@0.8).",
    "reglages.fontSize": "Font size", "reglages.fontColor": "Color",
    "reglages.boxOpacity": "Box opacity",
    "reglages.clock": "Time format",
    "reglages.clock.24h": "24h (14:05:09)", "reglages.clock.12h": "12h (02:05:09 PM)",
    "reglages.timezone": "Time zone",
    "reglages.timezone.browser": "This browser is set to {zone}.",
    "reglages.timezone.use": "Use this time zone",
    "reglages.cameraAudio.title": "Camera audio",
    "reglages.cameraAudio": "Include camera audio in Live View and recordings",
    "reglages.cameraAudio.hint": "With audio enabled, live sessions use compatible MSE mode and may take longer to start. Playback starts muted; listening does not change recorded audio.",
    "reglages.cameraAudio.track": "Audio channel",
    "reglages.cameraAudio.primary": "Primary",
    "reglages.cameraAudio.alternate": "Alternate (if the primary stays silent)",
    "live.audio.listen": "🔇 Listen", "live.audio.mute": "🔊 Mute",
    "live.audio.unavailable": "🔇 Audio unavailable", "live.audio.waiting": "🔇 Waiting for audio",
    "reglages.liveProtocol": "Live view protocol",
    "reglages.liveProtocol.webrtc": "WebRTC (fast)",
    "reglages.liveProtocol.mse": "MSE (compatible)",
    "reglages.liveAutoStop": "Auto-stop live view (s)",
    "reglages.liveAutoStop.hint": "Stops the live view on its own after this delay, up to 420 s, even in continuous live. Empty or 0: no auto-stop; Blink closes every live view by itself after about 6 minutes, and a camera's \"Continuous live\" box starts it again.",
    "reglages.archivage": "Per-camera time-based video creation",
    "reglages.downloadAuto": "Download clips automatically",
    "reglages.downloadAuto.hint": "Unchecked, no clip is fetched or stored anymore: useful to keep only the live view. The cadences below then have no effect.",
    "reglages.mergeJour": "Daily",
    "reglages.mergeSemaine": "Weekly", "reglages.mergeMois": "Monthly",
    "reglages.conservation": "Retention (days, 0 = forever)",
    "reglages.conservation.hint": "An assembled video is rebuilt as long as what it is made of exists: raw clips are deleted a whole day at a time once the daily video is made, a daily video once its raw clips are gone, a weekly or monthly video once its daily videos are gone. Each period must therefore be at least that of its source.",
    "reglages.conservation.clips": "Raw clips", "reglages.conservation.jour": "Daily videos",
    "reglages.conservation.semaine": "Weekly videos", "reglages.conservation.mois": "Monthly videos",
    "reglages.conservation.directs": "Live recordings", "reglages.conservation.photos": "Snapshots",
    "reglages.archivage.hint": "Weekly and Monthly are assembled from the Daily: unchecking \u201cDaily\u201d also disables the other two.",
    "reglages.alertes": "Mute alerts",
    "reglages.suppressionAuto": "Automatic deletion after download",
    "reglages.webhook": "Webhook picture",
    "reglages.webhook.hint": "Triggers a picture remotely (home automation) without opening this page.",
    "reglages.webhook.hint.text": "Call this URL with GET, replacing NOM_CAMERA with a camera's exact name, to trigger a picture remotely. The secret is part of the URL: keep it private.",
    "reglages.webhook.url": "URL",
    "reglages.webhook.regenerer": "Regenerate the secret",
    "reglages.webhook.regenerer.confirm": "Regenerating will invalidate the current URL: any existing automation will need the new one. Continue?",
    "reglages.webhookNotif": "Webhook notification",
    "reglages.webhookNotif.hint": "Calls this URL with POST on every new clip or picture, once the file is actually done writing to disk.",
    "reglages.webhookNotif.hint.text": "Sends a JSON POST (camera, path, type) to the URL below every time a clip or picture is ready. Best-effort, no retry: a missed notification never holds up downloading.",
    "reglages.webhookNotifUrl": "Notification URL",
    "reglages.entete": "Page header",
    "reglages.entete.hint": "To tell this installation from another one: the title and icon show at the top of the page and in the browser tab, in every browser. Empty: blink2video.",
    "reglages.entete.titre": "Title",
    "reglages.entete.icone": "Icon (an emoji)",
    "reglages.hint": "Settings only take effect on restart: \u201cApply\u201d saves and restarts. Changing the port redirects this page to the new address.",
    "reglages.apply": "Apply", "reglages.restarting": "Restarting…",
    "reglages.restart": "Restart",
    "reglages.restart.hint": "Restarts without changing any setting, for example to pick up an update already in place.",
    "reglages.checkUpdates": "Check for updates",
    "reglages.checkUpdates.hint": "Asks GitHub right away whether a newer version is out. Without this button, blink2video checks by itself every hour.",
    "reglages.checkUpdates.running": "Checking…",
    "reglages.checkUpdates.none": "blink2video {version} is up to date.",
    "reglages.checkUpdates.found": "Version {version} is out: the \"Install {version}\" button is at the top of the page.",
    "reglages.checkUpdates.offline": "GitHub did not answer. Try again in a moment.",
    "reglages.restarting.settings": "Restarting with the new settings…",
    "reglages.portchange": "Port changed: redirecting to {url} once the shutdown is confirmed…",
    "reglages.stop": "Stop camera monitoring", "reglages.close": "Close",
    "reglages.error.cadence": "Intervals must be at least 1 minute.",
    "reglages.error.port": "The port must be between 1 and 65535.",
    "reglages.error.timezone": "The time zone cannot be empty.",
    "stop.stopping": "Stopping…",
    "stop.stopped": "Shutdown requested. This page will become unavailable.",
    "stop.failed": "Shutdown did not complete; blink2video is still responding.",
    "reglages.restartFailed": "Restart did not begin. Check the logs and try again.",
    "sourdine.loading": "Loading…", "sourdine.unavailable": "Camera list unavailable.",
    "sourdine.none": "No known camera yet.",
    "suppressionAuto.loading": "Loading…",
    "suppressionAuto.unavailable": "Camera list unavailable.",
    "suppressionAuto.none": "No known camera yet.",
    "suppressionAuto.hint": "Once a clip is successfully downloaded, it is deleted from its source (local USB/microSD storage or subscription cloud, depending on the camera).",
    "phase.inventory_clips": "Finding clips to download",
    "phase.download_clips": "Downloading clips",
    "phase.prepare_clips": "Preparing clips",
    "phase.assemble_videos": "Assembling videos",
    "phase.update_download": "Downloading the update ({mo} MB)",
    "phase.update_install": "Installing the update",
    "phase.step_download": "Downloading", "phase.step_merge": "Merging",
    "phase.cloud_section": "Subscription cloud",
    "phase.usb_section": "Local storage: {hub}",
    "live.querying": "Querying the Blink system…",
    "live.count": "{n} camera(s) · {m} with detection on",
    "system.armed": "System armed", "system.disarmed": "System disarmed",
    "camera.offline": "OFFLINE", "camera.noeffect": "no effect, system disarmed",
    "camera.detection.on": "Detection on", "camera.detection.off": "Detection off",
    "camera.wake": "Wake", "camera.waking": "Waking…",
    "camera.wake.title": "Wakes the camera now (takes a photo). Uses a bit of battery, up to 2 minutes.",
    "camera.snapshot": "Snapshot", "camera.snapshotting": "Snapshot…",
    "camera.snapshot.saved": "Snapshot saved ✓",
    "camera.snapshot.title": "Takes a picture now and keeps it under Pictures. Uses a bit of battery, up to 2 minutes.",
    "camera.continuous": "Continuous live",
    "camera.continuous.title": "Starts the live view again each time Blink closes it, after about 6 minutes, until you click Stop. A pause of about ten seconds marks each restart.",
    "camera.continuous.title.battery": "Starts the live view again each time Blink closes it, after about 6 minutes, until you click Stop. A pause of about ten seconds marks each restart. On this battery camera, an endless live view drains it quickly.",
    "camera.battery": "battery {v}", "camera.wifi": "Wi-Fi {v} dBm",
    "camera.lfr": "module link {v}", "camera.measured.at": "measured at {v}",
    "camera.measured.on": "measured on {d} at {h}", "camera.firmware": "firmware {v}",
    "camera.noclips": "no clip retrieved", "camera.clipssource": "clips: {v}",
    "camera.none": "—",
    "watch.live": "View live", "watch.retry": "Retry", "watch.stop": "Stop",
    "watch.repliMse": "MSE: this browser cannot play this camera over WebRTC",
    "watch.waking": "Waking the camera…", "watch.waking.seconds": "Waking the camera… {s} s",
    "watch.waking.slow": "Waking the camera… {s} s (a battery camera is slower)",
    "watch.reconnecting": "Reconnecting…",
    "live.fullscreen.title": "Expand fullscreen",
    "live.fullscreen.title.exit": "Exit fullscreen",
    "live.record.start": "Record", "live.record.stop": "Stop recording",
    "live.record.title": "Records this live view to disk (Blink_Direct folder)",
    "ronde.button": "▶ Rotation…", "ronde.button.title": "Live views in fullscreen, one camera after another",
    "ronde.titre": "Rotating live view",
    "ronde.explication": "Fullscreen, one camera after another: each one stays on screen for the chosen time, counted from its first image.",
    "ronde.cameras": "Cameras in the rotation", "ronde.secondes": "Seconds per camera",
    "ronde.plage": "Only from", "ronde.plage.a": "to",
    "ronde.plage.aide": "Leave the hours empty for the whole day.",
    "ronde.batterie": "Each turn wakes the camera: on battery, the rotation drains it quickly. While it runs, local storage (USB) downloads wait for a pause or the end.",
    "ronde.demarrer": "Start", "ronde.suivante": "Next ⏭", "ronde.arreter": "■ Stop",
    "ronde.pause": "Rotation paused until {debut}.",
    "ronde.aucune": "No online camera in the rotation.",
    "ronde.waiting": "Waiting for connection",
    "watch.noimage": "No image received. The camera did not respond.",
    "watch.interrupted": "The live view was interrupted. You can restart it.",
    "watch.refused": "The stream was refused by the server.",
    "watch.refused.code": "The stream was refused by the server ({code}).",
    "watch.refused.retry": "Stream refused. A previous live view may still be closing: try again in a few seconds.",
    "watch.codec.unsupported": "Codec not supported by this browser: {codec}",
    "command.sending": "Sending command…",
    "clips.none.filtered": "No clip matches this filter.",
    "clips.none.ever": "No clip retrieved yet.<br>Download is already running in the background (USB every 10 min, cloud every minute): clips will appear here on their own. Check that a USB drive is plugged into the module: without it, recordings only go to the Blink subscription cloud, which this tool does not read.",
    "direct.none.ever": "No direct recording yet.<br>Open Direct, click Record while a camera is playing: it will appear here.",
    "clips.window": "{m}/{total} clips",
    "clips.previous": "Previous", "clips.next": "Next",
    "clips.first": "First", "clips.last": "Last",
    "clips.go.page": "Go to page", "clips.go": "Go",
    "clips.per.page": "Clips per page", "clips.all": "All",
    "clips.page": "Page {page}/{pages} · {total} clips",
    "filtre.showHidden": "Show hidden cameras",
    "filtre.ia.search": "Description",
    "filtre.ia.search.placeholder": "person, car, cat…",
    "filtre.ia.unusual": "Unusual events only",
    "filtre.ia.actif": "search “{texte}”",
    "filtre.ia.inhabituels": "unusual only",
    "clip.ia.unusual": "Unusual",
    "reglages.tailleCartes": "Thumbnail size",
    "reglages.tailleCartes.petites": "Small", "reglages.tailleCartes.moyennes": "Medium",
    "reglages.tailleCartes.grandes": "Large", "reglages.tailleCartes.tres_grandes": "Extra large",
    "reglages.uniteTemperature": "Temperature unit",
    "reglages.uniteTemperature.C": "Celsius (°C)", "reglages.uniteTemperature.F": "Fahrenheit (°F)",
    "reglages.barrePagination": "Show the pagination bar at the top of the list",
    "reglages.barrePagination.title": "When hidden, the bar at the bottom of the list stays available to change page. Specific to this browser.",
    "reglages.masquees": "Hidden cameras",
    "reglages.masquees.hint": "A hidden camera disappears from the lists on this page (clips, videos, pictures, live) but keeps recording and downloading. This setting is specific to this browser.",
    "masquees.none": "No known camera yet.",
    "live.toutesMasquees": "All cameras of this system are hidden.",
    "range.title": "Period",
    "range.today": "Today (24h)", "range.week": "This week (7d)",
    "range.month": "This month", "range.2months": "Last 2 months",
    "range.all": "All history", "range.custom": "Custom period",
    "range.custom.depuis": "from {v}", "range.custom.jusqua": "until {v}",
    "range.custom.hint": "Or a precise range, down to the hour:",
    "filtre.button": "🔍 Filter", "filtre.button.title": "Filter",
    "filtre.title": "Filter", "filtre.camera": "Camera",
    "filtre.groupBy": "Group by", "filtre.groupBy.camera": "Camera",
    "filtre.groupBy.day": "Day",
    "range.from": "From", "range.to": "to", "range.apply": "Filter",
    "videos.count": "{n} video(s) · {duree} total",
    "videos.none": "No assembled video. Run a refresh.",
    "videos.download": "Download",
    "pictures.count": "{n} picture(s)",
    "pictures.none": "No picture yet. Take one from Live, or via the webhook.",
    "pictures.delete": "Delete",
    "pictures.delete.title": "Delete this picture from disk.",
    "pictures.delete.confirm": "Delete this picture?",
    "clip.resume": "Resume", "clip.discard": "Discard",
    "clip.discard.title": "Remove this clip from the assembled videos (daily, weekly, monthly). The downloaded copy stays on disk.",
    "clip.resume.title": "Include this clip in future assemblies again.",
    "clip.deleteSource": "Delete",
    "clip.deleteSource.pending": "Deleting…",
    "clip.deleteSource.title": "Delete this clip from its source (local storage or subscription cloud). The copy already downloaded here is not affected. Can take up to a minute for local storage.",
    "selection.apply": "✓ Apply ({n})",
    "selection.page": "This page:",
    "selection.page.discard": "Discard all",
    "selection.page.discard.title": "Tick (or untick) “Discard” on every clip of this page. Nothing happens before Apply.",
    "selection.page.delete": "Delete all",
    "selection.page.delete.title": "Tick (or untick) “Delete” on every clip of this page. Nothing is deleted before Apply and its confirmation.",
    "selection.confirm.suppression": "{n} clip(s) will be deleted from their source (local USB/microSD storage or subscription cloud). Copies already downloaded here are not affected. Continue?",
    "selection.partial": "{n} deletion(s) failed or found nothing to delete (already removed elsewhere). The rest of the selection was applied.",
    "refresh.starting": "Starting…", "refresh.errors": "Finished with errors",
    "refresh.disconnected": "\\nConnection lost.\\n",
  },
  // Allemand (issue #176) : une clé absente se rend en anglais, voir t().
  de: {
    "view.live": "Live-Ansichten",
    "view.direct": "Live-Aufnahmen",
    "view.clips": "Bewegungsclips",
    "view.daily": "Bewegung täglich",
    "view.weekly": "Bewegung wöchentlich",
    "view.monthly": "Bewegung monatlich",
    "view.pictures": "Fotos",
    "filter.allcameras": "alle Kameras",
    "btn.refresh": "↻ Aktualisieren",
    "btn.reglages": "⚙ Einstellungen…",
    "btn.reglages.title": "Einstellungen",
    "entete.pid": "Server-PID {pid}",
    "update.installing": "{version} installieren",
    "update.title": "Version {version} veröffentlicht. Download, Beenden und Neustart erfolgen automatisch.",
    "update.updating": "Update läuft…",
    "update.progress": "Update auf {version}: Download, dann Neustart…",
    "update.failed": "Das Update konnte nicht gestartet werden: {erreur}",
    "passages.updated": "aktualisiert {heure}",
    "passages.new.one": " · {n} neuer Clip, Aktualisieren klicken",
    "passages.new.many": " · {n} neue Clips, Aktualisieren klicken",
    "auth.title": "Blink-Anmeldung",
    "auth.title.2fa": "Zwei-Faktor-Bestätigung",
    "auth.hint": "Das Passwort dient nur zum Öffnen der Sitzung; gespeichert werden nur die Tokens, nie das Passwort.",
    "auth.hint.2fa": "Blink hat soeben einen Code gesendet. Gib ihn ein, um die Anmeldung abzuschließen.",
    "auth.email": "E-Mail-Adresse",
    "auth.password": "Passwort",
    "auth.show": "Zeigen",
    "auth.hide": "Verbergen",
    "auth.show.aria": "Passwort zeigen",
    "auth.hide.aria": "Passwort verbergen",
    "auth.code": "Per SMS oder E-Mail erhaltener Code",
    "auth.cancel": "Abbrechen",
    "auth.ok": "Anmelden",
    "auth.validate": "Bestätigen",
    "auth.connecting": "Anmeldung läuft…",
    "auth.failed": "Anmeldung fehlgeschlagen.",
    "reglages.title": "Einstellungen",
    "reglages.tab.general": "Allgemein",
    "reglages.tab.video": "Video",
    "reglages.tab.acces": "Zugriff & Automatisierung",
    "reglages.tab.alertes": "Warnungen",
    "reglages.initial.hint": "Prüfe vor allem den Datenordner und die Zeitzone. Es wird kein Clip heruntergeladen, bevor du diese Einstellungen übernimmst.",
    "reglages.autostart": "Überwachung automatisch starten",
    "reglages.autostart.title": "Startet den Webserver und die Clipverarbeitung im Hintergrund, wenn deine Sitzung beginnt (beim Hochfahren für einen Linux-Dienst mit Lingering); öffnet diese Seite nicht von selbst",
    "reglages.auto": "Seite automatisch aktualisieren",
    "reglages.auto.title": "Die Liste neu laden, sobald Clips eintreffen",
    "reglages.showOut": "Aussortierte Clips anzeigen",
    "reglages.serveur": "Server-Port",
    "dossier.absent": "Videoordner nicht gefunden: {dossier}. Bis er wieder da ist, wird nirgendwo anders geschrieben. Binde sein Laufwerk ein oder wähle in den Einstellungen einen anderen Ordner.",
    "reglages.storageDir": "Videoordner",
    "reglages.storageDir.placeholder": "C:/pfad/zum/ordner",
    "reglages.storageDir.hint": "Clips, zusammengefügte Videos, Live-Aufnahmen und Fotos. Bereits am alten Ort gespeicherte Dateien werden nicht verschoben: tu das selbst, wenn du diesen Pfad änderst. Leer = Standardort, Dokumente/blink2video.",
    "reglages.storageDir.browse": "Durchsuchen…",
    "reglages.storageDir.browse.unavailable": "Ordnerauswahl auf diesem Rechner nicht verfügbar: gib den Pfad direkt ein.",
    "reglages.accesDistant": "Fernzugriff über ein Mesh-VPN",
    "reglages.accesDistant.hint": "Um diese Instanz direkt aus einem Mesh-VPN (Tailscale, WireGuard) zu erreichen, ohne vorgeschalteten Reverse-Proxy.",
    "reglages.accesDistant.hint.text": "Zusammen mit der Umgebungsvariablen BLINK_BIND verwenden, gesetzt auf die Lauschadresse (siehe README, Abschnitt \"Reaching it remotely\"): diese Einstellung allein, ohne sie, ändert nichts daran, wer die Oberfläche erreicht. Mehrere Werte erlaubt, durch Kommas getrennt: Hostnamen, IP-Adressen oder Subnetze (192.168.1.0/24). Nur genaue Namen und Adressen erlauben außerdem, die Seite in einem iframe einzubetten.",
    "reglages.trustedHost": "Vertrauenswürdiger Host",
    "reglages.cadence": "Abfrageintervall der Kameras",
    "reglages.usb": "Lokaler Speicher (Minuten)",
    "reglages.cloud": "Cloud (Minuten)",
    "reglages.video": "Video",
    "reglages.timestamp": "Datum und Uhrzeit ins Bild einblenden",
    "reglages.timestamp.style.hint": "Leer = Größe automatisch an die Videohöhe angepasst. Farbe: ein Name (white, yellow…) oder Hexadezimalcode, wahlweise mit Transparenz (z. B. white@0.8).",
    "reglages.fontSize": "Schriftgröße",
    "reglages.fontColor": "Farbe",
    "reglages.boxOpacity": "Deckkraft des Kastens",
    "reglages.clock": "Zeitformat",
    "reglages.clock.24h": "24h (14:05:09)",
    "reglages.clock.12h": "12h (02:05:09 PM)",
    "reglages.timezone": "Zeitzone",
    "reglages.timezone.browser": "Dieser Browser ist auf {zone} eingestellt.",
    "reglages.timezone.use": "Diese Zeitzone verwenden",
    "reglages.cameraAudio.title": "Kameraton",
    "reglages.cameraAudio": "Kameraton in Live-Ansicht und Aufnahmen einbeziehen",
    "reglages.cameraAudio.hint": "Mit Ton nutzen Live-Sitzungen den kompatiblen MSE-Modus und brauchen eventuell länger zum Starten. Die Wiedergabe startet stumm; Zuhören ändert den aufgezeichneten Ton nicht.",
    "reglages.cameraAudio.track": "Tonkanal",
    "reglages.cameraAudio.primary": "Haupt",
    "reglages.cameraAudio.alternate": "Alternativ (falls der Hauptkanal stumm bleibt)",
    "live.audio.listen": "🔇 Anhören",
    "live.audio.mute": "🔊 Stumm",
    "live.audio.unavailable": "🔇 Ton nicht verfügbar",
    "live.audio.waiting": "🔇 Warte auf Ton",
    "reglages.liveProtocol": "Protokoll der Live-Ansicht",
    "reglages.liveProtocol.webrtc": "WebRTC (schnell)",
    "reglages.liveProtocol.mse": "MSE (kompatibel)",
    "reglages.liveAutoStop": "Live-Ansicht automatisch beenden (s)",
    "reglages.liveAutoStop.hint": "Beendet die Live-Ansicht nach dieser Zeit von selbst, bis zu 420 s, auch im Dauer-Live. Leer oder 0: kein automatisches Ende; Blink schließt jede Live-Ansicht nach etwa 6 Minuten selbst, und das Kästchen \"Dauer-Live\" einer Kamera startet sie wieder.",
    "reglages.archivage": "Zeitbasierte Videoerstellung pro Kamera",
    "reglages.downloadAuto": "Clips automatisch herunterladen",
    "reglages.downloadAuto.hint": "Ohne Haken wird kein Clip mehr abgeholt oder gespeichert: nützlich, um nur die Live-Ansicht zu behalten. Die Intervalle unten haben dann keine Wirkung.",
    "reglages.mergeJour": "Täglich",
    "reglages.mergeSemaine": "Wöchentlich",
    "reglages.mergeMois": "Monatlich",
    "reglages.conservation": "Aufbewahrung (Tage, 0 = für immer)",
    "reglages.conservation.hint": "Ein zusammengefügtes Video wird neu erstellt, solange das existiert, woraus es besteht: Rohclips werden tageweise gelöscht, sobald das Tagesvideo erstellt ist, ein Tagesvideo, sobald seine Rohclips weg sind, ein Wochen- oder Monatsvideo, sobald seine Tagesvideos weg sind. Jede Frist muss daher mindestens so lang sein wie die ihrer Quelle.",
    "reglages.conservation.clips": "Rohclips",
    "reglages.conservation.jour": "Tagesvideos",
    "reglages.conservation.semaine": "Wochenvideos",
    "reglages.conservation.mois": "Monatsvideos",
    "reglages.conservation.directs": "Live-Aufnahmen",
    "reglages.conservation.photos": "Fotos",
    "reglages.archivage.hint": "Wöchentlich und Monatlich entstehen aus Täglich: wird „Täglich“ abgewählt, sind auch die beiden anderen deaktiviert.",
    "reglages.alertes": "Warnungen stummschalten",
    "reglages.suppressionAuto": "Automatisches Löschen nach dem Download",
    "reglages.webhook": "Webhook-Foto",
    "reglages.webhook.hint": "Löst aus der Ferne ein Foto aus (Hausautomation), ohne diese Seite zu öffnen.",
    "reglages.webhook.hint.text": "Rufe diese URL per GET auf und ersetze NOM_CAMERA durch den genauen Namen einer Kamera, um aus der Ferne ein Foto auszulösen. Das Geheimnis ist Teil der URL: halte sie privat.",
    "reglages.webhook.url": "URL",
    "reglages.webhook.regenerer": "Geheimnis neu erzeugen",
    "reglages.webhook.regenerer.confirm": "Das Neuerzeugen macht die aktuelle URL ungültig: jede bestehende Automatisierung braucht dann die neue. Fortfahren?",
    "reglages.webhookNotif": "Webhook-Benachrichtigung",
    "reglages.webhookNotif.hint": "Ruft diese URL per POST bei jedem neuen Clip oder Foto auf, sobald die Datei tatsächlich fertig auf die Festplatte geschrieben ist.",
    "reglages.webhookNotif.hint.text": "Sendet jedes Mal, wenn ein Clip oder Foto bereit ist, einen JSON-POST (camera, path, type) an die URL unten. Nach bestem Bemühen, ohne Wiederholung: eine verpasste Benachrichtigung hält den Download nie auf.",
    "reglages.webhookNotifUrl": "Benachrichtigungs-URL",
    "reglages.entete": "Kopfzeile der Seite",
    "reglages.entete.hint": "Um diese Installation von einer anderen zu unterscheiden: Titel und Symbol erscheinen oben auf der Seite und im Browser-Tab, in jedem Browser. Leer: blink2video.",
    "reglages.entete.titre": "Titel",
    "reglages.entete.icone": "Symbol (ein Emoji)",
    "reglages.hint": "Einstellungen wirken erst nach einem Neustart: „Übernehmen“ speichert und startet neu. Eine Portänderung leitet diese Seite auf die neue Adresse um.",
    "reglages.apply": "Übernehmen",
    "reglages.restarting": "Neustart…",
    "reglages.restart": "Neu starten",
    "reglages.restart.hint": "Startet neu, ohne eine Einstellung zu ändern, zum Beispiel um ein bereits vorhandenes Update zu laden.",
    "reglages.checkUpdates": "Nach Updates suchen",
    "reglages.checkUpdates.hint": "Fragt sofort bei GitHub nach, ob eine neuere Version erschienen ist. Ohne diese Schaltfläche prüft blink2video stündlich von selbst.",
    "reglages.checkUpdates.running": "Prüfung läuft…",
    "reglages.checkUpdates.none": "blink2video {version} ist aktuell.",
    "reglages.checkUpdates.found": "Version {version} ist erschienen: die Schaltfläche \"{version} installieren\" befindet sich oben auf der Seite.",
    "reglages.checkUpdates.offline": "GitHub hat nicht geantwortet. Bitte gleich noch einmal versuchen.",
    "reglages.restarting.settings": "Neustart mit den neuen Einstellungen…",
    "reglages.portchange": "Port geändert: Weiterleitung zu {url}, sobald das Beenden bestätigt ist…",
    "reglages.stop": "Kameraüberwachung beenden",
    "reglages.close": "Schließen",
    "reglages.error.cadence": "Intervalle müssen mindestens 1 Minute betragen.",
    "reglages.error.port": "Der Port muss zwischen 1 und 65535 liegen.",
    "reglages.error.timezone": "Die Zeitzone darf nicht leer sein.",
    "stop.stopping": "Wird beendet…",
    "stop.stopped": "Beenden angefordert. Diese Seite wird nicht mehr erreichbar sein.",
    "stop.failed": "Das Beenden wurde nicht abgeschlossen; blink2video antwortet noch.",
    "reglages.restartFailed": "Der Neustart hat nicht begonnen. Prüfe die Protokolle und versuche es erneut.",
    "sourdine.loading": "Wird geladen…",
    "sourdine.unavailable": "Kameraliste nicht verfügbar.",
    "sourdine.none": "Noch keine bekannte Kamera.",
    "suppressionAuto.loading": "Wird geladen…",
    "suppressionAuto.unavailable": "Kameraliste nicht verfügbar.",
    "suppressionAuto.none": "Noch keine bekannte Kamera.",
    "suppressionAuto.hint": "Sobald ein Clip erfolgreich heruntergeladen ist, wird er an seiner Quelle gelöscht (lokaler USB-/microSD-Speicher oder Cloud des Abos, je nach Kamera).",
    "phase.inventory_clips": "Herunterzuladende Clips werden gesucht",
    "phase.download_clips": "Clips werden heruntergeladen",
    "phase.prepare_clips": "Clips werden vorbereitet",
    "phase.assemble_videos": "Videos werden zusammengefügt",
    "phase.update_download": "Update wird heruntergeladen ({mo} MB)",
    "phase.update_install": "Update wird installiert",
    "phase.step_download": "Download",
    "phase.step_merge": "Zusammenfügen",
    "phase.cloud_section": "Cloud des Abos",
    "phase.usb_section": "Lokaler Speicher: {hub}",
    "live.querying": "Blink-System wird abgefragt…",
    "live.count": "{n} Kamera(s) · {m} mit aktiver Bewegungserkennung",
    "system.armed": "System scharf",
    "system.disarmed": "System unscharf",
    "camera.offline": "OFFLINE",
    "camera.noeffect": "ohne Wirkung, System unscharf",
    "camera.detection.on": "Erkennung an",
    "camera.detection.off": "Erkennung aus",
    "camera.wake": "Aufwecken",
    "camera.waking": "Wird aufgeweckt…",
    "camera.wake.title": "Weckt die Kamera jetzt auf (macht ein Foto). Verbraucht etwas Batterie, bis zu 2 Minuten.",
    "camera.snapshot": "Foto",
    "camera.snapshotting": "Foto…",
    "camera.snapshot.saved": "Foto gespeichert ✓",
    "camera.snapshot.title": "Macht jetzt ein Foto und legt es unter Fotos ab. Verbraucht etwas Batterie, bis zu 2 Minuten.",
    "camera.continuous": "Dauer-Live",
    "camera.continuous.title": "Startet die Live-Ansicht jedes Mal neu, wenn Blink sie nach etwa 6 Minuten schließt, bis du auf Stopp klickst. Eine Pause von etwa zehn Sekunden markiert jeden Neustart.",
    "camera.continuous.title.battery": "Startet die Live-Ansicht jedes Mal neu, wenn Blink sie nach etwa 6 Minuten schließt, bis du auf Stopp klickst. Eine Pause von etwa zehn Sekunden markiert jeden Neustart. Bei dieser Batteriekamera leert eine endlose Live-Ansicht die Batterie schnell.",
    "camera.battery": "Batterie {v}",
    "camera.wifi": "WLAN {v} dBm",
    "camera.lfr": "Modulverbindung {v}",
    "camera.measured.at": "gemessen um {v}",
    "camera.measured.on": "gemessen am {d} um {h}",
    "camera.firmware": "Firmware {v}",
    "camera.noclips": "kein Clip abgeholt",
    "camera.clipssource": "Clips: {v}",
    "camera.none": "—",
    "watch.live": "Live ansehen",
    "watch.retry": "Erneut versuchen",
    "watch.stop": "Stopp",
    "watch.repliMse": "MSE: Dieser Browser kann diese Kamera nicht über WebRTC abspielen",
    "watch.waking": "Kamera wird aufgeweckt…",
    "watch.waking.seconds": "Kamera wird aufgeweckt… {s} s",
    "watch.waking.slow": "Kamera wird aufgeweckt… {s} s (eine Batteriekamera ist langsamer)",
    "watch.reconnecting": "Neue Verbindung…",
    "live.fullscreen.title": "Vollbild",
    "live.fullscreen.title.exit": "Vollbild verlassen",
    "live.record.start": "Aufnehmen",
    "live.record.stop": "Aufnahme beenden",
    "live.record.title": "Nimmt diese Live-Ansicht auf die Festplatte auf (Ordner Blink_Direct)",
    "ronde.button": "▶ Rundgang…",
    "ronde.button.title": "Live-Ansichten im Vollbild, eine Kamera nach der anderen",
    "ronde.titre": "Live-Rundgang",
    "ronde.explication": "Vollbild, eine Kamera nach der anderen: jede bleibt für die gewählte Zeit auf dem Bildschirm, gezählt ab ihrem ersten Bild.",
    "ronde.cameras": "Kameras im Rundgang",
    "ronde.secondes": "Sekunden pro Kamera",
    "ronde.plage": "Nur von",
    "ronde.plage.a": "bis",
    "ronde.plage.aide": "Uhrzeiten leer lassen für den ganzen Tag.",
    "ronde.batterie": "Jede Runde weckt die Kamera: bei Batteriebetrieb leert der Rundgang sie schnell. Solange er läuft, warten die Downloads vom lokalen Speicher (USB) auf eine Pause oder das Ende.",
    "ronde.demarrer": "Starten",
    "ronde.suivante": "Weiter ⏭",
    "ronde.arreter": "■ Stopp",
    "ronde.pause": "Rundgang pausiert bis {debut}.",
    "ronde.aucune": "Keine Kamera im Rundgang ist online.",
    "ronde.waiting": "Warte auf Verbindung",
    "watch.noimage": "Kein Bild empfangen. Die Kamera hat nicht geantwortet.",
    "watch.interrupted": "Die Live-Ansicht wurde unterbrochen. Du kannst sie neu starten.",
    "watch.refused": "Der Stream wurde vom Server abgelehnt.",
    "watch.refused.code": "Der Stream wurde vom Server abgelehnt ({code}).",
    "watch.refused.retry": "Stream abgelehnt. Eine vorherige Live-Ansicht wird vielleicht noch geschlossen: in ein paar Sekunden erneut versuchen.",
    "watch.codec.unsupported": "Codec von diesem Browser nicht unterstützt: {codec}",
    "command.sending": "Befehl wird gesendet…",
    "clips.none.filtered": "Kein Clip passt zu diesem Filter.",
    "clips.none.ever": "Noch kein Clip abgeholt.<br>Der Download läuft bereits im Hintergrund (USB alle 10 Min., Cloud jede Minute): die Clips erscheinen hier von selbst. Prüfe, ob ein USB-Stick am Modul steckt: ohne ihn gehen die Aufnahmen nur in die Cloud des Blink-Abos, die dieses Werkzeug nicht liest.",
    "direct.none.ever": "Noch keine Live-Aufnahme.<br>Öffne die Live-Ansicht und klicke auf Aufnehmen, während eine Kamera läuft: sie erscheint dann hier.",
    "clips.window": "{m}/{total} Clips",
    "clips.previous": "Zurück",
    "clips.next": "Weiter",
    "clips.first": "Erste",
    "clips.last": "Letzte",
    "clips.go.page": "Gehe zu Seite",
    "clips.go": "Los",
    "clips.per.page": "Clips pro Seite",
    "clips.all": "Alle",
    "clips.page": "Seite {page}/{pages} · {total} Clips",
    "filtre.showHidden": "Ausgeblendete Kameras zeigen",
    "filtre.ia.search": "Beschreibung",
    "filtre.ia.search.placeholder": "Person, Auto, Katze…",
    "filtre.ia.unusual": "Nur ungewöhnliche Ereignisse",
    "filtre.ia.actif": "Suche „{texte}“",
    "filtre.ia.inhabituels": "nur ungewöhnliche",
    "clip.ia.unusual": "Ungewöhnlich",
    "reglages.tailleCartes": "Größe der Vorschaubilder",
    "reglages.tailleCartes.petites": "Klein",
    "reglages.tailleCartes.moyennes": "Mittel",
    "reglages.tailleCartes.grandes": "Groß",
    "reglages.tailleCartes.tres_grandes": "Sehr groß",
    "reglages.uniteTemperature": "Temperatureinheit",
    "reglages.uniteTemperature.C": "Celsius (°C)",
    "reglages.uniteTemperature.F": "Fahrenheit (°F)",
    "reglages.barrePagination": "Seitenleiste oben in der Liste anzeigen",
    "reglages.barrePagination.title": "Ausgeblendet bleibt die Leiste unten in der Liste zum Blättern verfügbar. Gilt nur für diesen Browser.",
    "reglages.masquees": "Ausgeblendete Kameras",
    "reglages.masquees.hint": "Eine ausgeblendete Kamera verschwindet aus den Listen dieser Seite (Clips, Videos, Fotos, Live), nimmt aber weiter auf und wird weiter heruntergeladen. Diese Einstellung gilt nur für diesen Browser.",
    "masquees.none": "Noch keine bekannte Kamera.",
    "live.toutesMasquees": "Alle Kameras dieses Systems sind ausgeblendet.",
    "range.title": "Zeitraum",
    "range.today": "Heute (24 h)",
    "range.week": "Diese Woche (7 T.)",
    "range.month": "Dieser Monat",
    "range.2months": "Letzte 2 Monate",
    "range.all": "Gesamter Verlauf",
    "range.custom": "Eigener Zeitraum",
    "range.custom.depuis": "ab {v}",
    "range.custom.jusqua": "bis {v}",
    "range.custom.hint": "Oder ein genauer Bereich, auf die Stunde genau:",
    "filtre.button": "🔍 Filter",
    "filtre.button.title": "Filter",
    "filtre.title": "Filter",
    "filtre.camera": "Kamera",
    "filtre.groupBy": "Gruppieren nach",
    "filtre.groupBy.camera": "Kamera",
    "filtre.groupBy.day": "Tag",
    "range.from": "Von",
    "range.to": "bis",
    "range.apply": "Filtern",
    "videos.count": "{n} Video(s) · {duree} insgesamt",
    "videos.none": "Kein zusammengefügtes Video. Starte eine Aktualisierung.",
    "videos.download": "Herunterladen",
    "pictures.count": "{n} Foto(s)",
    "pictures.none": "Noch kein Foto. Mach eines in der Live-Ansicht oder über den Webhook.",
    "pictures.delete": "Löschen",
    "pictures.delete.title": "Dieses Foto von der Festplatte löschen.",
    "pictures.delete.confirm": "Dieses Foto löschen?",
    "clip.resume": "Zurückholen",
    "clip.discard": "Aussortieren",
    "clip.discard.title": "Diesen Clip aus den zusammengefügten Videos entfernen (täglich, wöchentlich, monatlich). Die heruntergeladene Kopie bleibt auf der Festplatte.",
    "clip.resume.title": "Diesen Clip wieder in künftige Zusammenstellungen aufnehmen.",
    "clip.deleteSource": "Löschen",
    "clip.deleteSource.pending": "Wird gelöscht…",
    "clip.deleteSource.title": "Diesen Clip an seiner Quelle löschen (lokaler Speicher oder Cloud des Abos). Die hier bereits heruntergeladene Kopie bleibt unberührt. Kann beim lokalen Speicher bis zu einer Minute dauern.",
    "selection.apply": "✓ Übernehmen ({n})",
    "selection.page": "Diese Seite:",
    "selection.page.discard": "Alle aussortieren",
    "selection.page.discard.title": "„Aussortieren“ bei jedem Clip dieser Seite an- (oder ab-)haken. Vor Übernehmen passiert nichts.",
    "selection.page.delete": "Alle löschen",
    "selection.page.delete.title": "„Löschen“ bei jedem Clip dieser Seite an- (oder ab-)haken. Vor Übernehmen und seiner Bestätigung wird nichts gelöscht.",
    "selection.confirm.suppression": "{n} Clip(s) werden an ihrer Quelle gelöscht (lokaler USB-/microSD-Speicher oder Cloud des Abos). Die hier bereits heruntergeladenen Kopien bleiben unberührt. Fortfahren?",
    "selection.partial": "{n} Löschung(en) fehlgeschlagen oder ohne zu löschenden Inhalt (anderswo bereits entfernt). Der Rest der Auswahl wurde übernommen.",
    "refresh.starting": "Wird gestartet…",
    "refresh.errors": "Mit Fehlern beendet",
    "refresh.disconnected": "\\nVerbindung verloren.\\n",
  },
};
let _lang = "fr";
// Une clé absente de la langue affichée se rend en anglais, puis en français :
// une phrase anglaise se lit mieux qu'une française pour un germanophone.
function t(k) { return (I18N[_lang] && I18N[_lang][k]) || I18N.en[k] || I18N.fr[k] || k; }
function tf(k, v) {
  let s = t(k);
  for (const p in (v || {})) s = s.split("{" + p + "}").join(v[p]);
  return s;
}
function langueConnue(code) { return Object.prototype.hasOwnProperty.call(I18N, code); }
function detectLang() {
  const langue = (navigator.language || "en").toLowerCase().slice(0, 2);
  return langueConnue(langue) ? langue : "en";
}
function applyI18n() {
  document.documentElement.lang = _lang;
  document.querySelectorAll("[data-i18n]").forEach((el) => {
    const v = t(el.dataset.i18n); if (v) el.textContent = v;
  });
  document.querySelectorAll("[data-i18n-placeholder]").forEach((el) => {
    const v = t(el.dataset.i18nPlaceholder); if (v) el.placeholder = v;
  });
  document.querySelectorAll("[data-i18n-title]").forEach((el) => {
    const v = t(el.dataset.i18nTitle); if (v) el.title = v;
  });
  document.querySelectorAll("[data-lang-btn]").forEach((b) =>
    b.classList.toggle("active", b.dataset.langBtn === _lang));
}
function setLang(code, persist) {
  _lang = langueConnue(code) ? code : "fr";
  applyI18n();
  // Valeur dynamique (PID du process), donc rendue ici plutôt que par
  // data-i18n, qui ne sait interpoler aucun paramètre dans sa traduction.
  $("pidServeur").textContent = tf("entete.pid", { pid: BLINK_PID });
  // Le bouton « afficher/masquer » le mot de passe suit son propre état
  // (masqué ou non), qu'applyI18n ne connaît pas : ré-appliqué ici plutôt
  // que par data-i18n, qui écraserait « Masquer » par « Afficher » si le
  // mot de passe était déjà visible au moment du changement de langue.
  const pass = $("pass");
  if (pass) {
    const masque = pass.type === "password";
    $("passToggle").textContent = t(masque ? "auth.show" : "auth.hide");
    $("passToggle").setAttribute("aria-label", t(masque ? "auth.show.aria" : "auth.hide.aria"));
  }
  // Rendu par JS plutôt que par data-i18n : reconstruire pour que la langue
  // s'applique immédiatement, sans attendre le prochain événement qui
  // déclencherait normalement ce rendu. fill() gère un tableau vide sans
  // problème (l'option « tout » reste posée), donc pas de garde ici.
  if (typeof fill === "function") {
    fill($("camera"), camerasConnues(), t("filter.allcameras"));
  }
  if (typeof render === "function" && data.clips) render();
  if (typeof renderLive === "function" && system) renderLive();
  // Un direct actif gèle la grille (voir renderLive()) : le bouton plein
  // écran déjà posé survit donc au changement de langue sans se refaire,
  // et doit être retraduit ici plutôt que de rester dans l'ancienne langue.
  if (typeof syncExpandButtons === "function") syncExpandButtons();
  for (const video of document.querySelectorAll(".live video")) actualiserBoutonAudio(video);
  // #sourdineListe porte data-i18n="sourdine.loading" en repli HTML :
  // applyI18n() vient d'écraser ses cases à cocher réelles par ce texte de
  // chargement si le panneau est ouvert pendant la bascule de langue.
  // Reconstruire immédiatement plutôt que de laisser la liste figée ainsi
  // jusqu'à la prochaine ouverture du panneau.
  if (typeof chargerSourdine === "function" && $("reglages")?.open) chargerSourdine();
  if (typeof chargerCamerasMasquees === "function" && $("reglages")?.open) chargerCamerasMasquees();
  if (typeof chargerSuppressionAuto === "function" && $("reglages")?.open) chargerSuppressionAuto();
  // Phrase « ce navigateur est à l'heure de… » composée par tf() : à refaire.
  if (typeof signalerFuseauNavigateur === "function" && $("fuseauNavigateur")) signalerFuseauNavigateur();
  if (persist) localStorage.setItem("lang", _lang);
  // Envoyé à chaque appel, pas seulement un choix explicite (persist) :
  // le menu du systray (tray.py) lit cette valeur pour s'afficher dans la
  // même langue que la page, y compris quand elle vient de detectLang()
  // et n'a jamais été choisie à la main. Best-effort, jamais bloquant : une
  // page ouverte hors-ligne ou un onglet d'arrière-plan ne doit pas faire
  // échouer l'affichage.
  fetch("/api/lang", { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ lang: _lang }) }).catch(() => {});
}

// ── Préférences d'affichage propres à ce navigateur (issue #40) ───────────
// Comme la taille de page et l'actualisation automatique : mémorisées dans
// localStorage, donc propres à chaque appareil (un téléphone et un PC peuvent
// vouloir des choses différentes), sans réglage serveur ni redémarrage. Masquer
// une caméra ne la touche pas : elle continue d'enregistrer et de télécharger.
const CLE_CAMERAS_MASQUEES = "blink2video.camerasMasquees";
const CLE_TAILLE_CARTES = "blink2video.tailleCartes";
const TAILLES_CARTES = { petites: 220, moyennes: 320, grandes: 480, tres_grandes: 720 };
const TAILLE_CARTES_DEFAUT = "moyennes";
let camerasMasquees = restaurerCamerasMasquees();
// Dévoilement temporaire (case de la fenêtre de filtre) : jamais mémorisé, la
// liste redevient masquée au prochain chargement.
let montrerMasquees = false;
let tailleCartes = restaurerTailleCartes();

function restaurerCamerasMasquees() {
  try {
    const liste = JSON.parse(localStorage.getItem(CLE_CAMERAS_MASQUEES) || "[]");
    if (Array.isArray(liste)) return new Set(liste.filter((nom) => typeof nom === "string"));
  } catch (erreur) {}
  return new Set();
}

function memoriserCamerasMasquees() {
  try {
    localStorage.setItem(CLE_CAMERAS_MASQUEES, JSON.stringify([...camerasMasquees].sort()));
  } catch (erreur) {}
}

function estMasquee(nom) {
  return camerasMasquees.has(nom) && !montrerMasquees;
}

function restaurerTailleCartes() {
  try {
    const nom = localStorage.getItem(CLE_TAILLE_CARTES);
    if (Object.prototype.hasOwnProperty.call(TAILLES_CARTES, nom)) return nom;
  } catch (erreur) {}
  return TAILLE_CARTES_DEFAUT;
}

function appliquerTailleCartes() {
  document.documentElement.style.setProperty("--carte-min", `${TAILLES_CARTES[tailleCartes]}px`);
}
appliquerTailleCartes();

// Unité de température (issue #146) : propre à ce navigateur, comme la taille
// des vignettes. Sans choix mémorisé, la règle de blink2temp, sa page web comme
// son application Android : Fahrenheit dans les territoires qui l'emploient,
// d'après le pays de la langue du navigateur, Celsius ailleurs et pour une
// langue sans pays. blink2video y ajoute le choix des réglages, qui l'emporte.
const CLE_UNITE_TEMPERATURE = "blink2video.uniteTemperature";
const TERRITOIRES_FAHRENHEIT = new Set([
  "AS", "BQ", "BS", "FM", "GU", "IO", "JM", "KY", "LR", "MH", "MM",
  "MP", "PW", "PR", "PS", "SX", "TC", "TL", "UM", "US", "VG", "VI",
]);
let uniteTemperature = restaurerUniteTemperature();

function uniteTemperatureDuPays(langue) {
  let region = "";
  try {
    region = new Intl.Locale(langue).region || "";
  } catch (erreur) {
    region = String(langue).split("-")[1] || "";
  }
  return TERRITOIRES_FAHRENHEIT.has(region.toUpperCase()) ? "F" : "C";
}

function restaurerUniteTemperature() {
  try {
    const unite = localStorage.getItem(CLE_UNITE_TEMPERATURE);
    if (unite === "C" || unite === "F") return unite;
  } catch (erreur) {}
  const langue = typeof navigator !== "undefined" ? navigator.language || (navigator.languages || [])[0] : "";
  return uniteTemperatureDuPays(langue || "fr");
}
// Fin des préférences d'unité.

// Ordre naturel des noms de caméras (« 2-Escalier » avant « 10-Cave »), dans
// la langue de la page. Un collateur par langue : en construire un par
// comparaison coûterait cher sur une liste longue.
const _collateurs = {};
function comparerNoms(a, b) {
  if (!_collateurs[_lang]) {
    _collateurs[_lang] = new Intl.Collator(_lang, { numeric: true, sensitivity: "base" });
  }
  return _collateurs[_lang].compare(a, b);
}

// Ordre des caméras dans la vue Direct (issue #40) : celles en ligne d'abord,
// puis les hors ligne, qui n'ont rien à montrer ; chaque groupe dans l'ordre
// naturel des noms. La grille et la ronde le partagent.
function comparerCamerasDirect(a, b) {
  return (a.offline ? 1 : 0) - (b.offline ? 1 : 0) || comparerNoms(a.name, b.name);
}

function majCaseMasquees() {
  $("hiddenLabel").hidden = camerasMasquees.size === 0;
  if (!camerasMasquees.size) {
    montrerMasquees = false;
    $("showHidden").checked = false;
  }
}

function chargerCamerasMasquees() {
  const conteneur = $("camerasMasqueesListe");
  const noms = camerasPourMasquage();
  if (!noms.length) {
    conteneur.textContent = t("masquees.none");
    return;
  }
  conteneur.replaceChildren();
  for (const nom of noms) {
    const label = document.createElement("label");
    const case_ = document.createElement("input");
    case_.type = "checkbox";
    case_.checked = camerasMasquees.has(nom);
    case_.onchange = () => {
      if (case_.checked) camerasMasquees.add(nom);
      else camerasMasquees.delete(nom);
      memoriserCamerasMasquees();
      majCaseMasquees();
      fill($("camera"), camerasConnues(), t("filter.allcameras"));
      render();
    };
    label.appendChild(case_);
    label.append(` ${nom}`);
    conteneur.appendChild(label);
  }
}

// data.cameras (issu de /api/clips) ne connaît qu'une caméra qui a au moins
// un clip de détection téléchargé. Une caméra seulement vue en direct
// (bouton Enregistrement Direct, jamais de clip) en était donc absente : ses
// vidéos s'affichaient bien groupées sous son nom, mais impossible de la
// choisir dans le filtre pour s'y limiter (constaté en réel, 2026-09-04).
// L'union avec les caméras réellement présentes dans chaque catégorie de
// videos (daily/weekly/monthly/direct) couvre aussi bien ce cas que les
// mêmes catégories pour la même raison, sans rien de spécifique à direct.
function toutesLesCameras() {
  const ensemble = new Set(data.cameras || []);
  for (const liste of Object.values(videos)) {
    for (const v of liste) ensemble.add(v.camera);
  }
  // Une caméra sans aucun clip ni vidéo assemblée (webhook seul, jamais
  // armée) doit quand même apparaître ici : sinon rien ne permet de filtrer
  // sur elle dans Photos.
  for (const s of snapshots) ensemble.add(s.camera);
  return [...ensemble];
}

// Le filtre ne propose pas les caméras masquées (sauf dévoilement temporaire),
// triées dans l'ordre naturel : « 2-Escalier » avant « 10-Cave ».
function camerasConnues() {
  return toutesLesCameras().filter((nom) => !estMasquee(nom)).sort(comparerNoms);
}

// Liste de la fenêtre des réglages : toutes les caméras, masquées ou non, y
// compris celles vues seulement en direct et celles masquées puis disparues.
function camerasPourMasquage() {
  const ensemble = new Set([...toutesLesCameras(), ...camerasMasquees]);
  for (const s of (system && system.systems) || []) {
    for (const c of s.cameras) ensemble.add(c.name);
  }
  return [...ensemble].sort(comparerNoms);
}

// c.battery (cameraCard, plus bas) n'est renseigné que si Blink en publie
// un pour cette caméra : une Blink Mini, câblée en permanence, n'en a pas
// - vu en vrai (2026-09-04) : le texte de réveil prolongé ("une caméra sur
// batterie est plus lente") s'affichait quand même dessus, une affirmation
// fausse pour ce modèle. Inconnue (systeme pas encore charge) => true : on
// garde alors l'ancien texte plutot que d'affirmer a tort le contraire.
function cameraSurBatterie(name) {
  for (const s of (system && system.systems) || []) {
    const c = s.cameras.find((cam) => cam.key === name);
    if (c) return Boolean(c.battery);
  }
  return true;
}

function fill(select, values, all) {
  const kept = select.value;
  select.replaceChildren();
  const optionToutes = document.createElement("option");
  optionToutes.value = "";
  optionToutes.textContent = all;
  select.append(optionToutes);
  for (const value of values) {
    const option = document.createElement("option");
    option.value = value;
    option.textContent = value;
    select.append(option);
  }
  if (values.includes(kept)) select.value = kept;
}

// "clips" et "direct" partagent data.clips (voir collect(), serve.py) : le
// champ "kind" de chaque entrée décide laquelle des deux vues la montre.
function visible() {
  const kindAttendu = $("view").value === "direct" ? "direct" : "clip";
  const recherche = sansAccents($("iaRecherche").value.trim());
  const inhabituels = $("iaInhabituels").checked;
  return data.clips.filter((c) =>
    c.kind === kindAttendu &&
    (!$("camera").value || c.camera === $("camera").value) &&
    !estMasquee(c.camera) &&
    ($("showOut").checked || !c.excluded) &&
    (!inhabituels || c.ai?.unusual === true) &&
    (!recherche || texteIA(c).includes(recherche)));
}

// Description IA de Blink (issue #181) : la recherche ignore casse et
// accents : « fahrrader » trouve « Fahrräder », « vehicule » trouve « Véhicule ».
function sansAccents(texte) {
  return texte.normalize("NFD").replace(/\p{M}/gu, "").toLowerCase();
}

function texteIA(c) {
  if (!c.ai) return "";
  return sansAccents([c.ai.short, c.ai.full, ...(c.ai.detections || []), c.ai.unusual_description]
    .filter(Boolean).join(" "));
}

// La section du filtre n'a d'objet que si Blink a décrit au moins un clip :
// sans forfait IA, elle n'apparaît jamais.
function aDesDescriptionsIA() {
  return data.clips.some((c) => c.ai && (c.ai.short || c.ai.unusual === true));
}

function duration(seconds) {
  const s = Math.round(seconds);
  const parts = [Math.floor(s / 3600), Math.floor(s / 60) % 60, s % 60];
  return (parts[0] ? parts : parts.slice(1))
    .map((v, i) => (i ? String(v).padStart(2, "0") : v)).join(":");
}

function render() {
  heuresDePassage();
  const kind = $("view").value;
  // Clips et Clips Directs partagent data.clips et donc renderClips()
  // (2026-09-04, même présentation demandée pour les deux) ; Journalières/
  // Hebdomadaires/Mensuelles restent sur renderVideos(kind), Direct (le
  // live) sur renderLive().
  const carteClips = kind === "clips" || kind === "direct";
  $("outLabel").hidden = !carteClips;
  $("iaSection").hidden = !carteClips || !aDesDescriptionsIA();
  // Même périmètre que la caméra : Clips, Clips Directs, Journalières,
  // Hebdomadaires, Mensuelles s'y filtrent toutes, seul Direct (le live)
  // n'en a pas l'usage. La période, elle, vaut pour Clips et Clips Directs
  // (/api/clips, les deux depuis data.clips) : daily/weekly/monthly ne la
  // lisent toujours pas.
  $("filtreButton").hidden = kind === "live";
  // La ronde n'a de sens que dans le direct, et ne lui survit pas.
  $("rondeButton").hidden = kind !== "live";
  if (kind !== "live") arreterRonde();
  $("periodeSection").hidden = !carteClips;
  // Grouper par jour n'a de sens que pour les journalieres : hebdomadaires
  // et mensuelles n'ont qu'un seul fichier par semaine/mois et par camera,
  // regrouper par jour n'y changerait rien (issue #14 : "week and month
  // makes no sense" pour ce mode, dixit le rapporteur). Pas davantage avec
  // une caméra choisie (issue #37, voir regroupable()).
  majGroupBy();
  $("filtreResume").textContent = carteClips ? resumeFiltre() : "";
  // Le décompte n'a de sens que pour clips/direct ; renderClips() le repose
  // à chaque rendu, mais quitter cette vue doit l'effacer, pas le laisser
  // périmé derrière une autre vue.
  if (!carteClips) $("filtreCompte").textContent = "";
  if (!carteClips) nettoyerLecteursClips();
  if (kind === "live") return renderLive();
  if (kind === "pictures") return renderPictures();
  return carteClips ? renderClips() : renderVideos(kind);
}

// --- direct et armement ----------------------------------------------------
let system = null;
let rafraichirVignettes = true;

async function loadSystem(force) {
  if (system && !force) return renderLive();
  // La vue peut avoir changé entre le déclenchement de cet appel et sa
  // résolution (bascule rapide vers Clips, ou déclenchement précoce au
  // chargement avant que la vue par défaut ne soit posée) : ne toucher au
  // DOM que si Direct est encore affiché, sinon la réponse tardive
  // écraserait une liste de clips déjà à l'écran sans que le menu déroulant
  // ne le laisse deviner.
  if ($("view").value === "live" && !nomsDirectsActifs().length && !ronde.boite) {
    $("list").innerHTML = `<p class="empty">${t("live.querying")}</p>`;
    $("count").textContent = "";
  }
  try {
    system = await lireJSON(await fetch("/api/system"));
  } catch (error) {
    system = { error: String(error) };
  }
  if ($("view").value === "live") renderLive();
  // Ronde en cours à la fermeture de la page : elle reprend une fois les
  // caméras connues, pas avant (sans elles, elle attendrait 30 s sur
  // « aucune caméra »).
  if (rondeAReprendre && $("view").value === "live" && !system.error) {
    rondeAReprendre = false;
    demarrerRonde();
  }
}

// Un calcul lancé par les boucles de fond, hors de cette page : le
// téléchargement et l'assemblage publient leur avancement dans un fichier, seul
// moyen pour la page d'apprendre que la machine travaille. Tant qu'il tourne,
// le bouton reste inactif : un second calcul attendrait le même verrou, sans
// rien avancer.
let travailEnCours = false;
let travailVisible = false;
let actualisationLocale = false;
// Boucle d'attente d'un redémarrage après clic sur « Mettre à jour » (voir
// son onclick plus bas). montrerTravail() l'arrête depuis l'extérieur quand
// la mise à jour conclut sans redémarrer (phase.update_noop) : sans ça, elle
// attendrait un retour du serveur qui ne viendra jamais.
let miseAJourAttente = null;
let generationMaj = 0;

// Le serveur ne connaît jamais la langue affichée (choix propre à chaque
// onglet, en localStorage) : un libellé de phase arrive donc toujours en
// français, accompagné d'une clé stable quand une traduction existe. Clé
// absente ou inconnue de ce dictionnaire : le texte reçu reste affiché tel
// quel plutôt qu'une chaîne vide, qui masquerait un travail réellement en
// cours (ex. bug vécu en vrai : « Téléchargement des clips » figé en
// français quelle que soit la langue choisie).
function libellePhase(cle, texteBrut, valeurs) {
  if (!cle || !((I18N[_lang] && I18N[_lang][cle]) || I18N.fr[cle])) return texteBrut;
  return valeurs ? tf(cle, valeurs) : t(cle);
}

function montrerTravail(travail) {
  if (actualisationLocale) return;    // notre propre barre parle déjà
  const visible = !!(travail && travail.quoi);
  if (!visible) {
    if (travailVisible) {
      $("work").classList.remove("on");
      rechargerEnArrierePlan();
    }
    travailEnCours = false;
    travailVisible = false;
    $("refresh").disabled = false;
    return;
  }
  if (travail.cle === "phase.update_noop") {
    // La mise à jour a conclu sans arrêter ni relancer le serveur (déjà à
    // jour, archive absente, git pull refusé...). L'onclick du bouton
    // n'attend qu'une chose, sa disparition-puis-retour : sans ce
    // déblocage explicite, il resterait bloqué sur « Mise à jour… »
    // indéfiniment alors que rien n'est en cours.
    if (miseAJourAttente !== null) {
      clearInterval(miseAJourAttente);
      miseAJourAttente = null;
    }
    const bouton = $("update");
    delete bouton.dataset.encours;
    bouton.disabled = false;
    montrerMaj({ version: bouton.dataset.version });
    gelerPendantMaj(false);
  }
  const termine = !!travail.termine;
  const actif = travail.actif === undefined ? !termine : !!travail.actif;
  const etaitActif = travailEnCours;
  travailEnCours = actif;
  travailVisible = true;
  $("refresh").disabled = actif;
  $("work").classList.add("on");
  const total = travail.total || 0;
  const fait = travail.fait || 0;
  // Le téléchargement de la mise à jour avance en mégaoctets décimaux, pas en
  // éléments comptés : des entiers, et pas de « +1 » de rang (« 77.5/
  // 82.67831420898438 », vu en vrai le 2026-10-17).
  const enMo = travail.cle === "phase.update_download";
  const quoi = enMo
    ? libellePhase(travail.cle, travail.quoi, { mo: Math.round(total) })
    : libellePhase(travail.cle, travail.quoi);
  // total === 1 : un pas unique, pas une mesure de progression (ex. « déjà à
  // jour », voir phase.update_noop) - une fraction « 1/1 (100 %) » n'y
  // ajouterait rien.
  if (total > 1) {
    $("bar").max = total;
    $("bar").value = fait;
    const plafond = enMo ? Math.round(total) : total;
    const courant = fait >= total ? plafond : (enMo ? Math.floor(fait) : fait + 1);
    $("phase").textContent =
      `${quoi} ${courant}/${plafond} (${Math.round((fait / total) * 100)} %)`;
  } else {
    $("bar").removeAttribute("value");
    $("phase").textContent = quoi;
  }
  // Le N/N retenu dix secondes est visible, mais n'est plus un verrou : un
  // nouveau clic reste possible. Si la page avait vu le travail actif, sa fin
  // déclenche exactement le même rafraîchissement qu'une disparition directe.
  if (termine && etaitActif && !actif) rechargerEnArrierePlan();
}

// Une version publiée plus récente que celle qui tourne : le bouton apparaît,
// et il fait tout, du téléchargement à la relance. Pendant l'opération le
// serveur s'arrête et revient : la page attend son retour, puis se recharge.
function montrerMaj(neuve) {
  const bouton = $("update");
  bouton.hidden = !(neuve && neuve.version);
  if (bouton.hidden || bouton.dataset.encours) return;
  bouton.dataset.version = neuve.version;
  bouton.textContent = tf("update.installing", { version: neuve.version });
  bouton.title = tf("update.title", { version: neuve.version });
}

// Contrôles capables d'envoyer une requête ou d'ouvrir un nouvel état
// (réglages, filtre, sélection, passage en direct) pendant qu'une mise à
// jour est en vol : gelés le temps de l'opération, faute de quoi un clic
// ailleurs peut atterrir sur un serveur en train de s'arrêter puis de
// revenir sous une autre version. « refresh » a déjà sa propre règle (lié à
// n'importe quel travail actif dans montrerTravail) et n'a pas besoin d'y être.
const CONTROLES_GELES_PENDANT_MAJ = ["reglagesButton", "filtreButton", "applyButton", "view"];

function gelerPendantMaj(gele) {
  for (const id of CONTROLES_GELES_PENDANT_MAJ) {
    const element = $(id);
    if (element) element.disabled = gele;
  }
}

// État du serveur vu depuis la page, pour attendre une relance (mise à jour,
// Appliquer, Redémarrer) :
//   "absent"  connexion refusée, ou 502/503/504 : un mandataire (nginx...)
//             devant le serveur répond à sa place tant qu'il est arrêté, sans
//             que fetch() lève quoi que ce soit ;
//   "autre"   403 : un autre processus répond, avec son propre jeton. C'est
//             le serveur relancé, plus vite que le sondage n'a pu le voir
//             absent ;
//   "present" toute autre réponse.
async function etatServeur() {
  try {
    const reponse = await fetch("/api/status", { cache: "no-store" });
    if (reponse.status === 403) return "autre";
    if (reponse.status >= 502 && reponse.status <= 504) return "absent";
    return "present";
  } catch (erreur) {
    return "absent";
  }
}

// Un pas de sondage : la relance est finie, et la page se recharge, quand le
// serveur revient après avoir été vu absent, ou dès qu'un autre processus
// répond (issue #35 : la page restait sur l'ancien serveur, et il fallait la
// recharger à la main). suivi.parti dit si l'absence a été vue.
async function sonderRelance(suivi) {
  const etat = await etatServeur();
  if (etat === "absent") suivi.parti = true;
  else if (etat === "autre" || suivi.parti) location.reload();
}

$("update").onclick = async () => {
  const generation = ++generationMaj;
  const bouton = $("update");
  bouton.dataset.encours = "1";
  bouton.disabled = true;
  bouton.textContent = t("update.updating");
  // Le bouton reste utilisable tant que le serveur n'a pas confirmé le
  // lancement : une requête rejetée (serveur injoignable) ou une réponse
  // illisible le laissait grisé jusqu'au rechargement de la page (audit du
  // 2026-10-02, B13).
  let resultat;
  try {
    const reponse = await fetch("/api/update", { method: "POST",
      headers: { "Content-Type": "application/json" }, body: "{}" });
    resultat = await lireJSON(reponse);
  } catch (erreur) {
    resultat = { error: tf("update.failed", { erreur: String(erreur) }) };
  }
  if (resultat.error) {
    alert(resultat.error);
    bouton.disabled = false;
    delete bouton.dataset.encours;
    montrerMaj({ version: bouton.dataset.version });
    return;
  }
  gelerPendantMaj(true);
  $("phase").textContent = tf("update.progress", { version: resultat.version });
  $("bar").removeAttribute("value");
  $("work").classList.add("on");
  $("refresh").disabled = true;
  // Le serveur va disparaître puis revenir sous sa nouvelle version. On teste
  // sa présence, et c'est son retour qui sert de fin de course. Une conclusion
  // qui ne redémarre rien (déjà à jour, échec...) ne déclenche jamais ça :
  // c'est phase.update_noop, vu par montrerTravail(), qui arrête alors cette
  // boucle et débloque le bouton depuis l'extérieur.
  const suivi = { parti: false };
  miseAJourAttente = setInterval(() => sonderRelance(suivi), 2000);
  // Dernier filet si même phase.update_noop n'est jamais arrivé (ex. sous-
  // processus mort avant de pouvoir écrire quoi que ce soit) : mieux vaut un
  // bouton qui se débloque sans explication qu'un bouton mort pour de bon.
  setTimeout(() => {
    if (generation !== generationMaj || miseAJourAttente === null) return;
    clearInterval(miseAJourAttente);
    miseAJourAttente = null;
    bouton.disabled = false;
    delete bouton.dataset.encours;
    gelerPendantMaj(false);
  }, 900000);
};

let dernierRechargementAuto = 0;

// Rechargement déclenché par l'arrière-plan (nouveau clip détecté, ou fin
// d'un calcul) plutôt que par un clic explicite : jamais plus d'une fois
// toutes les 60 secondes, le rythme normal de veille de veiller(). Pendant
// un gros lot en cours de traitement, chaque nouveau clip détecté ou chaque
// bascule de travailEnCours pouvait sinon redéclencher un rechargement
// complet de la grille (toutes les vignettes vidéo détruites et
// reconstruites), perçu comme un clignotement (constaté en réel, 2026-08-27).
function rechargerEnArrierePlan() {
  const maintenant = Date.now();
  if (maintenant - dernierRechargementAuto < 60000) return;
  // load() remet à zéro toute sélection Écarter/Supprimer non encore
  // appliquée (voir son commentaire) : correct pour un rechargement voulu
  // par l'utilisateur, mais ici l'appelant est un événement de fond (fin de
  // travail suivi, nouveaux clips détectés) sans rapport avec ce qu'il est
  // en train de faire. Reporter au lieu d'écraser en silence ; le prochain
  // passage de heuresDePassage()/montrerTravail() retentera.
  const { exclure, inclure, supprimer } = calculerSelection();
  if (exclure.length + inclure.length + supprimer.length > 0) return;
  // Même raison que le gel de renderLive() pour un direct actif (voir son
  // commentaire) : reconstruire #list détruit toute <video> de clip en train
  // d'être lue, perçu comme un rafraîchissement intempestif en plein
  // visionnage (signalé par Nico, 2026-09-12). On reporte, comme pour une
  // sélection en attente ci-dessus.
  if ([...$("list").querySelectorAll("video")].some((v) => !v.paused)) return;
  dernierRechargementAuto = maintenant;
  load();
}

async function heuresDePassage() {
  let etat = {};
  try {
    etat = await lireJSON(await fetch("/api/passages"));
  } catch (erreur) { return; }
  montrerMaj(etat.maj);
  const vus = etat.passages || {};
  // Des clips sont arrivés depuis que la page a été chargée : on le dit, et
  // c'est à vous de cliquer sur Actualiser. La liste ne se réorganise pas sous
  // les yeux de qui est en train de la lire.
  //
  // Face à total_known.clip (le vrai total du registre, jamais borné par le
  // filtre actif), jamais data.clips.length : celui-ci ne compte que ce que
  // le filtre courant affiche (une caméra, une période étroite…), pas tout
  // ce qui est connu. Comparer le total réel à un sous-ensemble filtré
  // annonçait des centaines de « nouveaux » clips qui n'avaient rien de
  // nouveau (constaté en réel, 2026-08-27). total_known est un objet par
  // genre depuis le 2026-09-04 : le soustraire entier donnait NaN, et les
  // nouveaux clips n'étaient plus jamais annoncés (audit du 26/09, B03).
  // Avant le premier chargement de la galerie, rien à comparer.
  const connus = data && data.total_known ? data.total_known.clip : undefined;
  const arrives = typeof connus === "number"
    ? Math.max(0, (etat.clips || 0) - connus) : 0;
  // Une seule heure, la plus récente des trois. Le détail du verbe le plus en
  // retard alourdissait la ligne pour un cas rare.
  const dates = ["watch", "download", "merge"].filter((cle) => vus[cle]);
  if (!dates.length) return;

  const instant = (cle) => new Date(vus[cle]).getTime();
  const plusRecent = dates.reduce((a, b) => (instant(a) > instant(b) ? a : b));
  // Choix mémorisé d'un affichage à l'autre : une préférence qu'il faudrait
  // recocher à chaque ouverture n'en serait pas une. Pendant un calcul, on ne
  // recharge pas : la liste changerait sous les yeux à chaque vidéo assemblée.
  if (arrives && $("auto").checked && !travailEnCours) {
    rechargerEnArrierePlan();
    return;
  }
  const nouveaux = arrives
    ? tf(arrives > 1 ? "passages.new.many" : "passages.new.one", { n: arrives })
    : "";
  $("passages").textContent =
    tf("passages.updated", { heure: vus[plusRecent].slice(11, 16) }) + nouveaux;
}

async function etatDuTravail() {
  if ($("update").dataset.encours && miseAJourAttente === null) return;
  const generation = generationMaj;
  try {
    const etat = await lireJSON(await fetch("/api/travail", { cache: "no-store" }));
    if (generation === generationMaj) montrerTravail(etat.travail);
    // Issue #134 : sans ce bandeau, un disque démonté ressemble à une galerie
    // vide, et rien ne dit que les clips attendent ailleurs.
    const bandeau = $("dossierAbsent");
    bandeau.hidden = !etat.dossier_absent;
    bandeau.textContent = etat.dossier_absent
      ? tf("dossier.absent", { dossier: etat.dossier_absent }) : "";
  } catch (erreur) { /* le prochain passage réessaiera */ }
}

function nomsDirectsActifs() {
  return [...new Set([
    ...Object.keys(LIVE_PENDING), ...Object.keys(MSE_ABORT),
    ...Object.keys(WEBRTC_ABORT), ...Object.keys(WEBRTC_PC),
    ...Object.keys(WEBRTC_SESSION),
  ])];
}

function renderLive() {
  // Reconstruire la grille remplace tout son HTML, direct en cours compris :
  // la balise <video> et son AbortController survivraient, orphelins, sous
  // un DOM tout neuf qui ne les référence plus (vu en vrai : un clip qui
  // arrive en tâche de fond suffit à déclencher ce rafraîchissement pendant
  // qu'un direct tourne, qui semble alors s'arrêter sans jamais reprendre).
  // Un direct actif gèle donc la grille jusqu'à ce qu'il s'arrête. De même
  // une case prêtée à la ronde : redessinée en son absence, la grille en
  // aurait deux du même identifiant, même après l'échec de son direct.
  if (nomsDirectsActifs().length || ronde.boite) return;
  if (!system) return loadSystem(false);
  if (system.error) {
    $("list").innerHTML = `<p class="empty">${h(system.error)}</p>`;
    return;
  }
  // Caméras masquées exclues, les hors ligne en fin de liste.
  const camerasVisibles = (s) => s.cameras
    .filter((c) => !estMasquee(c.name))
    .sort(comparerCamerasDirect);
  const cameras = system.systems.reduce((n, s) => n + camerasVisibles(s).length, 0);
  const armed = system.systems.reduce(
    (n, s) => n + camerasVisibles(s).filter((c) => c.armed).length, 0);
  $("count").textContent = tf("live.count", { n: cameras, m: armed });

  $("list").innerHTML = system.systems.map((s) => `
    <h2>
      ${h(s.name)}
      <span class="sub tiny">${h([s.module,
        s.module_firmware ? tf("camera.firmware", { v: s.module_firmware }) : null,
        s.module_serial].filter(Boolean).join(" · "))}</span>
      <button class="act ${s.armed ? "in" : "out"}"
              data-action="arm" data-scope="system" data-name="${h(s.key)}"
              data-armed="${!s.armed}">
        ${h(s.armed ? t("system.armed") : t("system.disarmed"))}
      </button>
    </h2>
    ${camerasVisibles(s).length
      ? `<div class="grid wide">${camerasVisibles(s).map((c) => cameraCard(c, s.armed)).join("")}</div>`
      : `<p class="sub tiny">${h(t("live.toutesMasquees"))}</p>`}
  `).join("");
  if (rafraichirVignettes) actualiserVignettes();
  rafraichirVignettes = false;
}

function actualiserVignettes() {
  for (const cadre of $("list").querySelectorAll(".live")) {
    const still = cadre.querySelector(".still");
    const name = cadre.querySelector('[data-action="watch-live"]')?.dataset.name;
    if (!still || !name) continue;
    // Garder la dernière image visible pendant la requête à Blink.
    fetch(urlVignette(name, true)).then((response) => {
      if (response.ok && still.isConnected) still.src = urlVignette(name);
    }).catch(() => {});
  }
}

// Un relevé de caméra arrive daté (ISO, à la minute, à l'heure du serveur),
// avec « est-ce aujourd'hui ? » : la page compose le texte dans sa langue et
// au format de date du navigateur, comme dateLocale() et dateSnapshot(). Le
// serveur envoyait « 28/09 à 14:30 », français en dur (issue #37), et la page
// devinait la phrase à prendre en cherchant ce « à » dedans.
function dateReleve(c, locale) {
  const m = (c.measured_at || "").match(/^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/);
  if (!m) return null;
  const heure = `${m[4]}:${m[5]}`;
  if (c.measured_today) return tf("camera.measured.at", { v: heure });
  const jour = new Date(Date.UTC(+m[1], +m[2] - 1, +m[3])).toLocaleDateString(
    locale, { day: "2-digit", month: "2-digit", timeZone: "UTC" });
  return tf("camera.measured.on", { d: jour, h: heure });
}

// Température : séparateur décimal du navigateur, pas une virgule en dur.
function degres(valeur, locale) {
  return valeur.toLocaleString(locale, { minimumFractionDigits: 1, maximumFractionDigits: 1 });
}

// La température d'une caméra dans l'unité de ce navigateur. En Fahrenheit, la
// mesure de Blink telle quelle (temperature_f) : reconvertir le Celsius
// arrondi la ferait dériver. Un relevé d'avant ce champ se reconvertit.
function texteTemperature(c, locale) {
  if (uniteTemperature === "F") {
    const f = typeof c.temperature_f === "number" ? c.temperature_f : c.temperature * 9 / 5 + 32;
    return `${degres(f, locale)} °F`;
  }
  return `${degres(c.temperature, locale)} °C`;
}

function cameraCard(c, systemArmed) {
  // Une mesure vieille de plus d'une heure est datée, et une caméra hors
  // ligne est signalée comme telle : sa dernière température connue peut
  // remonter à plusieurs semaines.
  const vieille = c.age_seconds !== null && c.age_seconds > 3600;
  const num = (v) => v !== null && v !== undefined;
  const releve = [
    c.battery ? tf("camera.battery", { v: c.battery }) + (num(c.battery_signal) ? ` (${c.battery_signal})` : "") : null,
    num(c.temperature) ? texteTemperature(c) : null,
    num(c.wifi) ? tf("camera.wifi", { v: c.wifi }) : null,
    num(c.lfr) ? tf("camera.lfr", { v: c.lfr }) : null,
  ].filter(Boolean).join(" · ");
  const date = dateReleve(c);
  const details = [
    c.offline ? t("camera.offline") : null,
    releve || null,
    date,
    c.armed && !systemArmed ? t("camera.noeffect") : null,
  ].filter(Boolean).join(" · ");
  return `<div class="card ${c.offline ? "out" : ""}">
    <div class="live" id="live-${cssId(c.key)}">${repos(c.key, t("watch.live"))}</div>
    <div class="meta">
      <div>
        <div class="time">${h(c.name)}</div>
        <div class="sub">${h(details || t("camera.none"))}</div>
        <div class="sub tiny">${h([c.model,
          c.firmware ? tf("camera.firmware", { v: c.firmware }) : null, c.serial,
          c.clips_source ? tf("camera.clipssource", { v: c.clips_source }) : t("camera.noclips"),
        ].filter(Boolean).join(" · "))}</div>
      </div>
      <button class="act ${c.armed ? "in" : "out"}"
              data-action="arm" data-scope="camera" data-name="${h(c.key)}"
              data-armed="${!c.armed}">
        ${h(c.armed ? t("camera.detection.on") : t("camera.detection.off"))}
      </button>
      <button class="act grouped" title="${h(t("camera.wake.title"))}"
              data-action="wake" data-name="${h(c.key)}">${h(t("camera.wake"))}</button>
      <button class="act grouped" title="${h(t("camera.snapshot.title"))}"
              data-action="snapshot" data-name="${h(c.key)}">${h(t("camera.snapshot"))}</button>
      <label class="act grouped continu"
             title="${h(t(c.battery ? "camera.continuous.title.battery" : "camera.continuous.title"))}">
        <input type="checkbox" data-action="continu" data-name="${h(c.key)}"${directContinu(c.key) ? " checked" : ""}>
        ${h(t("camera.continuous"))}
      </label>
    </div>
  </div>`;
}

const cssId = (name) => name.replace(/[^\w-]/g, "_");

// Seul maillon de toute la chaîne que le serveur ne peut pas observer
// lui-même : négociation SDP réussie ou connectionState "connected" ne
// prouvent pas qu'une image est réellement arrivée à l'écran (décodage,
// rendu <video>, tout ça se passe ici). Best-effort à dessein : un signal
// perdu ne doit jamais gêner le direct affiché, seul direct.log en pâtit.
function signalerDirect(name, evenement, detail, sessionId = WEBRTC_SESSION[name]) {
  fetch(`/api/direct-signal/${encodeURIComponent(name)}`, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ evenement, detail: detail || "", session_id: sessionId }),
  }).catch(() => {});
}

// Un direct qui échoue doit rendre son bouton d'origine : laisser « Arrêter »
// laisserait croire qu'un flux tourne, et il n'y aurait plus aucun moyen de
// relancer. Retirer la balise <img> ferme au passage la connexion restée
// ouverte côté serveur.
function failWatch(name, message, sessionId) {
  signalerDirect(name, "abandon", message, sessionId);
  const box = $("live-" + cssId(name));
  if (box) box.innerHTML = repos(name, t("watch.retry")) + `<p class="hint overlay">${h(message)}</p>`;
}

// Ni <img> (MJPEG) ni la balise <video> du direct MSE ne portent l'attribut
// controls (un scrubber n'aurait aucun sens sur un flux sans fin) : le
// plein écran ne peut donc pas venir gratuitement du navigateur comme pour
// les clips enregistrés. Bouton dédié plutôt qu'un clic sur toute la case :
// essayé d'abord, jugé peu explicite à l'usage.
function toggleFullscreen(name) {
  if (document.fullscreenElement || document.webkitFullscreenElement) {
    (document.exitFullscreen || document.webkitExitFullscreen).call(document);
    return;
  }
  const box = $("live-" + cssId(name));
  (box.requestFullscreen || box.webkitRequestFullscreen).call(box);
}

// Commun aux deux protocoles depuis l'ajout de l'arrêt explicite MSE
// (2026-09-06) : /api/arreter-direct cherche déjà la session correspondante
// dans DIRECT_WEBRTC_SESSION ou DIRECT_MSE_SESSION indifféremment, le corps
// de la requête n'a jamais rien eu de spécifique à WebRTC.
function arreterSessionDirect(sessionId, beacon = false) {
  if (!sessionId) return;
  const body = JSON.stringify({ session_id: sessionId });
  if (beacon) {
    try {
      if (navigator.sendBeacon(
        `/api/arreter-direct?token=${encodeURIComponent(BLINK_TOKEN)}`,
        new Blob([body], { type: "application/json" }),
      )) return;
    } catch (erreur) { /* fetch keepalive sert de filet si Beacon est indisponible */ }
  }
  fetch("/api/arreter-direct", { method: "POST", keepalive: true,
    headers: { "Content-Type": "application/json" }, body }).catch(() => {});
}

function stopWatch(name, beacon = false) {
  // La case peut avoir disparu sous nos pieds (actualisation de la vue
  // pendant le direct) : la remise au repos est cosmétique, mais couper les
  // flux ci-dessous ne doit jamais en dépendre.
  const box = $("live-" + cssId(name));
  if (box) box.innerHTML = repos(name, t("watch.live"));
  const autoStopTimer = LIVE_AUTO_STOP_TIMER[name];
  if (autoStopTimer) { clearTimeout(autoStopTimer); delete LIVE_AUTO_STOP_TIMER[name]; }
  const pending = LIVE_PENDING[name];
  if (pending) { pending.abort(); delete LIVE_PENDING[name]; }
  const controller = MSE_ABORT[name];
  if (controller) { controller.abort(); delete MSE_ABORT[name]; }
  // Capturer l'identifiant avant d'annuler : le finally de la tentative peut
  // retirer son état, et une nouvelle tentative peut déjà avoir commencé.
  // Sans ce signal explicite, une caméra restée silencieuse après l'abort()
  // ci-dessus ne libérait le module qu'au bout de LIVE_MAX_SECONDS (300 s) :
  // send_live_mse() ne détecte une connexion fermée qu'en essayant d'écrire
  // le bloc suivant, qui pouvait ne jamais arriver (bug réel).
  const mseSessionId = MSE_SESSION[name];
  if (mseSessionId) {
    delete MSE_SESSION[name];
    arreterSessionDirect(mseSessionId, beacon);
  }
  // webrtcController coupe une reprise en cours (entre deux tentatives,
  // sans pc active pour l'instant) ; pc ferme la tentative en cours si une
  // negociation est deja engagee. Les deux peuvent coexister brievement,
  // aucun des deux n'est garanti present a un instant donne.
  const webrtcController = WEBRTC_ABORT[name];
  const sessionId = WEBRTC_SESSION[name];
  if (sessionId) {
    delete WEBRTC_SESSION[name];
    arreterSessionDirect(sessionId, beacon);
  }
  if (webrtcController) { webrtcController.abort(); delete WEBRTC_ABORT[name]; }
  const pc = WEBRTC_PC[name];
  if (pc) {
    pc.close();
    delete WEBRTC_PC[name];
  }
}

// --- MSE/fMP4 : remux sans réencodage, <video> décodé par le navigateur ---
// Contrairement à <img>, un fetch() ne s'arrête pas tout seul quand on jette
// la balise : il faut son propre AbortController, gardé ici par caméra pour
// que stopWatch() puisse le couper.
const MSE_ABORT = {};

// « Direct continu », caméra par caméra (case de cameraCard) : chaque session
// que Blink ferme de lui-même (au bout d'environ six minutes de vidéo, mesuré
// le 2026-09-28) est aussitôt suivie d'une nouvelle, sans le budget de dix
// minutes des reprises ordinaires, jusqu'à ce qu'on clique sur Arrêter.
// Décochée par défaut : sur une caméra à batterie, un direct sans fin la vide
// vite. Retenue d'une visite à l'autre, comme le filtre ; sans stockage
// (navigation privée), le choix vaut pour la page ouverte.
const CLE_DIRECT_CONTINU = "blink2video.directContinu";
const DIRECT_CONTINU_REVERIFICATION_MS = 60 * 1000;
const _directsContinus = new Set((() => {
  try {
    const liste = JSON.parse(localStorage.getItem(CLE_DIRECT_CONTINU) || "[]");
    return Array.isArray(liste) ? liste.filter((nom) => typeof nom === "string") : [];
  } catch (erreur) {
    return [];
  }
})());

function directContinu(name) {
  return _directsContinus.has(name);
}

function choisirDirectContinu(name, actif) {
  if (actif) _directsContinus.add(name);
  else _directsContinus.delete(name);
  try {
    localStorage.setItem(CLE_DIRECT_CONTINU, JSON.stringify([..._directsContinus]));
  } catch (erreur) { /* stockage indisponible : le choix vaut pour cette page */ }
}

// Minuterie du budget total d'un direct (MSE_BUDGET_TOTAL_MS,
// WEBRTC_BUDGET_TOTAL_MS) : à échéance, `surEcoulement`, sauf en direct
// continu où elle se revérifie chaque minute ; une case décochée en cours de
// route rend ainsi au budget, déjà écoulé, son effet. Rend un objet dont `id`
// est la minuterie en cours, pour clearTimeout.
function armerBudget(name, delaiMs, surEcoulement) {
  const minuterie = { id: null };
  const verifier = () => {
    if (directContinu(name)) {
      minuterie.id = setTimeout(verifier, DIRECT_CONTINU_REVERIFICATION_MS);
      return;
    }
    surEcoulement();
  };
  minuterie.id = setTimeout(verifier, delaiMs);
  return minuterie;
}

// Un seul identifiant par watchMse() (pas par tentative de reconnexion,
// comme WEBRTC_SESSION) : envoyé au serveur (send_live_mse) pour qu'il
// puisse interrompre sa boucle d'envoi sur demande explicite plutôt que
// d'attendre jusqu'à 300 s qu'un bloc arrive enfin de la caméra pour
// détecter que le fetch a été annulé (bug réel : onglet fermé pendant un
// silence de la caméra, module resté occupé plusieurs minutes).
const MSE_SESSION = {};
// Blink referme parfois la session en cours de route, sans rapport avec ce
// projet (vu en vrai : entre quelques images et ~1 Mo transmis, puis la
// connexion vers son relais s'interrompt en plein paquet - cause identifiée
// côté blinkpy, voir blink_engine.py). Une reprise manuelle marche presque
// toujours : on l'automatise. Le compteur d'échecs ne grimpe que sur une
// reprise qui n'aura livré aucune image ; dès qu'une image arrive, il
// retombe à zéro, pour ne pas abandonner un direct qui fonctionne juste par
// à-coups. MSE_BUDGET_TOTAL_MS borne quand même la durée totale : un onglet
// oublié ouvert ne doit pas relancer la caméra indéfiniment. Le délai entre
// deux tentatives n'est pas cosmétique : Blink n'accepte qu'une seule
// session de direct par compte à la fois et met du temps à libérer la
// précédente côté serveur ; une reprise trop rapide se heurte à cette
// session pas encore relâchée, pas à un vrai problème.
const MSE_MAX_ECHECS_A_VIDE = 5;
const MSE_DELAI_RECONNEXION_MS = 3000;
const MSE_DELAI_MODULE_OCCUPE_MS = 10000;
const MSE_BUDGET_TOTAL_MS = 10 * 60 * 1000;
// sourceopen est purement local et doit être quasi immédiat. La réponse HTTP,
// elle, couvre jusqu'à 45 s pour ouvrir Blink puis 40 s pour obtenir le moov ;
// sa borne est donc volontairement plus large. Une fois les en-têtes reçus,
// le navigateur a encore une minute pour décoder sa première vraie image.
const MSE_DELAI_SOURCEOPEN_MS = 10 * 1000;
const MSE_DELAI_REPONSE_MS = 110 * 1000;
const MSE_DELAI_PREMIERE_IMAGE_MS = 60 * 1000;
// Le serveur coupe lui-même une session après 420 s (LIVE_MAX_SECONDS),
// Blink d'ordinaire vers six minutes. Cette marge interrompt aussi read()
// ou updateend si le navigateur ne propage pas sa fermeture.
const MSE_DUREE_APRES_LECTURE_MS = 450 * 1000;
const MSE_DELAI_DECODAGE_FINAL_MS = 1000;

function erreurAnnulationMse() {
  // Error + name reste compris des navigateurs qui n'acceptent pas encore
  // le constructeur DOMException à deux arguments (notamment les vieux
  // moteurs encore rencontrés sur Windows 7).
  const error = new Error("Aborted");
  error.name = "AbortError";
  return error;
}

function attendreOuAbandon(ms, signal) {
  return new Promise((resolve, reject) => {
    if (signal.aborted) { reject(erreurAnnulationMse()); return; }
    let id = null;
    const nettoyer = () => {
      if (id !== null) clearTimeout(id);
      signal.removeEventListener("abort", abandonner);
    };
    const abandonner = () => {
      nettoyer();
      reject(erreurAnnulationMse());
    };
    signal.addEventListener("abort", abandonner, { once: true });
    id = setTimeout(() => {
      nettoyer();
      resolve();
    }, ms);
  });
}

// Contrairement à fetch(), une Promise quelconque (reader.read() compris
// selon le moteur) n'est pas tenue de rejeter quand son signal est annulé.
// Cette enveloppe garantit que chaque attente rend la main ; l'appelant peut
// alors annuler explicitement le reader dans son finally.
function operationOuAbandon(operation, signal) {
  return new Promise((resolve, reject) => {
    if (signal.aborted) { reject(erreurAnnulationMse()); return; }
    let terminee = false;
    const finir = (suite, valeur) => {
      if (terminee) return;
      terminee = true;
      signal.removeEventListener("abort", abandonner);
      suite(valeur);
    };
    const abandonner = () => finir(reject, erreurAnnulationMse());
    signal.addEventListener("abort", abandonner, { once: true });
    try {
      Promise.resolve(operation()).then(
        (valeur) => finir(resolve, valeur),
        (error) => finir(reject, error)
      );
    } catch (error) {
      finir(reject, error);
    }
  });
}

function creerTentativeMse(signalParent) {
  const controller = new AbortController();
  let expiree = false;
  let id = null;
  const expirer = () => {
    expiree = true;
    controller.abort();
  };
  const propagerArret = () => controller.abort();
  const armer = (ms) => {
    if (id !== null) clearTimeout(id);
    id = setTimeout(expirer, ms);
  };

  if (signalParent.aborted) controller.abort();
  else {
    signalParent.addEventListener("abort", propagerArret, { once: true });
    armer(MSE_DELAI_SOURCEOPEN_MS);
  }

  return {
    signal: controller.signal,
    abandonner: () => controller.abort(),
    attendreServeur: () => {
      if (!controller.signal.aborted) armer(MSE_DELAI_REPONSE_MS);
    },
    attendrePremiereImage: () => {
      if (!controller.signal.aborted) armer(MSE_DELAI_PREMIERE_IMAGE_MS);
    },
    confirmerLecture: () => {
      if (!controller.signal.aborted) armer(MSE_DUREE_APRES_LECTURE_MS);
    },
    aExpire: () => expiree,
    nettoyer: () => {
      clearTimeout(id);
      signalParent.removeEventListener("abort", propagerArret);
    },
  };
}

function attendreOuvertureMse(mediaSource, signal) {
  if (mediaSource.readyState === "open") return Promise.resolve();
  return new Promise((resolve, reject) => {
    if (signal.aborted) { reject(erreurAnnulationMse()); return; }
    let terminee = false;
    const nettoyer = () => {
      mediaSource.removeEventListener("sourceopen", ouverte);
      mediaSource.removeEventListener("sourceclose", fermee);
      mediaSource.removeEventListener("error", fermee);
      signal.removeEventListener("abort", abandonner);
    };
    const finir = (suite, valeur) => {
      if (terminee) return;
      terminee = true;
      nettoyer();
      suite(valeur);
    };
    const ouverte = () => finir(resolve);
    const fermee = () => finir(reject, new Error(t("watch.noimage")));
    const abandonner = () => finir(reject, erreurAnnulationMse());
    mediaSource.addEventListener("sourceopen", ouverte, { once: true });
    mediaSource.addEventListener("sourceclose", fermee, { once: true });
    mediaSource.addEventListener("error", fermee, { once: true });
    signal.addEventListener("abort", abandonner, { once: true });
  });
}

function ajouterSegmentMse(sourceBuffer, value, signal) {
  return new Promise((resolve, reject) => {
    if (signal.aborted) { reject(erreurAnnulationMse()); return; }
    let terminee = false;
    const nettoyer = () => {
      sourceBuffer.removeEventListener("updateend", ajoute);
      sourceBuffer.removeEventListener("error", echoue);
      signal.removeEventListener("abort", abandonner);
    };
    const finir = (suite, valeur) => {
      if (terminee) return;
      terminee = true;
      nettoyer();
      suite(valeur);
    };
    const ajoute = () => finir(resolve);
    const echoue = () => finir(reject, new Error(t("watch.noimage")));
    const abandonner = () => finir(reject, erreurAnnulationMse());
    sourceBuffer.addEventListener("updateend", ajoute, { once: true });
    sourceBuffer.addEventListener("error", echoue, { once: true });
    signal.addEventListener("abort", abandonner, { once: true });
    try {
      sourceBuffer.appendBuffer(value);
    } catch (error) {
      finir(reject, error);
    }
  });
}

// Un cycle connexion -> flux -> fin. Renvoie si au moins une image est
// arrivée (utilisé par watchMse pour décider de réessayer ou d'abandonner).
async function connecterMse(name, video, signalGlobal, texteAttente, t0, reveilInitial, sessionId) {
  const box = $("live-" + cssId(name));
  let hint = $("hint-" + cssId(name));
  if (box && !hint) {
    box.insertAdjacentHTML(
      "beforeend",
      `<p class="hint overlay" id="hint-${cssId(name)}">${h(texteAttente)}</p>`
    );
    hint = $("hint-" + cssId(name));
  }
  if (hint) hint.textContent = texteAttente;

  // Compteur pendant le tout premier réveil seulement (pas les reconnexions
  // après échec) : sans lui, les 15-25 s de réveil d'une caméra sur batterie
  // ressemblent à un blocage. Seuil et bascule de texte repris tels quels de
  // l'ancien direct MJPEG (watch(), supprimé par 7339f85 ; cf.
  // AUDIT-2026-08-13.md 28.15).
  let minuteur = null;
  if (hint && reveilInitial) {
    minuteur = setInterval(() => {
      const s = Math.round((performance.now() - t0) / 1000);
      const lent = s > 20 && cameraSurBatterie(name);
      hint.textContent = tf(lent ? "watch.waking.slow" : "watch.waking.seconds", { s });
    }, 500);
  }

  const tentative = creerTentativeMse(signalGlobal);
  const signal = tentative.signal;
  let mediaSource = null;
  let url = null;
  let response = null;
  let reader = null;
  let sourceBuffer = null;
  let lecture = false;
  let erreurMedia = null;

  const confirmerLecture = () => {
    if (lecture) return;
    lecture = true;
    signalerDirect(name, "image affichee (mse)");
    tentative.confirmerLecture();
    if (hint) hint.remove();
    if (window.__mseMetric == null) window.__mseMetric = performance.now() - t0;
  };
  const signalerErreurMedia = () => {
    if (signal.aborted) return;
    erreurMedia = new Error(t("watch.noimage"));
    tentative.abandonner();
  };
  try {
    mediaSource = new MediaSource();
    url = URL.createObjectURL(mediaSource);
    video.addEventListener("loadeddata", confirmerLecture);
    video.addEventListener("playing", confirmerLecture);
    video.addEventListener("error", signalerErreurMedia);
    const ouverture = attendreOuvertureMse(mediaSource, signal);
    video.src = url;
    await ouverture;
    tentative.attendreServeur();
    mediaSource.addEventListener("error", signalerErreurMedia);

    response = await operationOuAbandon(
      () => fetch(
        `/live-mse/${encodeURIComponent(name)}?session_id=${encodeURIComponent(sessionId)}`,
        { signal },
      ), signal
    );
    if (!response.ok) {
      let message = response.status === 409
        ? t("watch.refused.retry")
        : tf("watch.refused.code", { code: response.status });
      // Un 409 décrit le verrou courant, pas LAST_LIVE_ERROR. Consulter cet
      // endpoint dans ce cas réaffichait souvent l'ancien 503 de la caméra.
      if (response.status !== 409) {
        try {
          const reponseErreur = await operationOuAbandon(
            () => fetch("/api/live-error", { cache: "no-store", signal }), signal
          );
          const info = await operationOuAbandon(() => lireJSON(reponseErreur), signal);
          if (info.camera === name && info.message) message = info.message;
        } catch (error) { /* on garde le message générique */ }
      }
      const error = new Error(message);
      error.status = response.status;
      throw error;
    }

    const codec = response.headers.get("X-Codec") || "avc1.42E01E";
    video.blinkAudioDisponible = response.headers.get("X-Audio") === "1";
    actualiserBoutonAudio(video);
    const mimeType = `video/mp4; codecs="${codec}"`;
    if (!MediaSource.isTypeSupported(mimeType)) {
      throw new Error(tf("watch.codec.unsupported", { codec }));
    }
    if (!response.body || typeof response.body.getReader !== "function") {
      throw new Error(t("watch.noimage"));
    }
    tentative.attendrePremiereImage();
    sourceBuffer = mediaSource.addSourceBuffer(mimeType);
    sourceBuffer.mode = video.blinkAudioDisponible ? "segments" : "sequence";
    reader = response.body.getReader();

    for (;;) {
      const morceau = await operationOuAbandon(() => reader.read(), signal);
      if (morceau.done) break;
      if (!morceau.value || morceau.value.byteLength === 0) continue;
      await ajouterSegmentMse(sourceBuffer, morceau.value, signal);
      if (!lecture) {
        // Avec le son, le tampon garde les instants de la caméra (mode
        // « segments ») : il commence à 1,5 ou 2 s, et la lecture, restée à 0,
        // attendait des images qui ne viendraient jamais (#191). Le dixième de
        // seconde couvre Firefox, qui peut arrondir currentTime d'autant.
        const recu = video.buffered;
        if (recu.length && video.currentTime < recu.start(0)) {
          video.currentTime = recu.start(0) + 0.1;
        }
        // Le premier morceau est souvent seulement ftyp+moov. play() aide
        // l'autoplay, mais seul loadeddata/playing ci-dessus prouve qu'une
        // vraie image a été décodée.
        const lancement = lireVideo(video);
        if (lancement && typeof lancement.catch === "function") {
          lancement.catch(() => {});
        }
      }
    }
    if (mediaSource.readyState === "open" && !sourceBuffer.updating) {
      mediaSource.endOfStream();
    }
    // Laisser au moteur un tour pour émettre loadeddata après le dernier
    // append ; un EOF avec seulement le moov reste ensuite un vrai échec.
    if (!lecture) await attendreOuAbandon(MSE_DELAI_DECODAGE_FINAL_MS, signal);
    if (!lecture) throw new Error(t("watch.noimage"));
    return true;
  } catch (error) {
    let finalError = erreurMedia || error;
    if (signalGlobal.aborted) finalError = erreurAnnulationMse();
    else if (tentative.aExpire()) finalError = new Error(t("watch.noimage"));
    else if (!(finalError instanceof Error)) finalError = new Error(String(finalError));
    finalError.mseLecture = lecture;
    throw finalError;
  } finally {
    if (minuteur) clearInterval(minuteur);
    video.removeEventListener("loadeddata", confirmerLecture);
    video.removeEventListener("playing", confirmerLecture);
    video.removeEventListener("error", signalerErreurMedia);
    if (mediaSource) mediaSource.removeEventListener("error", signalerErreurMedia);
    // Même après un EOF ou une erreur codec (donc sans clic sur Arrêter), le
    // fetch de cette tentative doit recevoir son abort : cancel() seul n'est
    // pas uniformément propagé jusqu'à la connexion HTTP par les navigateurs.
    tentative.abandonner();
    // cancel() n'est volontairement pas awaité : certains moteurs savent
    // abandonner la lecture mais ne résolvent la Promise qu'après fermeture
    // réseau. Le nettoyage lui-même ne doit jamais devenir le nouveau blocage.
    try {
      const annulation = reader
        ? reader.cancel()
        : response && response.body && typeof response.body.cancel === "function"
          ? response.body.cancel() : null;
      if (annulation && typeof annulation.catch === "function") {
        annulation.catch(() => {});
      }
    } catch (error) { /* flux déjà fermé */ }
    if (sourceBuffer && mediaSource && mediaSource.readyState === "open") {
      try { sourceBuffer.abort(); } catch (error) { /* déjà détaché */ }
    }
    if (mediaSource && mediaSource.readyState === "open") {
      try { mediaSource.endOfStream(); } catch (error) { /* append interrompu */ }
    }
    if (url !== null) {
      try { URL.revokeObjectURL(url); } catch (error) { /* URL déjà rendue */ }
    }
    tentative.nettoyer();
  }
}

// --- WebRTC : relais sans réencodage (blink_webrtc.py côté serveur) ---
// Réglage de la page web depuis le 2026-09-03 (BACKLOG.md) : actif seulement
// si system.webrtc est vrai (réglage "live_protocol" = "webrtc", et aiortc
// installé côté serveur). Pas de repli automatique vers MSE sur un échec
// ordinaire (retiré le 2026-09-03, sur demande explicite de l'utilisateur) :
// le choix du protocole appartient au réglage, pas à une substitution
// silencieuse - sinon le réglage devient trompeur, on croit avoir WebRTC
// alors qu'on a parfois MSE sans le savoir. Seule exception, l'incompatibilité
// définitive : Firefox n'annonce que H.264 Baseline, les Mini 2 envoient du
// High (issue #183). Réessayer n'y changerait rien, le direct passe alors en
// MSE et l'image le dit (WEBRTC_INCOMPATIBLES). Boucle de reprise
// pour la négociation initiale (watchWebRTC()/tenterWebRTC() ci-dessous),
// symétrique à celle de connecterMse() : un essai unique laissait "ça
// bloque" à l'utilisateur des qu'une camera sur batterie mettait plus que
// PREMIERE_IMAGE_MAX_SECONDS (blink_webrtc.py) à se reveiller, surtout
// juste apres une bascule depuis une autre camera (2026-09-03,
// BACKLOG.md). Une coupure APRÈS la première image (connexion tombée en
// cours de route, une fois la négociation reussie) n'est, elle, toujours
// pas reprise automatiquement : portee differente, pas le symptome
// rencontre ici, un nouveau clic suffit pour ce cas-la.
const WEBRTC_PC = {};
const WEBRTC_ABORT = {};
const WEBRTC_SESSION = {};
// Caméras que ce navigateur ne sait pas lire en WebRTC, jusqu'au rechargement
// de la page : le direct suivant s'ouvre en MSE sans réveil inutile.
const WEBRTC_INCOMPATIBLES = new Set();
const LIVE_PENDING = {};
const LIVE_AUTO_STOP_TIMER = {};
const WEBRTC_MAX_ECHECS = 5;
const WEBRTC_DELAI_RECONNEXION_MS = 3000;
const WEBRTC_DELAI_MODULE_OCCUPE_MS = 10000;
const WEBRTC_BUDGET_TOTAL_MS = 10 * 60 * 1000;
// Budget absolu : acquisition du module, réveil Blink, paramètres H.264 et
// SDP. Après la réponse, la première image possède aussi sa propre borne.
const WEBRTC_DELAI_DEMARRAGE_MS = 130 * 1000;
const WEBRTC_DELAI_PREMIERE_IMAGE_MS = 30 * 1000;
const WEBRTC_DELAI_DECONNEXION_MS = 10 * 1000;
// Même marge qu'en MSE au-dessus des 420 s du serveur (SESSION_MAX_SECONDS).
const WEBRTC_DUREE_APRES_LECTURE_MS = 450 * 1000;

function nouvelIdentifiantDirect() {
  const octets = new Uint8Array(16);
  crypto.getRandomValues(octets);
  return Array.from(octets, (octet) => octet.toString(16).padStart(2, "0")).join("");
}

// MODULE_SLOT (serve.py) est global : le module de synchronisation ne
// relaie qu'un seul direct a la fois, quelle que soit la camera. /api/
// attente-module attend que ce jeton soit reellement libre avant de
// tenter quoi que ce soit - remplace le 2026-09-03 un delai fixe devine
// (10s, puis 1s pour ce cas precis) : mesure en reel sur deux bascules
// successives, le vrai temps de liberation (blinkpy attend la fin reelle
// de la connexion vers le relais Blink avant d'envoyer "done") variait de
// 1,65s a 8,8s - bien trop pour un delai fixe, pas assez pour un autre.
// Sans ceci, passer d'une camera a l'autre sans cliquer Arreter laissait
// la premiere camera tenir le verrou, la seconde tombant en 409 -
// "ca ne marche pas", signale par l'utilisateur (2026-09-03).
async function attendreModuleLibre(signal) {
  try {
    const reponse = await operationOuAbandon(
      () => fetch("/api/attente-module", { signal }), signal);
    const info = await operationOuAbandon(() => lireJSON(reponse), signal);
    return !!info.libre;
  } catch (erreur) {
    if (signal.aborted) throw erreurAnnulationMse();
    return true;  // en echouant ouvert : la tentative suivante dira si ca bloque toujours
  }
}

async function watchLive(name) {
  // Enregistrer le choix avant toute attente. Un clic plus récent invalide
  // aussi les demandes dont /attente-module n'a pas encore répondu.
  for (const autre of nomsDirectsActifs()) stopWatch(autre);
  const controller = new AbortController();
  LIVE_PENDING[name] = controller;
  const autoStopSeconds = Number(system && system.live_auto_stop_seconds) || 0;
  if (autoStopSeconds > 0) {
    LIVE_AUTO_STOP_TIMER[name] = setTimeout(() => stopWatch(name), autoStopSeconds * 1000);
  }
  const t0 = performance.now();
  let budgetEcoule = false;
  const idBudget = setTimeout(() => {
    budgetEcoule = true;
    controller.abort();
  }, WEBRTC_BUDGET_TOTAL_MS);
  const box = $("live-" + cssId(name));
  if (box) {
    box.innerHTML = `<p class="hint overlay">${h(t("watch.waking"))}</p>
      <button class="watch stop" data-action="stop-live"
              data-name="${h(name)}">${h(t("watch.stop"))}</button>`;
  }
  try {
    await attendreModuleLibre(controller.signal);
    if (controller.signal.aborted || LIVE_PENDING[name] !== controller) return;
    // Ces fonctions installent leur contrôleur avant leur première attente :
    // la grille reste protégée quand LIVE_PENDING est retiré dans le finally.
    return system && system.webrtc && !WEBRTC_INCOMPATIBLES.has(name)
      ? watchWebRTC(name, controller, t0) : watchMse(name);
  } catch (error) {
    if (budgetEcoule && LIVE_PENDING[name] === controller) failWatch(name, t("watch.noimage"));
    else if (error.name !== "AbortError") failWatch(name, String(error.message || error));
  } finally {
    clearTimeout(idBudget);
    if (LIVE_PENDING[name] === controller) delete LIVE_PENDING[name];
  }
}

async function watchWebRTC(name, controller = new AbortController(), t0 = performance.now()) {
  if (controller.signal.aborted) return;
  const box = $("live-" + cssId(name));
  if (!box) return;
  WEBRTC_ABORT[name] = controller;
  box.innerHTML =
    `<video autoplay muted playsinline></video>
     <button class="watch stop" data-i18n="watch.stop"
             data-action="stop-live" data-name="${h(name)}">${h(t("watch.stop"))}</button>
     ${recordBtn(name)}
     ${audioBtn(name)}
     ${expandBtn(name)}`;
  const video = box.querySelector("video");
  preparerAudioVideo(video);
  let budgetEcoule = false;
  let lecture = false;
  const budget = armerBudget(name,
    Math.max(0, WEBRTC_BUDGET_TOTAL_MS - (performance.now() - t0)), () => {
      budgetEcoule = true;
      controller.abort();
    });

  let hint = null;
  let minuteur = null;
  const afficherIndice = (texte) => {
    if (!hint) {
      box.insertAdjacentHTML(
        "beforeend",
        `<p class="hint overlay" id="hint-${cssId(name)}">${h(texte)}</p>`
      );
      hint = $("hint-" + cssId(name));
    } else if (hint.isConnected) {
      hint.textContent = texte;
    }
  };
  const confirmerLecture = () => {
    lecture = true;
    derniereErreur = null;
    if (minuteur !== null) { clearInterval(minuteur); minuteur = null; }
    if (hint) { hint.remove(); hint = null; }
  };

  // Une réponse SDP ne prouve pas la lecture : reprendre les échecs jusqu'à
  // la première image. Après celle-ci, une fin rend la main à l'utilisateur,
  // sauf en direct continu, où Blink ayant fermé la session (ou le flux
  // s'étant interrompu après lecture), une nouvelle s'ouvre aussitôt.
  let echecs = 0;
  let essais = 0;
  let derniereErreur = null;
  let repliMse = false;
  try {
    while (echecs < WEBRTC_MAX_ECHECS
           && (directContinu(name) || performance.now() - t0 < WEBRTC_BUDGET_TOTAL_MS)) {
      if (controller.signal.aborted) return;
      const reveilInitial = essais === 0;
      afficherIndice(reveilInitial ? t("watch.waking") : t("watch.reconnecting"));
      minuteur = reveilInitial ? setInterval(() => {
        const s = Math.round((performance.now() - t0) / 1000);
        const lent = s > 20 && cameraSurBatterie(name);
        afficherIndice(tf(lent ? "watch.waking.slow" : "watch.waking.seconds", { s }));
      }, 500) : null;
      try {
        await tenterWebRTC(name, video, controller.signal, ++essais, confirmerLecture);
        if (!directContinu(name)) break;
        echecs = 0;
        derniereErreur = null;
      } catch (error) {
        if (error.name === "AbortError" && controller.signal.aborted) {
          if (!budgetEcoule) return;
          break;
        }
        derniereErreur = error;
        if (error.webrtcIncompatible) {
          WEBRTC_INCOMPATIBLES.add(name);
          // Le module sert encore la tentative refusée : MSE attend sa libération.
          await attendreModuleLibre(controller.signal).catch(() => {});
          repliMse = !controller.signal.aborted;
          break;
        }
        if (error.webrtcLecture && !directContinu(name)) break;
        // Un autre onglet ou un téléchargement peut occuper le module.
        // Seul le budget global borne ce cas, sans épuiser les essais caméra.
        if (error.webrtcLecture) echecs = 0;
        else if (error.status !== 409) echecs++;
      } finally {
        if (minuteur !== null) { clearInterval(minuteur); minuteur = null; }
      }
      if (controller.signal.aborted || echecs >= WEBRTC_MAX_ECHECS) break;
      try {
        await attendreOuAbandon(derniereErreur && derniereErreur.status === 409
          ? WEBRTC_DELAI_MODULE_OCCUPE_MS : WEBRTC_DELAI_RECONNEXION_MS, controller.signal);
      } catch (error) {
        if (!budgetEcoule) return;
        break;
      }
    }
  } finally {
    clearTimeout(budget.id);
    if (WEBRTC_ABORT[name] === controller) delete WEBRTC_ABORT[name];
  }
  if (controller.signal.aborted && !budgetEcoule) return;
  if (hint) hint.remove();
  if (repliMse) {
    if (box.isConnected) return watchMse(name);
    return;
  }
  if (lecture && (!derniereErreur || budgetEcoule)) {
    if (box.isConnected) box.innerHTML = repos(name, t("watch.live"));
  } else {
    failWatch(name, String((derniereErreur && derniereErreur.message) || derniereErreur
      || t("watch.noimage")), derniereErreur && derniereErreur.sessionId);
  }
}

function erreurWebrtcIncompatible(message = t("watch.repliMse")) {
  const error = new Error(message);
  error.webrtcIncompatible = true;
  return error;
}

// Garder la tentative jusqu'à la fin du flux permet un nettoyage identique
// après erreur ICE, absence d'image, annulation pendant l'offre ou lecture.
async function tenterWebRTC(name, video, signal, essai, surLecture = () => {}) {
  if (signal.aborted) throw erreurAnnulationMse();
  // Absente de certains navigateurs (r3dfox).
  if (typeof RTCPeerConnection === "undefined") throw erreurWebrtcIncompatible();
  const sessionId = nouvelIdentifiantDirect();
  const controller = new AbortController();
  // Navigateur et serveur sur le même réseau local (c'est tout l'usage de
  // blink2video) : aucun NAT à traverser, un serveur STUN n'apporterait
  // qu'un aller-retour réseau inutile.
  const pc = new RTCPeerConnection({ iceServers: [] });
  WEBRTC_PC[name] = pc;
  WEBRTC_SESSION[name] = sessionId;
  let lecture = false;
  let finNormale = false;
  let erreurEvenement = null;
  let stream = null;
  let track = null;
  let idImage = null;
  let idPremiereImage = null;
  let idDuree = null;
  let idDeconnexion = null;
  const abandonner = () => controller.abort();
  const finir = (error = null) => {
    if (controller.signal.aborted) return;
    erreurEvenement = error || (!lecture ? new Error(t("watch.noimage")) : null);
    finNormale = !erreurEvenement;
    controller.abort();
  };
  const idDemarrage = setTimeout(() => finir(new Error(t("watch.noimage"))),
    WEBRTC_DELAI_DEMARRAGE_MS);
  const confirmerImage = () => {
    if (lecture || controller.signal.aborted || !stream || video.srcObject !== stream) return;
    lecture = true;
    clearTimeout(idDemarrage);
    clearTimeout(idPremiereImage);
    idDuree = setTimeout(() => finir(), WEBRTC_DUREE_APRES_LECTURE_MS);
    signalerDirect(name, "image affichee (webrtc)", "", sessionId);
    surLecture();
  };
  const verifierImage = () => {
    // playing seul peut précéder tout décodage. Les moteurs récents offrent
    // une preuve de présentation via requestVideoFrameCallback ; sur les
    // autres, vérifier aussi la présence d'une image décodée et ses dimensions.
    if (!video.requestVideoFrameCallback && video.readyState >= 2 && video.videoWidth > 0) {
      confirmerImage();
    }
  };
  const interrompu = () => finir(new Error(t(lecture ? "watch.interrupted" : "watch.noimage")));
  const finPiste = () => finir();
  const etatConnexion = () => {
    const etats = [pc.connectionState, pc.iceConnectionState];
    if (etats.includes("failed")) interrompu();
    else if (etats.includes("closed")) finir();
    else if (etats.includes("disconnected")) {
      if (idDeconnexion === null) idDeconnexion = setTimeout(interrompu, WEBRTC_DELAI_DECONNEXION_MS);
    } else if (idDeconnexion !== null) {
      clearTimeout(idDeconnexion);
      idDeconnexion = null;
    }
  };
  pc.ontrack = (evenement) => {
    if (controller.signal.aborted) return;
    track = evenement.track;
    stream = evenement.streams[0] || new MediaStream([track]);
    track.addEventListener("ended", finPiste);
    video.srcObject = stream;
    if (video.requestVideoFrameCallback) {
      idImage = video.requestVideoFrameCallback(() => {
        idImage = null;
        confirmerImage();
      });
    }
    try {
      const lancement = lireVideo(video);
      if (lancement && typeof lancement.catch === "function") lancement.catch(interrompu);
    } catch (error) { interrompu(); }
  };
  pc.addEventListener("connectionstatechange", etatConnexion);
  pc.addEventListener("iceconnectionstatechange", etatConnexion);
  video.addEventListener("loadeddata", verifierImage);
  video.addEventListener("playing", verifierImage);
  video.addEventListener("error", interrompu);
  video.addEventListener("ended", finPiste);
  signal.addEventListener("abort", abandonner, { once: true });

  try {
    pc.addTransceiver("video", { direction: "recvonly" });
    // Canal de données sans autre usage que sa fermeture : quand le serveur
    // ferme la session (Blink a coupé, plafond, flux silencieux), le
    // navigateur le voit se fermer aussitôt, alors que la connexion ne passe
    // « disconnected » qu'au bout de plusieurs secondes, suivies de
    // WEBRTC_DELAI_DECONNEXION_MS. La fin est constatée tout de suite, et
    // « Direct continu » relance sans attendre (vingt secondes gagnées,
    // mesuré le 2026-09-28).
    pc.createDataChannel("fin").addEventListener("close", () => finir());
    const offre = await operationOuAbandon(() => pc.createOffer(), controller.signal);
    // Vérifier l'offre réelle avant de réveiller la caméra. La présence
    // de RTCPeerConnection seule ne garantit pas le décodeur H.264.
    if (!/^a=rtpmap:\d+ H264\/90000\s*$/im.test(offre.sdp || "")) {
      throw erreurWebrtcIncompatible();
    }
    await operationOuAbandon(() => pc.setLocalDescription(offre), controller.signal);
    const reponse = await operationOuAbandon(() => fetch(`/live-webrtc/${encodeURIComponent(name)}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        sdp: pc.localDescription.sdp, type: pc.localDescription.type, essai, session_id: sessionId,
      }),
      signal: controller.signal,
    }), controller.signal);
    const info = await operationOuAbandon(() => lireJSON(reponse), controller.signal);
    if (info.incompatible) throw erreurWebrtcIncompatible(info.error);
    if (!reponse.ok) {
      const error = new Error(info.error || `HTTP ${reponse.status}`);
      error.status = reponse.status;
      throw error;
    }
    if (info.session_id !== sessionId) throw new Error(t("watch.refused"));
    await operationOuAbandon(() => pc.setRemoteDescription({ sdp: info.sdp, type: info.type }),
      controller.signal);
    if (!lecture) idPremiereImage = setTimeout(() => finir(new Error(t("watch.noimage"))),
      WEBRTC_DELAI_PREMIERE_IMAGE_MS);
    await operationOuAbandon(() => new Promise(() => {}), controller.signal);
  } catch (error) {
    if (signal.aborted) throw erreurAnnulationMse();
    if (finNormale) return true;
    const cause = erreurEvenement || error;
    cause.webrtcLecture = lecture;
    cause.sessionId = sessionId;
    throw cause;
  } finally {
    controller.abort();
    clearTimeout(idDemarrage);
    clearTimeout(idPremiereImage);
    clearTimeout(idDuree);
    clearTimeout(idDeconnexion);
    if (idImage !== null) video.cancelVideoFrameCallback(idImage);
    signal.removeEventListener("abort", abandonner);
    video.removeEventListener("loadeddata", verifierImage);
    video.removeEventListener("playing", verifierImage);
    video.removeEventListener("error", interrompu);
    video.removeEventListener("ended", finPiste);
    if (track) track.removeEventListener("ended", finPiste);
    pc.removeEventListener("connectionstatechange", etatConnexion);
    pc.removeEventListener("iceconnectionstatechange", etatConnexion);
    pc.ontrack = null;
    pc.close();
    if (stream && video.srcObject === stream) video.srcObject = null;
    if (WEBRTC_PC[name] === pc) delete WEBRTC_PC[name];
    if (WEBRTC_SESSION[name] === sessionId) delete WEBRTC_SESSION[name];
    arreterSessionDirect(sessionId);
  }
}

async function watchMse(name) {
  const box = $("live-" + cssId(name));
  box.innerHTML =
    `<video autoplay muted playsinline></video>
     <button class="watch stop" data-i18n="watch.stop"
             data-action="stop-live" data-name="${h(name)}">${h(t("watch.stop"))}</button>
     ${recordBtn(name)}
     ${audioBtn(name)}
     ${expandBtn(name)}
     ${system && system.webrtc && WEBRTC_INCOMPATIBLES.has(name)
    ? `<p class="repliMse" data-i18n="watch.repliMse">${h(t("watch.repliMse"))}</p>` : ""}`;
  const video = box.querySelector("video");
  preparerAudioVideo(video);
  const t0 = performance.now();
  window.__mseMetric = null;

  const controller = new AbortController();
  MSE_ABORT[name] = controller;
  // Un seul identifiant pour toute la durée de watchMse(), pas par tentative
  // de reconnexion : send_live_mse() l'enregistre à chaque nouvel essai, et
  // /api/arreter-direct doit pouvoir couper QUELLE que soit la tentative en
  // cours au moment où l'utilisateur clique sur Arrêter.
  const sessionId = nouvelIdentifiantDirect();
  MSE_SESSION[name] = sessionId;
  let budgetEcoule = false;
  const budget = armerBudget(name, MSE_BUDGET_TOTAL_MS, () => {
    budgetEcoule = true;
    controller.abort();
  });

  let echecsAVide = 0;
  let derniereErreur = null;
  let lecturePendantBudget = false;
  try {
    // En direct continu, seul Arrêter ou des échecs répétés sans image
    // mettent fin aux reprises (voir directContinu).
    while (echecsAVide < MSE_MAX_ECHECS_A_VIDE
           && (directContinu(name) || performance.now() - t0 < MSE_BUDGET_TOTAL_MS)) {
      const reveilInitial = echecsAVide === 0 && derniereErreur === null;
      const texte = reveilInitial ? t("watch.waking") : t("watch.reconnecting");
      try {
        const aLu = await connecterMse(
          name, video, controller.signal, texte, t0, reveilInitial, sessionId
        );
        lecturePendantBudget = lecturePendantBudget || aLu;
        derniereErreur = null;
        echecsAVide = aLu ? 0 : echecsAVide + 1;
      } catch (error) {
        if (error.name === "AbortError" && controller.signal.aborted) {
          if (!budgetEcoule) return;  // bouton Arrêter
          break;
        }
        derniereErreur = error;
        if (error.mseLecture) {
          lecturePendantBudget = true;
          echecsAVide = 0;
        } else if (error.status !== 409) {
          // 409 = un autre onglet ou une actualisation tient encore le module.
          // Ne pas consommer les cinq essais en quelques secondes ; le budget
          // global de dix minutes reste la borne dure.
          echecsAVide++;
        }
      }
      if (controller.signal.aborted || echecsAVide >= MSE_MAX_ECHECS_A_VIDE) break;
      const delai = derniereErreur && derniereErreur.status === 409
        ? MSE_DELAI_MODULE_OCCUPE_MS : MSE_DELAI_RECONNEXION_MS;
      try {
        await attendreOuAbandon(delai, controller.signal);
      } catch (error) {
        if (!budgetEcoule) return;  // arrêt demandé pendant l'attente
        break;
      }
    }
  } finally {
    clearTimeout(budget.id);
    if (MSE_ABORT[name] === controller) delete MSE_ABORT[name];
    if (MSE_SESSION[name] === sessionId) delete MSE_SESSION[name];
  }
  if (controller.signal.aborted && !budgetEcoule) return;
  const finParBudget = budgetEcoule
    || performance.now() - t0 >= MSE_BUDGET_TOTAL_MS;
  if (finParBudget && lecturePendantBudget) {
    // Budget total écoulé après une vraie lecture : retour silencieux au
    // repos, comme avant, plutôt qu'une fausse erreur de fin de flux.
    stopWatch(name);
  } else if (derniereErreur) {
    failWatch(name, String(derniereErreur.message || derniereErreur));
  } else {
    failWatch(name, t("watch.noimage"));
  }
}

// L'état de repos d'un cadre : la dernière image connue de la caméra, et le
// bouton par-dessus. Arrêter un direct ramène ici, donc la vignette revient au
// lieu de laisser un rectangle noir jusqu'au rechargement de la page.
function repos(name, libelle) {
  return `<img class="still" src="${h(urlVignette(name))}" alt="">
     <button class="watch" data-action="watch-live" data-name="${h(name)}">${h(libelle)}</button>
     ${expandBtn(name)}`;
}

function urlVignette(name, refresh = false) {
  const url = `/camthumb/${encodeURIComponent(name)}?v=${Date.now()}`;
  return avecJeton(refresh ? `${url}&refresh=1` : url);
}

// Factorisé : posé à la fois ici (repos, y compris l'état d'échec qui
// réutilise repos()) et dans watchMse() une fois le flux lancé, pour rester
// visible dans tous les états plutôt que d'apparaître seulement en cours de
// lecture.
function expandBtn(name) {
  // Icône seule, jamais de texte : un bouton neuf n'est jamais encore
  // l'élément plein écran courant, donc l'état "entrer" est toujours le bon
  // à la création. syncExpandButtons() corrige l'icône/le libellé ensuite,
  // au changement de langue comme au passage en/hors plein écran.
  return `<button class="watch expand" data-action="fullscreen" data-name="${h(name)}"
                   title="${h(t("live.fullscreen.title"))}"
                   aria-label="${h(t("live.fullscreen.title"))}">⛶</button>`;
}

function syncExpandButtons() {
  const actif = document.fullscreenElement || document.webkitFullscreenElement || null;
  document.querySelectorAll(".watch.expand").forEach((b) => {
    const estActif = b.closest(".live") === actif;
    b.textContent = estActif ? "×" : "⛶";
    const libelle = t(estActif ? "live.fullscreen.title.exit" : "live.fullscreen.title");
    b.title = libelle;
    b.setAttribute("aria-label", libelle);
  });
}
document.addEventListener("fullscreenchange", syncExpandButtons);
document.addEventListener("webkitfullscreenchange", syncExpandButtons);

// --- Ronde des directs (issue #40, demande de MCas86 du 2026-10-17) ---
// Les directs en plein écran, une caméra après l'autre : chacune reste à
// l'écran le temps choisi, compté à partir de sa première image, puis cède
// la place à la suivante, et la ronde recommence. Un navigateur n'accorde le
// plein écran qu'au clic : un seul conteneur (#ronde) y entre, une fois, et
// la case de direct de chaque caméra (#live-…) y passe à son tour avant de
// regagner sa carte. watchLive() fait le reste comme pour une bascule à la
// main : il arrête le direct précédent et attend que le module se libère
// (MODULE_SLOT ne relaie qu'un direct à la fois). Réglages retenus dans ce
// navigateur, comme la taille des vignettes : un écran mural n'a pas ceux
// d'un téléphone.
const CLE_RONDE = "blink2video.ronde";
const RONDE_SECONDES_DEFAUT = 30;
const RONDE_SECONDES_MIN = 10;
// Le relais de Blink coupe de lui-même au bout d'environ six minutes de
// vidéo (mesuré le 2026-09-28) : au-delà de cinq, la ronde montrerait un
// direct interrompu jusqu'à la fin du tour.
const RONDE_SECONDES_MAX = 300;
// Une caméra qui ne montre rien dans ce délai cède son tour ; après un échec
// déclaré, la suivante vient plus vite.
const RONDE_ATTENTE_IMAGE_MS = 60 * 1000;
const RONDE_APRES_ECHEC_MS = 5 * 1000;
// Hors plage horaire ou sans caméra, la ronde se revérifie à ce rythme.
const RONDE_REVERIFICATION_MS = 30 * 1000;

// `tour` numérote les passages : un rappel parti pour un tour révolu (la fin
// d'un direct déjà remplacé) ne décide plus rien.
const ronde = {
  active: false, pleinEcran: false, position: -1, tour: 0,
  cle: null, boite: null, ancre: null, image: false, minuterie: null,
  // Visible dwell countdown (setInterval); cleared on next camera / stop.
  decompte: null,
};
let reglagesRonde = lireReglagesRonde();

// Une ronde que seule la fermeture de la page a interrompue reprend à la
// réouverture (issue #40) : l'écran mural qui redémarre, ou la page rechargée
// après une mise à jour, retrouve sa ronde sans personne pour cliquer. Arrêtée
// à la main (Arrêter, Échap, autre vue), elle ne reprend pas.
const CLE_RONDE_EN_COURS = "blink2video.ronde.enCours";
let rondeAReprendre = false;

function memoriserRondeEnCours(enCours) {
  try {
    if (enCours) localStorage.setItem(CLE_RONDE_EN_COURS, "1");
    else localStorage.removeItem(CLE_RONDE_EN_COURS);
  } catch (erreur) { /* stockage indisponible : pas de reprise */ }
}

function rondeEtaitEnCours() {
  try {
    return localStorage.getItem(CLE_RONDE_EN_COURS) === "1";
  } catch (erreur) {
    return false;
  }
}

function normaliserReglagesRonde(brut) {
  const r = brut && typeof brut === "object" ? brut : {};
  const secondes = Number.parseInt(r.secondes, 10);
  const heure = (v) => (typeof v === "string" && /^([01]\d|2[0-3]):[0-5]\d$/.test(v) ? v : "");
  return {
    // Les caméras écartées plutôt que les retenues : une caméra ajoutée plus
    // tard entre d'elle-même dans la ronde.
    exclues: Array.isArray(r.exclues) ? r.exclues.filter((cle) => typeof cle === "string") : [],
    secondes: Number.isFinite(secondes)
      ? Math.min(RONDE_SECONDES_MAX, Math.max(RONDE_SECONDES_MIN, secondes))
      : RONDE_SECONDES_DEFAUT,
    debut: heure(r.debut),
    fin: heure(r.fin),
  };
}

function lireReglagesRonde() {
  try {
    return normaliserReglagesRonde(JSON.parse(localStorage.getItem(CLE_RONDE) || "null"));
  } catch (erreur) {
    return normaliserReglagesRonde(null);
  }
}

function enregistrerReglagesRonde() {
  try {
    localStorage.setItem(CLE_RONDE, JSON.stringify(reglagesRonde));
  } catch (erreur) { /* stockage indisponible : réglages valables pour cette page */ }
}

// Vrai si `maintenant` (heure locale du navigateur) tombe dans [debut, fin[.
// Sans plage complète, ou debut égal à fin, toute la journée ; une plage qui
// passe minuit (22:00 à 06:00) est comprise.
function dansPlageRonde(reglages, maintenant) {
  const { debut, fin } = reglages;
  if (!debut || !fin || debut === fin) return true;
  const minutes = (hhmm) => Number(hhmm.slice(0, 2)) * 60 + Number(hhmm.slice(3, 5));
  const m = maintenant.getHours() * 60 + maintenant.getMinutes();
  const d = minutes(debut), f = minutes(fin);
  return d < f ? m >= d && m < f : m >= d || m < f;
}

// Caméras de la grille, dans son ordre : les visibles seulement, une caméra
// masquée n'ayant pas de case de direct.
function camerasGrille() {
  if (!system || system.error || !system.systems) return [];
  return system.systems.flatMap((s) => s.cameras
    .filter((c) => !estMasquee(c.name))
    .sort(comparerCamerasDirect));
}

// Celles de la ronde : en ligne (réveiller une caméra hors ligne ne mène qu'à
// une attente) et non écartées dans ses réglages.
function camerasRonde(reglages) {
  return camerasGrille().filter((c) => !c.offline && !reglages.exclues.includes(c.key));
}

function afficherMessageRonde(texte) {
  $("rondeMessage").textContent = texte;
  $("rondeMessage").hidden = !texte;
  if (texte) $("rondeTitre").textContent = t("ronde.titre");
}

function arreterDecompteRonde() {
  if (ronde.decompte) clearInterval(ronde.decompte);
  ronde.decompte = null;
}

// Title line: "Name · n/m" plus waiting (red) or "(seconds)" after first frame.
// Prefer a <strong class="ronde-countdown"> when the DOM supports it; fall
// back to plain textContent for the headless ronde test harness.
function peindreTitreRonde(camera, total, attenteOuSecondes) {
  const base = `${camera.name} · ${ronde.position + 1}/${total}`;
  const el = $("rondeTitre");
  if (!el) return;
  const suffixe = attenteOuSecondes === "waiting"
    ? t("ronde.waiting")
    : `(${attenteOuSecondes})`;
  const classe = attenteOuSecondes === "waiting"
    ? "ronde-countdown waiting"
    : "ronde-countdown";
  if (typeof document !== "undefined" && document.createElement
      && typeof el.replaceChildren === "function") {
    const marqueur = document.createElement("strong");
    marqueur.className = classe;
    marqueur.textContent = suffixe;
    el.replaceChildren(document.createTextNode(base + " "), marqueur);
    return;
  }
  el.textContent = `${base} ${suffixe}`;
}

function demarrerDecompteRonde(secondesTotales) {
  arreterDecompteRonde();
  let restant = Math.max(0, Math.ceil(secondesTotales));
  const camera = camerasRonde(reglagesRonde)[ronde.position];
  const total = camerasRonde(reglagesRonde).length;
  const peindre = () => {
    if (!ronde.active || !camera) return;
    peindreTitreRonde(camera, total, restant);
  };
  peindre();
  ronde.decompte = setInterval(() => {
    restant -= 1;
    if (restant < 0) {
      arreterDecompteRonde();
      return;
    }
    peindre();
  }, 1000);
}

function armerTourRonde(delaiMs) {
  clearTimeout(ronde.minuterie);
  ronde.minuterie = setTimeout(tourDeRonde, delaiMs);
}

// Le direct de la caméra en cours montre-t-il encore des images ?
function imageEnCoursRonde() {
  const video = ronde.boite && ronde.boite.querySelector("video");
  return Boolean(video && !video.paused && !video.ended && video.readyState >= 2);
}

// Rend la case de direct à sa carte, son direct arrêté : stopWatch() la remet
// au repos là où elle se trouve, avant son retour.
function rendreCaseRonde() {
  const { cle, boite, ancre } = ronde;
  arreterDecompteRonde();
  Object.assign(ronde, { cle: null, boite: null, ancre: null, image: false });
  if (!boite) return;
  stopWatch(cle);
  if (ancre.isConnected) ancre.replaceWith(boite);
  else boite.remove();
}

// Un tour : la caméra suivante prend l'écran, ou un message dit pourquoi
// aucune ne le prend.
function tourDeRonde() {
  if (!ronde.active) return;
  const tour = ++ronde.tour;
  clearTimeout(ronde.minuterie);
  const cameras = camerasRonde(reglagesRonde);
  if (!cameras.length || !dansPlageRonde(reglagesRonde, new Date())) {
    rendreCaseRonde();
    afficherMessageRonde(cameras.length
      ? tf("ronde.pause", { debut: reglagesRonde.debut }) : t("ronde.aucune"));
    armerTourRonde(RONDE_REVERIFICATION_MS);
    return;
  }
  ronde.position = (ronde.position + 1) % cameras.length;
  const camera = cameras[ronde.position];
  // Seule de sa ronde, une caméra qui montre encore des images garde l'écran.
  if (camera.key === ronde.cle && imageEnCoursRonde()) {
    armerTourRonde(reglagesRonde.secondes * 1000);
    return;
  }
  rendreCaseRonde();
  // Grille pas encore dessinée, ou effacée par une relecture du système
  // pendant qu'elle prêtait une case : la redessiner avant de renoncer.
  if (!$("live-" + cssId(camera.key))) renderLive();
  const boite = $("live-" + cssId(camera.key));
  if (!boite) {
    // Système encore en cours de chargement.
    afficherMessageRonde(t("ronde.aucune"));
    armerTourRonde(RONDE_APRES_ECHEC_MS);
    return;
  }
  const ancre = document.createComment("ronde");
  boite.replaceWith(ancre);
  $("rondeScene").appendChild(boite);
  Object.assign(ronde, { cle: camera.key, boite, ancre, image: false });
  afficherMessageRonde("");
  peindreTitreRonde(camera, cameras.length, "waiting");
  armerTourRonde(RONDE_ATTENTE_IMAGE_MS);
  watchLive(camera.key).finally(() => {
    // Direct fini sans la moindre image, échec déclaré : inutile d'attendre
    // le délai entier.
    if (ronde.active && ronde.tour === tour && !ronde.image) armerTourRonde(RONDE_APRES_ECHEC_MS);
  });
}

// Première image de la caméra en cours : son temps d'antenne commence.
// « playing » ne remonte pas vers les parents, d'où l'écoute en phase de
// capture sur la scène.
function surImageRonde(event) {
  if (!ronde.active || ronde.image || !ronde.boite || !ronde.boite.contains(event.target)) return;
  ronde.image = true;
  demarrerDecompteRonde(reglagesRonde.secondes);
  armerTourRonde(reglagesRonde.secondes * 1000);
}

function demarrerRonde() {
  if (ronde.active) return;
  Object.assign(ronde, { active: true, pleinEcran: false, position: -1 });
  memoriserRondeEnCours(true);
  const conteneur = $("ronde");
  conteneur.hidden = false;
  // Sans API plein écran (iPhone), #ronde couvre déjà toute la fenêtre.
  const entrer = conteneur.requestFullscreen || conteneur.webkitRequestFullscreen;
  if (entrer) {
    try {
      const promesse = entrer.call(conteneur);
      if (promesse && promesse.catch) promesse.catch(() => {});
    } catch (erreur) { /* refusé : la fenêtre entière fait l'affaire */ }
  }
  tourDeRonde();
}

function arreterRonde() {
  if (!ronde.active) return;
  ronde.active = false;
  memoriserRondeEnCours(false);
  ronde.tour++;
  clearTimeout(ronde.minuterie);
  arreterDecompteRonde();
  rendreCaseRonde();
  $("ronde").hidden = true;
  if ((document.fullscreenElement || document.webkitFullscreenElement) === $("ronde")) {
    const sortir = document.exitFullscreen || document.webkitExitFullscreen;
    try {
      const promesse = sortir.call(document);
      if (promesse && promesse.catch) promesse.catch(() => {});
    } catch (erreur) { /* déjà sorti */ }
  }
  ronde.pleinEcran = false;
  // La grille, gelée tant qu'elle prêtait une case, rattrape ce qu'elle a
  // manqué ; seulement dans le direct, une autre vue la remplace déjà.
  if ($("view").value === "live") renderLive();
}

// Quitter le plein écran (Échap, geste du système) arrête la ronde, qui
// tournerait sinon derrière la page.
function surPleinEcranRonde() {
  const actif = document.fullscreenElement || document.webkitFullscreenElement || null;
  if (actif === $("ronde")) ronde.pleinEcran = true;
  else if (ronde.active && ronde.pleinEcran) arreterRonde();
}

function ouvrirReglagesRonde() {
  const conteneur = $("rondeCameras");
  const cameras = camerasGrille();
  conteneur.replaceChildren();
  if (!cameras.length) conteneur.textContent = t("ronde.aucune");
  for (const c of cameras) {
    const label = document.createElement("label");
    const case_ = document.createElement("input");
    case_.type = "checkbox";
    case_.value = c.key;
    case_.checked = !reglagesRonde.exclues.includes(c.key);
    label.appendChild(case_);
    label.append(` ${c.name}${c.offline ? ` (${t("camera.offline")})` : ""}`);
    conteneur.appendChild(label);
  }
  $("rondeSecondes").value = String(reglagesRonde.secondes);
  $("rondeDebut").value = reglagesRonde.debut;
  $("rondeFin").value = reglagesRonde.fin;
  $("rondeReglages").showModal();
}

// Le clic sur Démarrer est le geste qui autorise le plein écran : la ronde
// part de ce même clic, la fenêtre des réglages à peine refermée.
function demarrerRondeDepuisReglages() {
  const cases = [...$("rondeCameras").querySelectorAll('input[type="checkbox"]')];
  const listees = new Set(cases.map((c) => c.value));
  reglagesRonde = normaliserReglagesRonde({
    // Une caméra écartée mais absente de la liste (masquée) le reste.
    exclues: [
      ...reglagesRonde.exclues.filter((cle) => !listees.has(cle)),
      ...cases.filter((c) => !c.checked).map((c) => c.value),
    ],
    secondes: $("rondeSecondes").value,
    debut: $("rondeDebut").value,
    fin: $("rondeFin").value,
  });
  enregistrerReglagesRonde();
  $("rondeReglages").close();
  demarrerRonde();
}

$("rondeButton").onclick = ouvrirReglagesRonde;
$("rondeDemarrer").onclick = demarrerRondeDepuisReglages;
$("rondeFermer").onclick = () => $("rondeReglages").close();
$("rondeSuivante").onclick = () => tourDeRonde();
$("rondeArreter").onclick = arreterRonde;
$("rondeScene").addEventListener("playing", surImageRonde, true);
document.addEventListener("fullscreenchange", surPleinEcranRonde);
document.addEventListener("webkitfullscreenchange", surPleinEcranRonde);
// En plein écran, Échap revient au navigateur (surPleinEcranRonde) ; sans
// plein écran accordé, la ronde l'écoute elle-même.
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && ronde.active) arreterRonde();
});

// Comme expandBtn : posé dans repos() ET dans watchWebRTC()/watchMse(), mais
// seul un direct effectivement lancé a un flux à enregistrer - repos() ne
// l'inclut donc pas. Toujours "à l'arrêt" à la création : le serveur efface
// ENREGISTREMENT_DIRECT_ACTIF au début de chaque nouveau direct (serve.py),
// un bouton neuf ne peut donc jamais démarrer déjà actif.
function recordBtn(name) {
  return `<button class="watch record" data-action="toggle-record" data-name="${h(name)}"
                   title="${h(t("live.record.title"))}">${h(t("live.record.start"))}</button>`;
}

function appliquerEtatEnregistrement(bouton, actif) {
  bouton.classList.toggle("active", actif);
  bouton.textContent = t(actif ? "live.record.stop" : "live.record.start");
  bouton.title = actif ? t("live.record.stop") : t("live.record.title");
}

// Un seul drapeau global côté serveur (ENREGISTREMENT_DIRECT_ACTIF,
// serve.py) : la case "actif" de la réponse est la source de vérité, pas
// l'état supposé du bouton avant le clic - deux onglets sur le même direct
// restent ainsi cohérents l'un avec l'autre.
async function toggleRecord(name, bouton) {
  const sessionId = WEBRTC_SESSION[name] || MSE_SESSION[name] || "";
  if (!sessionId && !MSE_ABORT[name]) return;
  const actif = !bouton.classList.contains("active");
  bouton.disabled = true;
  try {
    const reponse = await fetch("/api/direct-enregistrement", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ actif, session_id: sessionId }),
    });
    const info = await lireJSON(reponse);
    const sessionActive = WEBRTC_SESSION[name] || MSE_SESSION[name] || "";
    if (!reponse.ok || info.error || (sessionId && sessionActive !== sessionId)) return;
    appliquerEtatEnregistrement(bouton, Boolean(info.actif));
  } catch (erreur) {
    // Rien de plus utile a afficher qu'un bouton resté sur son état
    // précédent : l'utilisateur voit que le clic n'a pas pris et peut
    // recliquer.
  } finally {
    bouton.disabled = false;
  }
}

async function setArmed(scope, name, armed) {
  $("count").textContent = t("command.sending");
  const answer = await fetch("/api/arm", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ scope, name, armed }),
  });
  const result = await lireJSON(answer);
  if (result.error) { alert(result.error); return loadSystem(true); }
  system = result;
  renderLive();
}

// Contrairement a setArmed(), peut prendre jusqu'a 2 minutes (voir
// reveiller_camera cote serveur) : le bouton se desactive pendant l'attente
// plutot que de laisser croire qu'un second clic accelererait quoi que ce
// soit. Le try/finally, pas juste le chemin normal, couvre aussi le cas ou
// renderLive() est gele (direct actif ailleurs, voir 28.20) et ne
// remplace donc jamais ce bouton par un neuf.
async function reveillerCamera(name, bouton) {
  const libelle = bouton.textContent;
  bouton.disabled = true;
  bouton.textContent = t("camera.waking");
  try {
    const answer = await fetch("/api/reveiller", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name }),
    });
    const result = await lireJSON(answer);
    if (result.error) { alert(result.error); return loadSystem(true); }
    system = result;
    renderLive();
  } finally {
    bouton.disabled = false;
    bouton.textContent = libelle;
  }
}

async function prendreSnapshot(name, bouton) {
  const libelle = bouton.textContent;
  bouton.disabled = true;
  bouton.textContent = t("camera.snapshotting");
  try {
    const answer = await fetch("/api/snapshot", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name }),
    });
    const result = await lireJSON(answer);
    if (result.error) { alert(result.error); bouton.textContent = libelle; return; }
    const still = document.querySelector(`#live-${cssId(name)} .still`);
    if (still) still.src = urlVignette(name);
    bouton.textContent = t("camera.snapshot.saved");
    setTimeout(() => {
      if (bouton.isConnected && bouton.textContent === t("camera.snapshot.saved")) {
        bouton.textContent = libelle;
      }
    }, 3000);
    if ($("view").value === "pictures") chargerSnapshots();
  } catch (error) {
    alert(String(error));
    bouton.textContent = libelle;
  } finally {
    bouton.disabled = false;
  }
}

// Fonction dédiée plutôt que passer par load() : un appel après une prise
// manuelle (prendreSnapshot) ou à chaque bascule de vue (load()) ne doit pas
// redemander clips/vidéos ni réinitialiser leurs cases à cocher en attente
// (excludedStaged/supprimerStaged), pour rien.
async function chargerSnapshots() {
  const answer = await fetch("/api/snapshots");
  const result = await lireJSON(answer);
  snapshots = result.snapshots || [];
  if ($("view").value === "pictures") render();
}

async function supprimerSnapshot(fichier, bouton) {
  if (!confirm(t("pictures.delete.confirm"))) return;
  bouton.disabled = true;
  try {
    const answer = await fetch("/api/snapshot-supprimer", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ fichier }),
    });
    const result = await lireJSON(answer);
    if (result.error) { alert(result.error); return; }
    await chargerSnapshots();
  } finally {
    bouton.disabled = false;
  }
}

const CLIPS_PAR_PAGE = 50;
const TAILLES_PAGE_CLIPS = [25, 50, 100, 0];
const CLE_TAILLE_PAGE_CLIPS = "blink2video.clipsParPage";
let pageClips = 0;
// Les clips de la page affichée, ceux que cochent les cases « Cette page » (issue #40).
let trancheAffichee = [];
// La barre du haut (figée sous l'en-tête) prend de la place et n'intéresse pas tout le monde : une
// case du panneau Réglages la masque, propre à ce navigateur comme la taille des vignettes. Celle du
// bas de la liste reste, pour changer de page.
const CLE_BARRE_PAGINATION = "blink2video.barrePagination";
let barrePaginationHaute = (() => {
  try { return localStorage.getItem(CLE_BARRE_PAGINATION) !== "0"; } catch (erreur) { return true; }
})();
let clipsParPage = restaurerTaillePageClips();
let nettoyerLecteursClips = () => {};

// L'en-tête est figé en haut de la page, et la barre « Clips par page » se fige juste dessous :
// elle a besoin de sa hauteur réelle, qui change quand l'en-tête passe à la ligne (fenêtre
// étroite). Publiée en variable CSS (--entete-h), suivie quand l'en-tête change de taille.
(function suivreHauteurEntete() {
  const entete = document.querySelector("header");
  if (!entete) return;
  const publier = () => document.documentElement.style.setProperty("--entete-h", `${entete.offsetHeight}px`);
  publier();
  if (window.ResizeObserver) new ResizeObserver(publier).observe(entete);
  else window.addEventListener("resize", publier);
})();

function restaurerTaillePageClips() {
  try {
    const taille = Number(localStorage.getItem(CLE_TAILLE_PAGE_CLIPS) ?? CLIPS_PAR_PAGE);
    if (TAILLES_PAGE_CLIPS.includes(taille)) return taille;
  } catch (erreur) {}
  return CLIPS_PAR_PAGE;
}

function navigationClips(total, pages) {
  const selecteur = `<label>${h(t("clips.per.page"))}
    <select data-action="clip-page-size" data-direction="size">${TAILLES_PAGE_CLIPS.map((taille) => `<option value="${taille}" ${taille === clipsParPage ? "selected" : ""}>${taille || h(t("clips.all"))}</option>`).join("")}</select>
  </label>`;
  if (pages === 1) return total > CLIPS_PAR_PAGE ? `<div class="pagination">${selecteur}</div>` : "";
  return `<nav class="pagination" aria-label="${h(tf("clips.page", { page: pageClips + 1, pages, total }))}">
    ${selecteur}
    <button data-action="clip-page" data-page="0" data-direction="first" ${pageClips === 0 ? "disabled" : ""}>${h(t("clips.first"))}</button>
    <button data-action="clip-page" data-page="${pageClips - 1}" data-direction="previous" ${pageClips === 0 ? "disabled" : ""}>${h(t("clips.previous"))}</button>
    <span>${h(tf("clips.page", { page: pageClips + 1, pages, total }))}</span>
    <button data-action="clip-page" data-page="${pageClips + 1}" data-direction="next" ${pageClips === pages - 1 ? "disabled" : ""}>${h(t("clips.next"))}</button>
    <button data-action="clip-page" data-page="${pages - 1}" data-direction="last" ${pageClips === pages - 1 ? "disabled" : ""}>${h(t("clips.last"))}</button>
    <form data-action="clip-page-jump">
      <label>${h(t("clips.go.page"))} <input name="page" type="number" min="1" max="${pages}" step="1" value="${pageClips + 1}" inputmode="numeric" required></label>
      <button type="submit">${h(t("clips.go"))}</button>
    </form>
  </nav>`;
}

function changerPageClips(page, direction, taille = clipsParPage) {
  if (page === pageClips && taille === clipsParPage) return;
  pageClips = page;
  if (taille !== clipsParPage) {
    try { localStorage.setItem(CLE_TAILLE_PAGE_CLIPS, String(taille)); } catch (erreur) {}
  }
  clipsParPage = taille;
  renderClips();
  $("list").scrollIntoView({ block: "start" });
  const navigation = $("list").querySelector(".pagination");
  const controle = navigation?.querySelector(`[data-direction="${direction}"]:not(:disabled)`)
    || navigation?.querySelector('input[name="page"]');
  controle?.focus({ preventScroll: true });
}

function renderClips() {
  nettoyerLecteursClips();
  // Propre au genre affiché (clip ou direct) : data.clips mélange les deux
  // depuis le 2026-09-04, ce récapitulatif ne doit pas compter l'autre vue.
  const kindAttendu = $("view").value === "direct" ? "direct" : "clip";
  const genre = data.clips.filter((c) => c.kind === kindAttendu);
  const clips = visible();
  const taille = clipsParPage || Math.max(1, clips.length);
  const pages = Math.max(1, Math.ceil(clips.length / taille));
  pageClips = Math.max(0, Math.min(pageClips, pages - 1));
  // Pas de décompte ici : les clips sont sous les yeux, et trois nombres de
  // plus en haut de page ne disent rien qu'on cherchait.
  $("count").textContent = "";

  // À côté du résumé du filtre plutôt que dans la liste : un texte qui décrit
  // ce qui est affiché reste avec le reste de ce qui décrit le filtre, pas
  // mélangé aux résultats eux-mêmes qui défilent.
  // Une recherche dans les descriptions se rappelle ici aussi : le panneau
  // fermé, elle expliquerait sinon une liste vide sans rien en dire.
  const recherche = $("iaRecherche").value.trim();
  $("filtreCompte").textContent = [
    data.filtered ? tf("clips.window", { m: genre.length, total: data.total_known[kindAttendu] }) : "",
    recherche ? tf("filtre.ia.actif", { texte: recherche }) : "",
    $("iaInhabituels").checked ? t("filtre.ia.inhabituels") : "",
  ].filter(Boolean).join(" · ");

  if (!clips.length) {
    // Distinguer « rien ne correspond au filtre » de « rien n'a jamais été
    // récupéré » : dans le second cas, la cause la plus fréquente est l'absence
    // de clé USB sur le module, les enregistrements partant alors dans le cloud
    // de l'abonnement Blink, que cet outil ne lit pas. « Lancez blink2video
    // download » n'a plus sa place ici : avec la composition par défaut
    // (start), le téléchargement tourne déjà en arrière-plan, et le dire
    // dessus n'aidait qu'à confondre un premier utilisateur pile au moment
    // où la page est encore vide (vu en vrai, essai à froid).
    // "clips.none.ever" parle de téléchargement/clé USB, propre aux clips
    // de détection - sans objet pour un enregistrement du direct, qui a son
    // propre message ("direct.none.ever").
    $("list").innerHTML = genre.length
      ? `<p class="empty">${t("clips.none.filtered")}</p>`
      : `<p class="empty">${t(kindAttendu === "direct" ? "direct.none.ever" : "clips.none.ever")}</p>`;
    return;
  }
  const tranche = clips.slice(pageClips * taille, (pageClips + 1) * taille);
  const navigation = navigationClips(clips.length, pages);
  const days = [...new Set(tranche.map((c) => c.day))];
  trancheAffichee = tranche;
  $("list").innerHTML = (barrePaginationHaute ? navigation : "") + barreSelectionPage() + days.map((day) => `
    <h2>${h(day)}</h2>
    <div class="grid">${tranche.filter((c) => c.day === day).map(card).join("")}</div>
  `).join("") + navigation;
  majSelectionPage();
  preparerLecteursClips();
}

// « Grouper par » : le choix ne se pose que pour les journalières, et tant
// qu'aucune caméra n'est choisie. Avec une caméra, chaque jour n'aurait
// qu'une carte, seule sur sa ligne sous son propre titre (issue #37) : on
// retombe alors sur un seul groupe, où les journées se suivent en grille,
// chacune datée sur sa carte. Le choix reste enregistré et revient quand la
// caméra est décochée.
function regroupable(kind) {
  return kind === "daily" && !$("camera").value;
}

// Le choix « Grouper par » suit la caméra tant que le panneau du filtre est
// ouvert : décidé seulement au rendu, il n'apparaissait qu'après « Filtrer »
// puis une réouverture du panneau (issue #36, suite).
function majGroupBy() {
  $("groupBySection").hidden = !regroupable($("view").value);
}

function renderVideos(kind) {
  const items = (videos[kind] || [])
    .filter((v) => !$("camera").value || v.camera === $("camera").value)
    .filter((v) => !estMasquee(v.camera));
  const total = items.reduce((sum, v) => sum + v.duration, 0);
  $("count").textContent = items.length
    ? tf("videos.count", { n: items.length, duree: duration(total) })
    : "";
  if (!items.length) {
    $("list").innerHTML = `<p class="empty">${t("videos.none")}</p>`;
    return;
  }
  // Grouper par jour (issue #14) : toutes les cameras d'une meme
  // journaliere ensemble, sans avoir a rouvrir chaque camera pour
  // comparer un meme jour. label d'une journaliere est deja AAAA-MM-JJ
  // (nom_fichier = f"{day}_{camera}.mp4", merge_daily.py) : le tri
  // alphabetique EST le tri chronologique, pas besoin de le reparser.
  // N'a de sens que pour "daily" (render() cache le selecteur sinon) :
  // hebdomadaires/mensuelles n'ont qu'un seul fichier par periode et par
  // camera, un groupement par "jour" n'y changerait rien.
  const parJour = regroupable(kind) && $("groupBy").value === "day";
  const cles = parJour
    ? [...new Set(items.map((v) => v.label))].sort().reverse()
    : [...new Set(items.map((v) => v.camera))].sort(comparerNoms);
  const correspond = parJour
    ? (v, cle) => v.label === cle
    : (v, cle) => v.camera === cle;
  const titre = parJour ? (cle) => dateLocale(cle) : (cle) => cle;
  $("list").innerHTML = cles.map((cle) => `
    <h2>${h(titre(cle))}</h2>
    <div class="grid wide">
      ${items.filter((v) => correspond(v, cle))
        .sort((a, b) => parJour ? comparerNoms(a.camera, b.camera) : 0)
        .map((v) => videoCard(v, parJour)).join("")}
    </div>
  `).join("");
}

// Le nom du fichier porte l'horodatage UTC (déclencherSnapshot, serve.py) :
// pas de champ séparé à demander, juste le reformater pour l'affichage.
function dateSnapshot(horodatage) {
  const m = horodatage.match(/^(\d{4}-\d{2}-\d{2})_(\d{2})-(\d{2})-(\d{2})Z_/);
  if (!m) return horodatage;
  return new Date(`${m[1]}T${m[2]}:${m[3]}:${m[4]}Z`).toLocaleString();
}

// label d'une journaliere est AAAA-MM-JJ (voir renderVideos) : sans heure,
// interpreter en UTC minuit puis reformater en date locale evite qu'un
// fuseau a l'ouest de UTC ne fasse glisser l'affichage sur la veille.
function dateLocale(jour) {
  const m = jour.match(/^(\d{4})-(\d{2})-(\d{2})$/);
  if (!m) return jour;
  return new Date(`${jour}T00:00:00Z`).toLocaleDateString(undefined, { timeZone: "UTC" });
}

function renderPictures() {
  const items = snapshots.filter((s) => (!$("camera").value || s.camera === $("camera").value)
    && !estMasquee(s.camera));
  $("count").textContent = items.length ? tf("pictures.count", { n: items.length }) : "";
  if (!items.length) {
    $("list").innerHTML = `<p class="empty">${t("pictures.none")}</p>`;
    return;
  }
  const cameras = [...new Set(items.map((s) => s.camera))].sort(comparerNoms);
  $("list").innerHTML = cameras.map((camera) => `
    <h2>${h(camera)}</h2>
    <div class="grid">
      ${items.filter((s) => s.camera === camera).map(pictureCard).join("")}
    </div>
  `).join("");
}

function pictureCard(s) {
  const media = avecJeton(`/snapshot/${encodeURI(s.fichier)}`);
  return `<div class="card">
    <img class="snapshot" loading="lazy" src="${h(media)}" alt="">
    <div class="meta">
      <div class="time">${h(dateSnapshot(s.horodatage))}</div>
      <a class="act" href="${h(media)}" download>${h(t("videos.download"))}</a>
      <button class="act grouped" title="${h(t("pictures.delete.title"))}"
              data-action="delete-snapshot" data-fichier="${h(s.fichier)}">${h(t("pictures.delete"))}</button>
    </div>
  </div>`;
}

function videoCard(v, parJour = false) {
  const url = `${v.kind}/${encodeURI(v.path)}`;
  const media = avecJeton(`/media/${url}`);
  const poster = avecJeton(`/thumb/${url}`);
  // Groupe par jour (issue #14) : le h2 porte deja la date, repeter le
  // meme label sur chaque carte n'apprendrait rien - la camera, elle,
  // n'apparait plus nulle part ailleurs dans ce mode.
  return `<div class="card">
    <video preload="none" controls playsinline
           poster="${h(poster)}" src="${h(media)}"></video>
    <div class="meta">
      <div>
        <div class="time">${h(parJour ? v.camera : v.label)}</div>
        <div class="sub">${h(duration(v.duration))}</div>
      </div>
      <a class="act" href="${h(media)}" download>${h(t("videos.download"))}</a>
    </div>
  </div>`;
}

function preparerLecteursClips() {
  const liste = $("list");
  const disponibles = [];
  const etats = new Map([...liste.querySelectorAll(".clip-player")].map((zone) =>
    [zone, { zone, proche: false, video: null, lecture: null }]));

  function liberer(etat, forcer = false) {
    const video = etat.video;
    if (!video || (!forcer && (etat.proche || !video.paused
        || etat.zone.contains(document.activeElement)
        || document.pictureInPictureElement === video
        || etat.zone.contains(document.fullscreenElement)))) return;
    etat.lecture = {
      temps: video.readyState ? video.currentTime : (etat.lecture?.temps || 0),
      volume: video.volume, muet: video.muted, vitesse: video.playbackRate, boucle: video.loop,
    };
    etat.video = null;
    etat.evenements.abort();
    video.pause();
    video.removeAttribute("src");
    video.removeAttribute("poster");
    video.load();
    video.remove();
    if (!forcer) disponibles.push(video);
    etat.zone.tabIndex = 0;
  }

  function creer(etat) {
    if (etat.video) return etat.video;
    const video = disponibles.pop() || document.createElement("video");
    etat.video = video;
    etat.evenements = new AbortController();
    const { signal } = etat.evenements;
    video.preload = "none";
    video.controls = true;
    video.playsInline = true;
    video.poster = etat.zone.dataset.poster;
    video.src = etat.zone.dataset.src;
    video.setAttribute("aria-label", etat.zone.getAttribute("aria-label"));
    const lecture = etat.lecture;
    video.volume = lecture?.volume ?? 1;
    video.muted = lecture?.muet ?? false;
    video.playbackRate = lecture?.vitesse ?? 1;
    video.loop = lecture?.boucle ?? false;
    if (lecture) {
      video.addEventListener("loadedmetadata", () => { video.currentTime = lecture.temps; }, { once: true, signal });
    }
    video.addEventListener("pause", () => liberer(etat), { signal });
    video.addEventListener("leavepictureinpicture", () => liberer(etat), { signal });
    video.addEventListener("fullscreenchange", () => liberer(etat), { signal });
    etat.zone.append(video);
    etat.zone.tabIndex = -1;
    return video;
  }

  const observation = new IntersectionObserver((entrees) => {
    for (const entree of entrees) {
      const etat = etats.get(entree.target);
      etat.proche = entree.isIntersecting;
      if (etat.proche) creer(etat);
      else liberer(etat);
    }
  }, { rootMargin: "600px 0px" });
  const focus = (event) => {
    const etat = etats.get(event.target.closest(".clip-player"));
    if (etat && event.target === etat.zone) creer(etat).focus({ preventScroll: true });
  };
  const quitterFocus = (event) => {
    const etat = etats.get(event.target.closest(".clip-player"));
    if (etat) queueMicrotask(() => liberer(etat));
  };
  liste.addEventListener("focusin", focus);
  liste.addEventListener("focusout", quitterFocus);
  for (const zone of etats.keys()) observation.observe(zone);
  nettoyerLecteursClips = () => {
    observation.disconnect();
    observation.takeRecords();
    liste.removeEventListener("focusin", focus);
    liste.removeEventListener("focusout", quitterFocus);
    for (const etat of etats.values()) liberer(etat, true);
    disponibles.length = 0;
    nettoyerLecteursClips = () => {};
  };
}

// Une carte ne propose « Supprimer » que si le clip est encore à sa source et
// que la caméra ne le supprime pas déjà d'elle-même après téléchargement.
function suppressionProposee(c) {
  return !c.sourceDeleted
    && !(c.kind === "clip" && (data.suppressionAuto || []).includes(c.cameraKey));
}

// « Cette page » (issue #40, demandé par rmoosreiner) : cocher d'un geste
// toutes les cartes de la page affichée, plutôt que cinquante cases une à
// une. Rien de plus qu'un raccourci vers les cases des cartes : la
// suppression attend toujours Appliquer et sa confirmation. La page seule,
// pas tout le filtre : on coche ce qu'on a sous les yeux, jamais des clips
// qu'on n'a pas vus.
function casesPage() {
  return [
    ["stage-page-exclusion", "stage-exclusion", "excludedStaged", trancheAffichee],
    ["stage-page-suppression", "stage-suppression", "supprimerStaged",
     trancheAffichee.filter(suppressionProposee)],
  ];
}

function barreSelectionPage() {
  if (!trancheAffichee.length) return "";
  const [, [, , , supprimables]] = casesPage();
  return `<div class="selectionPage">
    <span>${h(t("selection.page"))}</span>
    <label class="act" title="${h(t("selection.page.discard.title"))}">
      <input type="checkbox" data-action="stage-page-exclusion">
      ${h(t("selection.page.discard"))}
    </label>
    ${supprimables.length ? `
    <label class="act" title="${h(t("selection.page.delete.title"))}">
      <input type="checkbox" data-action="stage-page-suppression">
      ${h(t("selection.page.delete"))}
    </label>` : ""}
  </div>`;
}

// Cochée quand toute la page l'est, à moitié (indeterminate) quand une partie
// seulement : l'état se lit sur la case sans compter les cartes.
function majSelectionPage() {
  for (const [action, , champ, clips] of casesPage()) {
    const caseMaitre = $("list").querySelector(`[data-action="${action}"]`);
    if (!caseMaitre) continue;
    const n = clips.filter((c) => c[champ]).length;
    caseMaitre.checked = n > 0 && n === clips.length;
    caseMaitre.indeterminate = n > 0 && n < clips.length;
  }
}

// Coche les cases des cartes sans repeindre la liste : un rendu complet
// détruirait les lecteurs vidéo de la page.
function stagerPage(action, coche) {
  const [, actionCarte, champ, clips] = casesPage().find(([a]) => a === action);
  for (const c of clips) c[champ] = coche;
  for (const caseCarte of $("list").querySelectorAll(`input[data-action="${actionCarte}"]`)) {
    const clip = clips.find((c) => c.identity === caseCarte.dataset.identity);
    if (clip) caseCarte.checked = coche;
  }
  majBoutonAppliquer();
  majSelectionPage();
}

// Heure d'un clip selon le réglage « Format de l'heure » (issue #160) : le
// même que celui de l'heure incrustée, 12 h avec AM/PM comme son exemple
// (02:05:09 PM). Le serveur envoie toujours HH:MM:SS, qui lui sert à trier.
function heureAffichee(hms) {
  if (data.clock !== "12h") return hms;
  const m = /^(\d{1,2}):(\d{2}):(\d{2})$/.exec(String(hms || ""));
  if (!m) return hms;
  const heure = Number(m[1]);
  const douze = String(heure % 12 || 12).padStart(2, "0");
  return `${douze}:${m[2]}:${m[3]} ${heure < 12 ? "AM" : "PM"}`;
}

function card(c) {
  const [an, mois, jour] = c.day.split("-");
  const ligne = [c.camera, duration(c.duration), `${jour}/${mois}/${an}`, heureAffichee(c.time),
                 c.model].filter(Boolean).join(" · ");
  // c.kind ("clip" ou "direct") choisit le préfixe d'URL : resolve_media()
  // (serve.py) route chacun vers sa propre racine disque, mêmes routes
  // /media|thumb/<kind>/<identity> pour les deux (2026-09-04, même
  // présentation demandée pour les enregistrements du direct).
  const inhabituel = c.ai?.unusual === true;
  const ia = c.ai && (c.ai.short || inhabituel)
    ? `<div class="ia" title="${h([c.ai.full, inhabituel ? c.ai.unusual_description : ""].filter(Boolean).join("\n"))}">${
        inhabituel ? `<span class="inhabituel">${h(t("clip.ia.unusual"))}</span>` : ""}${h(c.ai.short || "")}</div>`
    : "";
  return `<div class="card ${c.excluded ? "out" : ""} ${inhabituel ? "inhabituel" : ""}">
    <div class="clip-player" tabindex="0" aria-label="${h(ligne)}"
         data-poster="${h(avecJeton(`/thumb/${c.kind}/${encodeURI(c.identity)}`))}"
         data-src="${h(avecJeton(`/media/${c.kind}/${encodeURI(c.identity)}`))}"></div>
    <div class="meta">
      <div class="time line">${h(ligne)}</div>
      <label class="act" title="${h(t("clip.discard.title"))}">
        <input type="checkbox" ${c.excludedStaged ? "checked" : ""}
               data-action="stage-exclusion" data-identity="${h(c.identity)}">
        ${h(t("clip.discard"))}
      </label>
      ${!suppressionProposee(c) ? "" : `
      <label class="act" title="${h(t("clip.deleteSource.title"))}">
        <input type="checkbox" ${c.supprimerStaged ? "checked" : ""}
               data-action="stage-suppression" data-identity="${h(c.identity)}">
        ${h(t("clip.deleteSource"))}
      </label>`}
    </div>
    ${ia}
  </div>`;
}

// Le filtre (caméra + période + « Grouper par ») survit d'une visite à
// l'autre : quelqu'un qui ne veut voir que les clips de la semaine ne doit
// pas refaire ce choix à chaque ouverture de la page. Défaut « tout
// l'historique » tant que rien n'a jamais été choisi (constaté en réel,
// 2026-08-27). « Grouper par » revenait à sa valeur par défaut à chaque
// rechargement, donc à chaque redémarrage de blink2video (issue #36).
const CLE_FILTRE = "blink2video.filtre";
const GROUPEMENTS = ["camera", "day"];

function sauvegarderFiltre() {
  try {
    localStorage.setItem(CLE_FILTRE, JSON.stringify(
      { camera: $("camera").value, plage: plageClips, groupBy: $("groupBy").value }));
  } catch (erreur) { /* stockage indisponible (navigation privée…) : tant pis */ }
}

// Le <select> de « Grouper par » a ses options dès le HTML (à l'inverse de
// celui des caméras, rempli plus tard) : le choix retenu se pose tout de
// suite, avant le premier rendu.
function restaurerGroupement(filtre) {
  if (filtre && GROUPEMENTS.includes(filtre.groupBy)) $("groupBy").value = filtre.groupBy;
}

function restaurerFiltre() {
  try {
    const brut = localStorage.getItem(CLE_FILTRE);
    return brut ? JSON.parse(brut) : null;
  } catch (erreur) {
    return null;
  }
}

const _filtrePersiste = restaurerFiltre();
let plageClips = _filtrePersiste?.plage || { preset: "all" };
restaurerGroupement(_filtrePersiste);
// Choix en cours dans le panneau, appliqué seulement au clic sur Filtrer -
// tant qu'aucun préréglage ni plage personnalisée n'a été retouché dans
// cette ouverture du panneau, Filtrer ne fait que reprendre plageClips.
let plageEnAttente = null;
// La caméra restaurée ne peut être posée qu'une fois la vraie liste connue
// (premier fill(), voir load()) : un <select> vide ignore toute valeur qu'on
// lui donne avant d'avoir ses <option>.
let _filtreCameraAppliquee = false;

function paramsPourPlage() {
  const params = new URLSearchParams();
  if (plageClips.preset === "all") params.set("all", "1");
  else if (plageClips.preset) params.set("preset", plageClips.preset);
  else {
    if (plageClips.depuis) params.set("depuis", plageClips.depuis);
    if (plageClips.jusqua) params.set("jusqua", plageClips.jusqua);
  }
  const s = params.toString();
  return s ? `?${s}` : "";
}

// Deux load() peuvent se chevaucher (clics rapprochés entre préréglages, ou
// un load() de fond pendant qu'un autre tourne encore) : sans annulation de
// celui d'avant, une requête plus lente mais lancée plus tôt (souvent celle
// du chargement initial, sur « ce mois-ci ») pouvait répondre après une plus
// rapide et réappliquer des données périmées par-dessus - la sélection
// paraissait alors bloquée sur ce mois-ci, ou la grille rendait deux fois
// coup sur coup (clignotement). AbortController est le mécanisme standard
// pour ça, pas une invention locale (constaté en réel, 2026-08-27).
let __chargementEnCours = null;

async function load() {
  __chargementEnCours?.abort();
  const controleur = new AbortController();
  __chargementEnCours = controleur;
  let nouvellesDonnees, nouvellesVideos;
  try {
    const [answer, videoAnswer] = await Promise.all([
      fetch(`/api/clips${paramsPourPlage()}`, { signal: controleur.signal }),
      fetch("/api/videos", { signal: controleur.signal }),
    ]);
    // La lecture des corps aussi : l'annulation peut tomber après les
    // en-têtes, pendant la lecture, et l'AbortError s'échappait alors en
    // rejet non traité (deux changements de vue rapprochés, vu par le test
    // de la page dans un vrai navigateur, 2026-10-12).
    nouvellesDonnees = await lireJSON(answer);
    nouvellesVideos = await lireJSON(videoAnswer);
  } catch (erreur) {
    if (erreur.name === "AbortError") return; // une requête plus récente a pris le relais
    throw erreur;
  }
  data = nouvellesDonnees;
  videos = nouvellesVideos;
  if (data.error) { $("log").style.display = "block"; $("log").textContent = data.error; return; }
  // État de la sélection : à zéro à chaque rechargement, il reflète l'état
  // réel qu'on vient de relire, pas une intention encore en attente.
  for (const c of data.clips || []) {
    c.excludedStaged = c.excluded;
    c.supprimerStaged = false;
  }
  // Le nom seul : le modèle n'apparaissait ici que pour les caméras déjà vues
  // en direct, et sous son code interne (hawk, sedona, lotus) quand Blink n'en
  // donne pas le nom (issue #37). Il reste sur la carte de la caméra.
  fill($("camera"), camerasConnues(), t("filter.allcameras"));
  // La caméra restaurée ne peut être posée qu'une fois ; les fois suivantes,
  // fill() a déjà de quoi préserver seul la sélection en cours (voir sa
  // propre note sur `kept`).
  if (!_filtreCameraAppliquee) {
    _filtreCameraAppliquee = true;
    if (_filtrePersiste?.camera && data.cameras.includes(_filtrePersiste.camera)) {
      $("camera").value = _filtrePersiste.camera;
    }
  }
  render();
  majBoutonAppliquer();
  chargerSnapshots();
}

// Un préréglage suffit à retrouver un incident récent (aujourd'hui, cette
// semaine…) ; la plage personnalisée, elle, vise une période précise à
// l'heure près, pour ne pas défiler tout l'historique d'une caméra toujours
// armée (signalé sur Reddit, 2026-08-27). Ni l'un ni l'autre ne s'applique
// tant que Filtrer n'a pas été cliqué : choisir un préréglage puis se
// raviser pour une caméra ne doit pas déjà avoir rechargé la grille une
// première fois pour rien.
function choisirPreset(nom) {
  plageEnAttente = { preset: nom };
  $("rangeFrom").value = ""; $("rangeTo").value = "";
  for (const bouton of document.querySelectorAll("#filtre .presets button")) {
    bouton.classList.toggle("primary", bouton.dataset.preset === nom);
  }
}

function choisirPlagePersonnalisee() {
  const depuis = $("rangeFrom").value, jusqua = $("rangeTo").value;
  plageEnAttente = (depuis || jusqua) ? { depuis, jusqua } : null;
  for (const bouton of document.querySelectorAll("#filtre .presets button")) {
    bouton.classList.remove("primary");
  }
}

function ouvrirFiltre() {
  plageEnAttente = null;
  for (const bouton of document.querySelectorAll("#filtre .presets button")) {
    bouton.classList.toggle("primary", bouton.dataset.preset === plageClips.preset);
  }
  $("rangeFrom").value = plageClips.depuis || "";
  $("rangeTo").value = plageClips.jusqua || "";
  majGroupBy();
  $("filtre").showModal();
}

async function appliquerFiltre() {
  pageClips = 0;
  if (plageEnAttente) plageClips = plageEnAttente;
  sauvegarderFiltre();
  $("filtre").close();
  // Pas de message de chargement intermédiaire : /api/clips répond en
  // quelques millisecondes en local, trop vite pour se lire comme un
  // chargement - seulement comme un clignotement de toute la grille à
  // chaque changement de filtre (constaté en réel, 2026-08-27).
  await load();
}

// Une plage personnalisée affiche les dates réellement choisies plutôt
// qu'un « Période personnalisée » générique : c'est justement pour cibler
// une période précise qu'on l'a choisie, autant la voir sans rouvrir le
// panneau.
function libellePlagePersonnalisee() {
  const formater = (v) => {
    if (!v) return null;
    const [date, heure] = v.split("T");
    const [, mois, jour] = date.split("-");
    return `${jour}/${mois} ${heure || "00:00"}`;
  };
  const depuis = formater(plageClips.depuis);
  const jusqua = formater(plageClips.jusqua);
  if (depuis && jusqua) return `${depuis} → ${jusqua}`;
  if (depuis) return tf("range.custom.depuis", { v: depuis });
  if (jusqua) return tf("range.custom.jusqua", { v: jusqua });
  return t("range.custom");
}

// Résumé affiché dans l'en-tête à côté du bouton Filtre, pour savoir ce qui
// est actif sans rouvrir le panneau. La caméra y figure toujours, y compris
// le défaut silencieux « toutes caméras » - même logique que la période,
// déjà affichée même sur son propre défaut (« tout l'historique ») : les
// deux disent la vérité sur ce qui est montré, jamais seulement ce qui
// restreint quelque chose.
function resumeFiltre() {
  const morceaux = [];
  const option = $("camera").selectedOptions[0];
  morceaux.push(option ? option.textContent : t("filter.allcameras"));
  if ($("view").value === "clips" || $("view").value === "direct") {
    morceaux.push(plageClips.preset ? t(`range.${plageClips.preset}`) : libellePlagePersonnalisee());
  }
  return morceaux.join(" · ");
}

// Écarter et Supprimer sont des cases, pas des actions immédiates : coup par
// coup, la suppression USB paierait à chaque clic le délai de régénération
// du manifeste par le Sync Module (jusqu'à une minute, voir AUDIT 28.73/75).
// Le bouton Appliquer traite tout le lot en un seul appel, une seule lecture
// de manifeste par Sync Module concerné plutôt qu'une par clip.
function stagerExclusion(identity, coche) {
  const clip = data.clips.find((c) => c.identity === identity);
  if (clip) clip.excludedStaged = coche;
  majBoutonAppliquer();
}

function stagerSuppression(identity, coche) {
  const clip = data.clips.find((c) => c.identity === identity);
  if (clip) clip.supprimerStaged = coche;
  majBoutonAppliquer();
}

function calculerSelection() {
  const exclure = [], inclure = [], supprimer = [];
  for (const c of data.clips || []) {
    if (!!c.excludedStaged !== !!c.excluded) (c.excludedStaged ? exclure : inclure).push(c.identity);
    if (c.supprimerStaged && !c.sourceDeleted) supprimer.push(c.identity);
  }
  return { exclure, inclure, supprimer };
}

function majBoutonAppliquer() {
  const bouton = $("applyButton");
  if (!bouton) return;
  const { exclure, inclure, supprimer } = calculerSelection();
  const n = exclure.length + inclure.length + supprimer.length;
  bouton.hidden = n === 0;
  bouton.textContent = tf("selection.apply", { n });
}

async function appliquerSelection() {
  const { exclure, inclure, supprimer } = calculerSelection();
  if (!exclure.length && !inclure.length && !supprimer.length) return;
  if (supprimer.length && !confirm(tf("selection.confirm.suppression", { n: supprimer.length }))) return;
  const bouton = $("applyButton");
  bouton.disabled = true;
  bouton.textContent = t("clip.deleteSource.pending");
  try {
    const reponse = await fetch("/api/appliquer-selection", { method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ exclure, inclure, supprimer }) });
    const resultat = await lireJSON(reponse);
    if (resultat.error) { alert(resultat.error); return; }
    // Écarter/Réintégrer : mise à jour optimiste, comme l'ancien toggle()
    // (AUDIT 28.33/28.75). Le registre s'écrit en tâche de fond côté
    // serveur pour ne jamais bloquer la réponse ; la relire tout de suite
    // ici la course parfois, avant que l'écriture n'ait fini (constaté par
    // Nico : « les écartés restent présents » jusqu'à un F5 manuel).
    for (const identity of exclure) {
      const clip = data.clips.find((c) => c.identity === identity);
      if (clip) { clip.excluded = true; clip.excludedStaged = true; }
    }
    for (const identity of inclure) {
      const clip = data.clips.find((c) => c.identity === identity);
      if (clip) { clip.excluded = false; clip.excludedStaged = false; }
    }
    // Supprimer : l'appel était synchrone côté serveur, le résultat est
    // donc fiable tout de suite, pas une supposition.
    let echecs = 0;
    for (const [identity, statut] of Object.entries(resultat.resultats || {})) {
      const clip = data.clips.find((c) => c.identity === identity);
      if (statut === "supprime" || statut === "deja_absent") {
        if (clip) { clip.sourceDeleted = true; clip.supprimerStaged = false; }
      } else {
        echecs++;
      }
    }
    if (echecs) alert(tf("selection.partial", { n: echecs }));
    render();
  } catch (erreur) {
    alert(String(erreur));
  } finally {
    bouton.disabled = false;
    majBoutonAppliquer();
  }
}

// --- connexion Blink -------------------------------------------------------
// Le serveur garde la session Blink ouverte entre les deux requêtes : la page
// n'a qu'à poser les questions dans l'ordre où il les réclame.
let authResolve = null;

function showAuth(stage, message) {
  $("authError").textContent = message || "";
  const code = stage === "2fa";
  $("authCreds").hidden = code;
  $("authCode").hidden = !code;
  $("authTitle").textContent = code ? t("auth.title.2fa") : t("auth.title");
  $("authHint").textContent = code ? t("auth.hint.2fa") : t("auth.hint");
  $("authOk").textContent = code ? t("auth.validate") : t("auth.ok");
  if (!$("auth").open) $("auth").showModal();
  (code ? $("code") : $("user")).focus();
}

function authenticate() {
  return new Promise((resolve) => {
    authResolve = resolve;
    showAuth("creds", "");
  });
}

$("passToggle").onclick = () => {
  const masque = $("pass").type === "password";
  $("pass").type = masque ? "text" : "password";
  $("passToggle").textContent = t(masque ? "auth.hide" : "auth.show");
  $("passToggle").setAttribute("aria-label", t(masque ? "auth.hide.aria" : "auth.show.aria"));
};

$("authCancel").onclick = () => {
  $("auth").close();
  if (authResolve) { authResolve(false); authResolve = null; }
};

$("authOk").onclick = async () => {
  const code = !$("authCode").hidden;
  $("authOk").disabled = true;
  $("authError").textContent = t("auth.connecting");
  const body = code
    ? { code: $("code").value }
    : { username: $("user").value, password: $("pass").value };
  let result;
  try {
    const answer = await fetch(code ? "/api/2fa" : "/api/login", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    result = await lireJSON(answer);
  } catch (error) {
    result = { status: "error", message: String(error) };
  }
  $("authOk").disabled = false;
  $("pass").value = "";
  if (result.status === "ok") {
    $("auth").close();
    $("code").value = "";
    // ?login=1 n'a servi qu'à ouvrir ce dialogue au premier lancement ; le
    // laisser dans l'adresse referait apparaître la connexion à chaque
    // actualisation ou depuis un signet, alors que la session est valide.
    const parametres = new URLSearchParams(location.search);
    if (parametres.get("login") === "1") {
      parametres.delete("login");
      const suite = parametres.toString();
      history.replaceState(null, "", location.pathname + (suite ? `?${suite}` : ""));
    }
    if (authResolve) { authResolve(true); authResolve = null; }
  } else if (result.status === "2fa") {
    $("code").value = "";
    showAuth("2fa", "");
  } else {
    showAuth(code ? "2fa" : "creds", result.message || t("auth.failed"));
  }
};

$("refresh").onclick = async () => {
  const status = await lireJSON(await fetch("/api/status"));
  if (!status.authenticated && !(await authenticate())) return;
  if (status.initial_setup) {
    await ouvrirReglages(true);
    return;
  }

  const button = $("refresh");
  button.disabled = true;
  actualisationLocale = true;
  $("log").style.display = "block";
  $("log").textContent = "";
  $("work").classList.add("on");
  let label = t("refresh.starting");
  $("phase").textContent = label;
  $("bar").removeAttribute("value");   // barre indéterminée tant qu'on ne sait pas

  const source = new EventSource(avecJeton("/api/refresh"));
  source.onmessage = (message) => {
    const event = JSON.parse(message.data);
    if (event.phase) {
      label = event.phase_key === "phase.usb_section"
        ? libellePhase(event.phase_key, event.phase, { hub: event.phase_hub })
        : libellePhase(event.phase_key, event.phase);
      $("phase").textContent = label;
      $("bar").removeAttribute("value");
    }
    if (event.progress) {
      // done est fractionnaire : la partie entière compte les clips terminés,
      // la décimale l'avancement dans le clip en cours. La barre est donc
      // continue au lieu de sauter d'un cran par clip.
      const p = event.progress;
      $("bar").max = p.total;
      $("bar").value = p.done;
      const current = Math.min(Math.floor(p.done) + 1, p.total);
      $("phase").textContent =
        `${label} ${current}/${p.total} (${Math.round((p.done / p.total) * 100)} %)`;
    }
    if (event.line !== undefined) {
      $("log").textContent += event.line + "\n";
      $("log").scrollTop = $("log").scrollHeight;
    }
    if (event.done) {
      // Sans close(), EventSource se reconnecte tout seul et relancerait
      // l'actualisation en boucle.
      source.close();
      $("work").classList.remove("on");
      button.disabled = false;
      actualisationLocale = false;
      if (!event.ok) $("phase").textContent = t("refresh.errors");
      load();
      // « Actualiser » ne rapatriait que les clips : la batterie, la
      // température et le signal de chaque caméra restaient sur leur
      // dernière lecture, parfois vieille de plusieurs jours, tant qu'on
      // n'ouvrait pas soi-même l'onglet Direct (bug vécu en vrai : une
      // caméra affichait une mesure ancienne jusqu'à un rafraîchissement
      // manuel depuis l'appli officielle). loadSystem(true) force le même
      // passage que cette appli fait de son côté (blink.refresh(force=True),
      // qui relit vraiment chaque caméra, pas seulement le résumé du
      // compte - voir system_state() côté serveur).
      rafraichirVignettes = true;
      loadSystem(true);
    }
  };
  source.onerror = () => {
    source.close();
    $("work").classList.remove("on");
    button.disabled = false;
    actualisationLocale = false;
    $("log").textContent += t("refresh.disconnected");
  };
};

$("showOut").onchange = () => { pageClips = 0; render(); };
// Effet immédiat, comme « Voir les clips écartés » : la liste se resserre
// pendant la frappe, sans passer par « Filtrer » (issue #181).
$("iaRecherche").oninput = () => { pageClips = 0; render(); };
$("iaInhabituels").onchange = () => { pageClips = 0; render(); };
$("showHidden").onchange = () => {
  montrerMasquees = $("showHidden").checked;
  pageClips = 0;
  fill($("camera"), camerasConnues(), t("filter.allcameras"));
  render();
};
$("barrePagination").onchange = () => {
  barrePaginationHaute = $("barrePagination").checked;
  try { localStorage.setItem(CLE_BARRE_PAGINATION, barrePaginationHaute ? "1" : "0"); } catch (erreur) {}
  render();
};
$("uniteTemperature").onchange = () => {
  uniteTemperature = $("uniteTemperature").value === "F" ? "F" : "C";
  try { localStorage.setItem(CLE_UNITE_TEMPERATURE, uniteTemperature); } catch (erreur) {}
  render();
};
$("tailleCartes").onchange = () => {
  tailleCartes = $("tailleCartes").value;
  try { localStorage.setItem(CLE_TAILLE_CARTES, tailleCartes); } catch (erreur) {}
  appliquerTailleCartes();
};
majCaseMasquees();
// "view" a besoin de données fraîches, pas juste d'un nouveau rendu de ce qui
// est déjà en mémoire : Clips, Clips Directs, Journalières, Hebdomadaires,
// Mensuelles peuvent tous avoir changé pendant que l'onglet restait ouvert
// (bouton d'enregistrement, téléchargement de fond...) sans qu'/api/clips ou
// /api/videos n'aient jamais été redemandés depuis (constaté en réel,
// 2026-09-04 : direct enregistré, invisible dans Clips Directs jusqu'à un
// rechargement complet de la page). "live" n'en a pas besoin, il lit
// `system` (loadSystem), jamais `data`/`videos`.
// La dernière vue choisie, retenue par navigateur plutôt qu'une vue par
// défaut unique (issue #40) : l'écran mural rouvre le direct, le navigateur du
// bureau les clips. Inconnue ou absente : les clips, comme avant.
const CLE_VUE = "blink2video.vue";

function restaurerVue() {
  let vue = null;
  try { vue = localStorage.getItem(CLE_VUE); } catch (erreur) { /* stockage indisponible */ }
  return [...$("view").options].some((o) => o.value === vue) ? vue : "clips";
}

function memoriserVue(vue) {
  try { localStorage.setItem(CLE_VUE, vue); } catch (erreur) { /* stockage indisponible */ }
}

$("view").onchange = () => {
  pageClips = 0;
  memoriserVue($("view").value);
  if ($("view").value === "live") {
    rafraichirVignettes = true;
    render();
    return;
  }
  // Quitter Direct retire ses vidéos du DOM : fermer aussi les sessions
  // et les réveils en attente avant de reconstruire une autre vue.
  for (const name of nomsDirectsActifs()) stopWatch(name);
  load();
};
// Seule cette ligne de texte se met à jour d'elle-même : elle sert précisément
// à repérer une boucle arrêtée, ce qu'on ne verrait pas en regardant des clips
// qui, eux, ne changent plus.
// Un worker automatique peut commencer à n'importe quel moment. La sonde
// dédiée ne lit que .blink_travail.json : trois secondes en permanence restent
// légères, même sous Windows 7. Le bilan plus coûteux (registre + passages +
// mise à jour) conserve, lui, sa cadence d'une minute.
etatDuTravail();
(function veillerTravail() {
  setTimeout(async () => {
    await etatDuTravail();
    veillerTravail();
  }, 3000);
})();
(function veillerPassages() {
  setTimeout(async () => {
    await heuresDePassage();
    veillerPassages();
  }, 60000);
})();
$("auto").checked = localStorage.getItem("auto") === "1";
$("auto").onchange = () => {
  localStorage.setItem("auto", $("auto").checked ? "1" : "0");
  heuresDePassage();
};
// Reflète l'état réel du système (fichier de démarrage présent ou non), pas
// une préférence mémorisée côté page : deux installations d'un même profil
// navigateur ne doivent pas se faire croire l'état de l'autre.
fetch("/api/autostart").then(lireJSON).then((etat) => {
  $("autostart").checked = !!etat.actif;
}).catch(() => {});
$("autostart").onchange = async () => {
  const voulu = $("autostart").checked;
  $("autostart").disabled = true;
  try {
    const reponse = await fetch("/api/autostart", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ actif: voulu }),
    });
    const etat = await lireJSON(reponse);
    if (etat.error) alert(etat.error);
    $("autostart").checked = !!etat.actif;
  } catch (error) {
    alert(String(error));
    $("autostart").checked = !voulu;
  } finally {
    $("autostart").disabled = false;
  }
};

let portActuel = null;   // relu à chaque ouverture, comparé à l'envoi
// Conservation par catégorie (issue #120) : champ de la page, réglage serveur.
const CHAMPS_CONSERVATION = [
  ["conservationClips", "conservation_clips"], ["conservationJour", "conservation_jour"],
  ["conservationSemaine", "conservation_semaine"], ["conservationMois", "conservation_mois"],
  ["conservationDirects", "conservation_directs"], ["conservationPhotos", "conservation_photos"],
];

function afficherFormulaireReglages(reglages) {
  $("usbMinutes").value = reglages.usb_minutes;
  $("cloudMinutes").value = reglages.cloud_minutes;
  $("port").value = reglages.port;
  portActuel = reglages.port;
  $("storageDir").value = reglages.storage_dir;
  $("trustedHost").value = reglages.trusted_host || "";
  $("webhookNotifUrl").value = reglages.webhook_notif_url || "";
  $("headerTitle").value = reglages.header_title || "";
  $("headerIcon").value = reglages.header_icon || "";
  $("liveAutoStopSeconds").value = reglages.live_auto_stop_seconds || "";
  for (const [id, champ] of CHAMPS_CONSERVATION) $(id).value = reglages[champ] || "";
  $("timestamp").checked = reglages.timestamp;
  $("fontSize").value = reglages.font_size ?? "";
  $("fontColor").value = reglages.font_color;
  $("boxOpacity").value = reglages.box_opacity;
  $("clock").value = reglages.clock || "24h";
  appliquerDependanceTimestamp();
  remplirFuseaux(reglages.timezone);
  signalerFuseauNavigateur();
  $("liveProtocol").value = reglages.live_protocol;
  $("cameraAudioEnabled").checked = reglages.camera_audio_enabled ?? false;
  $("cameraAudioTrack").value = reglages.camera_audio_track ?? 0;
  appliquerDependanceAudio();
  $("mergeJour").checked = reglages.merge_jour;
  $("mergeSemaine").checked = reglages.merge_semaine;
  $("mergeMois").checked = reglages.merge_mois;
  appliquerDependanceMergeJour();
  $("downloadAuto").checked = reglages.download_auto;
  appliquerDependanceDownloadAuto();
  afficherUrlWebhook(reglages.webhook_token);
}

// NOM_CAMERA reste un espace réservé littéral : l'utilisateur le remplace
// lui-même dans la configuration de son automatisation, cette page ne
// connaît pas d'avance quelle caméra sera visée par l'appel externe.
function afficherUrlWebhook(jeton) {
  $("webhookUrl").value = `${location.origin}/webhook/snapshot?camera=NOM_CAMERA&token=${jeton}`;
}
$("webhookUrl").onclick = () => $("webhookUrl").select();
$("webhookRegenerer").onclick = async () => {
  if (!confirm(t("reglages.webhook.regenerer.confirm"))) return;
  const reponse = await fetch("/api/webhook-regenerer", { method: "POST",
    headers: { "Content-Type": "application/json" }, body: "{}" });
  const resultat = await lireJSON(reponse);
  afficherUrlWebhook(resultat.token);
};

// Un onglet par groupe plutôt qu'une longue page à défiler : la liste des
// noms sert à la fois à peupler tabXxx/panelXxx (voir le gabarit HTML) et à
// éviter de répéter les quatre mêmes lignes pour bascule/ouverture.
const ONGLETS_REGLAGES = ["General", "Video", "Acces", "Alertes"];

function basculerOngletReglages(actif) {
  for (const nom of ONGLETS_REGLAGES) {
    const estActif = nom === actif;
    $(`tab${nom}`).classList.toggle("active", estActif);
    $(`panel${nom}`).hidden = !estActif;
  }
}

for (const nom of ONGLETS_REGLAGES) {
  $(`tab${nom}`).onclick = () => basculerOngletReglages(nom);
}

function configurerDialogueReglages(configurationInitiale) {
  $("initialSetupHint").hidden = !configurationInitiale;
  $("reglagesClose").hidden = configurationInitiale;
  $("stopButton").hidden = configurationInitiale;
  $("reglages").dataset.initialSetup = configurationInitiale ? "1" : "0";
  // Toujours le premier onglet à l'ouverture : plus simple à retrouver qu'un
  // dernier onglet mémorisé, pour un dialogue qui ne reste jamais affiché
  // longtemps entre deux ouvertures.
  basculerOngletReglages("General");
}

// ── Fuseau horaire (issue #178) ───────────────────────────────────────────
// Une vraie liste déroulante de tous les fuseaux que connaît le navigateur,
// plutôt qu'un champ texte à datalist : celle-ci ne propose que ce qui
// ressemble au texte déjà saisi, si bien que, pré-remplie d'« Europe/Paris »,
// elle ne montrait qu'elle-même. Le navigateur sait aussi dans quel fuseau
// il se trouve (nom IANA, comme ceux que lit le serveur) : il est proposé
// d'office à la première configuration, puis signalé s'il diffère du réglage.
const FUSEAUX_REPLI = [
  "Europe/Paris", "Europe/London", "Europe/Brussels", "Europe/Madrid", "Europe/Berlin",
  "America/Montreal", "America/New_York", "America/Chicago", "America/Denver",
  "America/Los_Angeles", "Africa/Casablanca", "Africa/Abidjan", "Indian/Reunion",
  "Asia/Tokyo", "Australia/Sydney", "UTC",
];

function fuseauDuNavigateur() {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "";
  } catch (erreur) {
    return "";
  }
}

function listeFuseaux() {
  try {
    if (typeof Intl.supportedValuesOf === "function") return Intl.supportedValuesOf("timeZone");
  } catch (erreur) { /* navigateur trop ancien : liste courte ci-dessus */ }
  return FUSEAUX_REPLI;
}

function remplirFuseaux(valeur) {
  const noms = new Set(listeFuseaux());
  // La valeur enregistrée reste choisissable même absente de la liste du
  // navigateur (« UTC » n'y figure pas toujours) : sinon le <select>
  // l'effacerait sans bruit au prochain « Appliquer ».
  for (const nom of [valeur, fuseauDuNavigateur(), "UTC"]) if (nom) noms.add(nom);
  $("timezone").replaceChildren(...[...noms].sort().map((nom) => {
    const option = document.createElement("option");
    option.value = nom;
    option.textContent = nom;
    return option;
  }));
  $("timezone").value = valeur;
}

function signalerFuseauNavigateur() {
  const fuseau = fuseauDuNavigateur();
  const different = !!fuseau && fuseau !== $("timezone").value;
  $("fuseauNavigateur").hidden = !different;
  if (different) $("fuseauNavigateurTexte").textContent = tf("reglages.timezone.browser", { zone: fuseau });
}

$("timezone").onchange = signalerFuseauNavigateur;
$("fuseauNavigateurUtiliser").onclick = () => {
  $("timezone").value = fuseauDuNavigateur();
  signalerFuseauNavigateur();
};

async function ouvrirReglages(configurationInitiale = false) {
  try {
    const reglages = await lireJSON(await fetch("/api/reglages"));
    configurationInitiale = configurationInitiale || !!reglages.initial_setup;
    afficherFormulaireReglages(reglages);
    // Première configuration : le fuseau de l'appareil plutôt que le défaut
    // du serveur (Europe/Paris), que rien ne relie à l'utilisateur.
    const fuseau = fuseauDuNavigateur();
    if (configurationInitiale && fuseau) {
      $("timezone").value = fuseau;
      signalerFuseauNavigateur();
    }
  } catch (erreur) { /* les champs gardent leur dernière valeur affichée */ }
  configurerDialogueReglages(configurationInitiale);
  chargerCamerasMasquees();
  $("tailleCartes").value = tailleCartes;
  $("uniteTemperature").value = uniteTemperature;
  $("barrePagination").checked = barrePaginationHaute;
  chargerSourdine();
  chargerSuppressionAuto();
  $("reglages").showModal();
}
$("reglagesButton").onclick = () => ouvrirReglages(false);
$("reglagesClose").onclick = () => $("reglages").close();
$("reglages").addEventListener("cancel", (evenement) => {
  // Échap ne doit pas transformer une installation neuve en page vide : le
  // parent attend la validation et aucun téléchargement ne démarrera. Le
  // dialogue reste fermable lors de toutes les ouvertures ordinaires.
  if ($("reglages").dataset.initialSetup === "1") evenement.preventDefault();
});

$("filtreButton").onclick = ouvrirFiltre;
$("camera").addEventListener("change", majGroupBy);
$("filtreClose").onclick = () => $("filtre").close();
$("filtreApply").onclick = appliquerFiltre;
for (const bouton of document.querySelectorAll("#filtre .presets button")) {
  bouton.onclick = () => choisirPreset(bouton.dataset.preset);
}
$("rangeFrom").oninput = choisirPlagePersonnalisee;
$("rangeTo").oninput = choisirPlagePersonnalisee;

// Ouvre le sélecteur natif côté serveur (tkinter : voir /api/choisir-dossier)
// plutôt qu'un <input type="file" webkitdirectory> - celui-ci ne rend qu'un
// nom de dossier relatif au navigateur, jamais un chemin absolu utilisable
// par le serveur (restriction de vie privée du web, pas une limite de ce code).
$("storageDirBrowse").onclick = async () => {
  const bouton = $("storageDirBrowse");
  bouton.disabled = true;
  try {
    const reponse = await fetch("/api/choisir-dossier");
    const resultat = await lireJSON(reponse);
    if (resultat.error) {
      alert(t("reglages.storageDir.browse.unavailable"));
    } else if (resultat.path) {
      $("storageDir").value = resultat.path;
    }
  } catch (erreur) {
    alert(t("reglages.storageDir.browse.unavailable"));
  } finally {
    bouton.disabled = false;
  }
};

// Semaine et mois n'ont de sens que si la journalière tourne : décocher
// « jour » les grise et les décoche, plutôt que de laisser espérer un
// agrégat qui ne sera jamais construit faute de base.
function appliquerDependanceMergeJour() {
  const actif = $("mergeJour").checked;
  $("mergeSemaine").disabled = !actif;
  $("mergeMois").disabled = !actif;
  if (!actif) {
    $("mergeSemaine").checked = false;
    $("mergeMois").checked = false;
  }
}
$("mergeJour").onchange = appliquerDependanceMergeJour;

// Les cadences n'ont plus de sens si rien n'est téléchargé : grisées plutôt
// que retirées, pour retrouver la dernière valeur en recochant.
function appliquerDependanceDownloadAuto() {
  const actif = $("downloadAuto").checked;
  $("usbMinutes").disabled = !actif;
  $("cloudMinutes").disabled = !actif;
}
$("downloadAuto").onchange = appliquerDependanceDownloadAuto;

function appliquerDependanceAudio() {
  const actif = $("cameraAudioEnabled").checked;
  $("cameraAudioTrack").disabled = !actif;
  $("liveProtocol").disabled = actif;
}
$("cameraAudioEnabled").onchange = appliquerDependanceAudio;

// Taille/couleur/opacité n'ont d'effet que si l'horodatage est incrusté :
// grisées plutôt que retirées, même principe que les cadences ci-dessus. Le
// format de l'heure, lui, règle aussi l'heure des clips dans la page (issue
// #160) : il reste toujours modifiable.
function appliquerDependanceTimestamp() {
  const actif = $("timestamp").checked;
  $("fontSize").disabled = !actif;
  $("fontColor").disabled = !actif;
  $("boxOpacity").disabled = !actif;
}
$("timestamp").onchange = appliquerDependanceTimestamp;

// Séparé du reste du panneau : contrairement aux cadences, au port ou au
// fuseau, la sourdine n'exige pas de redémarrage (watch relit son état à
// chaque passage), donc chaque case s'applique tout de suite, comme le
// bouton Écarter d'un clip.
async function chargerListeReglageCameras({ liste, url, traduction, selection, champ, nomCamera }) {
  const conteneur = $(liste);
  conteneur.textContent = t(`${traduction}.loading`);
  let etat;
  try {
    etat = await lireJSON(await fetch(url));
  } catch (erreur) {
    conteneur.textContent = t(`${traduction}.unavailable`);
    return;
  }
  if (!etat.cameras.length) {
    conteneur.textContent = t(`${traduction}.none`);
    return;
  }
  conteneur.replaceChildren();
  for (const entree of etat.cameras) {
    const camera = nomCamera(entree);
    const label = document.createElement("label");
    const case_ = document.createElement("input");
    case_.type = "checkbox";
    case_.checked = etat[selection].includes(camera);
    case_.onchange = async () => {
      case_.disabled = true;
      try {
        const reponse = await fetch(url, { method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ camera, [champ]: case_.checked }) });
        const resultat = await lireJSON(reponse);
        if (resultat.error) {
          alert(resultat.error);
          case_.checked = !case_.checked;
        }
      } catch (erreur) {
        alert(String(erreur));
        case_.checked = !case_.checked;
      } finally {
        case_.disabled = false;
      }
    };
    label.appendChild(case_);
    label.append(` ${camera}`);
    conteneur.appendChild(label);
  }
}

async function chargerSourdine() {
  return chargerListeReglageCameras({
    liste: "sourdineListe", url: "/api/sourdine", traduction: "sourdine",
    selection: "ignored", champ: "ignored", nomCamera: (camera) => camera,
  });
}

// Même motif que chargerSourdine() : chaque case s'applique tout de suite,
// pas de redémarrage. Une caméra peut porter plusieurs clés internes au fil
// du temps (Sync Module remplacé, vieux clips USB sans identifiant stable -
// issue GitHub #1) : la page n'affiche que son nom, la résolution
// nom -> clé(s) est réglée côté serveur (suppression_auto_choices() dans
// serve.py), jamais ici.
async function chargerSuppressionAuto() {
  return chargerListeReglageCameras({
    liste: "suppressionAutoListe", url: "/api/suppression-auto", traduction: "suppressionAuto",
    selection: "actives", champ: "actif", nomCamera: (camera) => camera.name,
  });
}

// « Vérifier les mises à jour » : GitHub tout de suite, sans attendre le fil
// de fond du serveur (une heure au plus). Une version trouvée fait paraître
// le bouton « Installer » en haut de la page, comme d'habitude (issue #35).
$("verifierMajButton").onclick = async () => {
  const bouton = $("verifierMajButton");
  bouton.disabled = true;
  bouton.textContent = t("reglages.checkUpdates.running");
  try {
    const resultat = await lireJSON(await fetch("/api/maj/verifier", { method: "POST",
      headers: { "Content-Type": "application/json" }, body: "{}" }));
    if (resultat.error) {
      alert(resultat.error);
      return;
    }
    montrerMaj(resultat.maj);
    if (!resultat.ok) alert(t("reglages.checkUpdates.offline"));
    else if (resultat.maj && resultat.maj.version) {
      alert(tf("reglages.checkUpdates.found", { version: resultat.maj.version }));
    } else alert(tf("reglages.checkUpdates.none", { version: resultat.version }));
  } catch (erreur) {
    alert(t("reglages.checkUpdates.offline"));
  } finally {
    bouton.disabled = false;
    bouton.textContent = t("reglages.checkUpdates");
  }
};

// Même déroulé que le bouton de mise à jour : enregistrer, attendre que le
// serveur redémarre, puis retrouver la page. Les trois parcours d'attente
// restent distincts : nouveau port, première configuration, relance ordinaire.
function lireParametresReglages() {
  const usb = parseInt($("usbMinutes").value, 10);
  const cloud = parseInt($("cloudMinutes").value, 10);
  const port = parseInt($("port").value, 10);
  if (!(usb >= 1) || !(cloud >= 1)) {
    alert(t("reglages.error.cadence"));
    return null;
  }
  if (!(port >= 1 && port <= 65535)) {
    alert(t("reglages.error.port"));
    return null;
  }
  const timezone = $("timezone").value.trim();
  if (!timezone) {
    alert(t("reglages.error.timezone"));
    return null;
  }
  return { usb, cloud, port, timezone };
}

async function envoyerFormulaireReglages({ usb, cloud, port, timezone }) {
  const reponse = await fetch("/api/reglages", { method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      usb_minutes: usb, cloud_minutes: cloud, port,
      storage_dir: $("storageDir").value.trim(),
      trusted_host: $("trustedHost").value.trim(),
      webhook_notif_url: $("webhookNotifUrl").value.trim(),
      header_title: $("headerTitle").value.trim(),
      header_icon: $("headerIcon").value.trim(),
      live_auto_stop_seconds: Number($("liveAutoStopSeconds").value) || 0,
      ...Object.fromEntries(CHAMPS_CONSERVATION.map(
        ([id, champ]) => [champ, Number($(id).value) || 0])),
      timestamp: $("timestamp").checked, timezone,
      live_protocol: $("liveProtocol").value,
      camera_audio_enabled: $("cameraAudioEnabled").checked,
      camera_audio_track: Number($("cameraAudioTrack").value),
      merge_jour: $("mergeJour").checked,
      merge_semaine: $("mergeSemaine").checked,
      merge_mois: $("mergeMois").checked,
      download_auto: $("downloadAuto").checked,
      font_size: $("fontSize").value.trim() ? parseInt($("fontSize").value, 10) : null,
      font_color: $("fontColor").value.trim(),
      box_opacity: parseFloat($("boxOpacity").value),
      clock: $("clock").value,
    }) });
  return lireJSON(reponse);
}

$("reglagesApply").onclick = async () => {
  const parametres = lireParametresReglages();
  if (!parametres) return;

  const bouton = $("reglagesApply");
  let configurationInitiale = false;
  bouton.disabled = true;
  bouton.textContent = t("reglages.restarting");
  try {
    const resultat = await envoyerFormulaireReglages(parametres);
    if (resultat.error) {
      alert(resultat.error);
      return;
    }
    configurationInitiale = !!resultat.initial_setup;
  } catch (erreur) {
    // Le redémarrage peut couper la réponse. Conserver le sondage dans ce
    // cas : son délai de garde signalera si l'arrêt n'a pas commencé.
  } finally {
    bouton.disabled = false;
    bouton.textContent = t("reglages.apply");
  }
  $("reglages").close();

  if (parametres.port !== portActuel) {
    attendreChangementPortReglages(parametres.port);
  } else if (configurationInitiale) {
    attendreFinConfigurationInitiale();
  } else {
    attendreRedemarrageReglages();
  }
};

function afficherAttenteReglages(message) {
  $("phase").textContent = message;
  $("bar").removeAttribute("value");
  $("work").classList.add("on");
  $("refresh").disabled = true;
}

function signalerEchecRedemarrageReglages() {
  $("phase").textContent = t("reglages.restartFailed");
  $("bar").value = 0;
  $("refresh").disabled = false;
}

function attendreChangementPortReglages(port) {
  // Attendre la disparition de l'ancien serveur avant de quitter son origine.
  const nouvelleAdresse = `http://${location.hostname}:${port}/`;
  afficherAttenteReglages(tf("reglages.portchange", { url: nouvelleAdresse }));
  let parti = false;
  const attentePort = setInterval(async () => {
    try {
      await fetch("/api/status", { cache: "no-store" });
    } catch (erreur) {
      parti = true;
    }
    if (parti) {
      clearInterval(attentePort);
      // Laisser au nouveau serveur le temps de se lier au port.
      setTimeout(() => { location.href = nouvelleAdresse; }, 3000);
    }
  }, 1000);
  setTimeout(() => {
    if (!parti) {
      clearInterval(attentePort);
      signalerEchecRedemarrageReglages();
    }
  }, 45000);
}

function attendreFinConfigurationInitiale() {
  // Le parent start remplace le serveur temporaire après validation. Le
  // statut explicite évite de manquer une coupure très brève entre les deux.
  afficherAttenteReglages(t("reglages.restarting.settings"));
  let delaiInitial = null;
  const attenteInitiale = setInterval(async () => {
    try {
      const reponse = await fetch("/api/status", { cache: "no-store" });
      if (reponse.status === 403) {
        // Le nouveau serveur est là, avec son propre jeton : cette page ne
        // peut plus l'interroger, et .json() échouait ici en silence jusqu'au
        // délai d'échec (audit du 26/09/2026, B04). Une page fraîche obtient
        // le nouveau jeton ; lancerParcoursInitial() n'y rouvre les réglages
        // que si le serveur les exige encore.
        clearInterval(attenteInitiale);
        clearTimeout(delaiInitial);
        location.reload();
        return;
      }
      const etat = await reponse.json();
      if (etat.initial_setup === false) {
        clearInterval(attenteInitiale);
        clearTimeout(delaiInitial);
        // Retirer ?setup=1 pour ne pas rouvrir les réglages déjà validés.
        location.href = location.pathname;
      }
    } catch (erreur) { /* coupure attendue entre les deux serveurs */ }
  }, 1000);
  delaiInitial = setTimeout(() => {
    clearInterval(attenteInitiale);
    signalerEchecRedemarrageReglages();
  }, 60000);
}

function attendreRedemarrageReglages() {
  afficherAttenteReglages(t("reglages.restarting.settings"));
  const suivi = { parti: false };
  const attente = setInterval(() => sonderRelance(suivi), 2000);
  setTimeout(() => {
    if (!suivi.parti) {
      clearInterval(attente);
      signalerEchecRedemarrageReglages();
    }
  }, 45000);
}

$("redemarrerButton").onclick = async () => {
  const bouton = $("redemarrerButton");
  bouton.disabled = true;
  bouton.textContent = t("reglages.restarting");
  try {
    const reponse = await fetch("/api/redemarrer", { method: "POST",
      headers: { "Content-Type": "application/json" }, body: "{}" });
    const resultat = await lireJSON(reponse);
    if (resultat.error) {
      alert(resultat.error);
      return;
    }
  } catch (erreur) {
    // Comme pour Appliquer : le redémarrage peut couper la réponse avant
    // qu'elle n'arrive, le sondage ci-dessous prend le relais.
  } finally {
    bouton.disabled = false;
    bouton.textContent = t("reglages.restart");
  }
  $("reglages").close();
  attendreRedemarrageReglages();
};

$("stopButton").onclick = async () => {
  const bouton = $("stopButton");
  bouton.disabled = true;
  bouton.textContent = t("stop.stopping");
  try {
    const reponse = await fetch("/api/stop", { method: "POST",
      headers: { "Content-Type": "application/json" }, body: "{}" });
    const resultat = await reponse.json();
    if (resultat.error) {
      alert(resultat.error);
      bouton.disabled = false;
      bouton.textContent = t("reglages.stop");
      return;
    }
  } catch (erreur) { /* la réponse peut ne pas arriver, l'arrêt est déjà lancé */ }
  document.body.innerHTML = `<p class="empty">${t("stop.stopped")}</p>`;
  // « accepté » n'est pas « terminé ». Si le serveur répond encore après le
  // délai maximal de grâce + kill, rendre l'échec visible au lieu d'affirmer
  // indéfiniment que l'application est arrêtée.
  setTimeout(async () => {
    try {
      const reponse = await fetch("/api/status", { cache: "no-store" });
      if (reponse.ok) {
        document.body.innerHTML = `<p class="empty">${t("stop.failed")}</p>`;
      }
    } catch (erreur) { /* disparition attendue : arrêt confirmé */ }
  }, 30000);
};

// Les cartes sont reconstruites à chaque actualisation : une délégation sur
// leur conteneur garde les handlers hors des chaînes HTML et évite toute
// interprétation d'un nom de caméra ou de fichier comme code JavaScript.
$("list").addEventListener("click", (event) => {
  const cible = event.target.closest("[data-action]");
  if (!cible || !$("list").contains(cible)) return;
  const name = cible.dataset.name || "";
  switch (cible.dataset.action) {
    case "clip-page":
      changerPageClips(Number(cible.dataset.page), cible.dataset.direction);
      break;
    case "arm":
      setArmed(cible.dataset.scope, name, cible.dataset.armed === "true");
      break;
    case "wake":
      reveillerCamera(name, cible);
      break;
    case "continu":
      // La case bascule d'elle-même (aucun preventDefault ici) : on
      // retient son nouvel état, lu par les boucles de reprise du direct.
      choisirDirectContinu(name, cible.checked);
      break;
    case "snapshot":
      prendreSnapshot(name, cible);
      break;
    case "watch-live":
      watchLive(name);
      break;
    case "stop-live":
      stopWatch(name);
      break;
    case "fullscreen":
      toggleFullscreen(name);
      break;
    case "toggle-audio":
      toggleAudio(name);
      break;
    case "toggle-record":
      toggleRecord(name, cible);
      break;
    case "delete-snapshot":
      supprimerSnapshot(cible.dataset.fichier, cible);
      break;
  }
});
$("list").addEventListener("submit", (event) => {
  if (event.target.dataset.action !== "clip-page-jump") return;
  event.preventDefault();
  changerPageClips(event.target.elements.page.valueAsNumber - 1);
});
$("list").addEventListener("change", (event) => {
  const cible = event.target.closest("[data-action]");
  if (!cible || !$("list").contains(cible)) return;
  if (cible.dataset.action === "clip-page-size") {
    changerPageClips(0, "size", Number(cible.value));
  } else if (cible.dataset.action === "stage-exclusion") {
    stagerExclusion(cible.dataset.identity, cible.checked);
    majSelectionPage();
  } else if (cible.dataset.action === "stage-suppression") {
    stagerSuppression(cible.dataset.identity, cible.checked);
    majSelectionPage();
  } else if (cible.dataset.action === "stage-page-exclusion"
             || cible.dataset.action === "stage-page-suppression") {
    stagerPage(cible.dataset.action, cible.checked);
  }
});
$("applyButton").onclick = appliquerSelection;
document.querySelectorAll("[data-lang-btn]").forEach((button) => {
  button.onclick = () => setLang(button.dataset.langBtn, true);
});

// Vue par défaut posée AVANT setLang() : celui-ci appelle render(), qui lit
// $("view").value pour décider quoi peindre. Sans cadre du navigateur pour
// distinguer une option "selected" ici, la valeur par défaut du <select>
// serait la première déclarée (Direct) - render() y déclencherait alors un
// appel réseau vers /api/system dont la réponse, arrivée en retard, écrase
// la liste de clips déjà affichée sans que le menu déroulant ne bouge (bug
// vécu en conditions réelles : la page « repassait en Direct toute seule »).
// Depuis l'issue #40, c'est la dernière vue de ce navigateur, posée de la même
// façon avant tout rendu : menu et contenu restent d'accord.
$("view").value = restaurerVue();
// La ronde ne reprend pas derrière la connexion ou la première configuration,
// qui attendent quelqu'un devant l'écran.
rondeAReprendre = $("view").value === "live" && rondeEtaitEnCours()
  && !/[?&](login|setup)=1\b/.test(location.search);
// Override manuel mémorisé prioritaire ; sinon la langue du navigateur, comme
// au premier lancement de lidar2map. Placé ici, en fin de script : setLang()
// appelle render()/renderLive(), qui référencent des `let` déclarés plus haut
// (MSE_ABORT, actualisationLocale...) — appelé trop tôt, avant l'exécution de
// ces déclarations, ça lève ReferenceError (zone morte temporelle), comme vu
// en testant réellement au navigateur.
setLang(localStorage.getItem("lang") || detectLang(), false);

load();
// E-01 : connexion puis réglages s'enchaînent dans le même onglet. Le second
// dialogue n'est ouvert qu'après une authentification réussie ; l'annulation
// laisse le parent en attente et garantit qu'aucun worker ne démarre.
(async function lancerParcoursInitial() {
  const parametres = new URLSearchParams(location.search);
  let continuer = true;
  if (parametres.get("login") === "1") continuer = await authenticate();
  if (continuer && parametres.get("setup") === "1") {
    // Une page rechargée avec ?setup=1 après la validation (jeton périmé au
    // remplacement du serveur, voir lireJSON()) ne rouvre le dialogue
    // obligatoire, sans Fermer ni Échap, que si le serveur l'exige encore
    // (audit du 26/09/2026, B04). Dans le doute, il reste obligatoire.
    let exige = true;
    try {
      const etat = await lireJSON(await fetch("/api/status", { cache: "no-store" }));
      exige = etat.initial_setup !== false;
    } catch (erreur) { /* statut illisible : garder le dialogue obligatoire */ }
    if (exige) {
      await ouvrirReglages(true);
    } else {
      history.replaceState(null, "", location.pathname);
    }
  }
})();
