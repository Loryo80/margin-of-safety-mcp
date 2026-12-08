# Annexe : serveur MCP local `vm` dans Claude Desktop (Windows 11)

Date : 2026-12-08. Complete `2026-12-08-annexe-mcp-deploiement.md` (Claude Code) : ne traite que ce qui differe pour Claude Desktop.
Convention : **UNVERIFIED** = non confirme par une source primaire lue pendant cette session. Les pages "vivantes" n'ont pas de date de page (beaucoup affichent "Updated today") : la date de consultation (2026-12-08) fait foi. Aucun essai local (Desktop non pilote ici) : tout ce qui suit vient de la documentation.
Sources primaires lues (toutes consultees 2026-12-08) : modelcontextprotocol.io (connect-local-servers, debugging, 2026-07-28) ; support.claude.com (local MCP sur Desktop, skills, connecteurs, Cowork, "Cowork et chat ne font qu'un") ; claude.com/docs (connectors/building, mcpb, add-unlisted, plugins/platform-support, desktop-extensions-admin) ; code.claude.com/docs (desktop, mcp, sessions, sub-agents) ; github.com/modelcontextprotocol/mcpb (README, MANIFEST.md). Note : claude.com/docs n'est pas dans la liste de domaines demandee mais est le domaine documentaire officiel d'Anthropic ; chaque fait est marque.

---

## 1. Declarer un serveur stdio local dans Claude Desktop (Windows)

