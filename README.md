# Quai

Tableau de bord tactile pour Raspberry Pi 5 et écran 7 pouces : **l'heure**, **la météo**
et **les prochains trains des lignes Transilien U et N**, aux heures des trajets domicile ↔ travail.

L'application tourne en permanence, redémarre seule et se lit à 2–3 mètres.
Elle ne demande **aucune installation de paquet Python** : Python 3.11 ou plus (fourni avec
Raspberry Pi OS Bookworm) suffit. Sur un ordinateur de développement, voir
[Installer Python 3.12](#installer-python-312).

---

## Sommaire

1. [Fonctionnalités](#1-fonctionnalités)
2. [Installation sur le Raspberry Pi](#2-installation-sur-le-raspberry-pi)
3. [Configuration](#3-configuration)
4. [Démarrer, arrêter, redémarrer](#4-démarrer-arrêter-redémarrer)
5. [Mise à jour](#5-mise-à-jour)
6. [Dépannage](#6-dépannage)
7. [Développement et tests](#7-développement-et-tests)

---

## 1. Fonctionnalités

### Deux dispositions selon l'heure

| Disposition | Quand | Contenu |
|-------------|-------|---------|
| **Trajet** | Pendant une plage horaire (par défaut 06:00–10:00 et 17:00–21:00) | Heure, météo et 6 prochaines heures à gauche ; une carte de départs par ligne à droite |
| **Ambiance** | Le reste du temps | Grande horloge centrée, **éphéméride** (un fait marquant du jour), météo actuelle et prévisions sur 5 jours, rappel discret « Trains à partir de 17:00 » ; un toucher sur **Voir** affiche pendant 30 s les trains de la plage choisie dans `[preview]` (par défaut, la prochaine) |

Le passage de l'une à l'autre se fait en fondu, à l'heure exacte de début ou de fin de plage.

### Heure et date
- Heure en très grand, secondes en petit (désactivables), date en français (« Mercredi 9 décembre »).
- Fuseau horaire réglable (Europe/Paris par défaut).

### Météo (source : Open-Meteo, gratuite et sans clé)
- Icône du temps (variante jour ou nuit), température, ressenti, libellé en français.
- Vent, humidité, probabilité de pluie, minimum et maximum du jour, coucher du soleil.
- Frise des 6 prochaines heures.
- **Au toucher** : détail avec les 12 prochaines heures, les 6 prochains jours, le lever et le coucher du soleil.
- Rafraîchie toutes les 10 minutes.

### Éphéméride (source : Wikipédia en français, gratuite et sans clé)
- Disposition Ambiance : sous la date, un fait marquant survenu à la date du jour (« 1642 Découverte
  européenne de la Nouvelle-Zélande… »), qui change toutes les 20 s en fondu.
- **Au toucher** : la liste complète des faits du jour (une demi-douzaine, choisis par les contributeurs
  de Wikipédia).
- Un appel par jour (nouvel essai toutes les 5 min en cas d'échec) ; désactivable dans l'admin
  ou par `[ephemeris] enabled = false`.

### Trains (source : API PRIM d'Île-de-France Mobilités, clé gratuite)
- Une carte par ligne : pastille aux couleurs de la ligne, direction, gare de départ, état du trafic
  (● vert *Trafic normal*, ● orange *Info trafic*, ● rouge *Perturbé*) ; une perturbation qui
  commence dans les 12 heures remplace « Trafic normal » : ● orange *Travaux prévus à 22:57*
  (*… demain à 05:00* si elle commence le lendemain).
- Les 3 prochains départs : délai en grand (« 4 min », « À quai », « Départ »), heure, voie, code mission.
- **Retard** : heure prévue barrée, nouvelle heure en orange et badge « +3 min ».
- **Suppression** : ligne en rouge, « Supprimé », heure barrée.
- Le décompte avance chaque seconde ; les trains partis disparaissent tout seuls.
- **Temps de marche jusqu'à la gare** (facultatif) : les trains qu'on ne peut plus attraper sont grisés
  et la carte indique « Partir dans X min ».
- **Au toucher** : détail avec jusqu'à 8 départs et le texte complet des messages d'info trafic.
- **Bouton ⇄ Direction** : affiche pendant 30 s la plage suivante (ex. « Soir » pendant « Matin »), donc
  l'autre sens ; « Retour » ou un second toucher revient à l'affichage normal.
- **Bouton ⌂ Terminer** : tout le monde est rentré, les trains ne servent plus. L'écran revient à
  l'accueil jusqu'à la fin prévue de la plage (« Trains Soir terminés plus tôt · Reprendre ») ; la plage
  suivante s'affiche normalement, même si le service redémarre entre-temps. Aussi depuis le téléphone
  (**Terminer les trains**).
- **Gares terminus** (U à La Défense, N à Montparnasse) : « Prochains passages » n'y annonce les trains
  qu'au dernier moment. Quand une carte y trouve moins de 3 départs, Quai demande aussi les départs du
  calculateur IDFM (horaires prévus, corrigés du temps réel quand il existe) pour compléter la carte.
  Les trains déjà annoncés par « Prochains passages » gardent leur voie, leur retard ou leur
  suppression ; ceux du calculateur n'ont pas de voie.
- Départs rafraîchis toutes les 30 s, info trafic toutes les 2 min, **uniquement pendant les plages horaires**
  (en dehors, aucun appel n'est fait).

### Écran tactile
| Geste | Effet |
|-------|-------|
| Toucher la météo | Ouvre le détail météo |
| Toucher une carte de ligne | Ouvre le détail de la ligne |
| Toucher l'horloge | Assombrit / rallume l'écran (mode nuit manuel) |
| **Appui long (1,5 s) sur l'horloge** | Ouvre l'**admin** (voir ci-dessous) |
| Toucher le fond grisé ou × | Ferme le panneau |
| Glisser le panneau vers le bas | Ferme le panneau |
| Toucher « ● À jour » | Force le rafraîchissement immédiat |

Un panneau ouvert se referme seul après 30 secondes. Pas de zoom, pas de sélection de texte,
pas de menu contextuel ; le pointeur de souris est masqué.

### Admin
Un **appui long sur l'heure** ouvre un écran de réglages plein écran, utilisable au doigt
(également à l'adresse `/admin` sur le Pi) :

- **Réglages** : mode nuit (activé, début, fin), secondes affichées, filtre info trafic
  (retards et suppressions seulement), trains en semaine seulement, éphéméride, plage du bouton
  « Voir ». Chaque changement s'applique
  tout de suite et est **enregistré dans `config.toml`** (commentaires conservés). En mode démo,
  les changements restent en mémoire.
- **Thème** : les sept thèmes en carrousel, avec un aperçu de chacun ; glisser le doigt vers la gauche
  ou la droite pour les parcourir (voir [Thèmes](#thèmes)).
- **État** : état de chaque source (météo, éphéméride, départs, info trafic) avec la dernière erreur,
  version, durée de fonctionnement, clé PRIM présente ou non, adresse.
- **Téléphones** : associer un téléphone par QR code, voir les téléphones associés, en retirer
  (voir [Piloter depuis un téléphone](#piloter-depuis-un-téléphone)).
- **Maintenance** : rafraîchir les données, recharger l'écran, redémarrer le service
  (deuxième toucher pour confirmer ; l'écran se recharge tout seul), fermer l'affichage plein
  écran pour revenir au bureau (deuxième toucher pour confirmer), mettre à jour depuis git
  (voir [Mise à jour](#5-mise-à-jour)).

L'admin n'est pas protégée par un code : quiconque touche l'écran peut changer ces réglages.
Depuis un autre appareil, seul un **téléphone associé** peut modifier quelque chose ; les autres
consultent en **lecture seule**. Les pages d'autres sites ne peuvent pas
l'atteindre : le serveur refuse les requêtes d'admin adressées à un nom inconnu (en-tête `Host`).
Seuls `localhost`, le nom du Pi (avec ou sans `.local`) et les adresses IP sont acceptés ; un
autre nom DNS du réseau local s'ajoute dans `[general] allowed_hosts`. Elle se referme seule
après 3 minutes sans toucher.

### Piloter depuis un téléphone
Un téléphone **associé** sert de télécommande et d'admin, depuis le Wi-Fi de la maison.

**Prérequis** : `host = "0.0.0.0"` dans la section `[general]` de `config.toml` (puis
`sudo systemctl restart quai`). Le QR code utilise le nom du Pi sur le réseau (commande
`hostname`) : un Pi nommé `raspberry` répond à **`http://raspberry.local:8080`**. Pour changer ce nom :
`sudo raspi-config` → *System Options* → *Hostname*, puis redémarrer le Pi.

**Associer un téléphone** (une fois) :
1. Sur l'écran : appui long sur l'heure → onglet **Téléphones** → **Associer un téléphone**.
   Un QR code s'affiche pendant 2 minutes ; il ne sert qu'une fois.
2. Viser le QR code avec l'appareil photo du téléphone et toucher le lien.
3. Donner un nom au téléphone (« Téléphone de Fred ») et toucher **Associer**.
4. Conseillé : *Partager* → **Sur l'écran d'accueil**, pour l'ouvrir comme une application.

La page du téléphone (`http://raspberry.local:8080/telephone`) a quatre onglets :

| Onglet | Contenu |
|--------|---------|
| **Télécommande** | Ce qu'affiche l'écran (« Écran d'accueil · trains à partir de 17:00 », « Aperçu Soir »…) et la météo ; **Voir les trains** (30 s, ou retour à l'affichage normal), **Terminer les trains** pendant une plage (puis **Reprendre les trains**), **Direction**, **Assombrir / Rallumer**, **Rafraîchir**, **Recharger** l'écran ; thème de l'écran (carrousel de vignettes) ; plage du bouton « Voir » |
| **Réglages** | Le thème de l'écran (carrousel de vignettes), puis les mêmes réglages que sur l'écran |
| **État** | Les mêmes informations que sur l'écran |
| **Maintenance** | Rafraîchir les données, recharger l'écran, redémarrer le service, mettre à jour depuis git. « Fermer l'affichage » reste réservé à l'écran |

Quand un téléphone agit, l'écran l'indique discrètement pendant 4 s (« Téléphone de Fred ·
Direction : Soir »), à la place de « ● À jour » en disposition Trajet, en haut au centre en
disposition Ambiance. « Rallumer » en mode nuit rallume l'écran 10 minutes.

**Sécurité** : le téléphone reçoit une clé secrète, gardée dans le navigateur où il a été associé.
Le lien de la page (`…/telephone#cle=…`, que le raccourci de l'écran d'accueil retrouve) ne porte
qu'une **clé limitée** à la télécommande et aux réglages : partagé ou resté dans l'historique, il ne
permet ni de redémarrer le service ni d'installer une mise à jour. Sur iPhone, le raccourci de
l'écran d'accueil ne partage pas le stockage de Safari : il n'a que cette clé limitée, et l'onglet
Maintenance renvoie vers Safari (ou l'écran) pour redémarrer et mettre à jour. Un raccourci créé
avant cette clé limitée garde la clé complète dans son lien : supprimez-le et recréez-le depuis
Safari pour l'en retirer.
Le Pi ne garde que l'empreinte des clés, dans `.cache/phones.json`. Associer un nouveau téléphone et
**retirer** un téléphone (onglet Téléphones, deuxième toucher pour confirmer) ne se font que sur
l'écran ; un téléphone retiré repasse aussitôt en lecture seule. Les échanges passent en HTTP
simple sur le réseau local : n'exposez pas le Pi sur Internet (pour un accès hors de la maison,
passez par un VPN comme Tailscale).

### Thèmes
Sept thèmes, au choix dans l'admin (onglet **Thème**), depuis un téléphone associé (Télécommande ou
Réglages) ou par `theme` dans la section `[general]` de `config.toml`. Dans l'admin, les thèmes défilent
en carrousel, une vignette par thème : on les parcourt en **glissant le doigt vers la gauche ou la
droite** (ou avec les flèches et les points au-dessus), et un toucher sur une carte choisit le thème.

| Thème | Apparence |
|-------|-----------|
| **Classique** (par défaut) | Fond sombre, léger halo aux couleurs de la météo |
| **Ciel** | Le fond prend les couleurs du ciel du moment, d'après les heures de lever et de coucher du soleil : aube, journée, lumière dorée, heure bleue, nuit (fondu lent d'un moment à l'autre). Les nuits dégagées, des étoiles scintillent doucement ; par temps couvert, les couleurs se voilent de gris. Sur l'écran d'accueil, un arc montre la course du soleil du lever au coucher, et la nuit celle de la lune (avec sa vraie phase) ; l'année du fait de l'éphéméride s'affiche en très grand, en filigrane. Pendant les trajets, les couleurs sont atténuées pour que les départs restent bien lisibles |

| **Aurore** (`aurore`) | Voiles d'aurore boréale (vert, bleu, violet) qui ondulent lentement sous un ciel étoilé, au-dessus d'une ligne de montagnes. Par temps couvert, l'aurore pâlit et les étoiles s'effacent |
| **Fenêtre** (`fenetre`) | La ville floue derrière une vitre, avec **la météo réelle** : pluie qui tombe et gouttes qui glissent sur le verre, flocons de neige, brouillard qui dérive, éclairs les jours d'orage ; plus clair le jour. Heure en gras, bien lisible |
| **Palettes** (`palettes`) | Tableau de gare : l'heure sur de grands volets qui basculent quand un chiffre change (les secondes en jaune), la date sur de petits volets, et le fait de l'éphéméride qui s'affiche lettre par lettre en cascade |
| **Orbite** (`orbite`) | L'heure au centre d'un système planétaire : l'anneau de 24 h est doré du **vrai lever au vrai coucher du soleil**, avec le soleil placé à l'heure actuelle ; une planète fait le tour en une heure, un point vert en une minute ; étoiles qui tournent lentement. La date et l'éphéméride passent à droite |
| **Néon** (`neon`) | Soleil couchant rayé, sol quadrillé qui défile vers soi, heure en tube néon rose qui s'allume en grésillant ; date en néon bleu |

Le changement de thème s'applique tout de suite, sans recharger l'écran. Dans `config.toml`, les
accents sont acceptés (`"néon"`, `"fenêtre"`). Pendant les trajets, le décor des thèmes animés est
atténué et les cartes de départs plus opaques, pour que les trains restent bien lisibles. Les décors
sont purement décoratifs : ils ne captent aucun toucher. Seul le thème choisi est animé, et seulement
en position et en transparence (fluide sur le Pi).

### Mode nuit
De 23:00 à 06:30 (réglable), l'écran descend à environ 30 % de luminosité avec une teinte plus chaude.
Un toucher n'importe où rallume l'écran pendant 60 secondes.

### Fonctionnement dégradé
| Situation | Ce qu'affiche l'écran |
|-----------|-----------------------|
| Pas de réseau au démarrage | L'horloge fonctionne ; « Chargement… » puis « Connexion indisponible » ; nouvelles tentatives automatiques |
| Service en panne après un succès | Dernières données conservées, mention orange « Données de 14:20 » ; au-delà de 10 min, les délais des trains sont remplacés par les heures |
| Clé PRIM absente ou refusée | « Clé API PRIM manquante — voir config.toml » (ou « refusée ») sur les cartes |
| Gare introuvable | « Gare introuvable : « Nom » » sur la carte |
| Aucun train | « Aucun départ prévu dans l'heure » |
| Quota dépassé | Les appels s'espacent automatiquement (jusqu'à 5 min) |

L'écran se recharge tout seul après une mise à jour ou un changement de configuration,
et une fois par nuit (3 h 30) par précaution.

---

## 2. Installation sur le Raspberry Pi

### Ce qu'il faut
- Raspberry Pi 5 avec **Raspberry Pi OS avec bureau** (Bookworm ou Trixie), à jour.
- Écran tactile 7" officiel (800 × 480) ou Touch Display 2 (1280 × 720) ; l'interface s'adapte seule.
- Une connexion Internet.
- Une **clé API PRIM** gratuite (voir [Obtenir la clé PRIM](#obtenir-la-clé-prim)).

### Étape 1 — Préparer le système
1. Activer la **connexion automatique au bureau** : `sudo raspi-config` → *System Options* → *Boot / Auto Login* → *Desktop Autologin*.
2. Pour le Touch Display 2, passer l'écran **en paysage** : menu *Préférences* → *Screen Configuration* → clic droit sur l'écran → *Orientation*.

### Étape 2 — Copier Quai sur le Pi
Avec git :
```bash
git clone <adresse-du-dépôt> ~/quai
```
ou en copiant le dossier depuis un ordinateur :
```bash
scp -r home-dashboard pi@<adresse-du-pi>:~/quai
```

### Étape 3 — Lancer l'installation
Depuis le compte qui ouvre la session graphique (**sans** `sudo`, le script le demandera lui-même) :
```bash
cd ~/quai
./deploy/install.sh
```
Le script :
1. vérifie que Python est en version 3.11 ou plus ;
2. crée `config.toml` à partir de `config.example.toml` (un fichier existant n'est jamais écrasé) ;
3. installe et démarre le service `quai` (démarrage automatique, redémarrage en cas de plantage) ;
4. installe Chromium si besoin et ajoute l'affichage plein écran au démarrage de la session graphique ;
5. désactive la mise en veille de l'écran.

Le script peut être relancé sans risque. Pour installer seulement le serveur, sans affichage
automatique : `./deploy/install.sh --no-kiosk`.

### Étape 4 — Renseigner la clé PRIM
```bash
nano ~/quai/config.toml          # remplir api_key dans la section [prim]
sudo systemctl restart quai
```

### Étape 5 — Vérifier les gares et les filtres
```bash
cd ~/quai
python3 -m quai --check
```
Cette commande interroge chaque gare configurée et affiche les lignes et destinations reçues, ainsi
que le nombre de départs retenus par chaque carte. Si une carte retient 0 départ alors que des trains
passent, ajustez `destination_match` (voir [Configuration](#3-configuration)).

### Étape 6 — Redémarrer
```bash
sudo reboot
```
Au démarrage, le bureau s'ouvre, puis Chromium affiche Quai en plein écran dès que le serveur répond.

### Obtenir la clé PRIM
1. Créer un compte sur [prim.iledefrance-mobilites.fr](https://prim.iledefrance-mobilites.fr).
2. Dans *Mon compte* → *Mes jetons d'authentification*, générer un jeton.
3. Le copier dans `api_key` de `config.toml`.

Quai utilise deux API de PRIM : « Prochains passages (requête unitaire) » et le calculateur IDFM
(Navitia : « Messages info trafic v2 » et prochains départs).
Si les cartes affichent « Clé API PRIM refusée », vérifiez dans votre compte PRIM que ces deux API sont
accessibles avec votre jeton.

Pour ne pas écrire la clé dans `config.toml`, on peut la placer dans `/etc/default/quai` :
```bash
echo 'QUAI_PRIM_API_KEY=votre-clé' | sudo tee /etc/default/quai
sudo chmod 600 /etc/default/quai
sudo systemctl restart quai
```
Cette variable prend le pas sur le fichier.

---

## 3. Configuration

Tout se règle dans **`config.toml`**, un fichier texte commenté. Après chaque modification :
```bash
sudo systemctl restart quai
```
Une erreur (heure mal écrite, ligne inconnue, couleur invalide…) est signalée au démarrage avec le
nom du champ en cause : `journalctl -u quai -n 20` pour la voir.

### Sections principales

| Section | Rôle |
|---------|------|
| `[general]` | Port, fuseau horaire, affichage des secondes, thème (`theme = "classique"`, `"ciel"`, `"aurore"`, `"fenetre"`, `"palettes"`, `"orbite"` ou `"neon"`, modifiable dans l'admin), masquage du pointeur. `host = "0.0.0.0"` permet d'ouvrir l'écran depuis un autre appareil du réseau (nécessaire pour [piloter depuis un téléphone](#piloter-depuis-un-téléphone)) |
| `[prim]` | Clé API |
| `[weather]` | Nom affiché et coordonnées du lieu |
| `[night_mode]` | Plage du mode nuit |
| `[refresh]` | Fréquences de rafraîchissement (facultatif) |
| `[preview]` | `slot = "Matin"` : plage affichée par le bouton « Voir » hors plage (vide = la prochaine) |
| `[schedule]` | `weekdays_only = true` : plages du lundi au vendredi seulement ; le week-end, l'écran reste sur l'heure (par défaut `false` ; modifiable dans l'admin) |
| `[traffic]` | `only_delays = true` (par défaut) : n'affiche que les messages de retard ou de suppression |
| `[ephemeris]` | `enabled = false` : masque l'éphéméride de la disposition Ambiance (par défaut `true` ; modifiable dans l'admin) |
| `[lines.X]` | Une ligne : libellé, identifiant IDFM (`C01741` pour U, `C01736` pour N), couleur |
| `[[slots]]` | Une plage horaire et ses cartes `[[slots.panels]]` |

### Plages horaires
```toml
[[slots]]
name = "Matin"
start = "06:00"
end = "10:00"
days = ["lun", "mar", "mer", "jeu", "ven"]   # facultatif ; absent = tous les jours

  [[slots.panels]]
  line = "U"                        # une ligne définie dans [lines.U]
  station = "La Verrière"           # gare de départ
  stop_area_id = "43147"            # identifiant de la gare (vide = recherche automatique)
  direction = "La Défense"          # texte affiché « vers … »
  destination_match = ["Defense"]   # garde les trains dont la destination contient un de ces mots
  walk_minutes = 0                  # temps de marche jusqu'à la gare (0 = désactivé)
```
- Une plage est active si `début ≤ heure < fin` ; une plage comme `22:00` → `01:00` passe minuit.
- Si deux plages se chevauchent, la première de la liste l'emporte.
- Les mots de `destination_match` sont comparés sans accents ni majuscules.
- Identifiants des gares déjà renseignés : La Verrière `43147`, La Défense `470549`, Gare Montparnasse `43238`.
  Pour une autre gare : `python3 -m quai --find "Nom de la gare"`.

---

## 4. Démarrer, arrêter, redémarrer

Quai se compose de deux éléments :
- le **serveur** (service systemd `quai`), qui interroge les API et sert l'interface ;
- l'**affichage** (Chromium en plein écran), lancé à l'ouverture de la session graphique.

### Le serveur
| Action | Commande |
|--------|----------|
| Démarrer | `sudo systemctl start quai` |
| Arrêter | `sudo systemctl stop quai` |
| Redémarrer (après modification de `config.toml`) | `sudo systemctl restart quai` |
| Voir l'état | `systemctl status quai` |
| Journaux en direct | `journalctl -u quai -f` |
| Ne plus lancer au démarrage du Pi | `sudo systemctl disable quai` |
| Relancer au démarrage du Pi | `sudo systemctl enable quai` |

### L'affichage plein écran
Ces commandes marchent aussi depuis une connexion SSH :

| Action | Commande |
|--------|----------|
| Lancer | `~/quai/deploy/kiosk.sh start` |
| Fermer (rend la main au bureau) | `~/quai/deploy/kiosk.sh stop` |
| Relancer | `~/quai/deploy/kiosk.sh restart` |

Si Chromium se ferme ou plante, il est relancé automatiquement : utilisez `kiosk.sh stop` pour le
fermer pour de bon, ou le bouton **Fermer l'affichage** de l'admin (onglet Maintenance,
toucher deux fois). Le serveur continue de tourner ; `kiosk.sh start` ou une nouvelle session
relance l'affichage. Avec un clavier branché, `Alt+F4` ferme la fenêtre (elle revient aussitôt).

### Tout arrêter / tout relancer
```bash
~/quai/deploy/kiosk.sh stop && sudo systemctl stop quai      # tout arrêter
sudo systemctl start quai && ~/quai/deploy/kiosk.sh start    # tout relancer
```

### Désinstaller
```bash
~/quai/deploy/uninstall.sh
```
Le service et le démarrage automatique sont supprimés ; le dossier et `config.toml` restent en place.

---

## 5. Mise à jour

`config.toml` n'est **jamais** écrasé par une mise à jour.

### Avec git (recommandé)
```bash
cd ~/quai
./deploy/update.sh
```
Le script récupère la dernière version, lance les tests, réapplique l'installation et redémarre
le service. L'écran se recharge tout seul dans la minute. **Si des tests échouent, le dossier
revient à la version d'avant** et rien n'est réinstallé : le service continue avec l'ancienne
version. `./deploy/update.sh --force` installe malgré tout.

### Depuis l'admin (sans SSH)
Onglet **Maintenance** → **Rechercher une mise à jour** : le Pi récupère les nouveautés (`git fetch`) et
les liste, sans rien modifier. **Installer** (deuxième toucher pour confirmer) :
1. le code avance jusqu'à la version listée, et rien de plus (`git merge --ff-only`) ;
2. les tests sont lancés ; **s'ils échouent, le code revient à la version d'avant** et l'erreur
   s'affiche, sans redémarrage ;
3. s'ils passent, le service redémarre et l'écran se recharge tout seul.

Tout se fait sans `sudo` : seul le code change. Si la mise à jour touche `deploy/` (service
systemd, installation, kiosque), l'admin le signale et un bandeau reste affiché jusqu'à ce que
`./deploy/update.sh` soit lancé en SSH.

Conditions : dossier cloné avec git, branche qui suit le dépôt distant, aucun fichier du dépôt
modifié sur le Pi (`config.toml` ne compte pas), et `git pull` qui marche sans mot de passe
(dépôt public en HTTPS, ou clé SSH sans phrase de passe). Sinon, l'admin dit ce qui bloque.
Une version installée ainsi reste **à l'essai** jusqu'à ce que le serveur ait tourné une minute.
Si elle ne démarre pas (3 démarrages ratés de suite), le Pi **revient tout seul à la version
d'avant** et l'admin l'annonce dans l'onglet Maintenance. En dernier recours, l'ancien commit est
noté dans le journal (`journalctl -u quai | grep "Mise à jour"`) : `git reset --hard <commit>` puis
`sudo systemctl restart quai`.

### Sans git
1. Remplacer le contenu du dossier `~/quai` par la nouvelle version **en gardant `config.toml`**
   (et, si possible, le dossier `.cache/`).
2. Lancer :
   ```bash
   cd ~/quai
   ./deploy/update.sh
   ```

---

## 6. Dépannage

| Problème | Que faire |
|----------|-----------|
| Écran noir ou « page inaccessible » | `systemctl status quai` puis `journalctl -u quai -n 50` |
| « Erreur de configuration » dans les journaux | Corriger le champ indiqué dans `config.toml`, puis `sudo systemctl restart quai` |
| Cartes « Clé API PRIM manquante » | Renseigner `api_key`, puis redémarrer le service |
| Une carte reste vide alors que des trains circulent | `python3 -m quai --check`, puis ajuster `destination_match` ou `line_ref` |
| Avertissement « Aucun train de la ligne … » dans les journaux, carte vide | Aucun train de cette ligne dans la réponse : ligne interrompue, ou identifiant de ligne (`line_ref`) erroné ; vérifier avec `--check` |
| Gare introuvable | `python3 -m quai --find "Nom"` et recopier l'identifiant dans `stop_area_id` |
| L'écran se met en veille | `sudo raspi-config nonint do_blanking 1`, puis redémarrer |
| Afficher les trains en dehors des plages pour tester | `python3 -m quai --force-slot Matin` (après `sudo systemctl stop quai`) |
| « Le Pi n'est pas joignable depuis le réseau » en associant un téléphone | Mettre `host = "0.0.0.0"` dans `[general]`, puis `sudo systemctl restart quai` |
| Le téléphone n'ouvre pas `raspberry.local` | Vérifier qu'il est sur le Wi-Fi de la maison et le nom du Pi (`hostname`) ; sinon, ouvrir `http://<adresse IP du Pi>:8080/telephone` et associer de nouveau |
| Télécommande : « écran injoignable » | L'affichage du Pi est fermé ou figé : le rouvrir (`deploy/kiosk.sh start`) ou redémarrer le service |
| Téléphone perdu | Sur l'écran : admin → Téléphones → **Retirer** |

Diagnostic complet de l'état des sources : <http://localhost:8080/api/health>.

### Commandes utiles
```bash
python3 -m quai                        # lancer le serveur à la main (lit config.toml)
python3 -m quai --demo                 # fausses données, sans réseau ni clé
python3 -m quai --force-slot Matin     # afficher la plage « Matin » à toute heure
python3 -m quai --force-slot aucune    # forcer la disposition « Ambiance »
python3 -m quai --config /chemin/config.toml
python3 -m quai --find "La Défense"    # chercher l'identifiant d'une gare
python3 -m quai --check                # vérifier gares, lignes et filtres
python3 -m quai --verbose              # journaux détaillés
```
Pour lancer à la main pendant que le service tourne, arrêtez-le d'abord (`sudo systemctl stop quai`)
ou utilisez un autre port (`--port 8081`).

---

## 7. Développement et tests

### Installer Python 3.12
Quai a besoin de **Python 3.11 ou plus** (pour lire `config.toml` avec `tomllib`). Sur un Mac,
le `python3` fourni par Apple est en 3.9 et donne l'erreur
*« Python 3.11 ou plus est nécessaire pour lire config.toml »*. Vérifier la version :
```bash
python3 --version
```

**macOS** (avec [Homebrew](https://brew.sh)) :
```bash
brew install python@3.12
python3.12 --version          # Python 3.12.x
```
Pour que `python3` désigne aussi la 3.12, ajouter à `~/.zshrc` puis ouvrir un nouveau terminal :
```bash
export PATH="$(brew --prefix python@3.12)/libexec/bin:$PATH"
```

**Linux (Debian, Ubuntu, Raspberry Pi OS)** : Bookworm et Ubuntu 24.04 fournissent déjà
Python 3.11 ou 3.12 (`sudo apt install python3`). Sur une version plus ancienne, passer à une
version récente du système plutôt que d'installer Python à la main.

**Windows** : installer Python 3.12 depuis [python.org](https://www.python.org/downloads/)
(cocher *Add python.exe to PATH*), puis utiliser `py -3.12` à la place de `python3.12`.

Les commandes ci-dessous utilisent `python3.12` ; `python3` convient aussi s'il est en 3.11 ou plus.

### Essayer sur un ordinateur
```bash
python3.12 -m quai --demo     # puis ouvrir http://localhost:8080
```
Le mode démo fonctionne sans clé ni réseau : il fabrique des réponses au format réel des API.
Pour simuler l'écran, réglez la fenêtre du navigateur sur 800 × 480 ou 1280 × 720.

### Tests
```bash
python3.12 -m unittest discover -s tests -v  # tests Python (bibliothèque standard)
node --test 'tests_js/*.test.mjs'            # tests JavaScript (Node 20+, poste de développement)
```
Avec un Python plus ancien que 3.11, une quinzaine de tests sont ignorés (*skipped*), dont ceux
qui vérifient l'écriture de `config.toml` depuis l'admin, et le serveur ne démarre pas : lancer
les tests avec `python3.12` (pas le `python3` de macOS, en 3.9) et vérifier qu'aucun n'est
ignoré hors tests de déploiement.
Les tests JavaScript se lancent avec le motif entre guillemets : `node --test tests_js/` (dossier
seul) échoue sous Node 24.

### Versions et tags
**Chaque tag change le numéro de version.** Avant de poser un tag, mettre à jour `__version__`
dans `quai/__init__.py` (seul endroit où il est écrit : serveur, `--version`, `/api/config` et
`User-Agent` le lisent) et le committer ; le tag est posé sur ce commit. Numérotation
`MAJEUR.MINEUR.CORRECTIF` : correctifs seuls → `1.1.1`, nouveautés → `1.2.0`, changement qui
demande une intervention sur le Pi (configuration, `deploy/`) → `2.0.0`. Le tag porte le numéro
(`v1.2.0`) ; un repère supplémentaire (`avant-relecture-…`) reste possible, mais accompagné du
changement de version.

### Captures d'écran automatiques
```bash
node tools/screenshots.mjs                    # résultat dans screenshots/
node tools/screenshots.mjs --python python3.12  # si python3 est plus ancien que 3.11
node tools/screenshots.mjs --browser "/chemin/vers/chromium"
node tools/screenshots.mjs --out docs/captures  # met à jour les captures versionnées
```
Les deux dispositions, les panneaux de détail (météo, ligne, éphéméride), les quatre onglets de
l'admin, le QR code d'association et le message affiché quand un téléphone agit, en 800 × 480 et
1280 × 720 ; puis la page du téléphone (association, télécommande, réglages, état, maintenance) en
390 × 844. Les captures du dépôt sont dans [`docs/captures/`](docs/captures/).

### Organisation du code
```
quai/            serveur Python (bibliothèque standard uniquement)
  config.py        lecture et validation de config.toml
  schedule.py      plage horaire active et prochaine plage
  siri.py          lecture des « Prochains passages » (SIRI) et filtrage
  navitia.py       départs du calculateur IDFM (complément aux gares terminus)
  traffic.py       lecture des messages d'info trafic
  weather.py       météo Open-Meteo, codes météo → libellés et icônes
  ephemeris.py     éphéméride Wikipédia (faits marquants du jour)
  stops.py         recherche des identifiants de gares
  transport.py     service transports (cache, erreurs, quota)
  cache.py         cache à durée de vie, conservation en cas d'erreur
  http_client.py   client HTTP minimal, messages d'erreur pour l'écran
  payload.py       lecture prudente des réponses JSON
  prefetch.py      préchargement des sources en arrière-plan
  demo.py          fausses réponses d'API pour le mode démo
  server.py        serveur HTTP et routes /api/*
  admin.py         réglages de l'admin et écriture ciblée de config.toml
  phones.py        téléphones associés : codes d'association, clés, liste
  remote.py        télécommande : commandes du téléphone vers l'écran
web/             interface (HTML, CSS, JavaScript sans framework ni compilation)
  js/theme.js      thèmes : Ciel (couleurs du moment, soleil et lune), Aurore, Fenêtre, Palettes, Orbite, Néon
  telephone.html   page du téléphone (js/phone.js) ; js/qr.js génère les QR codes
tests/           tests Python et réponses d'API enregistrées (fixtures/)
tests_js/        tests des fonctions pures de web/js/lib.js et du générateur de QR codes
deploy/          installation, mise à jour, service systemd, kiosque
tools/           captures d'écran automatiques
```

### API interne
| Route | Contenu |
|-------|---------|
| `GET /api/config` | Réglages utiles à l'interface (jamais la clé) |
| `GET /api/weather` | Météo actuelle, heures et jours à venir |
| `GET /api/ephemeris` | Faits marquants du jour (année, texte), du plus récent au plus ancien |
| `GET /api/transport` | Plage active, cartes et départs (ou prochaine plage) ; `?slot=Soir` : affiche cette plage à la place de la plage normale (aperçu, changement de direction) |
| `GET /api/health` | État du serveur et dernier succès de chaque source |
| `POST /api/refresh` | Force le rafraîchissement de toutes les sources (corps JSON obligatoire, ex. `{}`) |
| `GET /api/admin` | Réglages modifiables, état des sources, informations système |
| `POST /api/admin/settings` | `{"changes": {"night_mode.start": "22:30", …}}` : applique et enregistre (JSON obligatoire) |
| `POST /api/admin/restart` | Redémarre le serveur (même processus, mêmes options) |
| `POST /api/admin/remote` | Télécommande : `{"action": "peek"}` (aussi `unpeek`, `switch`, `refresh`, `reload`, `end_slot` / `resume_slot` pour terminer la plage en cours plus tôt ou la reprendre, ou `dim` avec `"value": true/false`) |
| `POST /api/admin/pair/start`, `…/pair/cancel` | Écran du Pi : affiche ou annule un code d'association (adresse du QR code) |
| `POST /api/admin/phones/revoke` | Écran du Pi : `{"id": "…"}` retire un téléphone |
| `POST /api/phone/pair` | Téléphone : `{"code": "…", "name": "…"}` échange le code contre une clé complète (`token`) et sa clé limitée (`remote_token`), à joindre ensuite dans l'en-tête `X-Quai-Phone` |
| `GET /api/screen/events` | Écran du Pi : attend les commandes (requête longue, 25 s) et transmet son état |

### Licences
La police [Inter](https://rsms.me/inter/) est distribuée sous licence SIL Open Font License 1.1
(`web/fonts/LICENSE.txt`). Données : Open-Meteo (CC BY 4.0), Île-de-France Mobilités (PRIM) et Wikipédia (CC BY-SA 4.0).
