# Quai — Tableau de bord tactile pour Raspberry Pi 5

**Spécifications fonctionnelles et techniques — v0.1 (brouillon à valider)**
Auteur : Frédéric DiB · Rédaction : Claude · Date : 9 décembre 2026

---

## 1. Contexte et objectifs

Quai est une application de tableau de bord qui tourne en permanence sur un Raspberry Pi 5 relié à un écran tactile 7 pouces. Elle montre d'un coup d'œil :

- la **date et l'heure** ;
- la **météo** (conditions actuelles et prévisions) ;
- les **prochains trains** sur les lignes Transilien **U** et **N**, uniquement aux heures où ils sont utiles (trajets domicile ↔ travail).

### Objectifs

| # | Objectif | Critère de réussite |
|---|----------|---------------------|
| O1 | Lisible à 2–3 m | L'heure et le délai du prochain train se lisent sans s'approcher |
| O2 | Pensée pour le tactile | Toutes les zones interactives font au moins 48 × 48 px, aucune interaction au survol |
| O3 | Design soigné | Thème sombre cohérent, typographie maîtrisée, animations discrètes |
| O4 | Fiable 24 h/24 | Redémarre seule, survit aux coupures réseau, aucune fuite mémoire sur 7 jours |
| O5 | Facile à configurer | Un seul fichier texte commenté, aucune modification de code nécessaire |
| O6 | Code propre et testé | Code commenté, tests unitaires sur toute la logique métier |

### Hors périmètre (v1)

- Interface d'administration graphique (la configuration se fait dans le fichier).

---

## 2. Matériel et environnement cible

| Élément | Valeur |
|---------|--------|
| Carte | Raspberry Pi 5 (4 ou 8 Go) |
| Écran | 7" tactile: Touch Display 2 en **1280 × 720** (après rotation paysage) |
| Orientation | Paysage |
| Système | Raspberry Pi OS (Bookworm ou Trixie), bureau Wayland (labwc) |
| Navigateur | Chromium en mode kiosque |
| Langage serveur | Python 3.11 ou plus, **bibliothèque standard uniquement** (aucun `pip install` requis) |
| Réseau | Wi-Fi ou Ethernet, accès Internet sortant |

> **Le choix « zéro dépendance »** est volontaire : l'installation se résume à copier un dossier, et rien ne casse lors des mises à jour du système.

---

## 3. Fonctionnalités

### 3.1 Date et heure (toujours visible)

- Heure au format **HH:MM** en très grand, avec les secondes en petit à côté (désactivables).
- Date complète en français : « Mercredi 9 décembre ».
- Mise à jour chaque seconde à partir de l'horloge du Pi (synchronisée par NTP).
- Fuseau horaire : `Europe/Paris`, réglable dans la configuration.

### 3.2 Météo (toujours visible)

**Affichage principal**

- Icône de la condition actuelle (variante jour ou nuit).
- Température actuelle en grand, ressenti en dessous.
- Libellé en français : « Partiellement nuageux », « Pluie faible »…
- Indicateurs secondaires : vent (km/h), humidité (%), probabilité de pluie sur l'heure.
- Mini-frise des **6 prochaines heures** : heure, icône, température.

**Détail (au toucher de la zone météo)**

- Panneau qui monte depuis le bas avec :
  - les 12 prochaines heures (température, icône, probabilité de pluie) ;
  - les 6 prochains jours (min/max, icône, probabilité de pluie) ;
  - lever et coucher du soleil.

**Source** : Open-Meteo (gratuit, sans clé). Rafraîchissement toutes les **10 minutes**.

### 3.2 bis Éphéméride (disposition Ambiance)

