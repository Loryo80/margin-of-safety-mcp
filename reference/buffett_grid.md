# Grille Buffett - version v1, 2026-12-08

Transcrite de docs/research/2026-12-08-buffett-methode-donnees.md (lignes [V] seulement) ; rien d'ajoute.
Gelee par sha256 dans docs/REGISTER.md ("Grille Buffett v1"), verifiee par tests/test_buffett_grid.py.
Colonne mesures : identifiants de l'amendement 7 du REGISTER (M1-M12), ROIC, OE_0, EPV.
Colonne sections : parties du 10-K (1, 1A, 7) et DEF14A ou chercher des citations.
Une question ne donne lieu a aucune note ni classe (REGISTER, decision post-H2' ; spec D6).

## Questions

| qid | question | mesures | sections |
| --- | --- | --- | --- |
| g01 | L'activite se decrit-elle simplement ? | M3 | 1 |
| g02 | Les benefices sont-ils reguliers ? | M4 M5 | 7 |
| g03 | La rentabilite est-elle bonne sans dette ? | M1 ROIC M6 M7 | 7 1A |
| g04 | Que valent les owner earnings ? | OE_0 M8 M10 M11 | 7 |
| g05 | Que vaut l'entreprise ? | EPV | 7 |
| g06 | Y a-t-il une marge de securite ? | M12 | 7 |
| g07 | L'avantage est-il durable, les prix tiennent-ils ? | M2 ROIC | 1 1A |
| g08 | Les benefices conserves creent-ils de la valeur ? | ROIC | 7 |
| g09 | Le capital est-il alloue rationnellement ? | M9 | 7 DEF14A |
| g10 | La direction parle-t-elle franchement ? | M11 | 7 1A |
| g11 | La remuneration est-elle alignee ? | M10 | DEF14A |
| g12 | Les hypotheses comptables sont-elles credibles ? | M11 | 7 1A |
| g13 | La croissance demande-t-elle beaucoup de capital ? | M3 ROIC | 7 |
| g14 | A ignorer : previsions macro, beta | - | 1A 7 |

## Regles

| rid | qid | annee | source | citation |
| --- | --- | --- | --- | --- |
| g01.a | g01 | 1977 | lettre | We want the business to be (1) one that we can understand, (2) with favorable long-term prospects, (3) operated by honest and competent people, and (4) available at a very attractive price. |
| g01.b | g01 | 1996 | lettre | You only have to be able to evaluate companies within your circle of competence. |
| g02.a | g02 | 1982 | lettre | demonstrated consistent earning power (future projections are of little interest to us, nor are 'turn-around' situations) |
| g03.a | g03 | 1982 | lettre | businesses earning good returns on equity while employing little or no debt |
| g04.a | g04 | 1986 | lettre | the average annual amount of capitalized expenditures for plant and equipment, etc. that the business requires to fully maintain its long-term competitive position and its unit volume |
| g05.a | g05 | 1994 | lettre | We define intrinsic value as the discounted value of the cash that can be taken out of a business during its remaining life. |
| g06.a | g06 | 1992 | lettre | If we calculate the value of a common stock to be only slightly higher than its price, we're not interested in buying. |
| g07.a | g07 | 1991 | lettre | An economic franchise arises from a product or service that: (1) is needed or desired; (2) is thought by its customers to have no close substitute and; (3) is not subject to price regulation. |
| g07.b | g07 | 2007 | lettre | A truly great business must have an enduring 'moat' that protects excellent returns on invested capital. |
| g08.a | g08 | 1983 | Owner's Manual | We test the wisdom of retaining earnings by assessing whether retention, over time, delivers shareholders at least $1 of market value for each $1 retained. |
| g09.a | g09 | 1999 | lettre | finds its stock selling in the market below its intrinsic value, conservatively-calculated |
| g09.b | g09 | 2011 | lettre | what is smart at one price is dumb at another |
| g10.a | g10 | 2000 | lettre | We're very suspicious of accounting methodology that is vague or unclear, since too often that means management wishes to hide something. |
| g11.a | g11 | 2002 | lettre | The acid test for reform will be CEO compensation. |
| g12.a | g12 | 2002 | lettre | If a company still does not expense options, or if its pension assumptions are fanciful, watch out. |
| g13.a | g13 | 2007 | lettre | The worst sort of business is one that grows rapidly, requires significant capital to engender the growth, and then earns little or no money. |
| g14.a | g14 | 1994 | lettre | We will continue to ignore political and economic forecasts, which are an expensive distraction for many investors and businessmen. |
