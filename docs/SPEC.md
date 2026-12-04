# dl-hub — Spécification

Statut : brouillon v0.1 — en attente de validation.
Auteur : J.A.R.V.I.S. pour Guillian (Dekadmin).
Aucun code écrit à ce stade.

## 1. Problème

Le téléchargement (torrent et DDL) se fait aujourd'hui à la main : ouvrir un site,
chercher, copier un lien, le coller dans qBittorrent ou JDownloader. Deux conséquences :
perte de temps à chaque acquisition, et abandon pur et simple quand le site change
d'adresse.

Les solutions existantes ne conviennent pas :
- Sonarr / Radarr / Prowlarr seuls : trop lourds, et Prowlarr ne connaît que le torrent
  (583 indexeurs, dont 2 seulement en français public).
- Plugins de recherche qBittorrent : l'écosystème français est mort (derniers commits
  2021–2024), aucun plugin n'existe pour les sites DDL utilisés.

## 2. Solution

Un service unique, `dl-hub`, tournant en conteneur sur l'Unraid, qui :
1. interroge plusieurs sources en parallèle (plugins qBittorrent, indexeurs Prowlarr,
   parseurs maison pour les sites DDL) ;
2. normalise les résultats, les filtre et les trie ;
3. pousse la sélection vers le bon downloader : aimant/.torrent → qBittorrent,
   lien direct → JDownloader via son dossier surveillé ;
4. journalise tout pour empêcher les doublons ;
5. maintient à jour les plugins et ses propres parseurs sans intervention humaine.

L'utilisateur pilote le tout depuis le Discord Hermes, en langage naturel.

## 3. Décisions verrouillées

1. **Mode** : à la demande uniquement pour la v1. La surveillance automatique des
   nouveautés (séries suivies) est hors périmètre, prévue en v2.
2. **Interface** : Discord via Hermes. Aucune interface web propre en v1.
3. **Sources** : plugins de recherche qBittorrent, indexeurs Prowlarr **et**
   deux sites torrent français scrapés (`cpasbien`, `oxtorrent`) qui exposent
   un info-hash, donc un aimant consommable directement par qBittorrent.
   Toutes les sources activées sont interrogées, les résultats fusionnés.
4. **Sites DDL** : parseurs écrits sur mesure par J.A.R.V.I.S., pour les sites de
   l'utilisateur et pour d'autres sites DDL connus. Liste élargie au-delà de la liste
   initiale, sous réserve de test de vivacité.
5. **Mise à jour** : automatique et sans intervention. Plugins tiers poussés via
   l'API qBittorrent ; parseurs maison versionnés et mis à jour par dl-hub lui-même.
6. **Hébergement** : conteneur Docker dédié sur l'Unraid, PUID 99 / PGID 100.
   Prototype d'abord dans le conteneur Hermes, livraison ensuite en conteneur.

## 4. Faits techniques vérifiés

- qBittorrent met à jour **uniquement ses propres plugins**, depuis un serveur codé en
  dur (`https://searchplugins.qbittorrent.org/nova3/engines/versions.txt`). Les plugins
  tiers ne sont jamais mis à jour par le logiciel.
- L'API web qBittorrent accepte `/api/v2/search/installPlugin?sources=<URL>` : un plugin
  tiers peut donc être installé ou remplacé **par HTTP**, sans accès au système de
  fichiers. C'est le mécanisme de mise à jour retenu.
- API de recherche qBittorrent : `POST /api/v2/search/start`, `GET /api/v2/search/results`.
- API torrents : `POST /api/v2/torrents/add` (champs `urls`, `savepath`, `category`).
- Prowlarr : `GET /api/v1/search?query=...` avec en-tête `X-Api-Key`.
- JDownloader : dossier surveillé (FolderWatch), fichiers `.crawljob` au format
  propriétés (`text=`, `packageName=`, `autoStart=TRUE`, `comment=`).
