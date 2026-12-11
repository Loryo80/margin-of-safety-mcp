"""Capex lu dans la structure de calcul du tableau de flux (REGISTER, serveur MCP 0.1.18, S22 et S23).

Sert seulement quand aucune balise habituelle ne donne le capex. Les lignes d'investissement du depot doivent
redonner le total publie ; chaque sortie d'argent est ensuite classee par son nom et par son libelle IMPRIME (S23 : le
nom choisi par le deposant ne dit pas toujours ce que la ligne contient). Une ligne douteuse laisse le
capex inconnu, sauf si le depot publie un total de capex que les lignes redonnent. Un rachat d'entreprise sur sa
propre ligne n'est jamais compte. Module pur : aucun reseau ; inconnu = ``Outcome.value is None`` avec sa cause.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date

from value_machine.quant import balance_structure as bs

TOTALS = tuple(f"{bs.US_GAAP}:NetCashProvidedByUsedInInvestingActivities{s}" for s in ("", "ContinuingOperations"))
TOLERANCE, EXACT = 1e-4, 0.5                         # S22.2 : 0,01 % + 0,5 $ ; S22.4 : total publie a 0,5 $
YEAR_DAYS = (340, 380)
METHOD_LINES = "cash_flow_structure"
METHOD_TOTAL = "cash_flow_structure_total"
NOTE_INVESTMENTS = "includes_investments"
UNCLASSIFIED = "unclassified_lines"
UNREADABLE = ("no_structure", "sum_mismatch", "no_capex_line")      # causes que les libelles ne peuvent pas lever
# S23.4 : balises de repli du capex, confirmees par le libelle imprime ; raison selon la classe du libelle
FALLBACK_TAGS = ("PaymentsToAcquireProductiveAssets", "PaymentsToAcquireOtherPropertyPlantAndEquipment")
NOTE_UNCONFIRMED = "unconfirmed_line"
INTANGIBLE_LABEL = re.compile(r"intangible|software|patents?\b|trademark|licen[sc]|intellectual|website|internal[- ]use", re.IGNORECASE)
NOTE_INTANGIBLES = "intangibles_only"                 # S26.4 : la seule sortie d'investissement est une ligne incorporelle
REFUSED = {"partial": "partial_line", "acquisition": "not_capex_line", "other": "not_capex_line"}

Labels = Mapping[str, tuple[str, ...]]

# S22.3 : listes fermees, us-gaap
CAPEX_LINES = frozenset({
    "PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets",
    "PaymentsToAcquireOtherPropertyPlantAndEquipment", "PaymentsForCapitalImprovements",
    "PaymentsToAcquireMachineryAndEquipment", "PaymentsForConstructionInProcess",
    "PaymentsToAcquireOtherProductiveAssets", "PaymentsToAcquireFurnitureAndFixtures",
    "PaymentsToAcquireOilAndGasPropertyAndEquipment", "PaymentsToAcquireOilAndGasEquipment",
    "PaymentsToExploreAndDevelopOilAndGasProperties", "PaymentsForNuclearFuel",
    "PaymentsForProceedsFromNuclearFuel",
})
DRILLING = f"{bs.US_GAAP}:PaymentsToExploreAndDevelopOilAndGasProperties"
OIL_PROPERTY = "PaymentsToAcquireOilAndGasProperty"
ACQUISITION = re.compile(r"Business|Subsidiar", re.IGNORECASE)
GAAP_DOUBTFUL = re.compile(r"RealEstate|Lease|Land|ProductiveAssets|PropertyPlant", re.IGNORECASE)
GAAP_OTHER = re.compile(
    r"Securit|Investment|Investing|Affiliate|JointVenture|Partnership|Loan|Receivable|LifeInsurance|PolicyLoan|"
    r"Fund|Crypto|Intangible|Software|RestrictedCash|InterestPaidCapitalized|RemovalCosts|RelatedPart", re.IGNORECASE)
# S22.3 : extensions du deposant
MIXED = re.compile(
    r"^(PaymentsTo(Acquire)?|PaymentTo(Acquire)?|PaymentsFor)?(CapitalExpenditures?|ProductiveAssets)And(Other)?"
    r"Investments$", re.IGNORECASE)
EXT_CAPEX = re.compile(
    r"CapitalExpenditure|PropertyPlant|PlantAndEquipment|PropertyAndEquipment|PropertyEquipment|ProductiveAssets",
    re.IGNORECASE)
EXT_DOUBTFUL = re.compile(                           # casse respectee : "Leas" n'est pas dans "IntangibleAssets"
    r"Proceeds|Net(?![a-z])|[Ee]xclud|RealEstate|RealProperty|Leas(e|ing)|Rental|Deposit|NotYetPaid|Accru|"
    r"Discontinued|WorkingCapital|OtherAssets|AndOther|Invest|Vessel|Vehicle")
EXT_OTHER = re.compile(
    r"Securit|EquityMethod|Affiliate|JointVenture|Loan|Notes|Receivable|RestrictedCash|Derivative|Collateral|"
    r"IntellectualProperty|Nonmarketable", re.IGNORECASE)

# S23.2 : classes d'un libelle imprime
_PHYSICAL = r"(property|properties|fixed|plant|equipment|tangible)"
PARTIAL = re.compile(rf"(?<!and )\bother {_PHYSICAL}|\bcorporate\b|office equipment|computer equipment", re.IGNORECASE)
NON_REAL_ESTATE = re.compile(r"non[- ]real estate", re.IGNORECASE)
INVESTMENT = re.compile(r"\binvestments?\b", re.IGNORECASE)             # S26.2 : un libelle d'investissements n'est pas "partiel"
STRONG = re.compile(
    r"capital (expenditure|improvement|addition|equipment|project|spending|outlay|asset)|"
    r"capital and intangible assets? expenditures?|equipment|\bplants?\b|"
    r"\bpremises\b|fixed assets?|\bfixed (and|or)\b|long-lived assets|\btangible|construction|leasehold|machinery|furniture|"
    r"\bfixtures|tooling|property additions|additions to property|\bimprovements?\b|\bbuildings?\b|productive assets|"
    r"nuclear fuel|drilling|exploration|development of (oil|natural|proved)|additions to (oil|natural gas|proved)", re.IGNORECASE)
NOT_PLAIN = re.compile(
    r"\bbusiness|\bsubsidiar|\bacquisitions\b(?! of)|proceeds|\bsales? of|dispos|\bloans?\b|receivable|securities|\bnotes\b|"
    r"finance lease|\brental|\bleas(ed|ing)\b|held for (lease|sale)", re.IGNORECASE)
ACQUIRED = re.compile(r"\bacqui", re.IGNORECASE)
SITE = re.compile(r"\bland\b|real estate|\bbuildings?\b", re.IGNORECASE)
EQUIPPED = re.compile(r"equipment|fixed asset", re.IGNORECASE)
UNSURE = re.compile(r"deposit|prepa(id|y)|\bvessel|aircraft|\bship|vehicle|\brigs?\b", re.IGNORECASE)
UNSURE_BUY = re.compile(r"\bland\b|develop|expenditure|addition", re.IGNORECASE)
BOUGHT = re.compile(r"\bbusiness|\bsubsidiar|\bacqui|asset purchase", re.IGNORECASE)
INTANGIBLE = re.compile(r"intangible", re.IGNORECASE)
NOT_CAPEX = re.compile(
    r"intangible|patent|trademark|licen[sc]|intellectual|software|website|goodwill|internal[- ]use|securities|"
    r"\bloans?\b|receivable|affiliate|joint venture|insurance|restricted cash|\bnotes?\b|crypto|digital asset", re.IGNORECASE)
MAYBE_REAL = re.compile(r"real estate|propert|\bland\b|hotel|develop|(?<!intangible )(?<!digital )\bassets?\b", re.IGNORECASE)


@dataclass(frozen=True)
class Outcome:
    value: float | None
    method: str | None = None                        # METHOD_LINES, METHOD_TOTAL ou None
    lines: tuple[tuple[str, float], ...] = ()        # lignes comptees (nom qualifie, montant paye)
    note: str | None = None                          # NOTE_INVESTMENTS ou None
    unknown: str | None = None                       # cause : UNCLASSIFIED (affichee) ou detail interne
    only_outflow: float | None = None                # S26.3 : montant paye de la balise de repli seule, si prouve


def classify(qname: str, *, drilling: bool = False) -> str:
    """'capex', 'mixed', 'acquisition', 'other' ou 'doubtful' (S22.3, dans cet ordre) pour une sortie d'argent."""
    prefix, _, local = qname.partition(":")
    if prefix == bs.US_GAAP:
        if local in CAPEX_LINES:
            return "capex"
        if ACQUISITION.search(local) or (local == OIL_PROPERTY and drilling):
            return "acquisition"
        return "other" if GAAP_OTHER.search(local) and not GAAP_DOUBTFUL.search(local) else "doubtful"
    if ACQUISITION.search(local):
        return "acquisition"
    if MIXED.search(local):
        return "mixed"
    if EXT_CAPEX.search(local):
        return "doubtful" if EXT_DOUBTFUL.search(local) else "capex"
    return "other" if EXT_OTHER.search(local) else "doubtful"


