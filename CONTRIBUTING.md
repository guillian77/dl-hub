# Protocole de développement

## Équipe

Trois rôles, **un agent actif par rôle à la fois**. Chaque agent travaille avec un
contexte neuf et ne voit pas les échanges privés des autres.

| Rôle | Responsabilité | Ne fait pas |
|---|---|---|
| **PO** | Écrit les issues et leurs critères d'acceptation, valide les règles métier, tranche les ambiguïtés | N'écrit pas de code |
| **DEV** | Implémente sur une branche, ouvre la PR avec ses preuves | Ne merge pas sa propre PR sans revue |
| **TESTEUR** | Vérifie de bout en bout dans un contexte neuf, revoit le diff, donne un verdict binaire | Ne corrige pas lui-même : il ouvre une issue de bug |

L'autonomie est la règle : l'équipe ne demande pas de confirmation pour avancer. Elle
s'arrête uniquement sur un blocage technique qu'aucun agent ne peut résoudre.

## Cycle de travail

1. **Issue** — le PO ouvre une issue par lot, avec un contrat explicite (voir le
   gabarit d'issue « lot »).
2. **Branche** — le DEV part de `master` sur `feat/lot-N-<slug>` ou `fix/<issue>-<slug>`.
3. **PR** — une PR par lot, jamais une PR fourre-tout. Le corps de PR contient
   `Closes #<issue>` et une section **Preuves**.
4. **Revue** — le TESTEUR, dans un contexte neuf, relit le diff complet et exécute
   réellement les tests. Verdict : `APPROVED` ou `CHANGES_REQUESTED`, jamais « ça me
   paraît bien ».
5. **Merge** — après approbation uniquement, en `--no-ff`, sur `master`.

## Règles non négociables

- **Aucun push direct sur `master`.** La branche est protégée.
- **Aucun force-push**, aucune réécriture d'historique, aucune modification d'un fichier
  hors du périmètre de l'issue.
- **Aucun secret** dans le dépôt : identifiants, clés d'API et URLs privées vivent en
  variables d'environnement.
- **Pas de CI** sur ce dépôt : le TESTEUR *est* la CI. Il exécute les tests et colle la
  sortie brute dans la PR. Une preuve sans sortie de commande n'est pas une preuve.
- **Un test qui passe sans le correctif n'est pas un test.** Toute correction de bug
  arrive avec un test qui échoue avant le correctif.
- **Chaque correctif est tracé sur son issue.** Le développeur commente l'issue qu'il
  traite (une ligne + SHA du commit) avant d'ouvrir ou de mettre à jour la PR. Une issue
  ne se ferme qu'après le merge de la PR qui la traite. Aucun agent ne conserve de
  mémoire d'un round à l'autre : sans ce commentaire, le retour du testeur est perdu.

## Définition de « terminé »

Une issue est terminée quand les cinq points sont vrais :

1. le comportement décrit fonctionne, vérifié par une exécution réelle et citée ;
2. les tests passent, avec la sortie collée dans la PR ;
3. le diff ne touche que les fichiers autorisés par l'issue ;
4. la documentation concernée est à jour (`docs/SPEC.md` en cas de décision changée) ;
5. la PR a une revue approuvée par un autre rôle que l'auteur.

## Conventions

- **Branches** : `feat/lot-N-<slug>`, `fix/<issue>-<slug>`, `docs/<slug>`.
- **Commits** : `feat(lot-N): …`, `fix(#issue): …`, `docs: …`, `chore: …`. Message en
  français, impératif, sans emoji.
- **Labels** : `lot:1`…`lot:4`, `type:spec|feat|bug`, `etat:prete|en-revue|bloquee`.
- **Priorité** : un lot à la fois. Le lot N+1 démarre quand le lot N est mergé, sauf
  fichiers strictement disjoints.

## Mémoire des décisions

Toute décision qui change le comportement est écrite, jamais seulement discutée :

- comportement fonctionnel → `docs/SPEC.md` (section « Décisions verrouillées ») ;
- décision technique structurante → section « Décisions d'implémentation » de la spec.
