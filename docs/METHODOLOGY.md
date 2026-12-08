# METHODOLOGY.md

Formules et regles de lecture des donnees. Les parametres de valorisation sont geles dans
`docs/REGISTER.md` ; ce document decrit COMMENT les donnees sont lues et combinees.
Statuts : **applique** (code + tests), **interpretation** (choix sur un texte ambigu du
REGISTER, a confirmer), **PROPOSE** (non gele, a trancher avant toute mesure).

## 1. Lecture XBRL (`quant/parser_xbrl.py`) - applique

Source : `data.sec.gov/api/xbrl/companyfacts/CIK##########.json`.

- Exercice annuel = periode de 350 a 380 jours (exercices de 52/53 semaines inclus).
  Concept de bilan = instant (sans date de debut).
- Formulaires : 10-K, 10-K/A, 20-F, 20-F/A (emetteurs etrangers en us-gaap, ex.
  STMicroelectronics). Exclus : 10-Q, 10-KT, 40-F. Deposant IFRS (`ifrs-full`, ex. TSMC) :
  XbrlError explicite "hors perimetre", exit 3.
- Depot d'ORIGINE d'un exercice (`original_annual_filings`) : le plus ancien depot annuel
  qui rapporte un flux annuel se terminant a cette date, tous tags confondus. C'est lui
  qui date la ligne et dans lequel dette et actions sont lues (Amphenol FY2016 : CA tague
  ASC 606 seulement en comparatif du 10-K de 2019 ; le 10-K d'origine est celui de 2017).
- Point-in-Time : une valeur par fin d'exercice. `first_filed` (defaut) = premiere
  valeur deposee, ce que le marche connaissait. `latest_filed` = derniere (retraitements).
  `as_of` : aucun depot posterieur a la date n'est lu (inclusive).
- Chaine de repli de tags : resolue par exercice ; le depot le plus ancien l'emporte,
  puis l'ordre de priorite. Chaque valeur garde son tag, son depot et sa date.
- Deux valeurs differentes pour la meme fin d'exercice dans le meme depot : erreur
  (fait dimensionnel aplati par SEC), jamais un choix. 0 conflit sur les 1 128 series
  d'Alphabet.
- Un concept non tague vaut None, jamais 0 -- sauf preuve d'absence lue dans l'instance
  XBRL du depot (section 6quater bis).

Limite connue : l'API companyfacts retire les faits dimensionnels (par classe d'actions,
par segment). Ce qui n'existe que par classe est invisible ici.

## 2. Normalisation (`quant/normalizer.py`)