def _one_label(text: str) -> str:
    strong, partial = STRONG.search(text), PARTIAL.search(text)
    if (NON_REAL_ESTATE.search(text) and not INVESTMENT.search(text)) or (
            partial and not (strong and strong.start() < partial.start())):
        return "partial"
    bought = ACQUIRED.search(text)
    if strong:
        site = bought and SITE.search(text) and not EQUIPPED.search(text)
        return "doubtful" if site or NOT_PLAIN.search(text) else "capex"
    if UNSURE.search(text) or (bought and UNSURE_BUY.search(text)):
        return "doubtful"
    if BOUGHT.search(text):
        return "other" if INTANGIBLE.search(text) else "acquisition"
    return "other" if NOT_CAPEX.search(text) and not MAYBE_REAL.search(text) else "doubtful"


def label_class(texts: tuple[str, ...] | None) -> str | None:
    """'capex', 'partial', 'acquisition', 'other' ou 'doubtful' (S23.2) ; None : ligne sans libelle imprime."""
    found = {_one_label(t) for t in texts or ()}
    return (found.pop() if len(found) == 1 else "doubtful") if found else None


def line_class(qname: str, labels: Labels, *, drilling: bool = False) -> str:
    """Classe d'une ligne par son nom (S22.3) et son libelle imprime (S23.3). 'conflict' (S23.7) : nom de rachat,
    libelle de depense ; interdit la somme simple, jamais comptee."""
    by_name, by_label = classify(qname, drilling=drilling), label_class(labels.get(qname))
    if by_name == "mixed":
        return "mixed"
    if by_label in ("capex", "partial"):
        return "conflict" if by_name == "acquisition" else "capex"
    if by_name in ("acquisition", "other"):
        return by_name
    return by_label or "doubtful"


