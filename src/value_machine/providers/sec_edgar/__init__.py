"""SEC EDGAR provider: primary-source filings, as filed.

  * Form 4: insider transactions with the transaction code (open-market purchase
    ``P`` versus option exercise or 10b5-1 sale).
  * 13F-HR: what a disclosed institution held, and the change quarter over quarter.
  * Filing index (8-K / 10-Q / 10-K): dated filings with their item codes.
  * XBRL companyfacts: as-reported fundamentals, each tagged with its filing.

Reports what was filed; does not interpret it. Codes, dates and accession numbers
are kept so any judgment can be checked against the filing later.
"""
