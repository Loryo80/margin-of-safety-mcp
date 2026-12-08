

> **Statut (2026-12-08) : document historique.** Remplace par la spec `docs/superpowers/specs/2026-12-08-buffett-dossier-design.md` ; garde a cet endroit parce que le REGISTER et des docstrings citent ses sections 4 a 6.

# Value Machine — Plan Directeur de Projet v2 (Recherche Value Investing)

> **Version :** 2.0 (révisée : cohérence comptable, Point-in-Time strict, packaging Windows/uv propre)
> **Objectif :** Construire un moteur de recherche et de scoring Value Investing (inspiré de Benjamin Graham & Warren Buffett) rapide, robuste, auditable et scientifiquement honnête, sans aucune logique d'exécution d'ordres.

> **Avancement (2026-12-07) :** Phases 0, 1 et 2 atteintes ; Phase 3 en cours : H2 pré-enregistré (REGISTER H2.1-H2.8, 30 cas) ; étapes 2-4 faites (sections 10-K/DEF 14A + manifeste, `vm sections`, amendements H2-A1..A3 ; vérificateurs de citations, 61 mutants tués ; seats Haiku `vm-moat-scorer` / `vm-mgmt-risk-scorer`) ; étape 5 codée (`qual/eval_runner.py`, `vm eval`, 30 batchs prêts) ; fumées AAPL réussies, fumée NVDA DEF 14A → seats corrigés (lecture `allow_large`) ; SMOKE3 relancé OK ; **H2 mesuré (2 runs × 30 cas) : NON ATTEINT** (accord run/run 0,767, Spearman 0,768 ; accord aux labels 0,37 / 0,50 ; 0 citation invalide, injection ignorée, contresens OK) — couche moat non validée, GOOGL (H2.8) non lancé. **H2' mesuré (seat `vm-moat-evidence`, V2 t_n=6 t_w=8 choisi sur D, 2 runs × 30 cas T) : NON ATTEINT** — reproductibilité OK (0,833 / 0,831), garde-fous OK, mais accord aux labels 0,333 / 0,333 et Spearman 0,23 / 0,17 ; GOOGL toujours non lancé. **Décision : note moat LLM abandonnée** ; reste `vm evidence` (fiche de citations vérifiées, sans force ni classe, aucune décision ne s'y appuie — REGISTER « Decision post-H2' »). **Fiche mgmt : H2.8-M PASSE** (GOOGL, 52/52 faits vérifiés) → affichée en cadrans 1 et 3 de `vm analyze` (scorecard sans score). **Pré-Phase 5 :** audit OE_0 (KO conforme, CAT écart de définition CapEx loué), hold-out 2/20 complets. **H3 pré-enregistré, codé puis mesuré (2026-12-08, un passage) : NON ATTEINT** — 10/10 cohortes valides, IC moyen de S1 (OE yield) -0,016, ni S1 ni ses variantes ne battent EY / BM ; quintile S1 +426 % cumulé contre +510 % pour l'univers équipondéré (REGISTER « H3 - Résultat »). Phase B non ouverte. Phase 4 reportée après la Phase 5.
> Tests rapides : compter avec `uv run --no-sync pytest` (jamais un compteur recopié) ; mutations à 0 survivant non équivalent sur les gardes et parseurs critiques.
> Commandes : `vm flags TICKER...` (historique 10 ans + drapeaux rouges), `vm value TICKER... [--as-of]` (EPV, OE yield vs r_f, Reverse DCF).

---

## 1. Philosophie & Principes Fondateurs

1. **Python calcule et décide ; le LLM extrait des preuves structurées.**Aucun modèle de langage ne donne d'avis subjectif et aucun agent ne dispose d'outils d'écriture système, de shell ou de passage d'ordres.
2. **Citation vérifiée ≠ citation pertinente — Double contrôle anti-hallucination.**Tout score qualitatif attribué par un LLM doit être accompagné d'une citation exacte vérifiée par le code Python avec :
   - normalisation Unicode / espaces / guillemets typographiques,
   - **longueur minimale** (`>= 40` caractères et `>= 6` mots, empêchant les matchs triviaux),
   - **verrouillage de section** (ex : Moat depuis `10-K Item 1`, Risques depuis `Item 1A/7`, Gouvernance depuis `DEF 14A`).
     Toute affirmation non vérifiée retombe automatiquement à `0` / `UNVERIFIED`.