def _year_facts(facts, end: date):
    return [f for f in facts if f.end == end and f.unit == "USD" and not f.dims and f.start is not None
            and YEAR_DAYS[0] <= (f.end - f.start).days <= YEAR_DAYS[1]]


def _role_capex(role, total_name: str, year, labels: Labels) -> Outcome:
    """Capex d'un role ; ``bs.Unknown`` : role sans preuve (ignore par ``capex``)."""
    total = bs.fact_value(year, total_name)
    flows = [(name, weight * (bs.fact_value(year, name) or 0.0)) for name, weight in bs.leaves(role, total_name)]
    if total is None or abs(sum(v for _, v in flows) - total) > TOLERANCE * abs(total) + EXACT:
        raise bs.Unknown("sum_mismatch")
    drilling = any(n == DRILLING and v < 0 for n, v in flows)
    paid: dict[str, list[tuple[str, float]]] = {}
    for name, value in flows:
        kind = line_class(name, labels, drilling=drilling)
        if value > 0 and kind in ("capex", "mixed"):
            return Outcome(None, unknown=UNCLASSIFIED)
        if value < 0:
            paid.setdefault(kind, []).append((name, -value))
    doubtful, blocked = paid.get("doubtful", []), "doubtful" in paid or "conflict" in paid
    counted = [*paid.get("capex", []), *paid.get("mixed", [])]
    if not counted:
        return Outcome(None, unknown=UNCLASSIFIED if blocked else "no_capex_line")
    if not blocked:
        return Outcome(sum(v for _, v in counted), METHOD_LINES, tuple(counted),
                       NOTE_INVESTMENTS if "mixed" in paid else None)
    lines = (*counted, *doubtful)
    value = sum(v for _, v in lines)
    bought = sum(v for kind in ("acquisition", "conflict") for _, v in paid.get(kind, []))
    published = [f.value for f in year if f.name.startswith("CapitalExpenditure") and "NotYetPaid" not in f.name]
    if any(abs(p - value) <= EXACT or abs(p - value - bought) <= EXACT for p in published):
        return Outcome(value, METHOD_TOTAL, lines, NOTE_INVESTMENTS)
    return Outcome(None, unknown=UNCLASSIFIED)


