# Stress test du serveur MCP 0.1.1 : constats verifies

Date : 2026-12-08. Source : un testeur LLM (Claude Code, extension 0.1.1) a fait ~35 appels sur
MSFT (bornes, dates absurdes, entrees mal formees, cas limites SEC) et sur Berkshire (13F). Chaque
constat a ete VERIFIE dans le code et, quand c'etait peu couteux, reproduit en direct (MSFT au
2026-12-08). Le testeur avait raison sur l'essentiel, mais plusieurs "bugs" sont des libelles
trompeurs sur des chiffres conformes au REGISTER : ils se corrigent par le texte, pas par le calcul.

Ce qui tient (confirme par le testeur, non reverifie ici) : validation des entrees et enveloppe
d'erreur uniforme, normalisation du ticker, Point-in-Time (`as_of 2020-01-01` -> FY2017 tel que
publie a l'epoque), borne de 150 000 caracteres, verrou de section des citations.

Legende. Verdict : REEL / PARTIEL / PAS UN BUG. REGISTER : effet sur un parametre gele
(CLAUDE.md regle 4).

## P1 - chiffres faux ou trompeurs sans erreur visible (a corriger d'abord)

| # | Outil | Verdict | Cause (fichier:ligne) | Correctif | REGISTER |
|---|---|---|---|---|---|
| 1 | `vm_financials` | REEL | `pipeline.py:133` coupe l'historique a `years` avant `buffett_report` (`pipeline.py:147`) ; la mediane CapEx/CA (`buffett_metrics.py:115-119`, `:135-139`) ne voit que la fenetre. MSFT FY2026 OE : 130,2 Md$ (years=10) contre 102,4 (years=3). Meme avec years=10, les premieres annees ont une mediane courte (FY2017 : 2 ans). | Calculer OE et CapEx de maintenance (`owner_earnings.py:55`) sur un historique d'au moins `max(years,10)+9` ans, couper ensuite pour l'affichage. Dire dans `vm_valuation` qu'il utilise la regle 10 ans. | Retablit la regle gelee (REGISTER l.38 "mediane 10 ans") ; derniere annee inchangee pour years>=10 |
| 6 | `vm_valuation` | REEL | Mode `price` : actions de base de la page de couverture (`pipeline.py:259-268`, `parser_xbrl.py:269`) ; modes Alpaca et `market_cap` : actions diluees du dernier 10-K (`pipeline.py:248-250`). MSFT : 7 426 M contre 7 453 M. | Mode `price` = prix x actions DILUEES du dernier 10-K ; la page de couverture reste la garde de fraicheur et de split ; exposer `shares_basis` et `cover_shares`. En mode `market_cap`, `shares` a null ou marque "non utilise". | Retablit la definition gelee (REGISTER l.34 "actions diluees x prix", METHODOLOGY:302). `SPLIT_GUARD_RATIO` 1,5 et 120 j non geles |
| 4 | `vm_holdings_13f` | REEL, plus grave que rapporte | `service.py:1125-1134` prend les N derniers DEPOTS (HR et HR/A) tries par date de depot ; aucun champ `form`/type d'amendement (`:1175-1178`) ; la page de couverture (amendmentType) n'est pas lue (`:1065-1069`). `changes` compare `periods[0]` et `periods[1]` a l'aveugle (`:1218-1219`) : entre le 2025-08-14 et le 2025-11-14, quarters=2 compare un amendement de 4 lignes a un trimestre complet -> ~110 fausses sorties. | Lire `amendmentType` ; grouper par `report_date` : RESTATEMENT remplace le trimestre, NEW HOLDINGS fusionne (`_aggregate_by_cusip`) ; N trimestres distincts tries par `report_date` ; `filings:[{accession, form, amendment_type, filing_date}]` par periode ; `changes` entre trimestres complets ; note PIT : lignes fusionnees publiques seulement depuis la date de l'amendement. | Aucun |
| 3 | `vm_financials`, `vm_valuation`, `vm_passages`, `vm_check_quote` | REEL | `params.as_of_date` (`params.py:22-32`) ne verifie que le format. `vm_valuation` au 2027-06-01 rend `missing_dgs10`, raison fausse. | `INVALID_PARAMS` si `as_of` > aujourd'hui (date du jour injectable pour les tests) ; refus avant tout appel reseau. | Aucun |
| 2 | `vm_valuation` | REEL | `pipeline.check_user_value` (`pipeline.py:186-192`) exige seulement > 0 et fini. `market_cap=1` -> OE yield 1,3e11. Le controle propose par le testeur (capitalisation / EPV) mesure ce qu'on cherche : a ecarter. | Toujours rendre `implied_price` = capitalisation / actions diluees du 10-K ; avertissement (jamais refus) `implied_price_below_listing_minimum` si < 1 $ et emetteur cote NYSE/Nasdaq (regle de cotation des bourses, pas un seuil invente). | NOUVEAU parametre (1 $) : l'inscrire au REGISTER avant usage |
| 7 | `vm_check_quote` | REEL (faux negatif) | `normalize` (`quotes.py:35-48`) change les guillemets typographiques en `"` qui restent colles a la citation. Une citation verbatim entre guillemets -> `not_found`. Les LLM citent presque toujours entre guillemets. | Dans `vm_check_quote` seulement : apres normalisation, retirer les guillemets de debut et de fin, puis `check_quote` ; les minimums 40 car. / 6 mots s'appliquent APRES le retrait. Ne pas toucher `qual/quotes.check_quote` (regle H2.4 gelee). | Aucun (regle 3 intacte) |

## P2 - libelles et messages trompeurs (chiffres justes)

