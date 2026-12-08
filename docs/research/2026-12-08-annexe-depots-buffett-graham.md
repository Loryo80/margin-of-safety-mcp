# Annexe : depots open source Buffett / Graham / EDGAR / agents LLM

Date de consultation : 2026-12-08. Lecture seule (API web GitHub via `gh api`, pages PyPI et Hugging Face) ; rien n'a ete clone, aucun code copie. Les dates sont celles du dernier push ou commit vu ; les etoiles sont arrondies. "Licence lue" = fichier LICENSE ou champ SPDX du depot. Ce qui n'a pas ete lu par moi est marque UNVERIFIED.

Contexte projet deja connu (non redecouvert) : chaine PIT `first_filed`, owner earnings OE_maint, EPV, Reverse DCF, drapeaux, Graham sans verdict, seats Haiku Read-only, citations verifiees en code, aucune note LLM sur le moat (H2/H2' non atteints). Voir `docs/research/2026-12-08-inventaire-outils.md`.

Profondeur de lecture : A = README + fichiers de calcul lus ; B = README + arborescence + un fichier cle ; C = metadonnees + README seulement.

---

## 1. virattt/ai-hedge-fund (profondeur A) : agent "Warren Buffett"

- URL : https://github.com/virattt/ai-hedge-fund
- Etat : ~65 000 etoiles ; dernier commit 2026-11-09 ; licence MIT (LICENSE, SPDX MIT). Tests : oui dans la version actuelle (`hedge_fund/**/test_*.py`, ~40 fichiers : backtesting, brokers, data, signals, ledger).
- Le depot a ete reecrit. Le chemin `src/agents/warren_buffett.py` n'existe plus sur `main` (404). Deux versions a distinguer :
  - Ancienne (commit 29302b5, 2025-09-12, que j'ai lue en entier, 826 lignes) : le calcul est en Python, le LLM ne fait que la decision finale.
  - Actuelle (`hedge_fund/signals/buffett.py`, push 2026-10-27) : l'agent n'est plus qu'un prompt systeme de ~25 lignes ; tout le calcul a disparu de l'agent, le LLM raisonne sur un `FundamentalsSnapshot` (ratios pre-calcules).

### 1.1 Formules exactes de l'ancienne version (lues dans le code)
Donnees : API payante Financial Datasets (`get_financial_metrics`, `search_line_items`, `period="ttm"`, `limit=10`).
- Owner earnings = `net_income + D&A - maintenance_capex - working_capital_change` ; `working_capital_change = (AC - PC)_N - (AC - PC)_{N-1}` (la tresorerie est dans le fonds de roulement, donc une hausse de cash est deduite des OE ; mal defini). Si le fonds de roulement est absent, il vaut 0 sans signal. Avertissements (non bloquants) si OE < 30 % du resultat net ou si capex maintenance > 2 x D&A.
- Capex de maintenance = mediane de trois estimations quand >= 3 periodes : (1) 85 % du capex de la derniere periode ; (2) 100 % de la D&A ; (3) moyenne des 5 derniers capex/CA x CA actuel ; sinon max(1, 2). Heuristiques sans source.
- Valeur intrinseque = DCF en 3 etages sur les OE : croissance historique = TCAM du resultat net sur <= 5 periodes, bornee [-5 %, +15 %], puis x 0.7 ; etage 1 (5 ans) = min(g, 8 %) ; etage 2 (5 ans) = min(g/2, 4 %) ; terminal 2.5 % ; taux d'actualisation FIXE 10 % (un `base_discount_rate = 9 %` est defini mais jamais utilise) ; puis x 0.85 ("decote de prudence") ; si resultat net de depart <= 0, g = 3 %.
- Marge de securite = (valeur intrinseque - capitalisation) / capitalisation. Note : divise par le prix, donc ce n'est pas `1 - prix/valeur`.
- Score de moat (0-5) : ROE > 15 % sur >= 80 % des periodes (+2) ou >= 60 % (+1) ; marge operationnelle moyenne > 20 % et recente >= ancienne (+1) ; rotation d'actifs > 1.0 sur au moins une periode (+1) ; "stabilite" des ROE > 0.7 (+1) ; plafonne a 5. Le moat est donc un score de ratios financiers, aucune lecture du 10-K.
- Autres scores : fondamentaux (ROE > 15 % +2, D/E < 0.5 +2, marge op. > 15 % +2, current ratio > 2 +1), regularite (resultat net strictement croissant sur toutes les periodes +3), management (rachat net +1, dividende +1), pricing power (tendance de marge brute, marge brute > 50 % +2 ou > 30 % +1), croissance de la valeur comptable par action (+3 max + CAGR).
- Ou intervient le LLM : un seul appel, apres tous les calculs. Entrees : les `details` texte des scores + valeur intrinseque + capitalisation + marge de securite. Sortie : `{signal: bullish|bearish|neutral, confidence: int, reasoning}`. Regles du prompt : bullish = "entreprise solide ET marge de securite > 0", bearish = "mauvaise OU nettement surevaluee", neutral sinon ; le raisonnement doit tenir en 120 caracteres. En cas d'echec : neutral, confiance 50, "Insufficient data".

### 1.2 Faiblesses (preuves)
- Sortie = recommandation achat/vente/neutre + confiance chiffree par le LLM (ancienne et actuelle). Interdit chez nous (regle 1).
- Look-ahead / PIT : l'ancienne version appelait l'API avec `end_date` sans controle de la date de depot (UNVERIFIED cote fournisseur). La nouvelle couche de donnees filtre sur `filing_date` (docstring de `features/snapshot.py`) : amelioration reelle.
- `period="ttm", limit=10` : les "10 periodes" sont des fenetres TTM glissantes (le commentaire de `snapshot.py` parle de "quarter-spaced ttm rows", `MIN_PERIODS = 4` = un an). Les tests "ROE > 15 % sur 80 % des periodes" et "croissance sur 5 ans" portent donc sur des fenetres qui se chevauchent, pas sur 5 ou 10 exercices (inference de ma part a partir de ces commentaires ; je n'ai pas lu le client de donnees).
- Parametres arbitraires non justifies et non geles (10 %, 0.7, 0.85, 8 %, 85 % du capex) ; pas de test de sensibilite ; le code n'a pas de pre-enregistrement.
- Pas de test du dollar conserve, pas de ROIC, pas de goodwill, pas de SBC (OE gonfles pour les societes a SBC), pas de lecture de texte.
- Biais de survivance : l'univers de backtest depend du fournisseur (UNVERIFIED).
- Prompt actuel : "Treat the most recent filing date shown as the present" ; defense de contamination par mode `blind` (voir idees).
- Recommandation de licence : MIT, reprise de code possible avec mention du copyright.

---

## 2. TauricResearch/TradingAgents (profondeur B)
- https://github.com/TauricResearch/TradingAgents ; ~126 000 etoiles ; push 2026-12-04 ; licence Apache-2.0 (LICENSE lu). Releases v1.0.0 a v1.0.2.
- Ce qu'il fait : la version actuelle est une reecriture TypeScript (CLI) avec "agents" et "skills" en Markdown (`specs/agents/*.md`, `specs/skills/dcf-valuation/SKILL.md`), fournisseur de donnees Tauric (cle API Tauric requise ; UNVERIFIED les sources sous-jacentes). La version Python multi-agents (debat haussier/baissier, article arXiv 2412.20138) n'est plus sur `main` ; je ne l'ai pas lue (UNVERIFIED).
- Tests : aucun fichier de test dans l'arborescence (280 fichiers, 0 test).
- A reprendre : `src/compute/valuation.ts` (lu) calcule WACC et DCF en code pur, avec grille de sensibilite, part de la valeur terminale dans la valeur (`terminal_share_pct`), refus explicite si WACC <= g terminal ; la skill DCF dit que la sortie est "une fourchette sous hypotheses, pas un objectif de cours" et que le prix implique "ce qui doit etre vrai" (proche de notre Reverse DCF). IDEE reprenable ; code Apache-2.0.
- A eviter : beta et prime de risque libres (4-6 %) = hypotheses non gelees ; plateforme avec cle hebergee ; pas de verification de citations.

## 3. AI4Finance-Foundation/FinRobot (profondeur B)
- https://github.com/AI4Finance-Foundation/FinRobot ; ~8 500 etoiles ; commit 2026-12-08 ; Apache-2.0 (LICENSE lu). Tests : nombreux fichiers de test (~390 chemins comptes, dont front-end ; ~250 en Python dans `finrobot_desktop`).
- Ce qu'il fait : plateforme d'agents d'equity research ; V2 "desktop" (PydanticAI) ; principe affiche : "les chiffres sont calcules par du code, les recits par le LLM, tout est trace" ; operateurs de calcul purs (DCF, DDM, LBO, WACC, comparables, Monte Carlo) et operateurs d'audit (`engine/compute/operators/audit/` : `ev_bridge`, `ttm_period`, `narrative_numeric_grounding`, `currency_caliber`, `sector_sign`).
- A reprendre (IDEES) : `narrative_numeric_grounding.py` (lu) exige qu'un paragraphe ou point cite au moins un nombre (hors annees et ordinaux), garde-fou code apres une instruction au LLM ; l'idee de "backstop deterministe" apres un prompt. Notre verificateur 5.5 est plus strict (chaque nombre doit correspondre a un ID).
- A ne pas reproduire : le rapport "12 chapitres" avec "objectif a 12 mois" et "confiance du modele" (README) = recommandation et cible de cours generees par LLM/agents ; debat haussier/baissier/juge qui produit un verdict. Le garde-fou numerique est declare "non bloquant" (le code lit : ne touche jamais verdict/price_target) : les chiffres non ancres passent quand meme. Le texte d'audit de leur propre code avoue qu'un audit aveugle de GOOGL/MSFT/KO avait trouve des recits generiques sans chiffre (preuve : docstring de `narrative_numeric_grounding.py`).
- La V0 (`finrobot_autogen`, installee par `pip install finrobot`) est declaree "educative, pas pour la production".

## 4. AI4Finance-Foundation/FinGPT (profondeur C)
- https://github.com/AI4Finance-Foundation/FinGPT ; ~21 800 etoiles ; push 2026-12-07 ; MIT. Tests : ~30 fichiers.
- Modeles finetunes (sentiment, "FinGPT-Forecaster" qui predit un mouvement de cours a la semaine). Peu d'interet pour nous (pas de fondamental Buffett/Graham, prediction de prix par LLM = ce que nous refusons). Seule utilite eventuelle : jeux de sentiment, non pertinents pour la phase actuelle. Lecture limitee au README.

## 5. OpenBB (profondeur B)
- https://github.com/OpenBB-finance/OpenBB redirige vers https://github.com/openbq-org/OpenBB (nom d'organisation different : "openbq", cree le 2026-09-11). Je n'ai pas pu confirmer s'il s'agit d'un transfert officiel ; l'organisation OpenBB-finance existe toujours (45 depots). A verifier avant toute dependance (risque de chaine d'approvisionnement). Etoiles ~76 000 ; push 2026-11-29 ; LICENSE lu : Apache-2.0 ("All files in this repository are licensed under the Apache License, Version 2.0"), le champ SPDX GitHub affiche NOASSERTION.
- Tests : ~1 650 chemins de test. Le fournisseur `openbb_platform/providers/sec/` expose bilan, flux, 13F-HR (`form_13FHR.py`), `company_facts`, recherche plein texte.
- Plateforme d'integration de donnees, pas une methode Buffett. Trop lourde ; IDEE : modele de fournisseurs interchangeables avec schema commun. Depot associe `OpenBB-finance/agents-for-openbb` (~417 etoiles, MIT, push 2026-07-01) : non lu (UNVERIFIED).

## 6. dgunning/edgartools (profondeur A) : la brique SEC la plus solide
- https://github.com/dgunning/edgartools ; ~2 900 etoiles ; commit 2026-12-03 ; licence MIT (SPDX). Tests : tres nombreux (~3 200 chemins).
- Ce qu'il fait : bibliotheque Python SEC sans cle : etats financiers standardises, sections 10-K (Item 1, 1A, 7), 13F (`edgar/thirteenf/`, parseurs XML et texte, `Company("BRK.A").get_filings(form="13F-HR")`), Form 4, recherche plein texte, serveur MCP et skill.
- Point-in-time : `facts.query().as_of(date)` filtre par `filing_date <= date` (lu dans `edgar/entity/query.py`). Je n'ai pas verifie si, pour une meme periode, la valeur renvoyee est la premiere deposee ou la derniere (restatement) : UNVERIFIED, et c'est le point decisif pour notre politique `first_filed`.
- A reprendre : jeu de fixtures 13F (schemas XSD, exemples XML) et parseurs 13F (IDEE et, si besoin, usage comme dependance, MIT) ; `docs/guides/stock-splits-eps-normalization.md` (traitement des splits).
- Faiblesses : standardisation des libelles entre emetteurs = choix de l'outil, non auditables chiffre par chiffre ; deux sources de verite avec notre `parser_xbrl.py`.

## 7. stefanoamorelli/sec-edgar-mcp (profondeur B)
- https://github.com/stefanoamorelli/sec-edgar-mcp ; ~390 etoiles ; commit 2026-10-03 ; licence AGPL-3.0 (README + SPDX). Tests : ~3 fichiers de test + evals Promptfoo.
- Outils : CIK, faits, 10-K/10-Q/8-K, extraction de sections, etats XBRL, Form 3/4/5 ; chaque reponse inclut l'URL du depot SEC. Dependance `sec-edgar-toolkit` du meme auteur.
- A reprendre (IDEE seulement) : "toute reponse porte l'URL du depot", surface d'outils MCP par categorie. Ne PAS reprendre le code : AGPL-3.0 (copyleft reseau) incompatible avec une reutilisation dans un projet non AGPL. PIT et filing date : non verifies (UNVERIFIED). HTTP sans authentification dans le mode streamable (README : "no authentication").

## 8. financial-datasets/mcp-server (profondeur B)
- https://github.com/financial-datasets/mcp-server ; ~2 300 etoiles ; dernier push 2025-06-05 (inactif depuis 18 mois) ; MIT (SPDX). Tests : aucun (8 fichiers au total, un `server.py`).
- Outils : etats de resultat, bilans, flux, cours courant et historique, actualites, crypto. Donnees payantes (API Financial Datasets). Aucune notion de date de depot ou de PIT dans le README. Peu a reprendre ; utile seulement comme exemple minimal de serveur MCP FastMCP.

## 9. JerBouma/FinanceToolkit (profondeur B)
- https://github.com/JerBouma/FinanceToolkit ; ~5 600 etoiles ; commit 2026-12-08 ; MIT. Tests : tres nombreux (~3 300 chemins).
- 1 400+ methodes ; modeles : Piotroski, Altman Z, WACC, `intrinsic_model.py` (DCF, lu), EVA, CFROI, Easton, Damodaran. Donnees : Financial Modeling Prep (cle ; plan gratuit : 250 requetes/jour, 5 ans, US seulement, selon le README) avec repli automatique sur Yahoo Finance si FMP echoue.
- A reprendre : IDEES de definitions documentees formule par formule dans les docstrings (lues : `get_intrinsic_value` dit explicitement que soustraire la dette d'un flux deja apres interets compte les interets deux fois). Ce genre de note de pieges est precieux ; reprendre la discipline "chaque formule cite sa source" (Damodaran).
- Faiblesses : repli silencieux FMP -> Yahoo = deux definitions possibles pour un meme chiffre ; donnees agregees et potentiellement retraitees, pas de date de depot par valeur dans le README (UNVERIFIED) ; pas de PIT garanti.

## 10. astro30/valinvest (profondeur B)
- https://github.com/astro30/valinvest ; ~200 etoiles ; dernier push 2023-07-25 ; MIT. Tests : 1 fichier.
- Score 0-9 (Piotroski/Graham/Buffett melanges) sur 10 ans de ratios FMP (cle requise depuis une mise a jour de l'API). Croissance, rentabilite, dette, "sensibilite au marche" (beta), investissement. Un score unique `fscore()` renvoie un nombre fractionnaire (6.8 dans le README) : melange de ponderations non justifie. Inclut le beta (que nous ignorons). Peu a reprendre ; abandonne depuis 2023.

## 11. IgnacioAnguita/Benjamin-Graham-Quant (profondeur A, 1 fichier)
- https://github.com/IgnacioAnguita/Benjamin-Graham-Quant ; 3 etoiles ; push 2018-02-04 ; aucune licence (toute reprise de code interdite par defaut).
- Criteres de l'investisseur defensif programmes : taille > 2 Md USD ; actifs >= 2 x passifs ; 10 ans de benefices positifs ; 20 ans de dividendes ; croissance du BPA >= 30 % sur 10 ans ; P/E <= 15 ; P/B <= 1.5 ; un "Buy_test" si tout passe. Saisie manuelle 0/1 dans un fichier texte.
- Erreurs (lues) : "actifs >= 2 x passifs" n'est pas le current ratio >= 2 de Graham ; P/E sur le BPA courant, pas la moyenne de 3 ans (Graham 1973) ; absence du critere composite P/E x P/B <= 22.5 ; un test nomme "Buy". Utile uniquement comme liste de controle des 7 criteres. IDEE.

## 12. dbogatic/value_investing (profondeur B)
- https://github.com/dbogatic/value_investing ; ~48 etoiles ; push 2022-08-03 ; MIT ; tests : aucun (carnets Jupyter). Methode Graham/Buffett sur FMP Starter (payant) ; definition des owner earnings dans le README = resultat net + D&A - capex - besoin en fonds de roulement. Notebooks `value_screen` et `intrinsic_value`. Non maintenu ; pas de PIT.

## 13. hjones20/fundamental-analysis (profondeur B)
- https://github.com/hjones20/fundamental-analysis ; ~79 etoiles ; push 2020-06-11 ; aucune licence ; tests : aucun. Screening par mediane de ROE sur 8 ans, stabilite EPS/dividende/valeur comptable/ROE/current ratio/D-E, puis DCF et marge de securite. IDEE : utiliser la MEDIANE sur N exercices et tracer la stabilite plutot que la derniere valeur (nous le faisons deja pour ROIC). Donnees FMP (payant), univers actuel (biais de survivance).

## 14. halessi/DCF (profondeur C)
- https://github.com/halessi/DCF ; ~505 etoiles ; push 2023-08-23 ; aucune licence ; tests : aucun. DCF a parametres codes en dur (croissance, capex, taux), donnees FMP. L'auteur avertit lui-meme (README) que la visualisation du DCF historique ne dit rien de la qualite des hypotheses. Rien a reprendre.

## 15. xbtlin/ai-berkshire (profondeur B)
- https://github.com/xbtlin/ai-berkshire ; ~17 400 etoiles ; commit 2026-12-06 ; MIT (SPDX). Tests : ~10 fichiers Python (`tests/test_financial_rigor.py`, `test_terminal_value.py`, `test_report_audit.py`...) + un systeme d'evaluation `evals/`.
- Ce qu'il fait : 22 skills Claude Code / Codex (Buffett, Munger, Duan Yongping, Li Lu), plus de 2 300 rapports d'entreprises generes par LLM (README) ; instruction "forcer une conclusion : passe / ne passe pas / zone grise" avec fourchettes de prix et recommandations par profil (README).
- A reprendre (IDEES) : `evals/README.md` : grille de controle en trois couches avec "fautes bloquantes" qui plafonnent la note ; tout FAIL du juge doit fournir une citation textuelle verifiee en Python contre l'original (meme principe que notre regle 3) ; bac a sable de test qui retire `reports/` et `evals/` pour empecher la triche ; benchmark "a pieges" (PACK-05 : faux P/E bas, capitalisation de R&D, minoritaires, owner earnings et EV ajustee).
- A ne pas reproduire : verdicts d'achat et prix cibles produits par LLM ; "track record" de +69 % et +66 % annonce en README (captures de compte, non auditable ; UNVERIFIED) utilise comme preuve de la methode ; 2 315 rapports generes sans verification systematique des chiffres.

## 16. agi-now/buffett-skills (profondeur B)
- https://github.com/agi-now/buffett-skills ; ~915 etoiles ; push 2026-04-13 ; aucune licence dans le depot (SPDX "none") : reprise de texte interdite par defaut.
- Skill Claude (prompt seul, 8 fichiers de reference) : OE = resultat net + D&A - capex de maintenance - hausse du BFR ; "ROIC moyen 10 ans > 15 %, conversion de cash > 90 %" ; 8 questions dont "prix raisonnable" ; une reference "quand vendre (4 criteres)". Aucun calcul ni verification : le LLM applique des seuils de memoire, avec recommandations de vente. Valeur nulle pour nous, sauf comme liste de questions (IDEE) a recouper avec les lettres (nous le faisons deja avec la grille).

## 17. user-4401/warren-buffett-archive (profondeur B) : corpus de lettres
- https://github.com/user-4401/warren-buffett-archive ; ~250 etoiles ; push 2026-12-04 ; aucune licence indiquee. 280 fichiers Markdown, 3.3 M mots, front-matter YAML avec `source_url`, `CATALOG.json` : lettres de partenariat 1956-1970 (33), lettres Berkshire 1965-2024 (60), assemblees 1994-2026, interviews, discours. Sources declarees : berkshirehathaway.com, berkshireletters.com, cnbc.com, sec.gov... ; certains fichiers OCR avec artefacts (README). Les droits sur les textes appartiennent a leurs auteurs/editeurs ; le depot n'a pas de licence : usage de recherche prive seulement, pas de redistribution. Preferer re-telecharger les lettres depuis berkshirehathaway.com (page officielle) avec hash, plutot que dependre de ce depot.
- A reprendre : IDEE du catalogue (hash, `source_url`, date, type) ; les dates de publication par document (un dossier PIT ne doit citer que les lettres parues avant la date d'analyse).

## 18. wayou/buffett-archive (profondeur B)
- https://github.com/wayou/buffett-archive ; 2 etoiles ; push 2026-06-01 ; aucune licence. Lettres 1965-2025 en HTML/PDF et 31 transcriptions de Q&A (sources citees : Bishop Rock Capital, Hendershot, Brown Advisory ; transcriptions tierces, fiabilite UNVERIFIED). Utile uniquement comme comparaison ; meme remarque de droits.

## 19. junyuo/berkshire-13f-tracker (profondeur B)
- https://github.com/junyuo/berkshire-13f-tracker ; 0 etoile ; push 2026-11-16 ; aucune licence. Tableau de bord statique (Vite/React) alimente par `scripts/update_data.py` depuis les endpoints publics de la SEC (CIK 0001067983) ; produit `latest.json`, `history.json`, `changes.json`, `quarters.json`, `performance.json`, `official_cost_basis.json` ; a un validateur de dossier et des tentatives (retry). Je n'ai pas verifie la gestion des 13F-HR/A, des positions confidentielles (`confidential treatment`) ni des options. A copier : rien (pas de licence) ; IDEE : decouper en fichiers d'historique et de changements trimestre a trimestre.

## 20. mhadam/holdingsparser (profondeur B)
- https://github.com/mhadam/holdingsparser ; ~8 etoiles ; push 2022-12-08 ; MIT ; tests : ~10 fichiers. Telecharge un 13F depuis EDGAR et ecrit les positions en DSV. Format ancien (XML d'avant les evolutions recentes ; UNVERIFIED). edgartools le remplace avantageusement.

## 21. CodeWritingCow/sec-web-scraper-13f et zpetan/sec-13f-portfolio-python (profondeur C)
- https://github.com/CodeWritingCow/sec-web-scraper-13f : ~49 etoiles, archive, push 2023-08-12, MIT. https://github.com/zpetan/sec-13f-portfolio-python : ~18 etoiles, push 2020-12-14, MIT. Scrapeurs HTML de 13F, non maintenus, README non lu en detail (UNVERIFIED). Ne pas utiliser (scraping HTML fragile).

## 22. lefterisloukas/edgar-crawler (nlpaueb/edgar-crawler) (profondeur B)
- https://github.com/nlpaueb/edgar-crawler redirige vers lefterisloukas/edgar-crawler ; ~556 etoiles ; push 2025-07-18 ; licence GPL-3.0 (SPDX et page). Telecharge 10-K/10-Q/8-K et extrait les items en JSON ; extraction par regex, retombe sur le texte de la partie complete quand l'item n'est pas trouve (README). Meme probleme que le notre ; notre `sections.py` (plus longue paire debut/fin en prose, `MIN_SECTION_CHARS`) est plus defensif. GPL-3.0 : idee seulement.

## 23. Jeu de donnees Hugging Face eloukas/edgar-corpus (profondeur B)
- https://huggingface.co/datasets/eloukas/edgar-corpus ; licence Apache-2.0 (tags) ; 10-K annuels 1993-2020, ~220 000 lignes au total (176 289 train / 22 050 val / 22 036 test), 40.7 Go, champs `section_1`, `section_1A`, `section_7`... Le seul champ temporel est `year` ("Year of report") : pas de date de depot dans la fiche (look-ahead possible si l'on ne recale pas par EDGAR). Le jeu s'arrete en 2020 ; la visionneuse HF est cassee (script de chargement). Utile pour tester le decoupeur de sections sur de vieux 10-K ; pas pour du PIT.

## 24. HansjoergW/sec-fincancial-statement-data-set (PyPI `secfsdstools`) (profondeur B)
- https://github.com/HansjoergW/sec-fincancial-statement-data-set ; PyPI v2.4.3 (2025-09-20) ; licence Apache-2.0 (PyPI). Charge les "Financial Statement Data Sets" trimestriels de la SEC dans SQLite/parquet ; index avec colonne `filed` (date de depot) et `period`. Les fichiers SEC contiennent les depots tels que deposes (donc PIT naturel si l'on filtre sur `filed`) ; la fiche ne dit pas si la bibliotheque preserve les valeurs d'origine ou les retraitements (UNVERIFIED). Piste serieuse pour un second chemin de donnees, independant de companyfacts, afin de recouper nos chiffres. Non teste par moi.

## 25. ChenFindling/tragic-algebra-analyzer ("Investor Toolkit") (profondeur B)
- https://github.com/ChenFindling/tragic-algebra-analyzer ; 2 etoiles ; push 2026-11-29 ; aucune licence ; tests : pas de dossier de tests, mais autotest integre et regression `baselines_app.py` avec tableau "publie vs moteur" (Alphabet FY2016 8 252 M$ identique ; Salesforce IV15 69.81 $ publie contre 69.63 $ calcule ; Apple 93.1 % contre 93.6 %, ecarts non nuls montres).
- Ce qu'il fait : cout reel de la SBC (rachats pour compenser les attributions + valeur de marche des actions livrees) et valeur a 15 % de rendement requis, depuis les depots SEC. Regles d'affichage (README) : une page "n'imprime jamais un nombre qu'elle ne peut pas defendre", elle refuse et dit pourquoi ; sorties separees entre "lu dans un depot" et "jugement" ; chaque page affiche un bloc "hypotheses utilisees" et un panneau des balises XBRL lues ou absentes. Tres proche de notre doctrine ("absent n'est jamais zero", provenance par chiffre).
- IDEES a reprendre : (1) SBC reelle = rachats compensatoires + valeur livree, plutot que SBC deduite en un bloc ; (2) afficher les balises XBRL lues/absentes ; (3) table de regression contre des chiffres publies, avec ecarts non lisses. Pas de licence : pas de code.

## 26. yangmin-seok/korea-ncav-screener (profondeur B)
- https://github.com/yangmin-seok/korea-ncav-screener ; 1 etoile ; push 2026-05-21 ; aucune licence ; tests presents (dossier `tests/`). CLI `uv` : OpenDART (etats consolides) + pykrx ; NCAV = actifs courants - passifs totaux ; P/NCAV = capitalisation / NCAV ; stockage des fichiers bruts pour debogage. Marche coreen, donc hors perimetre, mais la formule est celle de Graham (nous retranchons aussi les actions privilegiees). IDEE : conserver les fichiers sources bruts pour audit.

## 27. ethan-zhang-github/security-analysis (profondeur C)
- https://github.com/ethan-zhang-github/security-analysis ; 1 etoile ; push 2026-06-24 ; aucune licence ; a un dossier `tests`. Notes Obsidian sur "Security Analysis" + scripts Python (yfinance) pour NCAV, rentabilite, valorisation, dette. yfinance = donnees retraitees, sans date de depot (preuve : dependance annoncee dans `src/data_fetcher.py`). Pedagogique ; rien a reprendre.

## Non lus (metadonnees seulement, UNVERIFIED)
- JamesPNacino/Fundamental-Stock-Analysis-Intrinsic-Value-And-SEC-Financial-Statement-Data-Download (~74 etoiles, push 2023-05-21, aucune licence, ~120 fichiers, pas de tests visibles).
- sareegpt/edgartools-mcp (MIT, ~20 etoiles), SEC-API-io/sec-edgar-mcp (MIT ; adosse a un service commercial), kpace/sec-edgar-mcp-benchmarks (MIT, 2 etoiles : comparaison de serveurs MCP EDGAR, a lire plus tard).
- Aucun depot trouve qui implemente le "test du dollar conserve" (retained earnings vs hausse de valeur de marche) ni un tableau de positions de Berkshire dans le temps verifie contre les 13F-HR/A (aucune des recherches GitHub "owner earnings", "net-net", "ncav" n'a donne de depot serieux ; seuls les projets 11, 13, 26, 27 sont sortis pour Graham).

---

## (1) Tableau recapitulatif, trie par utilite pour nous

| Rang | Depot | Utilite | Licence lue | Tests | Dernier push | Nature de la reprise |
|---|---|---|---|---|---|---|
| 1 | dgunning/edgartools | 13F, sections, `as_of` par date de depot, splits | MIT | oui (~3 200) | 2026-12-03 | dependance possible ; verifier first_filed |
| 2 | ChenFindling/tragic-algebra-analyzer | SBC reelle, refus explicite, balises lues, regression | aucune | autotest, pas de pytest | 2026-11-29 | IDEES seulement |
| 3 | virattt/ai-hedge-fund | formules OE/DCF a ne pas copier ; mode `blind` et filtre `filing_date` a copier | MIT | oui | 2026-11-09 | IDEES (code MIT possible) |
| 4 | xbtlin/ai-berkshire | evals : fautes bloquantes, citations verifiees, bac a sable | MIT | oui (~10) | 2026-12-06 | IDEES ; code MIT |
| 5 | AI4Finance-Foundation/FinRobot | operateurs d'audit, "chiffres par code, recits par LLM" | Apache-2.0 | oui | 2026-12-08 | IDEES ; code Apache |
| 6 | HansjoergW/secfsdstools | second chemin de donnees SEC (jeux trimestriels, `filed`) | Apache-2.0 | UNVERIFIED | 2025-09 (release) | dependance possible |
| 7 | JerBouma/FinanceToolkit | formules documentees, pieges (double comptage de la dette) | MIT | oui | 2026-12-08 | IDEES ; code MIT |
| 8 | TauricResearch/TradingAgents | DCF en code, grille de sensibilite, part de la VT | Apache-2.0 | aucun | 2026-12-04 | IDEES ; code Apache |
| 9 | user-4401/warren-buffett-archive | corpus de lettres catalogue | aucune | n/a | 2026-12-04 | donnees ; droits tiers |
| 10 | stefanoamorelli/sec-edgar-mcp | surface MCP, URL de depot dans chaque reponse | AGPL-3.0 | 3 + evals | 2026-10-03 | IDEES seulement |
| 11 | IgnacioAnguita/Benjamin-Graham-Quant | liste de criteres Graham (mal implementee) | aucune | aucun | 2018 | IDEE seulement |
| 12 | eloukas/edgar-corpus (HF) | test du decoupeur sur 1993-2020 | Apache-2.0 | n/a | n/a | donnees ; pas de date de depot |
| 13 | yangmin-seok/korea-ncav-screener | NCAV, fichiers bruts conserves | aucune | oui | 2026-05 | IDEE seulement |
| 14 | hjones20/fundamental-analysis | mediane sur N annees | aucune | aucun | 2020 | IDEE seulement |
| 15 | OpenBB (openbq-org) | schema commun de fournisseurs ; 13F | Apache-2.0 | oui | 2026-11-29 | IDEE ; redirection a verifier |
| 16 | mhadam/holdingsparser | 13F ancien format | MIT | oui | 2022 | remplace par edgartools |
| 17 | lefterisloukas/edgar-crawler | extraction d'items | GPL-3.0 | UNVERIFIED | 2025-07 | IDEE seulement |
| 18 | financial-datasets/mcp-server | exemple minimal MCP (payant) | MIT | aucun | 2025-06 | rien |
| 19 | astro30/valinvest | score 0-9 melange | MIT | 1 | 2023 | rien |
| 20 | junyuo/berkshire-13f-tracker | historique 13F de Berkshire | aucune | UNVERIFIED | 2026-11 | IDEE seulement |
| 21 | agi-now/buffett-skills | prompts, seuils de memoire | aucune | aucun | 2026-04 | rien |
| 22 | AI4Finance-Foundation/FinGPT | sentiment, prediction de prix | MIT | ~30 | 2026-12-07 | rien |
| 23 | dbogatic/value_investing, halessi/DCF, ethan-zhang-github/security-analysis | pedagogiques | MIT / aucune / aucune | aucun | 2020-2026 | rien |

## (2) Idees a reprendre (10 max)

1. Politique PIT par date de depot, mais verifier avant usage ce que `edgartools.as_of` renvoie en cas de retraitement (premiere valeur deposee ou derniere) ; notre `first_filed` reste la reference (edgartools : filtre `filing_date <= as_of`, lu).
2. Mode `blind` pour tout test retrospectif d'un LLM (ai-hedge-fund) : retirer ticker, dates, montants en dollars, indexer les series sur 100, taille en percentile. Notre regle 8 interdit deja le test LLM retrospectif ; ce mode en est la version attenuee, avec l'aveu de l'auteur que le rappel n'est que reduit, pas supprime.
3. Cle de cache = hash du contenu du paquet de preuves, sans la date : un paquet inchange ne coute pas un second appel (`content_hash` de `snapshot.py`). Compatible avec notre `evidence_pack.json` versionne.
4. Prompt + reponse brute conserves meme en cas d'echec d'analyse (ai-hedge-fund `PromptCache`) : traces d'audit ; l'echec LLM = abstention, pas valeur neutre inventee.
5. Garde-fou numerique apres le prompt (FinRobot `narrative_numeric_grounding`), mais bloquant chez nous et rattache a des IDs ; ecarter les annees et ordinaux du comptage de "nombres".
6. SBC reelle = rachats compensatoires + valeur livree (tragic-algebra-analyzer) comme variante de notre OE (nous deduisons deja la SBC en bloc) ; a geler dans REGISTER avant mesure.
7. Afficher les balises XBRL lues ET absentes, avec raison de refus (tragic-algebra-analyzer) : cela confirme notre "None + reason" et notre `Fact.tag`.
8. Table de regression "chiffre publie vs moteur" avec ecarts non lisses (tragic-algebra-analyzer) pour nos propres mesures (GOOGL deja en fixture).
9. Evaluation des dossiers : liste de fautes bloquantes qui plafonnent la note, tout FAIL du juge cite un extrait verifie par code, bac a sable sans acces aux anciens rapports (ai-berkshire `evals/`) ; benchmark "a pieges" (faux P/E bas, R&D capitalisee, minoritaires).
10. DCF presente comme fourchette avec grille de sensibilite et part de la valeur terminale (TradingAgents `valuation.ts`, FinanceToolkit : note sur le double comptage de la dette) ; notre Reverse DCF reste la sortie principale.

## (3) Erreurs a ne pas reproduire (10 max)

1. Faire emettre par le LLM un signal achat/vente/neutre avec une confiance chiffree (ai-hedge-fund, valinvest, FinRobot : cible a 12 mois, ai-berkshire : verdict force).
2. Parametres de valorisation arbitraires et non geles (10 %, x0.7, x0.85, 85 % du capex) glisses dans le code (ai-hedge-fund ancien).
3. Prendre des fenetres TTM glissantes pour des exercices annuels et en tirer "ROE > 15 % sur 80 % des periodes" ou une croissance sur "5 ans" (ai-hedge-fund, d'apres `period="ttm", limit=10`).
4. Un score de moat bati sur des ratios financiers seuls, ou sur une note LLM (ai-hedge-fund ; H2 non atteint chez nous).
5. Inclure la tresorerie dans la variation du fonds de roulement des owner earnings (ai-hedge-fund) ; ne pas deduire la SBC.
6. Donnees retraitees ou agregees par un fournisseur sans date de depot, avec repli silencieux vers une autre source (FinanceToolkit FMP -> Yahoo ; yfinance dans security-analysis) : deux definitions pour un meme chiffre, look-ahead.
7. Univers actuel de societes cotees (survie) dans les screeners FMP (hjones20, dbogatic) sans etiquette de biais.
8. Criteres de Graham transcrits de travers : actifs >= 2 x passifs au lieu du current ratio, P/E sur BPA courant au lieu d'une moyenne de 3 ans, test appele "Buy" (Benjamin-Graham-Quant).
9. Un garde-fou "non bloquant" qui laisse passer le texte non ancre (FinRobot) ; un "track record" non auditable utilise comme preuve de methode (ai-berkshire) ; 2 300 rapports generes sans verification des chiffres.
10. Dependre d'un depot dont la provenance est incertaine ou d'une licence incompatible : OpenBB redirige vers une organisation recente (`openbq-org`, creee le 2026-09-11) ; sec-edgar-mcp en AGPL-3.0 ; edgar-crawler en GPL-3.0 ; corpus de lettres sans licence.

## (4) Licences

Compatibles avec une reprise de code (avec notice de copyright, et fichier NOTICE pour Apache-2.0) :
- MIT (licence lue) : virattt/ai-hedge-fund, dgunning/edgartools, JerBouma/FinanceToolkit, xbtlin/ai-berkshire, AI4Finance-Foundation/FinGPT, financial-datasets/mcp-server, astro30/valinvest, dbogatic/value_investing, mhadam/holdingsparser, CodeWritingCow/sec-web-scraper-13f, zpetan/sec-13f-portfolio-python.
- Apache-2.0 (licence lue) : TauricResearch/TradingAgents, AI4Finance-Foundation/FinRobot, OpenBB (LICENSE : Apache-2.0 ; SPDX GitHub : NOASSERTION), HansjoergW/secfsdstools (PyPI), eloukas/edgar-corpus (donnees, tags).

Non compatibles ou a ne pas reprendre en code :
- AGPL-3.0 : stefanoamorelli/sec-edgar-mcp (copyleft reseau ; idees seulement).
- GPL-3.0 : lefterisloukas/edgar-crawler (idees seulement ; ne pas lier ni copier).
- Aucune licence (tous droits reserves par defaut ; idees seulement) : ChenFindling/tragic-algebra-analyzer, IgnacioAnguita/Benjamin-Graham-Quant, hjones20/fundamental-analysis, halessi/DCF, agi-now/buffett-skills, junyuo/berkshire-13f-tracker, yangmin-seok/korea-ncav-screener, ethan-zhang-github/security-analysis, user-4401/warren-buffett-archive, wayou/buffett-archive, JamesPNacino/...

Remarques generales : une idee, une formule publique (Graham, owner earnings, EPV) ou une definition issue d'un livre ne sont pas soumises a la licence du depot qui les implemente ; seul le code et les textes le sont. Les lettres de Buffett sont publiees par Berkshire Hathaway ; les depots qui les rehebergent ne portent pas de licence, donc nous devons telecharger depuis la source officielle et ne pas redistribuer. Une dependance (edgartools MIT, secfsdstools Apache-2.0) vaut mieux qu'une copie de code.