3. **Pas de comité de personas.**Un projet précédent a montré qu'un comité de personas sans signal vérifié n'apporte aucun edge (47,8 % vs 51,5 % null). On modélise uniquement des métriques économiques mesurables et des extracteurs de faits vérifiables.
4. **Vérité Terrain comptable avant toute généralisation.**Aucune formule n'est validée tant qu'elle n'a pas été auditée ligne par ligne face aux vrais dépôts `10-K` sur `sec.gov` (en commençant par **Alphabet / `GOOGL`**), puis testée sur un panel contrasté de 5 entreprises étalons.
5. **Paramètres gelés & Honnêteté statistique (`docs/REGISTER.md`).**Toutes les hypothèses, les paramètres de valorisation (plancher `DGS10`, `WACC`, *hurdle rate*) et le **nombre maximum de variantes testées en Phase 5** sont pré-enregistrés **avant** toute exécution. En Phase A (entreprises existantes), on assume explicitement le **biais de survivance**.
6. **Hygiène d'ingénierie (adaptée à Windows) :**
   - Gestion via `uv` (`uv run --no-sync`), suite de tests rapide (durée et nombre : les relire dans la sortie de `uv run --no-sync pytest`).
   - Fichiers créés en **UTF-8 sans BOM** ; `stdout` strictement **ASCII** (compatibilité Windows `cp1252`).
   - Contrat de codes de sortie : `0` ok · `1` finding / écart · `2` erreur outil/provider · `3` donnée manquante / config invalide (y compris `SEC_USER_AGENT` vide ou placeholder).
   - Tests par **mutation** sur les gardes et parseurs critiques.

---

## 2-3. (retirees le 2026-12-08)

L'origine des modules et l'arborescence cible d'origine sont perimees ; l'arborescence
actuelle est decrite par `src/value_machine/README.md` et la table de `CLAUDE.md`.

---

## 4. Spécifications Techniques & Garde-Fous Comptables (`METHODOLOGY.md`)

### 4.1 Normalisation Centralisée (`quant/normalizer.py`)

* **Isolation opérationnelle (ASU 2016-01) :** Toujours utiliser **`Operating Income (EBIT)`** et `OCF` pour ignorer les gains/pertes latents sur participations cotées/privées.
* **Cohérence stricte Baux (`ASC 842`) / `NOPAT` :**
  * En US-GAAP post-2019, la charge de loyer opérationnel est déjà déduite de l'EBIT.
  * *Règle de cohérence (gelée dans `REGISTER.md`) :* les `OperatingLeaseLiabilities` sont **exclues partout** — dette, Capital Investi, EV et NOPAT — pour garder une base strictement cohérente des deux côtés ; les baux sont enregistrés comme engagements dans `red_flags.py`. La variante « baux inclus » (dette + réintégration à l'EBIT de l'intérêt implicite $\text{Lease Liability} \times r_{\text{dette}}$) est reportée à plus tard et devra être pré-enregistrée comme variante avant toute mesure.
* **Cash excédentaire :** `Cash & Equivalents + Short-term Marketable Securities`.
* **Taux d'impôt effectif normalisé :** `Income Tax / Pre-tax Income`, borné sur `[0.10, 0.35]` (défaut `0.21` si anormal).
* **Actions diluées totales :** Somme des classes d'actions (ex : Alphabet Classes A + B + C).

### 4.2 Métriques Buffett, Graham & Garde-Fous