| # | Outil | Verdict | Constat verifie | Correctif |
|---|---|---|---|---|
| 5 | `vm_financials` | PARTIEL (libelle) | Dette MSFT FY2026 106,9 Md$ = LTD non courante 31,07 + courante 9,23 + loyers de financement 66,59 : route 1 de la definition gelee (REGISTER l.39-40), qui INCLUT les loyers de financement. `method: excl_finance_leases` nomme l'element XBRL de depart (`normalizer.py:161-178`), pas le contenu. Les 93,4 du testeur = base non courante de `debt_exceeds_ncav` (REGISTER l.62). Drapeaux justes. | Ajouter `components` (element -> valeur, somme = total) ; renommer le libelle seulement par amendement divulgue (REGISTER l.40 et tests citent les noms). |
| 12 | `vm_financials` | PARTIEL (libelle) | 21,9 Md$ = `OperatingLeaseLiability` au bilan (`financials_10y.py:64`) ; le drapeau s'appelle `operating_lease_commitments` (`red_flags.py:197-200`). Les 443,5 Md$ du MD&A non verifies (baux non commences, engagements d'achat). FY2016-17 = 0 : vraiment depose (10-K 0001564590-17-014900), avant l'adoption d'ASC 842 ; regle "depot d'origine" correcte. | Note : "operating lease liabilities on the balance sheet; excludes leases not yet commenced and purchase commitments". Raison `pre_asc842_possible` si 0 et exercice clos avant 2018-12-15. Ne pas mettre les baux dans la dette (REGISTER l.36). |
| 11 | `vm_valuation` | PARTIEL | `rf = max(DGS10, 0,04)` (`valuation.py:24`, `:41-45`) est GELE (REGISTER l.27-28) et voulu ; `rf` et `dgs10` sont deja rendus, mais la description dit "risk-free rate (DGS10)". | `rf_rule` construit depuis `RF_FLOOR`, `rf_floor_applied` ; description "max(DGS10, 4%)". Valeur inchangee. |
| 8 | `vm_insiders` | REEL | La note conseille `max_filings` (`service.py:407-413`) ; le parametre n'existe pas dans l'outil (`tools_sources.py:112`) et le service plafonne a 40 (`service.py:286,296`). | Note : "only the 40 most recent were read; narrow `months`" ; ajouter `covered_since` (date du 40e depot). |
| 9 | `vm_passages` | REEL | `report_text.py:105-108` : message en francais, jargon "Phase 3" ; seule la page recente de l'index est lue (`service.py:171-176`), donc "aucun 10-K" peut etre faux. | Lire les pages anciennes via `history.filing_history` (`history.py:40`) quand la page recente commence apres `as_of` ; message ASCII anglais qui dit quand des pages n'ont pas ete lues. |
| 10 | `vm_passages` | PARTIEL (description) | Le code prend le premier DEF 14A depose apres le 10-K et au plus tard a `as_of` (`report_text.py:62-65`, regle gelee H2.1, REGISTER l.147). La docstring (`tools_text.py:84-85`) dit "after as_of". | Docstring seulement. |
| 15 | `vm_financials` | REEL (message) | `as_of 2009` -> "no annual revenue" (`financials_10y.py:143`) ; premier fait MSFT depose le 2009-10-23. | Message avec la date du premier depot XBRL de l'emetteur (donnee manquante, code 3). Aussi : signaler `rows_returned < years` (as_of 2010-12-31, years=10 -> 3 lignes en silence). |

## P3 - confort et documentation

| # | Outil | Verdict | Correctif |
|---|---|---|---|
| 13 | `vm_macro` | PARTIEL | Tolerance proportionnelle +-50 % (`fred/service.py:72,78,278`) : CPI "1y" sur 395 j (octobre 2025 absent), coherent mais trompeur (4,08 %). Plafonner l'ecart absolu (ex. `min(jours*0,5, 16)`) ou marquer `span_mismatch` au-dela de 7 j. Constantes non gelees. |
| 14 | `vm_holdings_13f` | PARTIEL (doc) | Pas de filtre par titre : choix de conception. Dire dans la docstring que `changes` compare les deux trimestres les plus recents ; filtre `cusip` en option. |
| 16 | `vm_passages` | REEL | Coupe a 40 000 car. exacts (`tools_text.py:95-99`) : couper sur le dernier espace dans les ~2 % finaux, `pages` derive des memes bornes. |
| 17 | `vm_macro` | PAS UN BUG | `groups=[]` = les 3 groupes publics (credit exclu sans licence) : le documenter. Pas d'`as_of` : manque fonctionnel ; FRED sert des donnees revisees, donc un `as_of` ne serait pas Point-in-Time (a etiqueter). |
| - | `vm_financials` | REEL | `capex_surge` exige 5 annees anterieures : avec years=3 il est toujours `unknown` (meme cause que #1). |
| - | extension `.mcpb` | report | CLI `mcpb` non epinglee ; verrou `.env` FRED qui lit un placeholder brut (`fred/provider.py:168`) ; placeholder reconnu au seul prefixe `${`. |

## Non verifie

- Les 443,5 Md$ d'engagements du MD&A de MSFT (#12).
- Les "deux definitions du rendement" et "l'alerte capex dans la valorisation" cites par le testeur
  comme reliquat d'un test precedent : contenu non fourni.
- Remarque d'un verificateur : hors serveur, un script sans `as_of` obtient
  `missing_price_credentials` et avec un `as_of` futur atteint l'etape Alpaca (`no_price_at_t`) :
  comportement de `price_auth_reason` a verifier selon le chargement du `.env`.