def _role_only_outflow(role, total_name: str, year, qname: str) -> float | None:
    """``only_outflow`` d'un role ; ``bs.Unknown`` : role sans preuve (ignore)."""
    total = bs.fact_value(year, total_name)
    flows = [(name, weight * (bs.fact_value(year, name) or 0.0)) for name, weight in bs.leaves(role, total_name)]
    if total is None or abs(sum(v for _, v in flows) - total) > TOLERANCE * abs(total) + EXACT:
        raise bs.Unknown("sum_mismatch")
    if qname not in {n for n, _ in flows}:
        return None
    nonzero = [(n, v) for n, v in flows if abs(v) > EXACT]
    if not nonzero:
        return 0.0 if abs(total) <= EXACT else None
    if len(nonzero) == 1 and nonzero[0][0] == qname and nonzero[0][1] < 0:
        return -nonzero[0][1]
    return None


def only_outflow(roles, facts, end: date, qname: str) -> float | None:
    """Montant paye de la ligne ``qname`` si c'est la SEULE ligne non nulle de la structure d'investissement du depot et que
    la somme des lignes redonne le total publie ; 0.0 si ``qname`` y figure et que toutes les lignes et le total sont nuls ;
    None sinon (S26.3). Roles en desaccord : None."""
    if roles is None:
        return None
    year, found = _year_facts(facts, end), []
    for role in roles:
        for total_name in TOTALS:
            if any(a.parent == total_name for a in role.arcs):
                try:
                    found.append(_role_only_outflow(role, total_name, year, qname))
                except bs.Unknown:
                    continue
    if not found or any(o is None for o in found) or any(abs(o - found[0]) > EXACT for o in found[1:]):
        return None
    return found[0]


def capex(roles, facts, end: date, labels: Labels) -> Outcome:
    """Capex de l'exercice clos a ``end`` d'apres la structure ``roles`` (None : aucune), les faits de l'instance et
    les libelles imprimes du meme depot (nom qualifie -> libelles)."""
    if roles is None:
        return Outcome(None, unknown="no_structure")
    year, found = _year_facts(facts, end), []
    for role in roles:
        for total_name in TOTALS:
            if any(a.parent == total_name for a in role.arcs):
                try:
                    found.append(_role_capex(role, total_name, year, labels))
                except bs.Unknown:                   # role d'une autre entite ou illisible : ne prouve rien
                    continue
    if not found:
        return Outcome(None, unknown="sum_mismatch")
    if any(abs((o.value or 0.0) - (found[0].value or 0.0)) > EXACT for o in found[1:]):
        return Outcome(None, unknown=UNCLASSIFIED)
    return found[0]