- Sous la date, un fait marquant survenu à la date du jour : année en blanc, texte en gris, 3 lignes
  au plus (hauteur fixe : l'horloge ne bouge pas quand le texte change).
- Un fait toutes les **20 s**, en fondu ; l'ordre se déduit de l'heure (même fait après un rechargement).
- Au toucher : panneau avec tous les faits du jour, du plus récent au plus ancien.
- Texte nettoyé : renvois à l'illustration de Wikipédia retirés (« (photo) », « (tableau) »…),
  majuscule initiale, point final ; années négatives en « 44 av. J.-C. ».
- Masqué si `[ephemeris] enabled = false` (réglable dans l'admin) ou si aucun fait n'est disponible.

**Source** : sélection « Éphéméride » de Wikipédia en français
(`https://fr.wikipedia.org/api/rest_v1/feed/onthisday/selected/MM/JJ`, gratuit, sans clé).

### 3.3 Transports (visible seulement sur les plages horaires)

#### 3.3.1 Plages horaires

Le widget transports n'apparaît que pendant les plages définies dans la configuration. Configuration par défaut :

| Plage | Horaires | Ligne U | Ligne N |
|-------|----------|---------|---------|
| **Matin** | 06:00 → 10:00 | Départs de **La Verrière** vers **La Défense** | Départs de **La Verrière** vers **Paris-Montparnasse** |
| **Soir** | 17:00 → 21:00 | Départs de **La Défense** vers **La Verrière** | Départs de **Paris-Montparnasse** vers **Rambouillet** (trains desservant La Verrière) |
| Autres heures | — | masqué | masqué |

Règles :

- Une plage est active si `début ≤ heure < fin`. Les plages qui passent minuit (ex. 22:00 → 01:00) sont prises en charge.
- Chaque plage peut être restreinte à certains jours (ex. du lundi au vendredi). Par défaut : tous les jours.
- Si deux plages se chevauchent, la première de la liste l'emporte.
- **Hors plage, le serveur n'interroge pas l'API transports** (économie du quota).
- Hors plage, un petit rappel discret indique la prochaine plage : « Trains à partir de 17:00 ».
  Un toucher sur ce rappel (bouton « Voir ») affiche pendant **30 s** la disposition « Trajet » de la plage
  choisie par `[preview] slot` (ex. `"Matin"` pour la direction Paris ; vide = la prochaine plage),
  avec un bouton « Retour · 24 s » pour revenir plus tôt (`GET /api/transport?slot=<nom>`, champ `slot.preview`).
- Un mode « forcer une plage » (option en ligne de commande) permet de tester l'affichage à toute heure.

#### 3.3.2 Contenu d'une carte de ligne

Une carte par ligne, empilées verticalement.

**En-tête**

- Pastille de ligne aux couleurs officielles (U : `#B90845`, N : `#00A88F`) avec la lettre.
- Direction : « vers La Défense ».
- Gare de départ en petit : « depuis La Verrière ».
- Indicateur d'état du trafic à droite :
  - point vert + « Trafic normal » ;
  - point orange + « Travaux prévus à 22:57 » (ou « Perturbation prévue à … ») quand le trafic est
    normal mais qu'une perturbation commence dans les 12 heures (mêmes filtres, pannes d'équipement
    exclues) ; « demain à 05:00 » si elle commence le lendemain ; heures Navitia lues à l'heure de
    Paris quel que soit le fuseau de l'écran ; son message apparaît dans le détail de la ligne ;
  - point orange + « Info trafic » (retards, ou travaux et information si `only_delays = false`) ;
  - point rouge + « Perturbé » (trafic interrompu ou fortement perturbé).

**Prochains départs** (3 sur la carte)

| Élément | Règle d'affichage |
|---------|-------------------|
| Délai | « 4 min » en grand. « À quai » si le train est en gare, « Départ » si ≤ 0 min |
| Heure | Heure de départ prévue réelle (ex. 07:42) |
| Retard | Si le départ réel dépasse l'horaire théorique : heure théorique barrée + badge orange « +3 min » |
| Suppression | Ligne entière en rouge, délai remplacé par « Supprimé », heure barrée |
| Voie | Puce « Voie 2 » si l'information est connue |
| Mission | Code mission en petit (ex. « DEFI ») si disponible |

- Le premier départ est mis en valeur (taille et contraste supérieurs).
- Le décompte se met à jour chaque seconde côté écran, sans attendre le rafraîchissement des données.
- Les départs déjà passés disparaissent automatiquement.
- **Temps de trajet jusqu'à la gare (optionnel)** : si `walk_minutes` est renseigné, les trains qu'on ne peut plus attraper sont grisés et la carte affiche « Partir dans X min » pour le prochain train atteignable.

**Détail (au toucher de la carte)**

- Panneau avec jusqu'à **8 départs** et le texte complet des messages d'info trafic en cours.

**Changement de direction**

- Petit bouton « ⇄ Direction » en bas de la colonne de gauche (masqué s'il n'y a qu'une plage).
- Il affiche pendant **30 s** la plage suivante dans l'ordre du fichier (Matin → Soir → Matin…), avec le
  bouton « Retour · 24 s » ; revenir sur la plage normale met fin à l'aperçu.
- Côté API : `GET /api/transport?slot=<nom>` remplace la plage active (`slot.preview = true`) ; `/api/config` liste les plages (`slots`).

**Fin anticipée de la plage** (« tout le monde est rentré »)

- Bouton « ⌂ Terminer » à côté de « ⇄ Direction » (masqué pendant un aperçu et pour une plage forcée
  par `--force-slot`) ; sur le téléphone, « Terminer les trains » remplace « Voir les trains » pendant une plage.
- L'écran passe à la disposition Ambiance jusqu'à l'heure de fin prévue de la plage, puis tout redevient
  normal : la plage suivante s'affiche à son heure. Le rappel du haut devient « Trains Soir terminés plus tôt ·
  Reprendre » (téléphone : « Reprendre les trains ») pour annuler.
- L'état est tenu par le serveur (`POST /api/admin/remote` avec `end_slot` / `resume_slot`, depuis l'écran du
  Pi ou un téléphone associé) : l'écran et les téléphones voient la même chose. Il est perdu au redémarrage du
  service, et la plage réapparaît alors.

**Sources** :
- Prochains passages : API PRIM d'Île-de-France Mobilités « Prochains passages — requête unitaire » (`stop-monitoring`), interrogée par zone d'arrêt (`STIF:StopArea:SP:<ZdAId>:`), comme l'exige IDFM pour les données SNCF depuis le 13/03/2025.
- Complément aux terminus : « Prochains passages » ne publie les trains qui partent de leur terminus
  (U à La Défense, N à Paris Montparnasse) qu'au dernier moment. Quand une carte retient moins de 3 départs
  (ou si « Prochains passages » échoue), Quai demande les départs du calculateur IDFM (Navitia,
  `/v2/navitia/stop_points/stop_point:IDFM:monomodalStopPlace:<ZdAId>/lines/line:IDFM:<code>/departures`,
  `data_freshness=realtime`), filtrés de la même façon, qui comblent les trains absents de « Prochains passages » : un train annoncé
  des deux côtés (heures prévues à moins de 90 s) garde sa version temps réel (voie, retard, suppression).
  Horaires prévus corrigés du temps réel quand il existe (statut `unknown` sinon) ; pas de voie. Même cache de 30 s,
  par gare et par ligne ; `--check` affiche aussi ce complément.
- Info trafic : API PRIM « Calculateur IDFM — Messages info trafic v2 » (`line_reports`).
  Par défaut (`[traffic] only_delays = true`), seuls les messages de **retard ou de suppression** sont gardés :
  effet `NO_SERVICE`, `REDUCED_SERVICE` ou `SIGNIFICANT_DELAYS`, ou, hors travaux (`cause` / `category`),
  texte contenant « retard », « supprimé », « interrompu », « annulé », « ne circule pas »…
- Une **clé API PRIM gratuite** est nécessaire (inscription sur prim.iledefrance-mobilites.fr).

Fréquences de rafraîchissement : départs toutes les **30 s**, info trafic toutes les **2 min**.

#### 3.3.3 Filtrage par direction

L'API renvoie tous les trains passant par la gare. Le serveur ne garde que ceux qui :

1. appartiennent à la bonne ligne (identifiant IDFM de la ligne, ex. `C01741`) ;
2. ont une destination qui contient l'un des mots-clés configurés (ex. `Défense`), comparaison sans accents ni majuscules.

Si aucun train de la réponse ne porte de code de ligne (format modifié par IDFM), le filtre par ligne est ignoré et seul le filtre par destination s'applique, avec un avertissement dans les journaux. Si la réponse contient d'autres lignes mais aucun train de la ligne attendue (ligne interrompue, ou identifiant erroné), la carte n'affiche aucun départ : jamais les trains d'une autre ligne. Un avertissement est écrit dans les journaux et `--check` le signale.

### 3.4 Disposition selon le contexte

L'écran a deux dispositions, avec un fondu de 400 ms entre les deux :

**Disposition « Trajet »** (plage horaire active)

```
┌──────────────────────────┬─────────────────────────────────┐
│ 07:38 ²⁴                 │ [U] vers La Défense    ● Normal │
│ Mercredi 9 décembre      │  4 min   07:42   Voie 2         │
│                          │  19 min  07:57   Voie 2         │
│ ☁  8°  Nuageux           │  34 min  08:12                  │
│    Ressenti 5°           ├─────────────────────────────────┤
│ 08h 09h 10h 11h 12h 13h  │ [N] vers Montparnasse  ● Info   │
│  7°  8°  9°  10° 11° 11° │  7 min   07:45  +3 min  Voie 1  │
│                          │  22 min  08:00          Voie 1  │
│ ● À jour                 │  Supprimé  08:15                │
└──────────────────────────┴─────────────────────────────────┘
```

Proportions : environ 42 % / 58 %.

**Disposition « Ambiance »** (hors plage)

```
┌────────────────────────────────────────────────────────────┐
│                                      Trains à partir de 17:00│
│                        14:32                               │
│                  Mercredi 9 décembre                       │
│     1889  Inauguration de la tour Eiffel à Paris…          │
│                                                            │
│   ☁ 8°  Nuageux  │ Jeu ☀ 9/3 │ Ven 🌧 8/4 │ Sam … │ Dim … │
└────────────────────────────────────────────────────────────┘
```

Grande horloge centrée, éphéméride sous la date, météo actuelle et prévisions sur 5 jours en bas.

### 3.5 Interactions tactiles

| Geste | Zone | Effet |
|-------|------|-------|
| Toucher | Zone météo | Ouvre le détail météo |
| Toucher | Carte de ligne | Ouvre le détail de la ligne (8 départs + info trafic) |
| Toucher | Horloge | Bascule la luminosité réduite (mode nuit manuel) |
| Toucher | Fond grisé ou bouton × | Ferme le panneau ouvert |
| Glisser vers le bas | Panneau ouvert | Ferme le panneau |
| Toucher | Indicateur « À jour » | Force le rafraîchissement immédiat |

Règles d'ergonomie :

- Cibles tactiles d'au moins 48 × 48 px (à l'échelle 800 × 480).
- Retour visuel immédiat à l'appui : léger enfoncement (`scale(0.98)`) et éclaircissement.
- Pas de sélection de texte, pas de zoom par pincement, pas de menu contextuel, pas de « tirer pour recharger ».
- Curseur masqué (réglable).
- Un panneau ouvert se referme tout seul après **30 s** sans interaction.