- Catalogue Prowlarr : 583 indexeurs, 79 publics, 22 francophones dont 2 publics
  (Torrent9, World-torrent).
- Écosystème de plugins FR : `menegop/qbfrench` (03/2024), `davy39/qbfrench` (10/2021),
  `MarcBresson/cpasbien` (12/2023), `CravateRouge/yggtorrent` (2019). Aucun dépôt
  maintenu pour les sites DDL visés.

## 5. Récits utilisateur (v1)

1. En tant qu'utilisateur, je veux écrire « cherche <titre> » dans Discord et recevoir
   une liste courte, triée par pertinence et seeders, pour choisir sans ouvrir de site.
2. En tant qu'utilisateur, je veux répondre par un numéro et que le téléchargement
   parte immédiatement dans le bon client, pour ne rien avoir à copier.
3. En tant qu'utilisateur, je veux que les résultats venant de sources différentes
   soient fusionnés et dédoublonnés, pour ne pas voir dix fois la même release.
4. En tant qu'utilisateur, je veux un filtre par langue, qualité et taille minimale de
   seeders, pour ne pas récupérer de la camelote.
5. En tant qu'utilisateur, je veux coller un lien DDL et qu'il atterrisse dans
   JDownloader, pour ne jamais ouvrir l'interface de JDownloader.
6. En tant qu'utilisateur, je veux que dl-hub me dise « déjà téléchargé il y a 6 jours »
   quand je redemande la même chose, pour éviter les doublons.
7. En tant qu'utilisateur, je veux consulter l'historique des 30 derniers téléchargements,
   pour savoir ce qui est parti et où.
8. En tant qu'utilisateur, je veux que les plugins et parseurs se mettent à jour seuls,
   pour ne jamais avoir à intervenir.
9. En tant qu'utilisateur, je veux être averti dans Discord quand un parseur casse,
   pour signaler le problème sans avoir à le découvrir moi-même.
10. En tant qu'utilisateur, je veux pouvoir lister les sources disponibles et leur état
    (vert/orange/rouge), pour savoir ce qui répond encore.

## 6. Architecture

```
Discord  ->  Hermes (skill dl-hub)  ->  dl-hub (HTTP, port 8089)
                                          |
                    +---------------------+---------------------+
                    |                     |                     |
             qBittorrent API        Prowlarr API         parseurs DDL (interne)
             (recherche+ajout)      (recherche)          (requests + selectolax)
                    |                                           |
               qBittorrent                                  JDownloader
               (téléchargement)                    (dossier surveillé .crawljob)
```

Composants de dl-hub :
- **Sources** : un adaptateur par source, interface commune `search(query, filters) -> [Result]`.
  - `QbitPluginsSource` : appelle l'API de recherche qBittorrent (couvre les plugins installés).
  - `ProwlarrSource` : appelle l'API Prowlarr.
  - `ScrapedTorrentSource` : un parseur par site torrent français
    (`CpasbienSource`, `OxtorrentSource`), page de recherche puis fiches
    bornées pour l'info-hash ; un `429` est un statut d'erreur par source.
  - `DdlSource` : un parseur par site, enregistré dans un registre.
- **Result** (normalisé) : `title, source, kind (torrent|ddl), size, seeders, leechers,
  quality, language, url, magnet, published_at`.
- **Routeur** : `torrent` → `POST /api/v2/torrents/add`; `ddl` → écriture d'un `.crawljob`.
- **Historique** : SQLite, table `downloads(id, hash, title, source, kind, target,
  added_at, status)`; clé de dédoublonnage = info-hash pour les torrents, URL normalisée
  pour le DDL.
- **Maintenance** : tâche planifiée quotidienne → rafraîchissement des plugins par
  `installPlugin(sources=...)`, mise à jour des parseurs, test de vivacité des sites.
- **Santé** : `GET /health` → état par source, alimenté par les tests de vivacité.