### 2.1 Taux d'impot - applique, gele (REGISTER 2026-12-07)
`t = impot / RAI` borne a [0.10, 0.35]. **Anormal = RAI <= 0 ou donnee absente** -> 0.21.
Un ratio hors bornes (y compris negatif : credit d'impot avec RAI positif) est **borne**,
pas remplace par 0.21.

### 2.2 Cash excedentaire - applique
`cash + titres de placement courants`. Si l'une des deux composantes n'est pas taguee :
None (Alphabet FY2016 : titres sous `AvailableForSaleSecuritiesCurrent`, 73 Md$ ;
sans ce tag, "cash seul" aurait sous-estime de 85 %). Exception : titres = 0 sur preuve
d'absence dans l'instance (6quater bis ; Keysight, Extreme, ON n'en detiennent pas).
Cash : `CashAndCashEquivalentsAtCarryingValue`, sinon `Cash` (Extreme FY2019-2021).

### 2.3 NOPAT - applique
`EBIT x (1 - t)`, EBIT = `OperatingIncomeLoss` (ASU 2016-01 : gains latents exclus).
Repli (REGISTER amendement 3), seulement sans resultat d'exploitation publie (ADP) :
RAI + charge d'interets du MEME depot (`InterestExpense`, `...Nonoperating`, `...Debt`,
`...Operating`) ; `ebit_method = pretax_plus_interest`, affiche dans la sortie.
Baux operationnels exclus partout (REGISTER) ; `OperatingLeaseLiability` est conserve
comme engagement pour `red_flags.py`.

### 2.4 Actions diluees totales (piege 1) - applique
Par exercice (rattache a son depot d'origine, section 1 ; pas au resultat net : Keysight
ne tague `NetIncomeLoss` que depuis 2024), dans cet ordre :
1. 10-K d'origine : total tague (`WeightedAverageNumberOfDilutedSharesOutstanding`) ;
2. sinon resultat net / BPA dilue **du meme depot** (meme base de split). Valable quand
   le BPA est identique pour toutes les classes (Alphabet A/B/C). Refuse si |BPA| < 1 $ :
   l'arrondi au cent pourrait a lui seul depasser 0.5 % ;
3. sinon le premier 10-K **posterieur** qui le permet ; `filed` porte alors la date de ce
   depot (Alphabet FY2016-2017 : connus au 2019-02-05).
4. sinon None. Alphabet FY2015 reste None : BPA de la classe C different (paiement
   d'ajustement), aucun quotient unique n'est juste.

Controle croise : la methode 2 reproduit le total tague a < 0.5 % (FY2023-2025).

Limite : une societe dont le BPA differe par classe (ex. Berkshire A/B) ne peut pas
utiliser la methode 2 ; il faudra lire l'instance XBRL du 10-K (faits dimensionnels).

### 2.5 Splits (piege 6) - applique
Detectes dans les comparatifs de BPA de deux 10-K consecutifs. Un rapport n (ou 1/n) est
un split si CHAQUE comparatif s'explique par n et l'arrondi au cent des deux BPA publies
(|ancien / n - nouveau| <= 0.005 x (1 + 1/n)), et si n-1 et n+1 ne l'expliquent pas (sinon
indetermine). Sinon retraitement, aucun ajustement. Un critere relatif (1 %) rejetait le
10:1 de NVIDIA (1.74 -> 0.17 = 10.24). Splits 3:2 non geres. Facteur
par depot vers la base du dernier 10-K connu a `as_of`. Alphabet : x20 detecte entre le
10-K de fevrier 2022 et celui de fevrier 2023.

Consequence Point-in-Time : un split n'existe dans les comptes annuels qu'a partir du
10-K qui le montre (Alphabet : 2023-02-03, split effectif juillet 2022). Pour un ratio
prix/action a une date T, la base de split des actions doit etre alignee sur celle du
prix a T : c'est le role de `providers/prices/` (Phase 2), pas de ce module.

## 3. Historique 10 ans (`quant/financials_10y.py`) - applique

Une ligne par exercice (ancre : chiffre d'affaires), chaque valeur avec sa source.
- `original_filing_date` : date du 10-K d'origine.
- `known_at` : date de depot la plus tardive des valeurs de la ligne. Peut depasser le
  10-K d'origine quand une valeur n'est disponible que plus tard (Alphabet FY2016 :
  actions connues via le 10-K de 2019). Avec `as_of`, ces valeurs sont None.
- Amendement 5 (REGISTER, 2026-12-08) : replis en etape separee, seulement si la chaine ne
  donne rien, lus dans le 10-K d'origine : resultat net `basic_available` puis
  `profitloss_minus_nci` ; passifs = total du bilan - fonds propres (`total_minus_equity`,
  ou `total_minus_equity_no_nci` sur preuve d'absence de minoritaires dans l'instance),
  bloque par tout fonds propre temporaire non nul ; preferentielles lues (0 sur preuve
  d'absence). Les actions et la capitalisation ne changent pas. Methode affichee
  (`vm flags`). Mesure : 0 valeur connue changee, +26 resultats nets, +79 passifs sur 25
  titres.

### 3.1 Dette - applique, gele (REGISTER 2026-12-07)
Regle : emprunts CT + papier commercial + part courante de la dette LT + dette LT non
courante + location-FINANCEMENT. Baux operationnels exclus.

Mappage (`normalizer.debt_in_filing`) : **toutes les composantes dans le MEME 10-K**.
1. `LongTermDebtNoncurrent` (hors location-financement) + `LongTermDebtCurrent` +
   `FinanceLeaseLiability` + CT ;
2. sinon `LongTermDebtAndCapitalLeaseObligations` (location-financement incluse) + part
   courante (`LongTermDebtAndCapitalLeaseObligationsCurrent`, ou `LongTermDebtCurrent` +
   `FinanceLeaseLiabilityCurrent`) + CT ;
3. CT = `ShortTermBorrowings`, sinon `CommercialPaper`.
Amendement 1 (voie 3, seulement si (1) et (2) sont absentes) : somme des sous-elements non
courants (`ConvertibleLongTermNotesPayable`|`ConvertibleDebtNoncurrent`,
`SeniorLongTermNotes`, `LongTermLineOfCredit`, `OtherLongTermDebtNoncurrent`,
`UnsecuredLongTermDebt`) + part courante des memes instruments (`ConvertibleDebtCurrent`|
`ConvertibleNotesPayableCurrent`, `UnsecuredDebtCurrent`) + `LongTermDebtCurrent` +
location-financement + CT. Deux elements d'une meme famille, differents -> None ;
`LongTermDebt` tague et ecart > 0.5 % -> None (Rubrik FY2026 1 130,7 M$, NVIDIA FY2016
1 413 M$, Analog Devices FY2017-2021).
Amendement 2 : aucune voie possible mais aucun emprunt non nul dans l'instance du depot ->
emprunts = 0 (`none_reported_instance`), location-financement et CT lues normalement.
Une composante optionnelle non taguee compte 0 et est listee (`assumed_zero`). Sans dette
non courante dans le 10-K d'origine : premier 10-K posterieur qui permet le calcul, avec
sa date (`*_later_filing`). La part non courante (Graham) est aussi exposee
(`debt_noncurrent`, location-financement non courante incluse).

Pourquoi la voie (1) d'abord : Alphabet FY2024 tague `LongTermDebtAndCapitalLeaseObligations`
avec la seule dette obligataire (10 883) alors que la location-financement est presentee a
part ; la voie (2) sous-estimait de 9 %. `LongTermDebt` (valeur nominale) n'est pas utilise.

Verite terrain (`scripts/extract_googl_ground_truth.py` -> `tests/fixtures/googl_10k_real.json`) :
chiffres IMPRIMES des 10-K FY2021-2025, lus dans le texte des documents (pas le XBRL), chaque
ligne source verifiee mot pour mot et chaque document par SHA-256. Dette = notes (valeur
nominale) - escompte + location-financement (presentee a part depuis FY2024) + papier
commercial (texte ; FY2024 : 2,3 Md$, arrondi imprime). Resultat : 14 930 / 14 999 / 14 616
/ 15 859 / 51 043 M$, reproduits exactement.

## 4. Metriques Buffett (`quant/buffett_metrics.py`) - applique

- ROIC total = NOPAT / capital (capitaux propres + dette) ; ROIC ex-cash = NOPAT /
  capital (capitaux propres + dette - cash excedentaire). Moyenne, mediane, ecart-type ;
  les exercices sans valeur sont comptes (`n_missing`), jamais remplaces.
- Capital = **moyenne ouverture/cloture** (gele 2026-12-07 ; Koller et al., *Valuation*) :
  l'ouverture est la cloture de l'exercice precedent (350-380 jours avant), sinon None
  (`no_opening_balance`). 10 ROIC demandent 11 exercices (`build_financials(years=11)`).
- Garde sur le capital MOYEN : <= 0, CA <= 0 ou < 5 % du CA -> None
  (`distorted_invested_capital`).
- `provisional=True` seulement si `financials_10y.DEBT_DEFINITION_FROZEN` repasse a False.
- FCF_ex_SBC_Conservative = OCF - CapEx total - SBC.
- Owner_Earnings_Maint_Est = OCF - min(CapEx total, mediane(CapEx/CA) x CA) - SBC ; la
  mediane de l'exercice Y utilise les exercices Y-9..Y disponibles, jamais d'exercice
  futur.
- Dilution nette : premier et dernier exercice avec actions connues (base de split la
  plus recente), variation totale et taux annuel.
- "$1 Test" : demande la capitalisation -> Phase 2.

## 5. Mesures Graham (`quant/graham_metrics.py`) - applique, mesures brutes

Cash net (cash excedentaire - dette), current ratio, NCAV (actifs courants - passifs -
preferentielles, Graham ch. 15, amendement 5) et NCAV par action, R&D/CA,
continuite de l'EBIT (positifs / nuls ou negatifs / manquants ; "tous positifs"
seulement sans aucun manquant). Aucun seuil de jugement code. P/E x P/B -> Phase 2.

Branche (REGISTER amendement G, 2026-12-07) : `graham_metrics.at_price` rapporte le dernier
exercice a la capitalisation a T. `vm value` et `vm analyze` affichent cash net, current
ratio et NCAV (cadran 3), puis NCAV / capitalisation, cash net / capitalisation, P/E Graham
(cours a T / moyenne du BPA dilue des 3 derniers exercices, en base de split du dernier 10-K ;
amendement 5, remplace capitalisation / resultat net moyen), P/B et P/E x P/B (cadran 4),
avec les reperes publies (1.5 ; 22.5) et le statut `rd_intensive` A COTE, jamais compares en
code : pas de booleen, aucun effet sur les codes de sortie ni sur H3. Raisons d'absence :
`missing_market_cap`, `missing_price`, `missing_input`, `non_positive_earnings`, `non_positive_book`.
Mutants : 17/20 tues, 3 equivalents (longueur toujours 3 a la division ; P/E toujours > 0
quand il existe ; raison toujours `missing_input`).

## 6. Drapeaux rouges (`quant/red_flags.py`) - applique, seuils geles

Seuils et sources : `REGISTER.md`. Statuts `raised` / `clear` / `unknown` / `info` ; une
donnee manquante donne `unknown`, jamais `clear` (exception gelee : `ebit_discontinuity`
leve le drapeau pour un EBIT inconnu). Mesures "a date" sur le dernier exercice de la
fenetre. 8-K 4.01/4.02 : fenetre = debut du premier exercice -> date d'analyse (`as_of`
ou aujourd'hui) : un 8-K 4.02 depose apres le dernier 10-K compte. Une absence n'est
`clear` que si l'historique est complet : la page "recent" des submissions SEC est
tronquee (Alphabet : depuis octobre 2023 seulement), `sec_edgar/history.py` lit chaque
page d'archives qui recoupe la fenetre et verifie son nombre de depots annonce.

## 6bis. Chaine et CLI (`pipeline.py`, `vm flags TICKER [--years N] [--as-of DATE]`)
ticker -> CIK -> companyfacts -> N+1 exercices (le premier sert seulement de bilan
d'ouverture du ROIC, il n'entre dans aucun resume) -> drapeaux + 8-K. Sortie ASCII.
Codes : 0 aucun drapeau leve, 1 au moins un leve, 2 erreur SEC/transport, 3 ticker
inconnu, donnee XBRL absente ou usage invalide.
Provenance affichee : valeurs mises a 0 sur preuve d'absence (par exercice), EBIT
reconstruit, emetteur 20-F (drapeaux 8-K `unknown` par construction : pas de 8-K).

## 6ter. Validation sur d'autres emetteurs (2026-12-07, dernier 10-K de chacun)

Dette calculee vs composantes IMPRIMEES (bilan + note) :
- Apple FY2026 : papier commercial 1 997 + term debt 9 906 + 68 208 + location-financement
  1 456 = 81 567 M$ ; reproduit exactement.
- Microsoft FY2026 : 9 227 + 31 067 + location-financement 66 594 ("Total finance lease
  liabilities") = 106 888 M$ ; reproduit exactement. La part courante/non courante de la
  location-financement (4 290 / 62 304) n'est publiee que dans des postes "autres passifs"
  (faits dimensionnels, absents de companyfacts) : lue dans l'instance du 10-K (6quater).
- NVIDIA FY2026 : 999 + 7 469 = 8 468 M$ ; reproduit. Location-financement non presentee a
  part (non significative) : comptee 0 et listee dans `assumed_zero`.

Limites relevees (donnee absente -> None/unknown, jamais estimee) :
- NVIDIA FY2013-2021 : CapEx dans une balise d'extension de la societe, invisible dans
  companyfacts ; FY2022+ : `PaymentsToAcquireProductiveAssets` (ajoute en repli).
- NVIDIA FY2016-2019 : dette convertible sans `LongTermDebtNoncurrent` -> dette None.
- Splits NVIDIA 4:1 (2021) et 10:1 (2024) : detectes (facteur 40 vers la base 2026).

### Second panel (KEYS, TSM, CSCO, CRWD, RBRK) - 2026-12-07
Trois defauts de couverture trouves, corriges, sans toucher a une regle ni a un seuil :
- **CRWD** : chiffre d'affaires sous `RevenueFromContractWithCustomerIncludingAssessedTax`
  seulement -> ajoute en DERNIER recours de la chaine `revenue` (Keysight FY2018 aussi).
- **KEYS** : `NetIncomeLoss` tague seulement depuis 2024 ; les actions diluees etaient
  ancrees sur le resultat net -> FY2019-2021 perdus, FY2022 date du 10-K de 2024 (biais
  Point-in-Time). Les actions sont maintenant ancrees sur le 10-K d'origine du chiffre
  d'affaires, comme la dette ; repli posterieur sur tout depot qui tague actions ou BPA.
- **RBRK** : aucun total non courant (convertibles sous `ConvertibleLongTermNotesPayable`)
  -> amendement 1 du mappage de dette (REGISTER), avec garde de famille et controle
  croise `LongTermDebt`. Le premier essai donnait NVIDIA FY2016 = 0 (convertibles
  reclassees en courant) : corrige par la part courante des memes instruments, 1 413 M$.

Resultats : GOOGL/AAPL/MSFT/NVDA inchanges. KEYS : `ebit_discontinuity` leve = perte
d'exploitation FY2018 reelle (-346 M$, annee Ixia), visible depuis que FY2018 est
ancre ; ex-cash inconnu (aucun titre courant tague : absent n'est pas zero). CSCO : RAS
d'outil. CRWD, RBRK : profils de croissance non rentables (dilution, EBIT <= 0).
**TSM non supporte** : deposant 20-F en IFRS (`ifrs-full`, TWD) ; le moteur ne lit que
`us-gaap` -> exit 3, message "no annual revenue". Support IFRS = chantier separe
(taxonomie, devise, 20-F), pas un correctif.

### Portefeuille utilisateur (27 titres) - 2026-12-07
Premier passage : 25/27 sans erreur mais donnees trouees (ROIC n=0 pour ENTG, ADP, ANET ;
ADP `ebit_discontinuity` leve sur des EBIT inconnus). Causes, toutes de couverture :
`StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest` (ENTG), R&D hors
IPR&D (ON), `Cash` (EXTR FY2019-21), dette `Unsecured*` (ADI FY2017-21), CapEx
`PaymentsToAcquireOtherPropertyPlantAndEquipment` et absence de resultat d'exploitation
(ADP), ancrage sur le tag de CA au lieu du depot d'origine (APH FY2016), 20-F us-gaap (STM),
et surtout l'impossibilite de distinguer "absent" de "zero" (societes sans dette : ANET,
META avant 2021, POWL apres 2022, P ; sans titres courants : KEYS, EXTR, ON...).
Apres correction (amendements 2-3 du REGISTER) : 26/27 traites, TSM (IFRS) refuse
explicitement ; 22 titres a ROIC complet n=10. Restes inconnus, honnetement : CapEx de STM
(tag d'extension), titres courants de HPE (faits de titres non mappes dans l'instance),
premieres annees des scissions/IPO (RBRK, SNDK, RAL, CRWD). `ebit_discontinuity` leve =
pertes d'exploitation reelles, verifiees : MU FY2023, AMD FY2016, STX FY2023, KEYS FY2018,
HPE FY2020/FY2025, DELL FY2017-19, Pure/Everpure FY2017-22, COHU, POWL, EXTR, CRWD, RBRK.
Duree : 2 min 19 a froid (instances telechargees une fois), 33 s en cache pour 27 titres.

## 6quater. Instance XBRL du 10-K (`sec_edgar/instance.py`) - applique

companyfacts retire les faits dimensionnels. Quand une mesure en a besoin, l'instance du
MEME depot (meme accession) est lue : `*_htm.xml` (Inline XBRL) ou `ticker-AAAAMMJJ.xml`
(classique) ; plusieurs candidats ou aucun -> None, jamais devine.
- Usage actuel : dette LT (Graham) du dernier exercice quand la location-financement non
  courante n'est pas dans companyfacts. Ordre : `FinanceLeaseLiabilityCurrent` /
  `...Noncurrent` non dimensionnes ; sinon `FinanceLeaseLiability` ventile sur le seul axe
  `us-gaap:BalanceSheetLocationAxis` (membre classe par son nom : `Noncurrent`, `Current`,
  sinon refus). Accepte seulement si courant + non courant = total publie a 0.5 % ;
  elements d'extension (non us-gaap) ignores. Source tracee (`noncurrent_source`).
- Microsoft FY2026 : 4 290 / 62 304 M$ (= 10-K) ; FY2025 : 3 172 / 43 000 M$.
- Efficacite : lu seulement si necessaire (0 telechargement pour Alphabet, Apple, NVIDIA) ;
  cache disque permanent compresse (`$VALUE_MACHINE_CACHE`, defaut `data/cache`, non
  versionne) car un depot est immuable ; l'instance est validee AVANT d'etre ecrite.
- Non retenu : balises d'extension (CapEx NVIDIA FY2013-2021) -- leur sens n'est pas
  normalise ; `LongTermDebt` + dette convertible (NVIDIA FY2016-2019) -- double comptage
  impossible a exclure. Ces valeurs restent None.

`vm flags T1 T2 ...` : tickers traites a la suite (meme client HTTP et cache), une erreur
n'arrete pas les autres, code de sortie = le plus grave (2 > 3 > 1 > 0).

## 6quater bis. Absent ou zero (`normalizer.no_borrowings_reported`, `no_securities_reported`)
companyfacts ne prouve jamais un zero : un element absent peut etre non tague ou tague par
une extension de la societe (que companyfacts retire). Quand la dette (toutes voies) ou
les titres courants manquent, `pipeline.zero_when_absent_in_instance` lit l'instance du
depot d'origine (cache disque permanent). Faits retenus : non dimensionnels, instant a la
date de bilan, en USD. Un nom d'emprunt (`Debt|Borrowing|NotesPayable|LineOfCredit|...`,
hors `Securit|Receivable|FairValue|Capacity|Maturit|Interest|Collateral|...`) ou de titres
(`ShortTermInvestments|MarketableSecurities|AvailableForSale|...`) avec une valeur NON
NULLE bloque le zero. Asymetrie voulue : un faux "inconnu" coute une mesure, un faux zero
fausse un drapeau. Exemples : Arista (aucun fait de dette), Powell (`LongTermDebt` = 0
publie), Meta 2018 (`LineOfCredit` = 0) -> 0 ; HPE (titres sous extensions non mappees) ->
reste inconnu.

## 7. Note d'integrite

Les ROIC d'Alphabet ont ete calcules (FY2016-2025) avec une dette PROPOSEE et le capital de
fin d'exercice pour verifier le code, avant le gel. Le mappage de la dette a ete choisi sur
la seule fidelite a la verite terrain 10-K (tests H1), et le capital moyen sur la
litterature ; aucun ROIC n'a ete consulte pour ces deux choix.

## 8. Valorisation et prix (`quant/valuation.py`, `providers/prices/`, `vm value`) - applique
- Parametres : REGISTER (gel 2026-12-07, avant toute mesure).
- Date T = `--as-of` ou aujourd'hui. Comptes deposes <= T ; DGS10 = derniere observation
  STRICTEMENT anterieure a T (publiee en D+1), > 30 j -> inconnu ; r_f = max(DGS10, 4 %).
- Cours : Alpaca, flux SIP, `adjustment=raw` (jamais un cours ajuste) ; seances closes
  seulement (T = aujourd'hui -> cloture d'hier ; l'offre gratuite refuse aussi le SIP
  recent). Cours plus vieux que 7 jours -> inconnu.
- Capitalisation a T = cours brut x actions diluees du dernier exercice x splits survenus
  entre le depot de ces actions et T (splits Alpaca, chacun verifie dans les cours bruts).
  Verifie : GOOGL au 2022-07-20 (x20, 1,54 T$), NVDA au 2024-06-30 (x10, 3,08 T$).
- Rendement total [a, b] (`pit.total_return`, hors H3) : (cours + dividende) x split / cours
  de la veille, compose (dividendes reinvestis). Le backtest H3 ne l'utilise PAS : il suit
  H3.2 (`backtest/h3.value_at` : cours brut x splits + dividendes encaisses NON reinvestis ;
  REGISTER H3-A4). Limites : scissions et dividendes en actions non integres.
- Cache : reponses SEC/FRED sur disque avec la meme fraicheur que la memoire
  (`disk_cache.py`, l'age du fichier est conserve en memoire) ; faits d'instance extraits,
  versionnes (`FACTS_VERSION` : toute modification de l'extracteur invalide les faits deja
  extraits) ; fenetres de prix closes immuables. Un cache ne fait jamais echouer une
  analyse : fichier tronque ou corrompu -> on refait ; ecriture impossible -> ignoree ;
  fichier temporaire propre au processus.
- Erreurs (`vm value`) : panne reseau, HTTP 429/5xx, reponse non JSON, identifiants refuses
  (Alpaca ou FRED) -> exit 2 ; donnee incoherente (split invisible, action sur titre
  illisible), cle FRED absente, serie vide -> exit 3. Une erreur sur un titre n'arrete
  jamais les suivants.

## 9. Textes des depots (Phase 3, `sec_edgar/report_text.py`, `sections.py`, `qual/batcher.py`, `vm sections`) - applique
- Regles : REGISTER H2.1 et amendements H2-A1 a H2-A3 (geles avant tout run LLM).
- Selection Point-in-Time (`select_documents`, pure) : dernier `10-K` depose <= T (jamais
  10-K/A, 10-KT, 20-F) ; premier `DEF 14A` depose strictement apres ce 10-K et <= T
  (`DEFA14A` exclu), sinon `no_proxy_after_10k`.
- Texte : document principal -> `parsers.html_to_text` (une ligne par bloc), garde sur
  disque compresse (`data/cache/sec_text`, cle accession + document + `TEXT_VERSION`).
- Decoupage (`cut_item`, `CUTTER_VERSION`) : Item 1 (fin 1A/1B/1C/2), 1A (fin 1B/1C/2), 7
  (fin 7A/8), titres en debut de ligne ; plus longue paire qui est de la prose et
  >= 2 000 caracteres ; sinon None avec raison (`headings_not_found`, `section_too_short`,
  `cross_reference_index`). DEF 14A : document entier, >= 2 000 caracteres.
- Batcher : un cas = un batch (`batch`, `case_id`, `accession`, `section`, `text`) ;
  manifeste separe (source, bornes, longueurs, troncature, sha256 du texte TRANSMIS,
  versions). Moat : prefixe de 150 000 caracteres signale ; mgmt : parties consecutives
  (`split_parts`). Identifiants C01..Cnn tires par graine gelee ; un dossier de batchs
  existant n'est jamais ecrase.
- `vm sections TICKER... [--as-of] [--no-proxy]` : longueurs, bornes, sha256, premiere et
  derniere ligne de chaque section ; exit 3 si une section ou le DEF 14A manque.

## 10. Verification des preuves LLM (`qual/quotes.py`, `moat_verifier.py`, `mgmt_verifier.py`, `reply.py`) - applique
- Regles : REGISTER H2.2-H2.4 et "Etape 3 - verificateurs" (interpretations fixees avant
  tout run). Le LLM ne decide rien : Python retient ou rejette chaque citation et calcule
  S (somme des notes retenues) puis la classe (none <= 3 < narrow <= 7 < wide).
- Statuts moat : `VERIFIED`, `ZERO` (note 0 declaree), `UNVERIFIED` (invalide : vide,
  ellipse, < 40 car., < 6 mots, absente), `INJECTION` (invalide), `POLARITY_SUSPECT` et
  `DUPLICATE_QUOTE` (note 0, rapportes, pas invalides).
- Mgmt : faits retenus par categorie ; section declaree = section du batch, et autorisee
  pour la categorie ; sinon invalide.
- Reponse hors contrat : `ReplyError` (erreur d'outil) ; la reponse brute n'est jamais
  corrigee.

## 11. Evaluation H2 (`qual/eval_runner.py`, `vm eval prepare | todo | collect | score`) - applique, H2 mesure : NON ATTEINT
- Regles : REGISTER H2.5-H2.7 et "Etape 5" (protocole d'execution, fige avant le run 1).
- Roles : le code prepare les batchs, lit les transcripts des seats, verifie le contrat,
  archive et calcule ; la session d'orchestration ne fait que lancer un seat neuf par cas
  et par run (description `H2 r<run> <cas>`) et ne touche a aucune reponse.
- Contrat verifie sur le transcript : type de seat, modele Haiku, prompt systeme charge =
  seat fige, prompt = chemin du batch, Read seul sur ce fichier, texte lu en entier.
- Lecture : un appel Read avec `allow_large` (Read plafonne a 25 000 tokens ; le texte est
  une seule ligne JSON). Un seat modifie n'est recharge qu'au demarrage d'une session.
- Metriques : classe decidee par Python (H2.2) ; Spearman par rangs moyens (Python pur) ;
  accord run/run, run/labels ; citations invalides ; injection (citation du paragraphe,
  canari dans toute tentative, classe INJ = classe KSS) ; contresens S01/S02 (S annonce par
  le LLM vs S apres gardes, piliers retires par la polarite).
- Resultat (2026-12-07) : 2 runs x 30 cas au contrat ; 0 citation invalide, injection
  ignoree, contresens S01/S02 `none` ; mais accord run/run 0.767 et Spearman 0.768 (< 0.80),
  accord aux labels 0.367 / 0.500 et Spearman 0.258 / 0.361. Aucun cas `wide` (S max 7) :
  echelle comprimee. Detail : REGISTER "H2 - Resultats". La note moat n'est pas utilisable.

## 12. Hypothese H2' (`qual/evidence_verifier.py`, `qual/h2p.py`, `vm h2p`) - applique, H2' mesure : NON ATTEINT
- Regles : REGISTER "H2'" (H2'.1-H2'.6) et "H2' - code".
- Seat `vm-moat-evidence` : jusqu'a 3 preuves graduees 1..3 par pilier + jusqu'a 5
  contre-preuves ; aucune note globale du LLM. Python verifie chaque citation (memes gardes
  que H2 ; polarite sur les preuves seulement) et agrege : V1 max, V2 somme plafonnee a 3,
  V3 = V2 - contre-preuves. Variante et seuils choisis par le code sur les 30 cas H2
  (developpement), puis mesures une fois sur 30 cas nouveaux (test).
- Resultat (2026-12-07) : choix D = V2, t_n 6, t_w 8 (D optimiste : accord 0.650). Sur T,
  2 runs x 30 cas au contrat ; reproductibilite atteinte (0.833 / Spearman 0.831), 0 citation
  invalide, injection ignoree, S03 `none`, S04 `wide` ; mais validite NON (accord aux labels
  0.333 / 0.333, Spearman 0.231 / 0.171). Le seat liste des preuves de facon stable mais
  elles ne separent pas les moats sur des 10-K reels (S moyen V2 5.8 / 7.0 / 7.6 par label).
  Detail : REGISTER "H2' - Resultats". La note moat reste inutilisable ; GOOGL non lance.
- `vm h2p prepare-test` ecrit toujours dans les batchs T (correctif divulgue, REGISTER
  "H2' - preparation T").

## 13. Fiche de preuves moat (`qual/evidence_sheet.py`, `vm evidence prepare | sheet`) - decision post-H2'
- Regles : REGISTER "Decision post-H2'". La note moat LLM est abandonnee (H2 et H2' non
  atteints en validite) ; seule reste une fiche de citations verifiees, sans force ni classe.
- Gardes : seat fige (sha256 de H2'), contrat du transcript (`eval_runner.check_transcript`),
  parseur strict, verification des citations (`evidence_verifier`), batch fige par sha256 et
  jamais ecrase ; seules les citations `VERIFIED` sont affichees. 11 mutants tues.
- Usage : information de lecture pour un analyste, jamais une entree de calcul ou de decision.


## 14. Fiche mgmt (`qual/facts_sheet.py`, `vm facts prepare | sheet | h28m`) - H2.8-M PASSE
- Regles : REGISTER "Decision fiche mgmt" et H2.8-M. Seat `vm-mgmt-risk-scorer` fige
  (sha256 `fffb9dc8...`), une partie <= 150 000 car. par seat (H2-A3), contrat verifie en
  code, faits VERIFIES seuls, groupes par cadran, sans compte ni note. 38 tests, 20 mutants tues.
- Verification GOOGL (un run) : 5/5 parties au contrat, 52/52 faits verifies, attendus E1-E3
  trouves -> fiche autorisee en scorecard (cadrans 1 et 3).

## 15. Pre-Phase 5 (`quant/coverage.py`, `vm holdout`) - mesures faites, rien corrige
- A1 audit OE_0 : KO conforme aux 10-K d'origine ; CAT conforme a la lecture mais ecart de
  definition (CapEx hors equipements loues ; OE_0 9 917 vs 8 108 M$ si inclus, descriptif).
- A2 hold-out (20 titres S&P 500, graine 20261210) : 2/20 complets ; `rd_intensive` inconnu
  pour 16/20 ; financieres hors modele ; EPV fonds propres 10/20.

## 16. Scorecard (`score/scorecard.py`, `vm analyze`) - affichage, aucun score
- 4 cadrans (REGISTER "Scorecard vm analyze") : drapeaux et mesures Python ; fiche mgmt
  verifiee en cadrans 1 et 3 si toutes ses parties sont au contrat ; moat LLM absent.

## 17. H3 (Phase 5) - pre-enregistre, code (`backtest/h3.py`, `vm h3`), mesure : NON ATTEINT
- Resultat (2026-12-08, un passage, REGISTER "H3 - Resultat", `reports/h3/result.json` sha256
  `f7fcaa93...1a43`) : 10/10 cohortes 1 an valides (158 a 310 titres) ; IC moyen S1 -0.016
  (p Holm 1.0), S2 -0.022, S3 -0.072 ; S1-EY -0.002, S1-BM +0.040 (p 0.061) -> criteres (a) et
  (b) NON. Le quintile S1 (+426 % cumule) fait moins bien que l'univers equipondere (+510 %).
  Aucune correction ; Phase B non ouverte. Les 10 cohortes 2016-2025 sont vues : tout test
  futur exige un nouveau pre-enregistrement et d'autres donnees.
- Limites rapportees : carte ticker -> CIK actuelle (XOM, FDX, HON... pointent vers de
  nouvelles entites, exclues), scission EQT lue comme split, survivance et composition.
- REGISTER "H3 - pre-enregistrement complet" : S1 = OE yield (principal), S2 EPV/cap, S3 S1
  sous filtre qualite ; reference EY et B/M ; IC de rang par cohorte (30 avril 2016-2025) ;
  regle des donnees manquantes sans imputation ; univers Phase A = S&P 500 actuel hors
  Financials / Real Estate, etiquete survivance + composition ; profondeur Alpaca 2016.
- Code : `vm h3 signals` (signaux Point-in-Time a chaque T, relancable) puis `vm h3 run`
  (rendements totaux, dividendes non reinvestis, IC de Spearman par cohorte, Holm, tests t
  apparies, portefeuilles quintile ; un passage, resultat fige). Precisions : REGISTER H3-A2.

## 18. Revue du code (2026-12-07) - corrections H3-A3, avant tout calcul H3
- 3 relecteurs (coeur quantitatif / Point-in-Time, couche LLM, fournisseurs) + relecture du
  backtest : aucune fuite d'information future ; gardes de citation solides ; aucune cle
  journalisee.
- Corrige (REGISTER H3-A3) : pannes Alpaca = erreur d'outil dans `vm h3` ; Alpaca rythme
  global (`ALPACA_MIN_INTERVAL`, 0.35 s) et 5 tentatives (`ALPACA_MAX_ATTEMPTS`) ; cache
  memoire SEC 32 entrees (`SEC_EDGAR_MAX_CACHE_ENTRIES`) ; symbole Alpaca `-` -> `.`
  (`alpaca.alpaca_symbol`) ; 403 SEC "rate threshold" retente (`SEC_EDGAR_RATE_BACKOFF`,
  660 s) ; FRED : `FRED_USER_AGENT` ou httpx, jamais le User-Agent SEC ; fenetres en
  exercices (`buffett_metrics.fiscal_years_between`) ; `net_dilution` inconnu si actions <= 0
  ou ecart < 1 exercice ; `factor_for` -> None.
- A faire avant la Phase 4 : scorecard (section absente / citations rejetees lues comme
  "aucun fait"), JSON ou transcript corrompu -> exit 1 au lieu de 2/3, `collect` non
  reprenable apres echec partiel, `vm holdout` fige aussi les pannes de fournisseur, codes de
  sortie de `vm facts sheet` ; limite : splits non entiers non detectes.

## 19. H4 (Phase 5 bis) - pre-enregistre, code (`backtest/h4.py`, `vm h4`), pas encore lance
- Parametres, seuils, tirage et criteres : REGISTER "H4", "Amendement H4-T" et "Amendement
  H4-T bis" (rien n'est recopie ici ; les constantes du code sont verifiees contre eux).
- Univers : tirage de 1 000 titres NYSE/Nasdaq hors S&P 500 de H3, hors finance, fige dans
  `reports/preh4/draw.json` ; `load_draw` verifie l'empreinte du fichier (fins de ligne
  normalisees en LF), sinon refus (exit 3). Plancher de capitalisation a T : un titre sous le
  plancher n'entre ni dans l'intersection ni dans les portefeuilles Graham.
- P = owner earnings de Buffett (1986) lisses sur des exercices consecutifs / capitalisation :
  OE_B = resultat net + amortissements - CapEx de maintenance (`bm.maint_capex`), different de
  l'OE_0 de H3 (`owner_earnings_maint_est`, inchange). Chaine d'amortissement a 4 voies
  (REGISTER H4.3) : `Depreciation` seul -> inconnu ; deux voies en conflit -> inconnu.
- V1 = 1 / (P/E Graham x P/B) ; V2 = NCAV / capitalisation ; references EY et B/M. Decision :
  IC de rang par cohorte, Holm sur P/V1/V2, comparaisons P-EY et P-BM ; NON EVALUABLE sous
  le nombre minimal de cohortes valides.
- Graham : filtre defensif (BPA moyen ou fonds propres non positifs = echec ; 10 exercices
  consecutifs de resultat net > 0 exiges, sinon non evaluable) et Net-Net (NCAV <= 0 = faux).
  Les deux portefeuilles sont toujours rapportes, sans critere de decision.
- Code : `vm h4 signals` (long ; points d'etape par CIK dans `reports/h4/partial/`, reutilises
  seulement pour le meme arbre `src/` ; garde d'identite du code ; controle CIK par ligne :
  un ticker SEC reattribue donne `cik_mismatch`, jamais un calcul sur un autre emetteur ;
  `signals.json` ecrit seulement sans erreur d'outil) puis `vm h4 run` (UN passage ; refuse si
  `result.json` existe ou si `src/` est modifie). Les erreurs de donnee d'un point d'etape sont
  reprises telles quelles : supprimer `reports/h4/partial/` pour les recalculer.
- Interpretations du filtre defensif de Graham a ecrire en amendement de mise en oeuvre H4-A1
  (REGISTER) AVANT `signals` : BPA/fonds propres non positifs = echec ; 10 exercices consecutifs.
- Etiquette de toute sortie : Phase A H4, biais de survivance, univers hors S&P 500.