### 3.6 Mode nuit

- Plage configurable (par défaut 23:00 → 06:30).
- La luminosité de l'interface descend à environ 30 % et les couleurs se réchauffent légèrement.
- Un toucher n'importe où rétablit la pleine luminosité pendant 60 s.
- (Optionnel, v1.1) pilotage réel du rétroéclairage via `/sys/class/backlight` si l'écran le permet.

### 3.7 États dégradés

| Situation | Comportement |
|-----------|--------------|
| Pas de réseau au démarrage | Horloge fonctionnelle, cartes météo et transports en « Chargement… » puis « Connexion indisponible », nouvelles tentatives automatiques |
| API en erreur après un succès | Dernières données conservées, mention « Données de 14:20 » en orange. Au-delà de 10 min pour les trains, les délais sont remplacés par les heures seules |
| Clé PRIM absente | Message clair sur la carte : « Clé API PRIM manquante — voir config.toml » |
| Gare introuvable | Message sur la carte avec le nom de la gare en cause |
| Aucun départ trouvé | « Aucun départ prévu dans l'heure » |
| Quota API dépassé (HTTP 429) | Les rafraîchissements s'espacent (×2, jusqu'à 5 min), message discret |

---

## 4. Design

### 4.1 Principes

- **Thème sombre** : reposant la nuit, bon contraste, discret dans une pièce.
- Hiérarchie forte : l'heure et le délai du prochain train dominent ; le reste est secondaire.
- Aucune décoration gratuite. Les couleurs vives sont réservées aux lignes et aux états (normal, retard, suppression).

### 4.2 Palette

| Rôle | Couleur |
|------|---------|
| Fond | `#0B0E14` avec un léger halo radial qui varie selon la météo et le moment de la journée |
| Cartes | `rgba(255,255,255,0.045)`, bordure `rgba(255,255,255,0.07)`, rayon 20 px |
| Texte principal | `#EEF1F7` |
| Texte secondaire | `#8A93A6` |
| OK | `#3DDC97` |
| Attention / retard | `#FFB547` |
| Perturbation / suppression | `#FF5C6C` |
| Ligne U | `#B90845` |
| Ligne N | `#00A88F` |

Contraste du texte principal sur le fond : supérieur à 12:1. Texte secondaire : au moins 4,5:1.

### 4.2 bis Thème « Ciel » (facultatif)

Choisi dans l'admin (onglet Thème), depuis un téléphone associé ou par `[general] theme = "ciel"` ;
le thème **Classique** (palette ci-dessus) reste celui par défaut et n'est pas modifié.

