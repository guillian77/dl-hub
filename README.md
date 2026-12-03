# dl-hub

Service d'automatisation de recherche et de téléchargement (torrent + DDL) pour un
homelab Unraid, piloté depuis un agent Discord.

- Recherche unifiée : plugins qBittorrent, indexeurs Prowlarr, parseurs DDL maison.
- Routage automatique : aimant/.torrent → qBittorrent, lien direct → JDownloader.
- Historique SQLite anti-doublon, mise à jour automatique des sources.

La spécification fonctionnelle vit dans [`docs/SPEC.md`](docs/SPEC.md).
Le protocole de l'équipe de développement est dans [`CONTRIBUTING.md`](CONTRIBUTING.md).

## État

Spécification validée (v0.1). Implémentation non commencée.
