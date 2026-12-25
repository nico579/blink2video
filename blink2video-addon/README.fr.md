# blink2video — add-on Home Assistant

Cet add-on fait tourner [blink2video](https://github.com/nico579/blink2video)
dans Home Assistant. C'est une enveloppe légère autour de l'image Docker
publiée : le tableau de bord, l'archive des clips et les assemblages
journalier/hebdomadaire/mensuel sont exactement ceux de l'installation Docker
décrite dans le README principal.

C'est un add-on, pas une intégration native : aucune entité, aucun service,
aucune automatisation n'est créé. L'interface, c'est le tableau de bord et les
clips.

## Installation

1. Dans Home Assistant : **Paramètres → Add-ons → Boutique d'add-ons**, puis
   le menu à trois points → **Dépôts**, et ajouter
   `https://github.com/nico579/blink2video`.
2. Installer **Blink2Video** depuis la boutique.
3. Ouvrir son onglet **Configuration** et renseigner les deux options
   ci-dessous. Cette étape compte : avec la valeur par défaut de
   `trusted_hosts`, seul `homeassistant.local` peut ouvrir le tableau de bord.
4. Démarrer l'add-on.

Ouvrir ensuite `http://<votre-home-assistant>:8765`, ou cliquer sur
**Blink2Video** dans la barre latérale. Au tout premier démarrage, le panneau
des réglages s'ouvre (fuseau horaire, dossier des clips), puis la page de
connexion Blink : adresse, mot de passe, et le code envoyé par Blink. Seul un
jeton de session est conservé, jamais le mot de passe.

Blink peut alors vous signaler par e-mail la connexion d'un nouvel appareil, un
« iPhone 15 Pro » : c'est blink2video, dont la bibliothèque se présente à Blink
comme son application sur ce téléphone. Si l'e-mail ne correspond à aucune connexion
de votre part, changez votre mot de passe Blink.

## Options

| Option | Défaut | Rôle |
|---|---|---|
| `timezone` | *(vide)* | Fuseau horaire du tableau de bord et des journaux. Vide : celui de Home Assistant, puis celui choisi dans les réglages du tableau de bord. |
| `trusted_hosts` | `homeassistant.local` | Noms d'hôte, adresses IP ou sous-réseaux autorisés à ouvrir le tableau de bord. |

Laissez `timezone` vide sauf pour imposer un fuseau : renseigné, l'add-on le
réapplique à chaque démarrage, par-dessus le choix fait dans le tableau de
bord. Installé avant la version 0.31.3 ? Vos options indiquent encore
`Europe/Paris` : videz le champ pour rendre la main au tableau de bord, qui
propose le fuseau de votre navigateur dans ses réglages.

`trusted_hosts` est la plus importante. Le tableau de bord n'a pas de mot de
passe : il ne répond qu'aux requêtes dont l'en-tête `Host` (et `Origin`, quand
le navigateur l'envoie) est couvert par cette liste, et l'add-on écoute sur
toutes les interfaces puisque le port publié est le seul chemin d'accès. Cette
liste *est* donc le contrôle d'accès. Y mettre l'adresse tapée dans le
navigateur, séparée par des virgules et sans port :

- `homeassistant.local` — nom d'hôte par défaut de Home Assistant OS ;
- `192.168.1.50` — l'adresse IP de votre Home Assistant ;
- `192.168.1.0/24` — tout le réseau local, pratique et plus large que
  nécessaire.

L'add-on réapplique ces deux options à chaque démarrage : mieux vaut les
changer ici que dans les réglages de la page web (le panneau les affiche et
les renvoie tels quels).

## Fichiers

- `/data` — réglages, session Blink, journaux et options de l'add-on.
  Conservés d'une mise à jour ou d'un redémarrage à l'autre.
- `/media/blink2video` — clips et vidéos assemblées, visibles depuis
  **Média**. Le premier démarrage pré-remplit le dossier des clips avec ce
  chemin ; un dossier choisi dans les réglages de la page est conservé.
  `/share` est monté aussi, pour qui préfère un dossier exposé par l'add-on
  Samba.

## Mises à jour

Chaque version de blink2video publie une nouvelle image Docker et fait suivre
la version de cet add-on. Quand Home Assistant propose une mise à jour de
l'add-on, l'installer : il récupère l'image de la même version.
`test_addon_version.py` garde `config.yaml`, `build.yaml` et `runtime.VERSION`
synchronisés, donc une version ne peut pas livrer un add-on qui pointe vers une
autre.

## En cas de problème

- **403 ou page blanche.** L'adresse du navigateur n'est pas couverte par
  `trusted_hosts`. Y ajouter son nom d'hôte, son IP ou son sous-réseau, puis
  redémarrer l'add-on. La raison du refus (`Host received`, `Origin received`,
  IP cliente) est ajoutée à `serve_erreurs.log` dans le dossier de données de
  l'add-on.
- **Port 8765 déjà utilisé.** Un autre blink2video (conteneur Docker ou
  binaire) écoute sur le même port de l'hôte. L'arrêter, ou changer le port
  dans la section **Réseau** de l'add-on.
- **Les clips n'apparaissent pas dans Média.** Vérifier que le dossier des
  réglages vaut `/media/blink2video`, ou un sous-dossier de `/media`.

## Comment c'est construit

`config.yaml` déclare l'add-on, `build.yaml` épingle l'image applicative
(`nico579dock/blink2video`, amd64 et aarch64), et `run.sh` l'adapte à Home
Assistant : il lit `/data/options.json`, recopie le fuseau et les hôtes de
confiance dans les réglages de l'application, crée `/media/blink2video`, puis
redescend de root vers l'utilisateur `blink2video` de l'image avant de lancer
`python blink2video.py start`.

Les limites de l'application s'appliquent, en particulier l'absence de mot de
passe sur le tableau de bord : voir le
[README](https://github.com/nico579/blink2video/blob/main/README.fr.md).
