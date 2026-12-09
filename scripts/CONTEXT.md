# scripts/ - scripts ponctuels

Scripts lances une fois pour une etape nommee du REGISTER ou pour regenerer une fixture de test.
Ils ne font pas partie du paquet `value_machine` et ne sont pas des commandes `vm`.

| Script | Role |
|---|---|
| `amend6_verify.py` | Verification A6.3 (P/E Graham avant et apres l'amendement 6) |
| `build_mcpb.py` | Extension Claude Desktop `dist/margin-of-safety-mcp-<version>.mcpb` (type uv) : liste blanche de fichiers suivis + `mcpb/manifest.json`, renommage comme l'export, garde de version, `npx -y @anthropic-ai/mcpb@2.1.2 pack` (CLI epinglee, `MCPB_CLI`) ; aucun push ni Release ; code 3 si arbre modifie ou version discordante |
| `build_googl_fixture.py` | Regenere `tests/fixtures/googl_companyfacts.json.gz` |
| `export_public.py` | Instantane du depot public : copie `git ls-files` (hors `EXPORT_EXCLUDE`) vers un dossier vide, renomme le projet en `margin-of-safety-mcp` (pyproject, uv.lock), nettoie la table de `CLAUDE.md`, lance la garde ; aucune commande git qui ecrit, aucun push ; relancable, code 1 si violation, 3 si arbre modifie ou dossier non vide |
| `extract_googl_ground_truth.py` | Verite terrain H1 tiree du texte des 10-K d'Alphabet |
| `h4_draw.py` | Tirage de l'univers H4 (REGISTER H4.1), un seul passage |
| `public_guard.py` | Garde du depot public : chemins Windows personnels, e-mails reels, noms de l'ancien projet dans les fichiers suivis (hors `EXPORT_EXCLUDE`) ; relancable, code 1 si violation |

Lancer depuis la racine : `uv run --no-sync python scripts/<nom>.py`. Un script de tirage ne se
relance pas : son resultat est fige dans `reports/` et cite par le REGISTER.