- **Fond** : un calque de couleur par moment de la journée, calculé à partir des heures de lever et de
  coucher du soleil (Open-Meteo) : aube (lever − 45 min à lever + 30 min), journée, lumière dorée
  (coucher − 75 min à coucher + 10 min), heure bleue (jusqu'à coucher + 1 h), nuit. Passage d'un moment
  à l'autre par un fondu d'opacité de 90 s. Sans heures de lever et de coucher : nuit.
- **Météo** : ciel couvert, pluie, neige, orage → voile gris ; étoiles seulement la nuit par ciel dégagé
  (moins nombreuses par ciel partiellement nuageux, quelques-unes à l'heure bleue).
- **Écran d'accueil** : arc pointillé au-dessus de l'horizon avec le soleil (du lever au coucher) ou la
  lune et sa phase (du coucher au lever suivant), heures de lever et de coucher aux extrémités ; année du
  fait de l'éphéméride en filigrane (contour fin, très transparent).
- **Trajet** : couleurs atténuées (opacité 55 %), ni arc ni année : les départs restent prioritaires.
- Aube et lumière dorée : texte secondaire éclairci sur l'écran d'accueil pour garder le contraste.
- Tous ces éléments sont décoratifs (`pointer-events: none`) et animés seulement en opacité.

### 4.2 ter Thèmes animés (facultatifs)

Aurore, Fenêtre, Palettes, Orbite et Néon (`[general] theme = "aurore"`, `"fenetre"`, `"palettes"`,
`"orbite"`, `"neon"` ; accents acceptés). Règles communes :

- Un calque décoratif par thème (`.fx--…`, `pointer-events: none`), invisible tant que le thème n'est pas
  choisi ; ses animations ne sont déclarées que pour le thème actif. Seules `transform` et `opacity` sont
  animées. Étoiles, gouttes et flocons sont placés une fois, par un tirage reproductible.
- **Trajet** : décor atténué (opacité 50 %), cartes plus opaques (`rgba(6,9,16,0.6)`).
- Aucun élément décoratif ne recouvre une cible tactile.

| Thème | Écran |
|-------|-------|
| Aurore | Trois voiles en dégradé radial qui ondulent (22–34 s), stries verticales qui glissent, étoiles qui scintillent, montagnes en silhouette. Ciel couvert : voiles à 40 %, étoiles à 15 % (même couverture que « Ciel ») |
| Fenêtre | Lumières floues de la ville, vitre légèrement teintée, voile sombre au centre pour la lisibilité. Selon l'icône météo : pluie et drizzle → pluie oblique et gouttes qui glissent ; neige → flocons qui se balancent ; orage → pluie et éclairs ; brouillard → brume qui dérive ; sinon rien ne tombe. Fond plus clair le jour |
| Palettes | Horloge sur volets (`clockHtml`) : seul le volet qui change bascule (moitié haute de l'ancien caractère rabattue en 0,3 s) ; tout bascule à l'arrivée sur le thème. Date sur petits volets, fait de l'éphéméride en capitales, lettre par lettre (12 ms d'écart), mots jamais coupés |
| Orbite | Disposition Ambiance en deux colonnes : anneaux à gauche (24 h doré du lever au coucher réels, 6 h–18 h s'ils sont inconnus ; secondes ; minutes), heure au centre ; date et éphéméride à droite. Les anneaux tournent en 1 s linéaire, sans tour à l'envers au passage de 59 à 0 |
| Néon | Soleil rayé derrière l'heure, ligne d'horizon à 66 %, sol quadrillé en perspective qui défile ; heure rose lumineuse (allumage qui grésille, puis léger scintillement toutes les 9 s), date en capitales bleues, éphéméride et météo sur fond sombre |

**Admin** : les thèmes sont présentés en carrousel (cartes avec vignette, 2 cartes et le début de la
suivante à l'écran), aimanté carte par carte. Défilement au doigt natif ; à la souris (ou écran tactile
vu comme une souris) par glissement, sans choisir le thème sous le pointeur. Flèches (d'une page) et un
point par thème (jusqu'à sa carte, point vert pour le thème choisi). La position est gardée d'un rendu à
l'autre ; à l'ouverture, le carrousel montre le thème choisi.

### 4.3 Typographie

- Police **Inter** (licence libre OFL), **embarquée** dans l'application : aucun appel à un service de polices en ligne.
- Horloge : Inter Display Light.
- Tous les chiffres en chasse fixe (`tabular-nums`) pour que l'heure et les décomptes ne « sautent » pas.

| Élément | Taille (base 800 × 480) |
|---------|--------------------------|
| Horloge (Trajet) | 72 px |
| Horloge (Ambiance) | 160 px |
| Délai du 1er train | 32 px |
| Température actuelle | 48 px |
| Texte courant | 15 px |
| Libellés secondaires | 12 px minimum |

### 4.4 Adaptation à la résolution

Toute l'interface est dimensionnée en `rem`, avec une taille de base calculée à partir de l'écran :

```css
html { font-size: min(2vw, 3.333vh); } /* 16 px en 800×480, 24 px en 1280×720 */
```

Le même rendu s'adapte donc aux deux écrans sans réglage.

### 4.5 Icônes météo

Jeu d'icônes **SVG dessiné pour l'application** (pas de bibliothèque externe) : soleil, lune, nuages, pluie, bruine, neige, orage, brouillard, avec variantes jour/nuit. Dégradés doux, style cohérent avec le reste de l'interface.

### 4.6 Animations

- Fondu entre les dispositions : 400 ms.
- Panneaux : glissement depuis le bas, 280 ms, courbe `cubic-bezier(.2,.8,.2,1)`.
- Arrivée d'un nouveau départ : fondu de 200 ms.
- Animations uniquement sur `transform` et `opacity` (fluide sur le Pi).

---

## 5. Architecture technique

### 5.1 Vue d'ensemble

```
┌──────────────── Raspberry Pi 5 ────────────────┐
│                                                 │
│  Chromium (kiosque)  ──HTTP──▶  Serveur Python  │──▶ Open-Meteo
│  http://localhost:8080          (quai)          │──▶ PRIM IDFM (passages, trafic)
│                                                 │──▶ Wikipédia (éphéméride)
│  HTML / CSS / JS                cache mémoire   │
│                                                 │
└─────────────────────────────────────────────────┘
```

**Pourquoi un petit serveur plutôt qu'une page seule ?**

- La clé API PRIM reste sur le Pi et n'est jamais exposée au navigateur.
- Contourne les restrictions CORS des API.
- Centralise le cache : un seul appel à l'API, quel que soit le nombre d'écrans.
- La logique métier (plages horaires, filtres) est en Python, donc facile à tester.

### 5.2 Arborescence

```
quai/
├── SPEC.md                    ← ce document
├── README.md                  ← installation et utilisation
├── config.example.toml        ← configuration commentée à copier
├── quai/                      ← paquet Python (serveur)
│   ├── __main__.py            ← point d'entrée : python3 -m quai
│   ├── config.py              ← lecture et validation de la configuration
│   ├── schedule.py            ← calcul de la plage horaire active
│   ├── transport.py           ← service transports (départs + trafic)
│   ├── siri.py                ← lecture des réponses « Prochains passages »
│   ├── navitia.py             ← départs Navitia (complément aux gares terminus)
│   ├── traffic.py             ← lecture des messages info trafic
│   ├── weather.py             ← service météo + codes météo → libellés/icônes
│   ├── ephemeris.py           ← éphéméride Wikipédia (faits du jour)
│   ├── stops.py               ← recherche de l'identifiant d'une gare
│   ├── http_client.py         ← client HTTP minimal (délai max, gzip, erreurs)
│   ├── payload.py             ← lecture prudente des réponses JSON
│   ├── cache.py               ← cache à durée de vie limitée
│   ├── prefetch.py            ← préchargement des sources en arrière-plan
│   ├── demo.py                ← fausses données pour le mode démo
│   └── server.py              ← serveur HTTP et routes
├── web/                       ← interface
│   ├── index.html
│   ├── css/style.css
│   ├── js/app.js              ← orchestration, rendu, interactions
│   ├── js/lib.js              ← fonctions pures (formatage, calculs) testées
│   ├── js/theme.js            ← thèmes « Ciel », Aurore, Fenêtre, Palettes, Orbite et Néon
│   ├── js/icons.js            ← icônes météo SVG
│   └── fonts/                 ← Inter (+ licence OFL)
├── tests/                     ← tests unitaires Python
│   ├── fixtures/              ← réponses d'API enregistrées
│   └── test_*.py
├── tests_js/                  ← tests unitaires JS (node --test)
└── deploy/
    ├── install.sh             ← installation complète sur le Pi
    ├── quai.service           ← service systemd
    └── kiosk.sh               ← lancement de Chromium en kiosque
```

### 5.3 Découpage du serveur

Chaque module a une responsabilité unique et ne dépend pas du réseau pour être testé :

- **Fonctions pures** (`schedule`, `siri`, `traffic`, `weather.parse`) : reçoivent des données, renvoient des données. Testées avec des réponses d'API enregistrées.
- **Services** (`TransportService`, `WeatherService`) : reçoivent en paramètres une fonction de téléchargement et une horloge, ce qui permet de les tester avec de faux appels réseau et une heure figée.
- **Serveur** : ne fait que router les requêtes et sérialiser en JSON.

### 5.4 API interne (serveur → interface)

Toutes les réponses sont en JSON, avec `Cache-Control: no-store`.

**`GET /api/config`** — réglages utiles à l'interface (sans la clé API)

```json
{
  "location": "Maurepas",
  "timezone": "Europe/Paris",
  "show_seconds": true,
  "hide_cursor": true,
  "night_mode": { "enabled": true, "start": "23:00", "end": "06:30" },
  "refresh": { "transport_s": 30, "weather_s": 600 }
}
```

**`GET /api/weather`**

```json
{
  "updated_at": "2026-12-09T14:30:00+01:00",
  "stale": false,
  "current": { "temp": 8.2, "feels_like": 5.1, "humidity": 82, "wind_kmh": 14,
               "code": 3, "icon": "cloudy", "label": "Couvert", "is_day": true,
               "rain_prob": 20 },
  "hourly": [ { "time": "15:00", "temp": 8, "icon": "cloudy", "rain_prob": 20 } ],
  "daily":  [ { "date": "2026-12-10", "weekday": "Jeu", "min": 3, "max": 9,
                "icon": "partly-day", "rain_prob": 10 } ],
  "sun": { "sunrise": "08:31", "sunset": "16:55" }
}
```

**`GET /api/ephemeris`**

```json
{
  "enabled": true,
  "date": "2026-12-13",
  "events": [ { "year": 1642, "year_label": "1642",
                "text": "Découverte européenne de la Nouvelle-Zélande par le navigateur néerlandais Abel Tasman." } ],
  "error": null,
  "source": "Wikipédia"
}
```

Désactivée : `{"enabled": false, "date": null, "events": [], "error": null}` (aucun appel à Wikipédia).

**`GET /api/transport`**

```json
{
  "updated_at": "2026-12-09T07:38:10+01:00",
  "active": true,
  "slot": { "name": "Matin", "ends_at": "10:00" },
  "next_slot": null,
  "panels": [
    {
      "line": "U", "label": "Ligne U", "color": "#B90845",
      "station": "La Verrière", "direction": "La Défense",
      "walk_minutes": 0,
      "traffic": { "level": "normal", "messages": [], "upcoming": [] },
      "departures": [
        { "expected": "2026-12-09T07:42:00+01:00",
          "aimed": "2026-12-09T07:42:00+01:00",
          "delay_min": 0, "status": "on_time",
          "platform": "2", "mission": "DEFI",
          "destination": "La Défense", "at_stop": false }
      ],
      "error": null,
      "stale": false
    }
  ]
}
```

Hors plage : `"active": false`, `"panels": []`, `"next_slot": { "name": "Soir", "starts_at": "17:00" }`.
Plage terminée plus tôt : de même, avec `"ended": { "name": "Soir", "ends_at": "21:00", "ends_at_iso": "…" }`
(sinon `"ended": null`).

Valeurs possibles de `status` : `on_time`, `delayed`, `cancelled`, `unknown`.
Valeurs possibles de `traffic.level` : `normal`, `info`, `disrupted`.

**`GET /api/admin`**, **`POST /api/admin/settings`**, **`POST /api/admin/restart`**, **`POST /api/admin/close-kiosk`**,
**`POST /api/admin/update/check`**, **`POST /api/admin/update/install`** — interface d'admin
(appui long de 1,5 s sur l'heure, ou page `/admin`). Réglages modifiables : `night_mode.enabled`,
`night_mode.start`, `night_mode.end`, `general.show_seconds`, `general.theme` (`classique`, `ciel`, `aurore`, `fenetre`, `palettes`, `orbite` ou `neon`),
`traffic.only_delays`, `preview.slot`, `schedule.weekdays_only`, `ephemeris.enabled`.
Ils sont validés, appliqués sans redémarrage, puis écrits dans `config.toml` en ne modifiant que les
lignes concernées (en mode démo : en mémoire seulement). Le texte obtenu est relu et validé avant
d'être enregistré : s'il n'est pas valide ou ne contient pas les nouvelles valeurs (table en ligne,
clés pointées…), rien n'est modifié et l'admin demande une modification à la main. Les modifications
sont appliquées une à une (verrou), pour qu'aucune n'en efface une autre. Les requêtes `POST` doivent être en
`application/json`, ce qui empêche une autre page web de les envoyer. Les routes d'admin et toutes
les routes `POST` refusent (403) un en-tête `Host` inconnu, contre le « DNS rebinding » : sont
acceptés `localhost`, toute adresse IP, le nom de la machine (avec ou sans `.local`) et les noms de
`general.allowed_hosts`. Les `POST` d'admin ne sont acceptés que depuis la machine elle-même
(adresse de bouclage) ou depuis un **téléphone associé** ; depuis un autre appareil, `GET /api/admin`
renvoie `system.read_only: true` et l'interface se met en lecture seule.

**Téléphones associés** (`quai/phones.py`, `quai/remote.py`, page `/telephone`). Sur l'écran,
`POST /api/admin/pair/start` crée un code aléatoire (2 min, usage unique, un seul à la fois) ; l'admin
l'affiche dans un QR code (`web/js/qr.js`, niveau M, versions 1 à 10) menant à
`http://<nom du Pi>.local:<port>/telephone#code=…`. Le téléphone envoie le code et un nom à
`POST /api/phone/pair` et reçoit une clé aléatoire de 256 bits, qu'il joint ensuite à chaque requête
(en-tête `X-Quai-Phone`, non « simple » : une autre page web ne peut pas l'envoyer). Le serveur ne
garde que l'empreinte SHA-256 des clés (`.cache/phones.json`, droits 600 ; en mémoire en démo).
Chaque téléphone a aussi une **clé limitée**, déduite de sa clé (`remote_key` : SHA-256 de la clé
précédée d'un préfixe fixe, donc toujours la même), dont le serveur garde aussi l'empreinte ; pour un
téléphone associé avant son existence, elle est enregistrée à sa première requête avec la clé
complète. La page met la clé complète dans le stockage local et seulement la clé limitée dans son
adresse (`#cle=…`) ; `GET /api/admin` avec la clé complète renvoie `remote_token`, qui remplace une
ancienne adresse portant encore la clé complète.
`GET /api/admin` indique `system.role` : `screen` (bouclage, sans clé), `phone` (clé complète),
`limited` (clé limitée, `system.limited: true`) ou `viewer`. Les droits de chaque action tiennent
dans la table `ADMIN_ACTIONS` de `quai/server.py` : un téléphone peut modifier les réglages et envoyer
des commandes (`POST /api/admin/remote`) avec l'une ou l'autre clé ; redémarrer et mettre à jour
demandent la clé complète (403 sinon) ; associer, retirer (`/api/admin/phones/revoke`) et fermer
l'affichage restent réservés à l'écran. L'écran attend les commandes par requête longue
(`GET /api/screen/events?after=N`, 25 s, réservée au bouclage) en transmettant son état (disposition,
assombri, aperçu, prochaine plage), que le téléphone affiche. Chaque action d'un téléphone (commande,
réglage, redémarrage) est annoncée sur l'écran par un message de 4 s. Le redémarrage relance
`python3 -m quai` dans le même processus (`execve`), sous systemd comme à la main. La fermeture de
l'affichage lance `deploy/kiosk.sh stop` (Chromium de Quai et sa boucle de relance ; le serveur
continue) ; indisponible en mode démo.

Mise à jour (`quai/updater.py`, sans `sudo`, indisponible en démo) : `update/check` vérifie le dépôt
(aucun fichier suivi modifié, branche suivie), fait `git fetch` et liste les commits nouveaux ;
`update/install` avance (`--ff-only`) jusqu'au commit vu par la recherche et pas au-delà, lance
`python3 -m unittest discover -s tests` (120 s max) et, en cas d'échec, revient au commit précédent
(`git reset --hard`, réponse 409 avec la fin de la sortie des tests) ; sinon le serveur redémarre.
Une seule opération à la fois. Une mise à jour qui touche `deploy/` est notée dans
`.cache/update.json` (bandeau dans l'admin) jusqu'au prochain `./deploy/update.sh`.
La version installée y est aussi notée **à l'essai** (`probation`) : `quai/boot.py` compte chaque
démarrage du serveur avant d'importer le reste du programme, le serveur qui tourne 60 s la valide,
et au-delà de 3 démarrages sans validation le dossier revient au commit d'avant (`rolled_back`,
affiché dans l'admin). `./deploy/update.sh` retire le bandeau et l'annonce du retour arrière
(`python3 -m quai.boot deploy-done`) mais garde la mise à l'essai : le garde-fou reste armé.

**`GET /api/health`** — état du serveur et date du dernier succès de chaque source (pour le diagnostic).

### 5.5 Cache et appels réseau

| Source | Durée de cache | Délai max d'appel | En cas d'échec |
|--------|----------------|-------------------|----------------|
| Météo | 10 min | 10 s | Dernière valeur + `stale: true` |
| Éphéméride | 6 h, et nouveau jour = nouvel appel | 10 s | Faits du jour conservés ; sinon module masqué ; nouvel essai après 5 min |
| Départs | 30 s | 8 s | Dernière valeur + `stale: true` |
| Info trafic | 2 min | 8 s | Dernière valeur |
| Identifiant de gare | 30 jours (fichier `.cache/stops.json`) | 15 s | Message d'erreur sur la carte (ou identifiant connu conservé) |

- Un verrou empêche que plusieurs requêtes simultanées déclenchent plusieurs appels identiques.
- Préchargement (`quai/prefetch.py`) : toutes les 5 s, un thread recharge chaque source dont la donnée
  expire dans moins de 5 s (mêmes règles que les requêtes : aucun appel aux trains hors plage). Les
  requêtes de l'écran trouvent donc une donnée fraîche en mémoire, sans attendre le réseau. Il tourne
  au démarrage puis tant que des données sont demandées (`/api/weather`, `/api/transport`,
  `/api/ephemeris`) depuis moins de 3 min : affichage fermé, il s'arrête et ne consomme rien.
- Les cartes d'une réponse `/api/transport` sont construites en parallèle (la réponse attend la plus
  lente, pas leur somme).
- Une panne est journalisée quand elle commence ou change, puis à son retour, et non à chaque requête.
- Consommation estimée de l'API PRIM : 2 gares × 2 appels/min × 8 h de plages = ~2 000 appels/jour, très en dessous du quota gratuit.

### 5.6 Identification des gares

L'API PRIM demande l'identifiant numérique de la zone d'arrêt (ZdAId), pas le nom.

- Si `stop_area_id` est renseigné dans la configuration, il est utilisé tel quel.
- Sinon, au démarrage, le serveur le recherche à partir du nom de la gare dans le référentiel ouvert « Zones d'arrêt » d'IDFM (type gare ferroviaire), puis l'enregistre dans `.cache/stops.json`. La recherche est refaite au bout de 30 jours ; si elle échoue, l'identifiant connu reste utilisé.
- Commande d'aide : `python3 -m quai --find "La Verrière"` affiche les gares correspondantes et leur identifiant à recopier.
- Commande de vérification : `python3 -m quai --check` interroge chaque gare configurée et affiche les lignes et destinations reçues, pour ajuster les filtres.

### 5.7 Lancement

```
python3 -m quai                      # normal, lit config.toml
python3 -m quai --demo               # fausses données, sans réseau ni clé
python3 -m quai --force-slot Matin   # affiche la plage « Matin » à toute heure
python3 -m quai --config /chemin/config.toml
python3 -m quai --find "La Défense"
python3 -m quai --check
```

---

## 6. Configuration

Fichier unique **`config.toml`** (format TOML : lisible, accepte les commentaires, lu nativement par Python). Toute erreur (heure mal écrite, ligne inconnue, couleur invalide…) est signalée au démarrage avec un message clair indiquant le champ en cause.

La clé API peut aussi être fournie par la variable d'environnement `QUAI_PRIM_API_KEY`, qui prend le pas sur le fichier.

```toml
# ─────────────────────────────────────────────
#  Quai — configuration
#  Après modification : sudo systemctl restart quai
# ─────────────────────────────────────────────

[general]
port = 8080
timezone = "Europe/Paris"
show_seconds = true
hide_cursor = true

[prim]
# Clé gratuite : https://prim.iledefrance-mobilites.fr  (Mon compte > Mes jetons)
api_key = ""

[weather]
name = "Maurepas"
latitude = 48.7636
longitude = 1.9206

[night_mode]
enabled = true
start = "23:00"
end = "06:30"

[traffic]
only_delays = true       # seulement les retards et suppressions

[schedule]
weekdays_only = false    # true : aucune plage le samedi et le dimanche (heure seule)

[ephemeris]
enabled = true           # faits marquants du jour sous l'heure (Wikipédia)

# ── Lignes : définies une fois, réutilisées dans les plages ──
[lines.U]
label = "Ligne U"
line_ref = "C01741"      # identifiant IDFM de la ligne
color = "#B90845"

[lines.N]
label = "Ligne N"
line_ref = "C01736"
color = "#00A88F"

# ── Plages horaires ──
# days : "lun", "mar", "mer", "jeu", "ven", "sam", "dim" (absent = tous les jours)

[[slots]]
name = "Matin"
start = "06:00"
end = "10:00"

  [[slots.panels]]
  line = "U"
  station = "La Verrière"
  stop_area_id = ""                 # vide = recherche automatique
  direction = "La Défense"          # texte affiché
  destination_match = ["Defense"]   # mots-clés, sans accents ni majuscules requis
  walk_minutes = 0                  # temps pour rejoindre la gare (0 = désactivé)

  [[slots.panels]]
  line = "N"
  station = "La Verrière"
  direction = "Paris Montparnasse"
  destination_match = ["Montparnasse"]

[[slots]]
name = "Soir"
start = "17:00"
end = "21:00"

  [[slots.panels]]
  line = "U"
  station = "La Défense"
  direction = "La Verrière"
  destination_match = ["Verriere"]

  [[slots.panels]]
  line = "N"
  station = "Paris Montparnasse"
  direction = "Rambouillet"
  destination_match = ["Rambouillet", "Verriere"]
```

---

## 7. Qualité du code

- **Python** : PEP 8, annotations de type partout, `dataclasses` pour les objets métier, docstrings en français sur chaque module, classe et fonction publique. Aucune dépendance externe.
- **JavaScript** : modules ES natifs, sans framework ni étape de compilation. Fonctions pures isolées dans `lib.js`. Commentaires JSDoc.
- **CSS** : variables CSS pour toute la palette et les espacements, nommage BEM léger.
- Commentaires utiles : ils expliquent le **pourquoi** (règle métier, contrainte d'API), pas le quoi.
- Journalisation via `logging` (niveau INFO par défaut, DEBUG avec `--verbose`), visible avec `journalctl -u quai`.
- Aucune donnée sensible dans les journaux (clé API masquée).

---

## 8. Tests

### 8.1 Tests unitaires Python (`unittest`, bibliothèque standard)

Lancement : `python3 -m unittest discover -s tests -v`

| Module | Cas testés |
|--------|-----------|
| `config` | Fichier valide ; valeurs par défaut ; heure invalide ; ligne inconnue dans une plage ; couleur invalide ; clé API par variable d'environnement |
| `schedule` | Avant / pendant / après une plage ; bornes exactes (06:00 inclus, 10:00 exclu) ; plage passant minuit ; filtre par jour ; chevauchement ; calcul de la prochaine plage (même jour, lendemain, après le week-end) ; plage forcée |
| `siri` | Lecture d'une réponse réelle enregistrée ; filtre ligne + destination ; comparaison sans accents ; repli si la réponse n'a aucun code de ligne, aucun train d'une autre ligne si la ligne attendue est absente ; calcul du retard ; train supprimé ; voie absente ; départs passés écartés ; tri et limite ; réponse vide ou malformée |
| `traffic` | Perturbation active ; perturbation future annoncée dans les 12 h (sinon ignorée) ; niveau `disrupted` / `info` / `normal` ; suppression du HTML ; dédoublonnage ; filtre retards / suppressions |
| `weather` | Lecture d'une réponse Open-Meteo ; correspondance de tous les codes météo ; icônes jour/nuit ; découpage des 6 prochaines heures à partir de l'heure courante |
| `ephemeris` | Lecture d'une réponse Wikipédia réelle ; nettoyage du texte (renvois d'illustration, majuscule, point) ; années négatives ; cache par jour ; erreur avec et sans faits déjà reçus ; désactivée → aucun appel |
| `cache` | Valeur fraîche ; expiration ; conservation de la dernière valeur si erreur |
| `transport` (service) | Hors plage → aucun appel réseau ; erreur réseau → données conservées + `stale` ; clé absente → message d'erreur ; quota dépassé → espacement des appels |
| `server` | Chaque route renvoie un JSON valide en mode démo ; fichiers statiques servis ; tentative de sortie du dossier `web/` (`../`) refusée (404) |

Objectif de couverture : **≥ 90 %** sur `schedule`, `siri`, `traffic`, `weather`, `config`.

### 8.2 Tests unitaires JavaScript (`node --test`)

Fonctions de `lib.js` : texte du délai (« 4 min », « À quai », « Départ », « Supprimé »), formatage de date en français, calcul « Partir dans X min », détection du mode nuit, choix du niveau d'alerte, rotation de l'éphéméride. Node n'est utile que sur le poste de développement, pas sur le Pi.

### 8.3 Vérification visuelle

Captures d'écran automatiques (mode démo) en 800 × 480 et 1280 × 720, dans les deux dispositions, avec un panneau ouvert.

---

## 9. Installation et exploitation

Script `deploy/install.sh`, à lancer une fois sur le Pi :

1. Vérifie la version de Python (≥ 3.11).
2. Crée `config.toml` à partir de l'exemple s'il n'existe pas.
3. Installe le service systemd `quai` (démarrage automatique, redémarrage en cas de plantage).
4. Ajoute le lancement de Chromium en kiosque au démarrage de la session graphique (labwc ; repli sur l'ancien bureau si nécessaire). Le script attend que le serveur réponde avant d'ouvrir le navigateur.
5. Désactive la mise en veille de l'écran.

Commandes utiles (documentées dans le README) :

```
sudo systemctl restart quai     # après modification de config.toml
journalctl -u quai -f           # journaux en direct
```

Mise à jour : remplacer le dossier puis redémarrer le service ; `config.toml` n'est jamais écrasé.

---

## 10. Plan de réalisation

| Étape | Contenu |
|-------|---------|
| 1 | Configuration + plages horaires + tests |
| 2 | Lecture des API (passages, trafic, météo) + tests sur réponses enregistrées |
| 3 | Services, cache, serveur, mode démo + tests |
| 4 | Interface : dispositions, cartes, panneaux, mode nuit |
| 5 | Icônes météo, finitions visuelles, captures aux deux résolutions |
| 6 | Script d'installation, README |
| 7 | Essai réel sur le Pi avec ta clé PRIM, ajustement des filtres via `--check` |

---

## 11. Hypothèses et questions ouvertes

Points à confirmer avant de coder :

1. **Gare du matin** : j'ai supposé **La Verrière**, seule gare commune aux lignes U et N côté Saint-Quentin. Est-ce bien ta gare ?
2. **Le soir, « dans l'autre sens »** : j'ai compris que tu veux voir les départs **depuis La Défense** (U) et **depuis Montparnasse** (N) pour rentrer. Ou préfères-tu voir les trains **arrivant** à La Verrière ?
3. **Jours** : les plages s'appliquent-elles tous les jours, ou seulement du lundi au vendredi ?
4. **Écran** : est-ce l'écran officiel 7" v1 (800 × 480) ou le Touch Display 2 (1280 × 720) ? Les deux seront gérés, mais je soignerai d'abord le tien.
5. **Temps de trajet jusqu'à la gare** : veux-tu activer « Partir dans X min » ? Si oui, combien de minutes ?
6. **Ligne N le soir** : seuls les trains vers Rambouillet desservent La Verrière. Faut-il garder ce filtre ?

Points techniques à vérifier sur le Pi (impossibles à tester d'ici) :

- Les identifiants IDFM des lignes U (`C01741`) et N (`C01736`) : une erreur donne une carte vide, signalée dans les journaux et par `--check`, qui permettra de corriger.
- Les identifiants de zone d'arrêt des trois gares : obtenus automatiquement ou via `--find`.
