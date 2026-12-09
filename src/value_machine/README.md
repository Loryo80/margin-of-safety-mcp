# value_machine

Paquet Python du labo Value Machine (recherche, zero trading). Point d'entree : la commande
`vm` (`value_machine.cli:main`). Regles du projet : `CLAUDE.md` a la racine ; parametres
geles : `docs/REGISTER.md` ; methode : `docs/METHODOLOGY.md`.

Principe : Python calcule, verifie et decide. Le LLM extrait des citations et relie chiffres
et citations aux questions de la grille (`reference/buffett_grid.md`) ; il n'ecrit aucun
chiffre. Chaque citation est verifiee ici en code, sinon elle est rejetee.

## Arborescence

| Chemin | Role |
|---|---|
| `cli.py` | CLI `vm` : sous-commandes, codes de sortie, sortie console ASCII. FIGE en taille : il porte les passages de recherche clos (h2, h2p, h3, h4, amend5, holdout) que les tests patchent ; toute commande NOUVELLE ira dans un module separe (`cli_dossier.py`, a creer), enregistre par une ligne dans `cli.build_parser` |
| `pipeline.py` | Chaine Phase 1 pour un emetteur : XBRL SEC -> historique 10 ans -> drapeaux rouges |
| `disk_cache.py` | Cache disque (gzip, ecriture atomique) des reponses HTTP SEC/FRED ; un cache ne fait jamais echouer une analyse |
| `quant/` | Calculs deterministes, sans LLM |
| `qual/` | Batchs pour les seats, parsing strict des reponses, verification des citations, fiches de preuves/faits |
| `score/` | Scorecard a 4 cadrans : affichage seul, aucun score ni total |
| `backtest/` | Backtests H3 et H4 (Phase A) |
| `providers/` | Acces reseau (SEC EDGAR, FRED, prix Alpaca) |
| `credentials.py` | Point unique de lecture des identifiants (surcouche par contexte, repli sur l'environnement) ; aucune valeur dans une sortie |
| `mcp/` | Serveur MCP `margin-of-safety-mcp` (stdio, lecture seule, aucun appel LLM) ; detail ci-dessous |

### mcp/

| Module | Role |
|---|---|
| `server.py` | Point d'entree (`--version`), journal sur stderr avec masquage des identifiants, outils `vm_version` et `vm_selftest` |
| `tools_numbers.py` | `vm_company`, `vm_financials`, `vm_valuation` (chiffres calcules par `quant/`) |
| `tools_sources.py` | `vm_filings`, `vm_insiders` (Form 4), `vm_holdings_13f`, `vm_macro` (FRED) |
| `tools_text.py` | `vm_passages` (sections de 10-K / DEF 14A par pages), `vm_check_quote` (verification par `qual/quotes.py`) |
| `prompts.py` | Prompt `buffett_review` et ressource `vm://grid` (grille figee `reference/buffett_grid.md`) |
| `params.py`, `errors.py`, `serialize.py` | Validation des parametres, erreurs structurees, borne de 150 000 caracteres par reponse |
| `cachedir.py` | Cache par defaut du serveur : `%LOCALAPPDATA%\margin-of-safety-mcp\Cache` (Windows), `~/.cache/margin-of-safety-mcp`, `~/Library/Caches/margin-of-safety-mcp` |

Les 11 outils, les identifiants et l'installation (Claude Code, Claude Desktop) sont decrits
pour l'utilisateur dans le `README.md` a la racine.

### quant/

| Module | Role |
|---|---|
| `parser_xbrl.py` | companyfacts SEC -> series annuelles Point-in-Time (fonctions pures) |
| `financials_10y.py` | Historique annuel avec provenance de chaque valeur et `known_at` |
| `normalizer.py` | Regles comptables centralisees (impot normalise, cash excedentaire, ...) ; constantes verifiees contre REGISTER |
| `buffett_metrics.py` | ROIC (total et ex-cash), capital moyen ouverture/cloture |
| `owner_earnings.py` | OE de Buffett 1986 et chaine des amortissements (gelee H4.3), utilises par H4 et le dossier |
| `graham_metrics.py` | Cash net, current ratio, NCAV (- preferentielles), P/E Graham sur BPA dilue 3 ans, P/B (mesures brutes, sans seuil) |
| `red_flags.py` | Drapeaux rouges : `raised` / `clear` / `unknown` / `info` ; `unknown` n'est jamais lu comme `clear` |
| `valuation.py` | EPV, Owner Earnings Yield vs r_f, Reverse DCF ; entree manquante -> `None` + raison |
| `coverage.py` | Hold-out de couverture pre-Phase 5 |

### qual/

| Module | Role |
|---|---|
| `batcher.py` | Batchs texte pour les seats + manifeste sha256 (jamais montre au seat) |
| `reply.py` | Validation stricte de la reponse d'un seat (un seul bloc JSON, cles uniques, identifiants recopies) |
| `quotes.py` | Verification d'une citation : NFKC, >= 40 car., >= 6 mots, pas d'ellipse, presence exacte |
| `moat_verifier.py`, `evidence_verifier.py` | Verification des preuves moat (H2, H2') |
| `mgmt_verifier.py` | Verification des faits management/risques avec verrou de section |
| `evidence_sheet.py`, `facts_sheet.py` | Fiches n'affichant que les citations VERIFIEES, sans note |
| `eval_runner.py`, `h2p.py` | Evaluations H2 / H2' : preparation, collecte des transcripts, metriques |

### providers/

| Paquet | Role |
|---|---|
| `sec_edgar/` | Depots SEC : identite de l'emetteur, companyfacts, instances XBRL, historique complet des depots, textes 10-K (Items 1, 1A, 7) et DEF 14A, decoupage des sections, transactions d'inities (Form 4, `insider_transactions`), positions 13F-HR (`institution_holdings`) |
| `fred/` | Series macro (DGS10, ...), tableau de bord macro (`snapshot`) ; donnee manquante -> `None`, jamais `0.0` |
| `prices/` | `pit.py` : cours bruts Point-in-Time, capitalisation a T, rendement total ; `alpaca.py` : API de donnees uniquement, aucune route d'ordres |

Chaque provider est le seul point d'acces reseau de son paquet (rythme, cache, identite) et
renvoie des erreurs structurees (`EdgarError`, `FredError`, `PriceError`, ...).

## Commandes

```
vm flags TICKER [...] [--years 10] [--as-of AAAA-MM-JJ]
vm value TICKER [...] [--years 10] [--as-of AAAA-MM-JJ]
vm sections TICKER [...] [--as-of AAAA-MM-JJ] [--no-proxy]
vm eval prepare | todo --run N | collect --run N --transcripts DIR | score
vm h2p todo|collect --set dev|test --run N [--transcripts DIR] | choose | prepare-test | score
vm evidence prepare|sheet TICKER [...] [--as-of AAAA-MM-JJ] [--transcripts DIR]
vm facts prepare|sheet TICKER [...] [--as-of AAAA-MM-JJ] [--transcripts DIR] | h28m --transcripts DIR
vm analyze TICKER [...] [--as-of AAAA-MM-JJ] [--transcripts DIR] [--out DIR]
vm holdout                      (pre-Phase 5 A2 : couverture des 20 titres tires, un passage)
vm amend5                       (amendement 5 : couverture des balises avec / sans, un passage)
vm h3 signals | run
vm h4 signals | run            (H4 : signals reprend par points d'etape, run = UN passage)
```

Serveur MCP (stdio, aucun appel LLM, aucune ecriture hors du cache) :

```
margin-of-safety-mcp [--version] (value_machine.mcp.server:main ; installation : README.md a la racine)
```

Extension Claude Desktop : `mcpb/manifest.json` (type uv, formulaire des 4 identifiants) ;
paquet construit par `uv run --no-sync python scripts/build_mcpb.py` -> `dist/margin-of-safety-mcp-<version>.mcpb`
(liste blanche de fichiers ; Node.js requis pour `npx -y @anthropic-ai/mcpb@2.1.2`, CLI epinglee par `MCPB_CLI` dans `scripts/build_mcpb.py`). Un identifiant
recu sous forme de placeholder `${...}` non remplace est traite comme absent (`credentials.py`).

Depuis le depot : `uv run margin-of-safety-mcp --version`. Un client MCP (Claude Code,
Claude Desktop) lance lui-meme le serveur ; une session deja ouverte garde l'ancien code
jusqu'a son redemarrage.

Lancer via `uv run vm ...`. Detail des options : docstring de `cli.py` et `vm <commande> -h`.

Codes de sortie : `0` ok, `1` finding (ex. drapeau rouge leve), `2` erreur outil/fournisseur,
`3` donnee manquante ou config invalide. Avec plusieurs tickers, le code rendu est le plus
grave (2 > 3 > 1 > 0) ; une erreur sur un ticker n'arrete pas les autres.

### Sorties H4 (`reports/h4/`)

Les dossiers `reports/h3/`, `reports/h4/`, `reports/preh3/` et `reports/amend6/` restent prives :
ils ne sont pas distribues dans le depot public (resultats tires des prix).

- `reports/h4/partial/<CIK>.json` : point d'etape par emetteur, ignore par git. `vm h4 signals`
  le reutilise seulement pour le meme arbre `src/` ; une coupure reprend donc sans perdre le
  travail fait. Les lignes en erreur de donnee sont reprises telles quelles : supprimer
  `reports/h4/partial/` pour les recalculer.
- `reports/h4/signals.json` : ecrit seulement si aucune erreur d'outil ; fige.
- `reports/h4/result.json` : ecrit par `vm h4 run` (un seul passage ; refuse s'il existe ou si
  `src/` est modifie). Entree : `reports/preh4/draw.json`, dont l'empreinte est verifiee.
- `vm h4 signals` doit etre lance depuis la racine du depot, avec le code installe = `./src`
  (garde d'identite du code). Codes : 0 ok, 2 erreur d'outil, 3 donnee manquante / config.

## Publier une version du serveur MCP

Le depot public `Loryo80/margin-of-safety-mcp` est un EXPORT de ce depot (jamais un push de
celui-ci, qui n'a pas de remote). Chaque etape publique se fait avec l'accord de l'utilisateur.

1. Version : changer ensemble `pyproject.toml`, `uv.lock` (`uv lock`), `server.json` (2 champs),
   `mcpb/manifest.json`, le repli de `__init__.py`, et ajouter l'entree du `CHANGELOG.md`.
   `tests/test_mcpb_manifest.py` refuse des versions discordantes.
2. Suite verte (`uv run --no-sync pytest`) et `scripts/public_guard.py` a 0 violation ; commit.
3. Export : `uv run --no-sync python scripts/export_public.py <dossier vide hors du depot>`,
   puis deplacer le `.git` du clone public (`Desktop/margin-of-safety-mcp`) dans l'export et
   remplacer le clone par l'export ; `git status` ne doit montrer que les changements attendus ;
   suite verte dans la copie ; commit (auteur : adresse noreply GitHub) et push.
4. Extension : `uv run --no-sync python scripts/build_mcpb.py` -> `dist/margin-of-safety-mcp-<version>.mcpb` ;
   essai par `uv run --directory <paquet dezippe> --frozen --no-dev margin-of-safety-mcp --version`.
5. Release : `gh release create v<version> dist/margin-of-safety-mcp-<version>.mcpb -R Loryo80/margin-of-safety-mcp --target main`,
   notes en anglais avec l'empreinte SHA-256 du `.mcpb` ; verifier
   `uvx --from git+https://github.com/Loryo80/margin-of-safety-mcp@v<version> margin-of-safety-mcp --version`.

Avant tout export : aucune citation longue d'un texte protege (les lettres de Berkshire sont
exclues pour cette raison ; la garde publique ne detecte pas ce cas).

## Configuration (`.env`)

| Variable | Usage |
|---|---|
| `SEC_USER_AGENT` | Obligatoire pour la SEC (nom + contact reel), sinon refus 403 |
| `FRED_API_KEY` | Optionnelle : avec, API officielle ; sans, CSV fredgraph (choix par configuration, jamais par repli silencieux) |
| `ALPACA_API_KEY`, `ALPACA_SECRET_KEY` | Prix journaliers (jamais journalises) |
| `VALUE_MACHINE_CACHE` | Racine du cache disque (HTTP SEC/FRED, instances XBRL, prix). Defaut : `data/cache` pour `vm` ; cache utilisateur du systeme pour le serveur MCP (`mcp/cachedir.py`) |
| `VALUE_MACHINE_DISK_CACHE=0` | Desactive le cache disque HTTP (tests) |
| `VM_ALLOW_LICENSED_SERIES=1` | Serveur MCP : sert les series FRED sous licence (voir `NOTICE`) |
| `VM_LOG_LEVEL` | Serveur MCP : niveau du journal sur stderr (defaut `WARNING`) |

Les caches ne contiennent que des donnees publiques telechargees ; on peut les effacer quand
aucun processus ne les utilise (serveur MCP arrete), ils se remplissent a nouveau.

Reglages fins (pacing, retries, timeouts) : `SEC_EDGAR_*`, `FRED_*`, `ALPACA_*`
(voir le `provider.py` de chaque paquet).

## Invariants a respecter

- **Point-in-Time** : avec `as_of`, aucun depot ni prix posterieur n'est lu.
- **Absent n'est jamais zero** : une valeur manquante vaut `None` avec une raison.
- Les regles du projet (parametres geles, role du LLM, ASCII, codes de sortie) sont dans
  `CLAUDE.md` (regles 1 a 8) et seulement la.

## Tests

```
uv run --no-sync pytest
```