Contrat d'API de dl-hub :
- `POST /search` `{query, kind?, min_seeders?, max_size_gb?, lang?, category?}` → liste de résultats.
- `POST /grab` `{result_id, target?}` → ajout au downloader, retourne l'identifiant.
- `GET /history?limit=30` → derniers téléchargements.
- `GET /sources` → état des sources.
- `GET /health` → vivacité.

## 7. Décisions d'implémentation

- Python 3.11, FastAPI + SQLite, même moule que spotisync (cohérence de maintenance).
- Aucune dépendance à un navigateur headless en v1 : `requests` + parsing HTML.
  Si un site exige JavaScript ou un anti-bot, il est marqué « indisponible » plutôt
  que contourné par un navigateur embarqué (poids et fragilité).
- Un parseur = un fichier autonome + un test de vivacité. Un parseur cassé ne doit
  jamais faire échouer une recherche globale : les erreurs sont isolées par source.
- Les identifiants qBittorrent et la clé Prowlarr vivent en variables d'environnement
  du conteneur, jamais dans le code ni dans l'historique.
- Le dossier surveillé de JDownloader est monté en lecture-écriture dans le conteneur.
- Toute écriture de `.crawljob` est suivie d'une vérification que le fichier a bien été
  consommé, sinon l'ajout est signalé comme échoué.

## 8. Décisions de test

Chaque lot se termine par une exécution réelle, jamais par « ça devrait marcher » :
1. Une recherche « andor » renvoie au moins un résultat par source active, avec les
   champs remplis.
2. Un aimant choisi arrive réellement dans qBittorrent : vérifié par relecture de
   `/api/v2/torrents/info`.
3. Un lien DDL produit un `.crawljob` réellement consommé par JDownloader : vérifié par
   disparition du fichier et apparition du paquet.
4. Une même demande deux fois de suite ne crée pas deux téléchargements.
5. Un parseur volontairement cassé n'empêche pas les autres sources de répondre.
6. Après un redémarrage du conteneur, l'historique et la configuration sont intacts.

## 9. Lots de livraison

1. **Lot 1 — socle torrent (~2 h).** dl-hub minimal, source qBittorrent, source Prowlarr,
   routeur torrent, historique. Recherche + grab depuis Discord.
2. **Lot 2 — volet DDL (~3 h).** 3 parseurs sur les sites les plus stables après test de
   vivacité, routeur `.crawljob`, vérification de consommation.
3. **Lot 3 — maintenance (~1 h 30).** Mise à jour automatique des plugins par l'API,
   mise à jour des parseurs, test de vivacité quotidien, alerte Discord en cas de casse.
4. **Lot 4 — industrialisation (~1 h).** Conteneur Docker + template Unraid,
   documentation d'installation, sauvegarde de la base.

## 10. Risques et limites assumés

- **Fragilité DDL** : chaque site peut changer sa structure ou son domaine sans prévenir.
  Mitigation : test de vivacité quotidien, alerte, parseurs isolés. Aucune garantie de
  durée de vie au-delà de quelques mois par site.
- **Sites protégés** : un site derrière Cloudflare ou JavaScript ne sera pas supporté en v1.
- **Prowlarr** : peu de contenu français hors comptes privés. Les trackers privés
  nécessitent une invitation que nous ne pouvons pas obtenir.
- **Responsabilité** : le choix des sources et l'usage restent ceux de l'utilisateur.
- **Contexte Hermes** : le conteneur Hermes est éphémère et n'a pas accès aux appdata ;
  d'où l'hébergement en conteneur dédié pour la version de production.

## 11. Questions ouvertes (hors v1)

- Surveillance automatique des séries suivies (RSS qBittorrent ou boucle dl-hub).
- Interface web de consultation de l'historique.
- Support des sites protégés (FlareSolverr ou équivalent).
- Notification de fin de téléchargement.