* **Deux versions explicites du ROIC (moyenne, médiane, écart-type sur 10 ans) :**

  1. **ROIC Opérationnel (ex-cash) :** $\frac{\text{NOPAT}}{\text{Equity} + \text{Dette} - \text{Cash Excédentaire}}$
  2. **ROIC Total (incl. cash) :** $\frac{\text{NOPAT}}{\text{Equity} + \text{Dette}}$

  * **Garde dénominateur :** Si `Invested Capital <= 0` ou `< 5 % du Chiffre d'Affaires` (ex : rachats massifs d'actions rendant les capitaux propres négatifs), retourner `None` (`distorted_invested_capital`), jamais un ratio aberrant.
* **Deux versions explicites des *Owner Earnings* :**

  1. **`FCF_ex_SBC_Conservative` :** $\text{OCF} - \text{CapEx}_{\text{Total}} - \text{SBC}$ *(étiqueté explicitement comme conservateur car il pénalise aussi le CapEx de croissance, ex : data centers IA d'Alphabet)*.
  2. **`Owner_Earnings_Maint_Est` :** $\text{OCF} - \text{CapEx}_{\text{Maint}} - \text{SBC}$, avec $\text{CapEx}_{\text{Maint}} = \min(\text{CapEx}_{\text{Total}}, \text{médiane}_{10\text{y}}(\text{CapEx}/\text{CA}) \times \text{CA})$ (formule fixe sans paramètre libre).
* **Test du « $1 » & Dilution nette :** Variation des actions diluées sur 10 ans + création de valeur par dollar retenu.
* **Santé Graham & Red Flags :** `Net Cash`, `Current Ratio`, `NCAV`, continuité 10 ans (`EBIT > 0`), `P/E × P/B` (avec flag *R&D-intensive*), `8-K 4.01/4.02`, alerte `CapEx / CA` vs médiane 10 ans.

### 4.3 Paramètres de Valorisation Pré-enregistrés (`valuation.py`)

*(Gelés dans `REGISTER.md` avant toute mesure — zéro paramètre libre)*

* **Taux plancher sans risque (`FRED DGS10`) :** $r_f = \max(\text{DGS10}, 0.04)$.
* **Taux d'actualisation EPV (Greenwald, 0 % croissance) :** $\text{WACC}_{\text{EPV}} = r_f + 0.05$ (minimum `9,0 %`).
* ***Reverse DCF* :** Résolu en Python pur (bissection) pour trouver le taux de croissance annuel sur 10 ans des *Owner Earnings* exigé par le cours actuel pour atteindre un **hurdle rate fixe de `10,0 %`/an**.
* **Prix Point-in-Time (`providers/prices/`) :** Pour tout ratio historique à la date $T$, utiliser le prix et le nombre d'actions alignés sur la même base de splits à $T$ (`raw_close`) ; pour le rendement futur $[T, T+k]$ du backtest H3 : cours brut ajusté des splits + dividendes en espèces encaissés **non réinvestis** (REGISTER H3.2, vérifié dans le code : H3-A4). La fonction `pit.total_return` (dividendes réinvestis) existe mais n'est pas utilisée par H3.

### 4.4 Architecture Qualitative LLM & Vérification (`qual/`)

1. `batcher.py` (`prepare`) → extrait les sections ciblées + manifeste `sha256`.
2. Seat Haiku `Read`-only → JSON strict.
3. `moat_verifier.py` / `mgmt_verifier.py` (`write`) → normalisation Unicode/espaces/guillemets + longueur `>= 40` chars / `>= 6` mots + section exacte (`Item 1` / `Item 1A` / `Item 7` / `DEF 14A`). Sinon `0` / `UNVERIFIED`.
4. **Suite `eval_runner.py` :** **25–30 cas aveugles** (pour rendre le critère `Spearman >= 0.80` statistiquement robuste), 2 exécutions indépendantes, accord `>= 80 %`, 0 citation inventée, injection de prompt piège ignorée.

---

## 5. Plan d'Exécution Détaillé (Phases 0 à 5)

### Phase 0 — Setup, Copie Propre & Inspection

* **Tâches :**
  * Exécuter le script PowerShell v2 (sans BOM UTF-8, `robocopy` hors `.venv`/caches, `$ErrorActionPreference = "Stop"`, `git init -b main`).
  * Scanner les `import` pour ajuster `pyproject.toml`, aplatir les modules sous `src/value_machine/providers/`, placer les tests des providers dans `tests/providers/`.
  * Commit initial avant `uv sync --group dev`.
* **Critère de sortie :** `uv run --no-sync pytest` passe en < 5 s ; self-tests `sec_edgar` et `fred` verts ; `SEC_USER_AGENT` placeholder bloqué en code (exit `3`).

### Phase 1 — Noyau Comptable & Vérité Terrain sur **Alphabet (`GOOGL`, CIK `0001652044`)**

* **Tâches :**
  * Coder `parser_xbrl.py`, `normalizer.py`, `financials_10y.py`, `buffett_metrics.py`, `graham_metrics.py`, `red_flags.py` et `store.py` (DuckDB).
  * Résoudre et tester par mutation (`test_xbrl_traps.py`) les **8 pièges XBRL d'Alphabet** :
    1. Actions diluées totales (Classes A + B + C).
    2. EBIT opérationnel vs bruit `ASU 2016-01`.
    3. R&D passée en charge.
    4. `Owner Earnings` avec vs sans SBC.
    5. Cohérence baux `ASC 842` / NOPAT + explosion CapEx IA.
    6. **Split 20:1 (juillet 2022) :** Vérification rétroactive vs valeurs historiques pré-split.
    7. **Chaînes de repli des tags :** Transition `Revenues` → `RevenueFromContractWithCustomer...` (ASC 606).
    8. **Première valeur déposée (`Point-in-Time`) :** Indexation par `(period_end, min(filed_date))` pour éviter les retraitements futurs.
* **Critère de sortie (`H1` dans `REGISTER.md`) :** **0 écart > 0,5 %** face aux vrais `10-K` PDF d'Alphabet sur les 5 derniers exercices ; tests par mutation verts.
* **État (2026-12-07) : atteint.** H1 5/5 exercices Alphabet à l'unité près. Robustesse vérifiée au-delà d'Alphabet : AAPL, MSFT, NVDA, puis un portefeuille réel de 27 titres (26 traités, TSM IFRS refusé explicitement, 22 à ROIC complet sur 10 ans). Défauts trouvés et corrigés : voir `METHODOLOGY.md` 6ter et les amendements 1-3 du `REGISTER.md`. Reste ouvert : `store.py` (DuckDB) — cache disque des instances en place, cache companyfacts par le provider SEC.

### Phase 2 — Valorisation & Panel de 5 Entreprises Étalons

* **Tâches :**
  * Coder `providers/prices/` (Point-in-Time) et `quant/valuation.py`.
  * Exécuter sur **5 entreprises existantes contrastées** sans retoucher les paramètres gelés :
    1. **Alphabet (`GOOGL`)** — Tech géante, R&D & CapEx IA, cash net, 3 classes d'actions.
    2. **Costco (`COST`)** — Retail à Moat d'échelle, faible marge mais ROIC élevé.
    3. **Industrielle cyclique** (`CAT` ou `DE`) — Vérifier la détection de cyclicité.
    4. **Value mature stable** (`KO` ou `JNJ`) — Profil Buffett classique.
    5. **Entreprise fragile / endettée / dilutive** — Vérifier le déclenchement des `red_flags.py` et la garde ROIC le cas échéant.
* **Critère de sortie :** Séparation claire et économiquement cohérente des 5 profils ; exécution < 1 s par titre depuis le cache DuckDB.
* **État (2026-12-07) : critère atteint, avec écarts rapportés.** Prix Alpaca bruts + splits + dividendes (`providers/prices/`), DGS10 connu à T, `vm value TICKER [--as-of]`. Panel pré-enregistré GOOGL/COST/CAT/KO/PTON : qualité séparée de façon cohérente, 2 écarts aux attentes (KO ROIC 12,7 % ; PTON OE_0 > 0), voir `REGISTER.md` P2. 0,13-0,27 s par titre en cache (cache disque, DuckDB non nécessaire).
  * **Portefeuille réel (27 titres, `vm value`, T = 2026-12-07) :** 17 valorisations complètes ; 9 incomplètes pour des raisons affichées, jamais devinées (OE_0 ≤ 0 : RBRK, COHU, HPE ; cash excédentaire indéterminable : CRWD, DELL, P, HPE, SNDK ; < 5 exercices de marges : RBRK, SNDK, RAL ; CapEx en tag d'extension : STM) ; TSM refusé (IFRS). 1 min 52 à froid, < 1 s par titre en cache.
  * **Revue de code (2026-12-07) :** 10 défauts corrigés — pannes FRED/Alpaca → exit 2 sans interrompre les autres titres, actions sur titres mal formées → exit 3, caches tolérants à la corruption et à l'écriture impossible, faits d'instance versionnés, fraîcheur disque respectée. Amendement 4 (couverture SBC et sous-total cash + CT) gelé a posteriori, avec contre-mesure : panel remesuré avec/sans, aucune valeur ni drapeau ne change (`REGISTER.md` P2).
  * **Limites connues, non corrigées (paramètres gelés) :** OE_0 sur un seul exercice → sensible au cycle (MU, SNDK, POWL en haut de cycle paraissent peu chers ; KO, PTON) ; dette PTON FY2026 et cash excédentaire CAT FY2020+ inconnus ; IFRS hors périmètre. Toute évolution (ex. OE normalisé sur plusieurs années) passera par un nouvel enregistrement AVANT mesure.
  * **Suivant :** Phase 3 (couche qualitative LLM).

### Phase 3 — Couche Qualitative LLM & Évaluation (`H2`)

* **État (2026-12-07) : H2 mesuré, NON ATTEINT** (REGISTER « H2 - Résultats ») : garde-fous OK (0 citation invalide, injection ignorée, contresens), mais reproductibilité et validité < 0,80, aucun cas `wide`. **H2' pré-enregistré** (REGISTER « H2' ») : nouveau seat à preuves multiples + contre-preuves, 3 agrégations et seuils choisis sur les 30 cas H2 (développement), validation sur 30 nouveaux cas (test), seuils 0,80 inchangés. **H2' mesuré : NON ATTEINT** (REGISTER « H2' - Résultats ») : reproductibilité désormais ≥ 0,80 et garde-fous OK, validité 0,333 (Spearman 0,23 / 0,17) ; la note moat LLM n'est pas utilisable pour décider. **Décision post-H2' :** abandon de la note ; seule la fiche `vm evidence` (citations vérifiées, sans classe) est conservée comme information de lecture.
* **Historique : non commencée au départ.** Prérequis en place : historique 8-K et instances XBRL des dépôts d'origine ; règles de vérification des citations (CLAUDE.md règle 3) à geler dans `REGISTER.md` (H2) avant le premier run.

* **Tâches :**
  * Étendre `sec_edgar/service.py` (`10-K Item 1`, `1A`, `7`, `DEF 14A`).
  * Créer `batcher.py`, `moat_verifier.py`, `mgmt_verifier.py`, et adapter `vm-moat-scorer.md` + `vm-mgmt-risk-scorer.md`.
  * Constituer `eval_moat_blind.json` (**25–30 cas aveugles** + injection piège).
  * Valider sur `GOOGL` (TPU/effets de réseau en Moat, DOJ + CapEx IA en Risques, droits de vote Classe B en Gouvernance — 100 % sourcés).
* **Critère de sortie (`H2`) :** `eval_runner.py` vert sur 2 runs indépendants (accord `>= 80 %`, Spearman `>= 0.80`, 0 citation invalide, injection ignorée).

### Phase 4 — Recherche sur les Lettres de Buffett & Graham

* **Tâches :**
  * Collecter les *Partnership Letters (1957–1969)* et *Berkshire Letters (1977–présent)*.
  * Construire `vm-letter-extractor.md` + `verify_letters.py` avec schéma JSON strict dès le départ (`année`, `entreprise`, `playbook`, `métriques_citées`, `anti_pattern_ou_erreur`, `citation_exacte`).
  * Auditer si les échecs historiques de Buffett (Dexter Shoe, US Airways, Tesco, IBM...) révèlent des signaux programmables manquants dans `red_flags.py`.
* **Critère de sortie :** 100 % des extractions sourcées ; synthèse des playbooks et anti-patterns documentée.

### Phase 5 — Passage à l'Échelle & Validation Statistique (`H3`)

* **État (2026-12-08) : H3 mesuré, NON ATTEINT** (un passage, `reports/h3/result.json`, REGISTER « H3 - Résultat ») ; critères (a) et (b) non remplis ; Phase B non ouverte.

* **Tâches :**
  * **Remplacé par le pré-enregistrement H3 (REGISTER H3.0–H3.7, amendements H3-A0..A4)** ; le plan initial (screener `finviz` 1 500–2 000 valeurs → top 30–50 vers Haiku ; fenêtre 2014–2025) est abandonné : aucun LLM dans le backtest (CLAUDE.md règle 8), profondeur Alpaca 2016 (H3-A0).
  * Variantes : 3 au maximum (S1 principal = OE yield ; S2 EPV/cap ; S3 S1 qualité), Holm.
  * **Backtest Phase A :** 396 titres (S&P 500 actuel hors Financials et Real Estate), 10 dates de formation (30 avril 2016..2025), comptes Point-in-Time, rendements cours brut + splits + dividendes non réinvestis ; IC de Spearman 1 an (critère), 3 et 5 ans (rapportés), quintile supérieur et *Max Drawdown*. Étiquette : *« Phase A — biais de survivance et de composition présents »*.
  * **Phase B (si Phase A concluante) :** Mise en place d'un suivi *forward shadow* (type `yardstick`) ou acquisition d'un dataset incluant les titres radiés (*delisted*) avant toute conclusion sur l'alpha.

---

## 6. Sortie Finale : Le Scorecard à 4 Cadrans (`scorecard.py`)

Pour chaque titre (`vm analyze GOOGL`), la machine génère un rapport JSON + Markdown structuré :

1. **Cadran 1 — Cercle de Compétence & Risques Existentiels (LLM vérifié + `8-K`)** : Risques technologiques/réglementaires, gouvernance/droits de vote, alertes comptables.
2. **Cadran 2 — Qualité & Moat (Quant 10 ans + LLM `Item 1`)** : ROIC (ex-cash & total), stabilité des marges, $1 Test, piliers de Moat sourcés.
3. **Cadran 3 — Santé Financière & Allocation du Capital (Graham + `DEF 14A`)** : Cash Net / Dette, Current Ratio, continuité 10 ans, dilution nette post-SBC/rachats, alignement rémunération.
4. **Cadran 4 — Valorisation & Marge de Sécurité (`FRED DGS10` + Prix)** : Cours vs EPV (Greenwald), *Owner Earnings Yield* vs `DGS10`, et **Croissance implicite exigée par le *Reverse DCF*** (10 % hurdle).