### 1.1 Fichier `claude_desktop_config.json`
- Emplacement Windows : `%APPDATA%\Claude\claude_desktop_config.json` (modelcontextprotocol.io, connect-local-servers). Ouverture guidee : menu Claude > Settings > onglet **Developer** > **Edit Config** (cree le fichier s'il manque). Si l'onglet Developer manque (poste gere) : Settings > Desktop app > Extensions > "Local MCP servers" (claude.com/docs, extensions).
- Format : `{"mcpServers": {"<nom>": {"command": "...", "args": [...], "env": {...}}}}`. Champs documentes : `command`, `args`, `env`. **Aucun champ `cwd` documente** dans les pages lues -> UNVERIFIED qu'il soit accepte.
- Chemins Windows : doubles antislashs `\\` ou barres `/` dans le JSON ; la doc exige des chemins **absolus** dans args et `.env`.
- Redemarrage : quitter **completement** Claude Desktop (pas seulement fermer la fenetre) puis relancer ; sinon la config n'est pas relue.
- Repertoire de travail du processus : la doc de debogage MCP dit que le repertoire courant d'un serveur lance depuis la config du client "peut etre indefini" (exemple `/` sur macOS) ; sous Windows la valeur n'est pas documentee -> **UNVERIFIED, ne jamais s'appuyer dessus**. Remede : `uv run --directory C:\\...\\value-machine ...` et chemins absolus dans le code.
- PATH : la doc Claude Code (desktop) dit que sous Windows Desktop **ne lit pas les profils PowerShell** : le PATH vient des variables d'environnement utilisateur/systeme, et il faut quitter et rouvrir Desktop apres modification. Pour la config chat, la doc MCP recommande le chemin absolu du `command` en cas d'echec. Decision (inference) : mettre le **chemin absolu de `uv.exe`** (a relever avec `Get-Command uv`), ce qui supprime toute dependance au PATH vu par l'application.
- Piege Windows documente : si un journal montre `${APPDATA}` non resolu dans un chemin (ENOENT), ajouter `"env": {"APPDATA": "C:\\Users\\<nom>\\AppData\\Roaming"}` dans l'entree.
- Variables d'environnement : le serveur recoit celles de `env` ; l'heritage du reste de l'environnement n'est pas decrit -> UNVERIFIED. Les secrets doivent donc etre soit dans `env` (en clair dans le fichier, hors depot), soit lus par le serveur dans un `.env` gitignore a chemin absolu (voie independante du lanceur, deja recommandee dans l'annexe Claude Code).
- Forme proposee (a valider a la main, non essayee) :
  `{"mcpServers":{"vm":{"command":"C:\\Users\\<nom>\\.local\\bin\\uv.exe","args":["run","--frozen","--quiet","--directory","C:\\Users\\<nom>\\Desktop\\value-machine","python","-m","<module_serveur>"]}}}` (le chemin exact de `uv.exe` est a relever sur le poste).

### 1.2 Journaux
- `mcp.log` : connexions et echecs ; `mcp-server-<NOM>.log` : **stderr** du serveur (tout le journal stdio y va, pas seulement les erreurs).
- Emplacement : **divergence entre sources officielles**. modelcontextprotocol.io (connect-local-servers et debugging) : `%APPDATA%\Claude\logs`. support.claude.com (local MCP sur Desktop) : `%LOCALAPPDATA%\Claude\logs`. Cause probable : version/packaging de l'app (le doc Desktop mentionne des dossiers `%LOCALAPPDATA%\Claude-Data` et `Packages\Claude_pzs8sxrjxfjjc`, donc une install MSIX). **Chercher dans les deux** ; UNVERIFIED lequel s'applique ici.
- Outils de debogage : DevTools Chromium dans Desktop apres creation de `developer_settings.json` avec `{"allowDevTools": true}` dans `%AppData%\Claude\`, puis Ctrl+Alt+I (debugging doc). Le doc conseille aussi de lancer la commande a la main dans un terminal pour voir les erreurs.
- Consequence pour nous : l'`print()` parasite sur stdout (annexe Claude Code, section 2.3) casserait aussi Desktop ; la regle "stderr/fichier seulement" est inchangee.

### 1.3 Extensions de bureau `.mcpb` (ex-`.dxt`)
- Renommage : DXT -> MCPB ; `.dxt` -> `.mcpb`, CLI `dxt` -> `mcpb` (README mcpb). Un `.mcpb` est une archive zip contenant le serveur + `manifest.json`. CLI : `npm install -g @anthropic-ai/mcpb`, `mcpb init`, `mcpb pack`.
- Manifest (MANIFEST.md) : champs requis `manifest_version`, `name`, `version`, `description`, `author.name`, `server`. `server.type` : `node`, `python`, `binary`, **`uv`** (v0.4+ : dependances declarees dans `pyproject.toml`, installees par l'hote avec uv, sans embarquer `server/lib` ni `server/venv`, `mcp_config` optionnel). Le MANIFEST.md indique en tete la version 0.3 mais illustre `uv` avec `manifest_version` 0.4 (incoherence interne). README : Node est recommande ; `python` classique ne sait pas embarquer de dependances compilees (pydantic, requis par le SDK MCP Python) ; `uv` est la voie prevue pour Python. La page support dit "Desktop extensions support Node.js, Python, and binary" sans citer uv. **Si Claude Desktop implemente reellement `type: "uv"` aujourd'hui : UNVERIFIED** (pas d'essai).
- Substitutions : `${__dirname}`, `${HOME}`, `${DESKTOP}`, `${DOCUMENTS}`, `${DOWNLOADS}`, `${pathSeparator}`, `${user_config.KEY}` ; `platform_overrides` par `win32`/`darwin`/`linux` ; `compatibility.platforms`, `compatibility.runtimes.python`.
- Secrets : `user_config` (types `string`, `number`, `boolean`, `directory`, `file` ; options `required`, `default`, `multiple`, `sensitive`). `sensitive: true` : la page support dit que Desktop chiffre ces valeurs avec le stockage securise du systeme, **Credential Manager sous Windows** (Keychain macOS). MANIFEST.md seul ne precise pas le magasin ; la page support le fait.
- Installation : Settings > Desktop app > Extensions > Manage > Advanced settings > "Install Extension..." (ou glisser le `.mcpb` / double-clic). L'extension est installee par utilisateur. Les listes de l'annuaire d'extensions sont **depreciees** (claude.com/docs, mcpb) ; distribution privee uniquement.
- Face a la config manuelle, pour un utilisateur unique (jugement) :
  - Pour l'extension : secrets dans Credential Manager (pas dans un JSON en clair), UI de configuration, versionnage/MAJ par paquet, pas de PATH ni de chemin absolu a gerer si `uv` est pris en charge.
  - Contre : il faut empaqueter a chaque modification du code (`mcpb pack` + reinstallation), l'extension embarque une COPIE du code (le depot n'est plus la source vivante, pas de `uv run --directory` sur le depot), `server.type: uv` non confirme, et les noms/approbations passent par un second systeme. Un serveur d'extension n'apparait pas dans `.mcp.json` du depot.
  - Verdict (inference) : **config manuelle** (`claude_desktop_config.json` + `uv.exe` absolu) tant que le code evolue ; `.mcpb` seulement si l'on veut le trousseau pour la cle API ET que `type: uv` est valide par un essai.

---

## 2. Ce que Claude Desktop prend en charge de MCP

Sources : claude.com/docs/connectors/building (index et mcp, consultes 2026-12-08), support.claude.com connecteurs. **Ces pages decrivent le client Claude (claude.ai et Desktop) en general, ecrites pour les connecteurs distants ; leur application aux serveurs stdio de `claude_desktop_config.json` est inferee sauf mention.**
- Outils, prompts, ressources (texte et binaires) : pris en charge. Resultats d'outil texte et image : oui. **Non pris en charge : abonnements aux ressources, sampling, capacites draft/avancees** (hors transferts de fichiers, en beta). Donc **le sampling MCP n'est pas pris en charge par le client Claude** (voir 6b).
- `readOnlyHint` / `destructiveHint` : la doc exige que tout outil declare les deux (pour les connecteurs ; "Claude et les utilisateurs lisent ces indices"). Les admins Team/Enterprise regroupent les outils par type (lecture seule / ecriture) et fixent par outil "Always allow", "Always ask" ou "Blocked". Comment Desktop applique les indices pour un serveur local (approbation par defaut, invite par appel) : **UNVERIFIED** ; la doc connecteurs parle de "Review tool approval requests" et du bouton "Always allow" par serveur. Comme dans Claude Code, traiter les annotations comme des metadonnees, pas comme une politique.
- `structuredContent` / `outputSchema` : la spec les definit ; **aucune page lue ne dit comment Desktop les traite** pour un serveur local. Un resultat de recherche cite que, pour les vues MCP Apps (distantes), Claude ne lit `structuredContent` que si `content` n'a pas de texte (non lu en source primaire : UNVERIFIED). Regle prudente : toujours renvoyer le contenu utile **en texte dans `content`** (le SDK v2 le fait deja : bloc texte JSON + `structured_content`).
- Taille : **~150 000 caracteres** par resultat d'outil dans claude.ai et Desktop, contre 25 000 tokens dans Claude Code (`MAX_MCP_OUTPUT_TOKENS`). Delai : **240 s par appel d'outil** dans claude.ai/Desktop (Claude Code : `MCP_TOOL_TIMEOUT`). `_meta["anthropic/maxResultSizeChars"]` est documente pour Claude Code, pas pour Desktop.
- Tool search : Claude Code a la recherche d'outils par defaut ; pour Desktop, la page connecteurs parle d'un reglage "Tool access" **Auto / On demand** (conseil On demand a partir de 10 connecteurs actifs). Mecanisme exact : UNVERIFIED.
- Elicitation : documentee seulement cote Claude Code (invite interactive) ; Desktop : UNVERIFIED.
- Differences avec Claude Code (resume) : pas de `--allowedTools`/`-p` (voir 3.4), limites de taille et delai differents, pas de `.mcp.json` dans le chat, approbation par l'interface plutot que par regles de permission.

---

## 3. Chat, Cowork, onglet Code : qui charge quoi

### 3.1 L'application contient les trois
- Oui. code.claude.com/docs/en/desktop : "In the Claude Desktop app, Claude Code is the **Code** tab" ; l'application contient aussi le chat et Cowork. Support (Cowork et chat ne font qu'un) : Cowork et chat sont **fusionnes en une seule entree** ("Claude decide quel outil utiliser") ; l'onglet Code **reste separe**. Deploiement progressif par plan : UNVERIFIED pour ce compte.
- Cowork : peut s'executer dans le cloud ou en local ; depuis le 2026-10-06 les nouvelles taches Cowork des plans Pro/Max/Ultra s'executent dans le cloud (support Cowork). Dans ce cas, un fichier local n'est atteint que via l'application ouverte et les dossiers connectes.

### 3.2 Fichiers du projet par mode
| Element | Chat / Cowork | Onglet Code (session locale) |
|---|---|---|
| `.mcp.json`, `~/.claude.json` | Non (aucune page ne dit que le chat lit `.mcp.json`) ; le chat lit `claude_desktop_config.json` et les extensions | **Oui** : "MCP servers configured in `~/.claude.json` or `.mcp.json` work in both" (desktop doc) |
| `claude_desktop_config.json` | Oui | **Oui, en plus** : "loads MCP servers from `claude_desktop_config.json` into local Code tab sessions, alongside `~/.claude.json` and `.mcp.json`" |
| `CLAUDE.md` du projet | Non documente pour le chat/Cowork (UNVERIFIED) | **Oui** (CLI et Desktop partagent les memes fichiers CLAUDE.md, CLAUDE.local.md) |
| `.claude/skills` (projet) | Non : Cowork et chat tirent leurs skills de la config du **compte claude.ai**, pas de `~/.claude` du CLI | Oui : sessions locales chargent les skills perso `~/.claude/skills/`, plus ceux du compte ; skills de projet via `.claude/skills` du dossier : meme moteur que le CLI (inference solide : "Desktop runs the same underlying engine") |
| `.claude/agents` (projet) | Non documente ; les agents de plugins se chargent dans Cowork ("Agents: Loads") mais pas dans le chat sauf experience unifiee | Moteur Claude Code : sous-agents disponibles (panneau "subagent", volet taches). Chargement de `.claude/agents` du projet : **non cite explicitement** par la page desktop ; inference depuis "meme moteur" -> UNVERIFIED |
| Hooks `settings.json` | Hooks de plugins : oui en Cowork | Oui, `~/.claude/settings.json` partage |

- Un serveur de `claude_desktop_config.json` est charge dans les sessions Code ; le CLI autonome **ne lit pas** ce fichier (`claude mcp add-from-claude-desktop` doit copier).
- Piege de nom : si `vm` existe dans `.mcp.json` ET dans `claude_desktop_config.json`, une session Code tombe sur deux definitions du meme nom ; l'ordre de priorite n'est pas documente ici (UNVERIFIED) -> risque de deux processus `vm` ou d'une definition ignoree.

### 3.3 Sous-agents et transcripts
- Onglet Code : memes transcripts que le CLI, `~/.claude/projects/<projet>/<session-id>.jsonl` (sessions doc). `claude --resume` retrouve une session Desktop ; `/resume` dans Desktop reprend une session CLI ("la meme session, pas une copie"). **Correction de l'annexe precedente** : sous Windows, `<projet>` est "un hachage de 16 caracteres" du chemin de travail (ex. `73295dabccd14c56`) selon la page sessions lue aujourd'hui ; "dans une session Desktop il peut etre la chaine elle-meme". L'ancienne annexe disait "chemin avec tirets". Pour un code qui relit les transcripts : **ne pas deviner le dossier ; le demander a la session ou imposer `CLAUDE_CODE_PROJECT_DIR_NAME`** (variable documentee) .
- Transcripts de sous-agents (`<session>/subagents/agent-<id>.jsonl`) : documentes pour le CLI (annexe precedente) ; pour Desktop, aucune page ne dit le contraire, mais non verifie -> UNVERIFIED.
- Cowork : `desktopSessionCleanupPeriodDays` regit "les transcripts de Claude Desktop et de Cowork" que Claude Code garde sur disque (sessions doc, Claude Code v2.1.248+) ; donc Cowork/Desktop **ecrivent des transcripts via le meme moteur**. Leur emplacement exact et l'existence de sous-agents dans le chat : **UNVERIFIED**.
- Chat sans Cowork : aucun transcript sur disque documente (l'historique est dans le compte claude.ai).

### 3.4 Skills
- Installer pour le chat/Cowork : Customize > Skills > "+" > "Create skill" > "Upload a skill", zip du dossier de skill (le dossier a la racine du zip, avec `SKILL.md` et frontmatter `name`/`description`). Plans individuels : Settings > Capabilities, activer "Code execution and file creation" (ou "Create and edit files" selon la version) ; sans cela la section Skills manque. Skills perso par utilisateur, non partages. Limite de taille du zip : non chiffree.
- Meme `SKILL.md` que Claude Code : la page support dit seulement que `SKILL.md` avec `name`/`description` est requis et renvoie aux docs Claude Code ; la parite exacte n'est **pas affirmee** -> UNVERIFIED (champs propres a Claude Code comme `allowed-tools` : comportement en chat inconnu).
- Synchronisation : les skills actives sur claude.ai se chargent dans Claude Code (compte identique, v2.1.273+, sens unique, rafraichi ~10 min) ; l'inverse n'est pas documente. Les skills de projet `.claude/skills` ne montent pas vers le chat.
- Desktop est **interactif seulement** : `--print`/`--output-format` n'ont pas d'equivalent, `--allowedTools` non plus (desktop doc, table des drapeaux). **Les lots planifies restent sur le CLI `claude -p`.**

---

## 4. Le chat Desktop peut-il lire un fichier ecrit par le serveur MCP ?
- Le chat/Cowork unifie peut acceder a des dossiers locaux que l'utilisateur **connecte** a l'application ("read, organize, and create files there"), uniquement tant que Desktop est ouvert (support, Cowork et chat). Rien ne garantit qu'un chemin quelconque ecrit par le serveur soit lisible : acces par dossier autorise a la main, hors garde du serveur.
- Les transferts de fichiers MCP (extension `io.modelcontextprotocol/files`) sont en beta et ne concernent que des connecteurs **distants listes dans l'annuaire** avec hotes approuves : inutilisables pour un serveur local.
- Limite de resultat ~150 000 caracteres ; au-dela, avec la sandbox de code active, Claude ecrit le resultat dans le systeme de fichiers de la sandbox (troubleshooting connecteurs, cite par une recherche ; non relu en source : UNVERIFIED).
- Conclusion de conception (inference) : **le serveur doit renvoyer le contenu utile dans la reponse de l'outil** (texte, sous ~150 000 caracteres, viser bien moins), ou le declarer en ressource MCP (les ressources sont prises en charge, mais leur mode d'ajout au contexte du chat n'est pas decrit ici : UNVERIFIED). Ecrire en plus dans `dossiers/` reste utile pour l'archive, pas pour la lecture par le chat.

---

## 5. Une seule definition pour Claude Code et Desktop ?
- **Non, pas de definition unique native.** Trois emplacements distincts : `.mcp.json` (CLI et onglet Code), `claude_desktop_config.json` (chat/Cowork + onglet Code), extension `.mcpb` (Desktop).
- Passerelles documentees : (1) `claude mcp add-from-claude-desktop` (mcp doc) : **macOS et WSL seulement**, copie vers `~/.claude.json`, noms limites a lettres/chiffres/tirets/underscores. **Sous Windows natif il ne marche pas** (conforme a la doc : "only works on macOS and WSL"). (2) Onglet Code : lit deja `claude_desktop_config.json` en plus de `.mcp.json`. (3) Plugin : un plugin avec `.mcp.json` charge un serveur local dans Cowork (si la session est locale) et Code ; **ignore dans le chat** (platform-support) ; pas de `${user_config}` en Cowork. Plugin deja deconseille pour le depot (annexe precedente, 2.4).
- Donc deux declarations a maintenir, avec la meme commande `uv run --frozen ... --directory <depot> python -m <module>` ; seules les formes de chemin (absolu pour Desktop) different. Un petit test (comparer les deux blocs, regle 7) evite la derive.
- Deux processus concurrents : chaque application lance **son propre processus** `vm` (un par client, plus un par session Code qui charge les deux sources). Pas de verrou documente. Si le cache disque est partage : ecritures concurrentes possibles (inference, a traiter en code) -> ecritures atomiques (fichier temporaire + `os.replace`), journal en ajout ligne a ligne avec verrou de fichier ou fichier par processus (nom avec pid), lectures tolerantes aux fichiers incomplets, cles de cache par hash du contenu (idempotentes). Aucune source primaire sur ce point : conception propre au projet.

---

## 6. Etape LLM d'extraction avec provenance verifiable dans le chat Desktop (sans sous-agents ni transcripts)

Constat : dans le chat, **aucun transcript de sous-agent sur disque n'est documente** ; la preuve "le code relit le transcript" n'existe donc pas. Quatre options :

**(a) Le serveur MCP appelle lui-meme l'API Anthropic (cle API).**
- Faits : faisable (le serveur est un processus local avec acces reseau et `env`/`.env`) ; facturation API distincte de l'abonnement ; cle stockee soit dans `env` de la config (clair), soit via `user_config` sensible d'un `.mcpb` (Credential Manager), soit dans un `.env` gitignore.
- Provenance (inference) : **la plus forte**, car c'est le code qui envoie le prompt, recoit la reponse brute, la valide (citations, regle 3) et archive : requete, reponse, `id` de reponse, modele, hash. C'est le seul schema ou la preuve ne depend d'aucun transcript du client et ou le modele de chat ne peut pas inventer la sortie. Cout : deux chemins LLM a maintenir (sous-agents Haiku Claude Code vs appel API), cle a gerer. Le meme code serait utilisable aussi depuis Claude Code et le CLI planifie.

**(b) MCP sampling.**
- Faits : la doc Claude liste **le sampling parmi les fonctions non prises en charge** (claude.com/docs/connectors/building, 2026-12-08). Dans la spec, Roots/Sampling/Logging sont deprecies (annexe precedente, spec 2026-07-28). Pour Claude Code, aucune mention de sampling dans la page mcp lue (recherche vide) : UNVERIFIED. **Non viable.**

**(c) Le modele du chat redige la sortie et la passe en argument a un outil de verification.**
- Faits : l'outil recoit le JSON et les citations, et peut tout verifier en code (normalisation Unicode, >= 40 car. et >= 6 mots, section lock, regle 3). Ce qui ne peut pas etre prouve : que la sortie vient de telle lecture de telle source, ni que le modele du chat n'a pas utilise des connaissances externes ou arrange la sortie ; le modele du chat n'est pas le modele fige (Haiku) et son prompt n'est pas fige. Provenance **plus faible** : la verification des citations reste valable (citation dans le texte source = preuve), mais l'attribution a un seat/prompt/modele precis est declarative. Compatible avec "Python decide" : seul le score vient du code.
- Atténuation (inference) : l'outil de verification ne recoit que des citations + references (ancres de section) et recalcule tout ; il enregistre le hash de la sortie et marque `provenance: "chat-declared"`.

**(d) N'utiliser que l'onglet Code de l'application.**
- Faits : l'onglet Code est Claude Code (meme moteur), charge `.mcp.json`, CLAUDE.md, skills et sous-agents, ecrit les transcripts `.jsonl` lisibles par le code (avec le dossier `<projet>` a determiner, voir 3.3), et reprend les sessions avec `claude --resume`. Interactif seulement (pas de `-p`) ; les lots planifies restent sur le CLI. Provenance : **identique a celle du CLI**, mais les sous-agents du projet dans Desktop et leurs transcripts `subagents/` restent UNVERIFIED (pas d'essai).
- Limite : la vue chat/Cowork ne sert alors pas pour l'etape LLM.

Synthese (inference) : (a) donne la provenance la plus forte et la plus portable ; (d) conserve le dispositif actuel ; (c) est un mode degrade a etiqueter ; (b) est exclu.

---

## Recommandations concretes

1. **Deux declarations, une commande** : `.mcp.json` pour Code/CLI (annexe precedente) et `claude_desktop_config.json` pour le chat ; meme `uv run --frozen --quiet --directory <depot> python -m <module>` ; chemin **absolu** de `uv.exe` et du depot cote Desktop. Test unitaire qui compare les deux blocs.
2. **Ne pas s'appuyer sur le repertoire courant ni le PATH de Desktop** (cwd "indefini", PATH sans profil PowerShell) ; `.python-version` epingle ; stderr/fichier pour tout journal, jamais stdout.
3. **Eviter la collision de nom** : l'onglet Code charge `claude_desktop_config.json` ET `.mcp.json`. Soit ne declarer `vm` que dans `.mcp.json` et utiliser le chat uniquement via un second nom explicite (`vm_chat`), soit verifier par essai laquelle des deux definitions gagne (UNVERIFIED). Ne pas lancer deux definitions du meme serveur sur le meme cache.
4. **Rester en config manuelle** pour l'instant ; evaluer `.mcpb` (type `uv`, `user_config.sensitive` -> Credential Manager) seulement pour la cle API, apres un essai reel de `server.type: "uv"`.
5. **Le serveur renvoie le contenu en texte dans la reponse** (< ~150 000 caracteres, viser < 30 000), jamais "lis ce fichier" : le chat ne lit pas un fichier arbitraire ; `readOnlyHint=True` + `destructiveHint=False` explicites sur chaque outil (annotations non fiables, a ne pas prendre pour une politique).
6. **Etape LLM** : implementer l'option (a) (appel API par le serveur, archive requete/reponse/modele/hash, validation des citations en code) comme chemin commun ; garder les sous-agents Haiku de Claude Code tant qu'ils servent aux lots ; mode (c) seulement comme degrade etiquete `chat-declared` ; exclure le sampling.
7. **Concurrence sur le cache** : ecriture atomique (`os.replace`), journal par processus ou verrou de fichier, relecture tolerante, cles de cache par contenu ; documenter dans REGISTER qu'un processus par client coexiste.
8. **Avant de s'y fier, tester a la main** (cout nul) : (i) config Desktop + journaux dans `%APPDATA%\Claude\logs` et `%LOCALAPPDATA%\Claude\logs` ; (ii) onglet Code : chargement de `.claude/agents` du projet, emplacement du transcript et de `subagents/` (le dossier `<projet>` est un hachage sous Windows : mettre a jour toute detection) ; (iii) upload d'un zip de skill dans le chat ; consigner les resultats dans l'annexe.
