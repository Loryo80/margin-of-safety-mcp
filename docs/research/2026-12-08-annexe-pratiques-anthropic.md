# Annexe : pratiques Anthropic (skills, sous-agents, hooks, MCP, sorties structurees, contexte, evals)

Date : 2026-12-08. Complete et corrige `docs/research/2026-12-08-systemes-agentiques.md` (nomme "ER" ci-dessous) pour la spec `docs/superpowers/specs/2026-12-08-buffett-dossier-design.md` (nommee "spec").
Sources primaires uniquement. Les pages de docs sont "vivantes" et sans date affichee : la date de consultation (2026-12-08) fait foi. Les billets ont une date de publication fixe. UNVERIFIED = non confirme dans une page primaire lue pendant cette session.
Limite : les pages hooks, sub-agents, mcp, tools-reference font 110k a 300k caracteres ; seules certaines tranches ont ete lues (indique quand c'est le cas).

Pour chaque theme : A = deja couvert correctement, B = faux ou perime, C = manque.

---

## 1. Skills

Sources : https://code.claude.com/docs/en/skills (consulte 2026-12-08, tranche 0-112k lue) ; https://platform.claude.com/docs/en/agents-and-tools/agent-skills/best-practices (2026-12-08) ; https://www.anthropic.com/engineering/equipping-agents-for-the-real-world-with-agent-skills (publie 2025-10-16, mention du 2025-12-18 sur le standard ouvert).

A. Deja correct dans ER : 3 niveaux de divulgation (metadonnees, corps, fichiers lies ; scripts executes sans etre lus), corps < 500 lignes, references a un seul niveau, description a la 3e personne "quoi + quand", gerondif, boucles validateur -> corriger, plan -> valider -> executer, tester avec Haiku/Sonnet/Opus, au moins 3 evaluations, `disable-model-invocation`, `context: fork` + `agent`, nom `Serveur:outil` pour un outil MCP.

B. A corriger ou nuancer :
- ER 1.4 : "pas d'outil d'eval integre pour les skills dans ce doc". Exact pour la page platform (qui dit encore "no built-in way to run these evaluations"), mais perime : Claude Code a `claude plugin eval` (v2.1.269+) et le plugin `skill-creator` (voir section 7).
- `allowed-tools` n'est PAS une restriction : ce sont des outils pre-approuves (sans invite) tant que le skill est actif ; en conversation principale le droit s'efface apres le tour qui l'a invoque ; les outils non listes suivent les permissions normales. Pour retirer des outils : `disallowed-tools`. Ignore pour les skills venant de serveurs MCP et si `allowManagedPermissionRulesOnly` est actif. Ne pas s'en servir comme garde-fou (code.claude.com/docs/en/skills).
- Limite de description : 1 024 car. cote API/platform ; cote Claude Code `description` + `when_to_use` sont tronques ensemble a 1 536 car. (reglable `skillListingMaxDescChars`). Le budget total du listing = 1 % de la fenetre de contexte (`skillListingBudgetFraction`) ; au-dela, les descriptions des skills les moins utilises sont retirees. `skillOverrides` permet `"name-only"` ou `"off"`.
- Champs de frontmatter actuels (Claude Code), tous optionnels sauf `description` recommande : `name`, `description`, `when_to_use`, `argument-hint`, `arguments`, `disable-model-invocation`, `user-invocable`, `allowed-tools`, `disallowed-tools`, `model`, `effort`, `context`, `agent`, `background`, `hooks`, `paths`, `shell` (`bash` ou `powershell`), `metadata`, `license`, `compatibility`. Les champs inconnus sont ignores sans erreur ; hors Claude Code (claude.ai, API) un champ non autorise = erreur a l'upload.

C. Manque dans ER :
- Cycle de vie : une fois invoque, le contenu reste en contexte et n'est pas relu ; apres auto-compaction, seuls les 5 000 premiers tokens de chaque skill invoque sont rattaches (budget commun 25 000). Mettre les regles critiques en tete du SKILL.md. Les regles qui doivent TOUJOURS tenir doivent etre des hooks, pas du texte de skill (doc "Claude stops following a skill").
- Mode `claude -p` : les skills se chargent ; invocation explicite par un prompt commencant par `/nom-du-skill` ; un seul skill est charge si on empile `/a /b` ; skills venant de serveurs MCP non pris en charge en `-p` ; un skill `context: fork` attend son resultat en `-p`. En `--bare`, Claude ne recoit PAS la liste des skills (donc pas de declenchement automatique) : passer par `/nom` explicite.
- Windows : chemins en `/` dans le skill ; `shell: powershell` pour les injections `` !`cmd` `` ; `${CLAUDE_SKILL_DIR}` utilisable dans les regles Bash de `allowed-tools`.
- Outils de verification : `claude plugin validate .claude/skills` detecte un frontmatter illisible (v2.1.233+) ; un YAML invalide charge le corps avec des metadonnees vides (le skill reste appelable par `/nom` mais ne se declenche plus) ; `/skill-doctor` et `/doctor` mesurent le cout du listing.
- Deux tests distincts a faire : (1) le skill se declenche-t-il sur les bons prompts, (2) la sortie est-elle correcte quand il se declenche ; baseline avec et sans skill en sessions neuves (skills doc).
- Securite : un skill de projet avec `allowed-tools` s'applique meme en `-p` dans un dossier non approuve (relire avant usage).

---

## 2. Sous-agents Claude Code

Sources : https://code.claude.com/docs/en/sub-agents (2026-12-08, tranches 0-100k et 100k-114k lues) ; https://code.claude.com/docs/en/headless (2026-12-08) ; https://code.claude.com/docs/en/hooks (2026-12-08, tranches 100k-300k).

A. Deja correct : contexte isole, seul le resume revient, `tools`, `model`, `maxTurns`, `skills` (jusqu'a 32), `mcpServers`, `hooks`, `memory`, profondeur d'imbrication 3 (`CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH`), budget de 15 000 tokens pour les descriptions, ordre de resolution du modele, usage des `*.meta.json` + `.jsonl` de transcripts.

B. A corriger :
- ER 5.1/5.2 sous-entend un lancement "en parallele" libre : par defaut les sous-agents sur mesure lances par Claude depuis la conversation principale demarrent EN ARRIERE-PLAN ; les sous-agents d'arriere-plan ont un jeu d'outils reduit (Read, Grep, Glob, Bash, Edit, Write, WebFetch, WebSearch, MCP restent). Le mode "fork" est actif par defaut depuis v2.1.302 ; tant qu'il est actif, Claude ne peut pas attendre un sous-agent (hors `web-fetch`) en session interactive ; `CLAUDE_CODE_FORK_SUBAGENT=0` permet d'attendre. Comportement exact en `claude -p` : UNVERIFIED (la doc headless dit seulement que le run reste ouvert jusqu'a la fin des sous-agents d'arriere-plan ou 10 min, plafond `CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS`). A tester sur un dossier reel avant le lot 3/5.
- `permissionMode` est ignore pour les sous-agents de plugin.
- Un sous-agent qui n'a que `tools: Read` ne peut pas ecrire, MAIS `tools: Bash` laisse modifier des fichiers : pour un seat Read seul, ne jamais lister Bash, et utiliser `disallowedTools` en plus.

C. Manque :
- Champs de frontmatter actuels : `name` (max 256 car., sans `:`), `description`, `tools`, `disallowedTools`, `model` (`sonnet|opus|haiku|fable|ID|inherit`), `permissionMode` (`default|acceptEdits|auto|dontAsk|bypassPermissions|plan`), `maxTurns`, `skills`, `mcpServers`, `hooks`, `memory` (`user|project|local`), `effort` (`low|medium|high|xhigh|max`), `isolation: worktree`, `background`, `omitClaudeMd`, `autoCompactWindow` (min 100000, v2.1.296+), `color`, `initialPrompt`, `experimental.cacheTtl` (`5m|1h`). Les champs inconnus sont ignores en silence : une faute de frappe n'echoue pas.
- `omitClaudeMd: true` : par defaut un sous-agent recoit les CLAUDE.md (sauf Explore, Plan, web-fetch) et un instantane git status. Pour de nouveaux seats Haiku d'extraction, `omitClaudeMd: true` reduit les tokens et evite d'exposer les regles du labo ; les seats existants sont figes par sha256 (ne pas modifier, UNVERIFIED s'ils le declarent deja).
- Sortie structuree d'un sous-agent : AUCUN parametre de schema JSON pour un sous-agent n'a ete trouve dans les tranches lues (UNVERIFIED qu'il n'existe pas). Le rapport final revient comme texte ; Claude Code l'analyse avant que Claude ne le lise. `--json-schema` (headless) ne s'applique qu'au resultat final de la session principale, champ `structured_output`. Donc le JSON d'un seat Haiku reste du texte a valider par le code (comme aujourd'hui).
- Nouveau (v2.1.271+) : un sous-agent qui dispose de l'outil `SubagentHandback` livre son rapport par cet outil (entree `message`) avant de s'arreter ; `last_assistant_message` ne contient alors que le texte de cloture. Les conditions exactes d'attribution de cet outil sont dans une ligne de tableau non lue : UNVERIFIED. RISQUE pour `vm facts` / `vm evidence` : le parseur de transcripts doit accepter soit le dernier texte assistant, soit le `tool_use` SubagentHandback ; a verifier sur un transcript reel du jour.
- Transcripts : `~/.claude/projects/{project}/{sessionId}/subagents/agent-{agentId}.jsonl` + `agent-{agentId}.meta.json` ; survivent a la compaction ; suppression automatique selon `cleanupPeriodDays` (30 jours par defaut). Archiver (copie + sha256) la sortie verifiee dans `dossiers/<TICKER>/<T>/` au moment du dossier, ne pas compter sur les transcripts plus tard.
- Concurrence : au moins 20 sous-agents en parallele (`CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS`) ; chaque rapport retourne consomme du contexte principal.
- Quand NE PAS en utiliser (doc) : allers-retours frequents, phases partageant beaucoup de contexte, modification rapide et ciblee, latence critique (un sous-agent non-fork repart a zero). Cout : un sous-agent compte dans les memes limites d'usage ; `model: haiku` reduit le cout ; un fork partage le cache de prompt du parent, pas un sous-agent normal (caches separes).
- Flux `stream-json` : les messages de sous-agents portent `parent_tool_use_id` ; `--forward-subagent-text` (ou variable d'environnement) ajoute leur texte, ce qui permet de reconstruire les transcripts sans lire le disque (alternative a la lecture des `.jsonl`, UNVERIFIED sur les versions anterieures a v2.1.265).

---

## 3. Hooks

Sources : https://code.claude.com/docs/en/hooks (2026-12-08, tranches 0-300k) ; headless doc ; sub-agents doc.

A. Deja correct dans ER 6.3 : evenements PreToolUse/PostToolUse/Stop/SubagentStop/SessionStart ; exit 2 = blocage ; `permissionDecision` ; `onFailure: "block"` (v2.1.295+, mcp_tool v2.1.328+) ; matcher MCP `mcp__serveur__.*` ; `if` best-effort ; hooks et `.mcp.json` du projet tournent en `-p` sans invite ; `--bare` les saute.

B. A corriger :
- ER 6.3 / reco 11 : "`onFailure: block` pour fail-closed" ne s'applique PAS a `Stop`, `SubagentStop`, `TaskCompleted`, `TeammateIdle` ni aux hooks asynchrones. Un hook SubagentStop qui plante laisse passer. Le verificateur de sortie d'agent ne peut donc pas etre un hook seul : la verification definitive reste dans le script Python appelant.
- Reco 11 "PreToolUse liste blanche" : une liste blanche se fait mieux par les permissions (`--permission-mode dontAsk` + `--allowedTools` + regles `deny`) que par un hook ; la doc dit que `if` est best-effort et qu'on doit utiliser les permissions pour l'application dure.
- Depuis v2.1.302, `claude -p` demarre en mode Manual si rien ne fixe le mode ; un appel qui demande approbation est refuse. Fixer explicitement `--permission-mode dontAsk` (headless doc).
- `--bare` "deviendra le defaut de `-p` dans une version future" (headless doc) : si le garde-fou est un hook, il cessera de tourner sans avertissement. Verifier `system/init` (hooks charges ?) ou, mieux, ne dependre d'aucun hook pour la correction.

C. Manque :
- Liste actuelle des evenements : Session (`SessionStart`, `SessionEnd`, `Setup`) ; tour (`UserPromptSubmit`, `UserPromptExpansion`, `Stop`, `StopFailure`) ; outils (`PreToolUse`, `PermissionRequest`, `PermissionDenied`, `PostToolUse`, `PostToolUseFailure`, `PostToolBatch`) ; agents (`SubagentStart`, `SubagentStop`, `TaskCreated`, `TaskCompleted`, `TeammateIdle`) ; compaction/modeles (`PreCompact`, `PostCompact`, `PreModelSwitch`, `PostModelSwitch`) ; autres (`Notification`, `MessageDisplay`, `InstructionsLoaded`, `ConfigChange`, `CwdChanged`, `DirectoryAdded`, `FileChanged`, `WorktreeCreate`, `WorktreeRemove`, `Elicitation`, `ElicitationResult`, `PreSkillShellCommand`).
- Types : `command` (forme shell ou exec), `http`, `mcp_tool`, `prompt` (30 s), `agent` (experimental, 60 s). Delais par defaut : 600 s command/http/mcp_tool.
- Entree commune : `session_id`, `transcript_path`, `cwd`, `permission_mode`, `hook_event_name` ; dans un sous-agent, aussi `agent_id` et `agent_type`.
- SubagentStop : entree = `stop_hook_active`, `agent_id`, `agent_type`, `agent_transcript_path`, `last_assistant_message`. Pour empecher l'arret : sortie JSON `{"decision":"block","reason":"..."}` (ou `hookSpecificOutput.additionalContext` avec `hookEventName: "SubagentStop"`) ; le sous-agent recoit le texte. Tester `stop_hook_active` pour ne pas boucler. `continue: false` l'emporte. Cas d'usage retenu : hook SubagentStop qui lance le validateur de schema/citations sur `last_assistant_message` ou `agent_transcript_path` et renvoie la liste d'erreurs une fois (reprend l'idee "UNE revision" de la spec 5.5, mais seulement comme aide ; voir B).
- PreToolUse : sortie `hookSpecificOutput.permissionDecision` (`allow|deny|ask|defer`), `permissionDecisionReason`, `updatedInput` (remplace tout l'objet) ; les champs de haut niveau `decision`/`reason` sont depreces pour PreToolUse ; priorite deny > defer > ask > allow ; exit 2 ne l'emporte pas sur un deny.
- Bloquer l'ecriture hors d'un dossier : matcher `Edit|Write` (noms exacts separes par `|` ; tout autre caractere = regex), filtre `if: "Edit(src/**)"` en syntaxe de regle de permission ; best-effort. Pour nos seats (Read seul) l'ecriture est deja impossible ; le hook ne sert que pour la session principale.
- PostToolUse : `updatedToolOutput` remplace la sortie d'un outil, MCP compris (utile pour caviarder) ; `additionalContext` plafonne a 10 000 car.
- Hooks de sous-agent en frontmatter : executes seulement pendant ce sous-agent ; ceux d'un sous-agent de PROJET exigent d'avoir accepte la boite de confiance du dossier, et une session `-p` ne compte PAS. En automatisation, mettre les hooks dans `.claude/settings.json`, pas dans le frontmatter d'un agent.
- Windows : `shell` par defaut = bash (Git Bash) sinon PowerShell ; definir `CLAUDE_CODE_GIT_BASH_PATH` si Git Bash n'est pas trouve ; forme exec : `command` doit etre un vrai `.exe` (les `.cmd`/`.bat` exigent la forme shell, ou `"command":"node","args":[...]`) ; exemple PowerShell : `powershell.exe -NoProfile -ExecutionPolicy Bypass -File ...` ; SANS Git Bash, pour PreToolUse/PermissionRequest/PreSkillShellCommand tout code de sortie autre que 0 ou 2 compte comme echec meme avec JSON valide ; variables `CLAUDE_PROJECT_DIR`, `CLAUDE_PLUGIN_ROOT` exportees. Pour des scripts Python : `command: "uv"`, `args: ["run","--no-sync","python","chemin.py"]` est plausible (UNVERIFIED, non teste ici).
- SIGTERM sur `claude -p` : code 143 sans resultat, seuls les hooks `SessionEnd` tournent ; utiliser SIGINT.

---

## 4. MCP : conception d'outils

Sources : https://www.anthropic.com/engineering/writing-tools-for-agents (publie 2025-09-11, pas de date de MAJ) ; https://modelcontextprotocol.io/specification/2026-07-28/server/tools (consulte 2026-12-08) ; https://code.claude.com/docs/en/mcp (2026-12-08, tranches 0-100k et 100k-190k) ; headless doc ; https://platform.claude.com/docs/en/agents-and-tools/tool-use/manage-tool-context (2026-12-08).

A. Deja correct dans ER 2 : outils orientes workflow, prefixes de nommage, `response_format` concis/detaille (~1/3 des tokens), noms lisibles plutot qu'UUID, pagination/filtre/troncature, 25 000 tokens par defaut, erreurs actionnables, `isError`, outputSchema/structuredContent + doublon texte, ordre deterministe de `tools/list`, 50 000 car. et `anthropic/maxResultSizeChars` (plafond 500 000), `readOnlyHint`, serveur sans etat et "handles" explicites, config invalide ignoree silencieusement avec code 0.

B. A corriger ou nuancer :
- ER 2.3 / reco 2 : "rester sous ~10 outils : tout charger d'avance est plus rapide que le tool search". Cette phrase vient de la doc Agent SDK ; dans Claude Code le tool search est ACTIF par defaut et differe les definitions MCP. Pour forcer le chargement : `"alwaysLoad": true` dans la config du serveur (tous les types) ou `_meta["anthropic/alwaysLoad"]: true` sur un outil (v2.1.285+) ; `ENABLE_TOOL_SEARCH=auto:N` ou `false` pour regler. Avec `alwaysLoad`, le demarrage attend les outils du serveur (plafond 5 s de connexion).
- Nommage : la spec 2026-07-28 dit SHOULD 1-128 car., [A-Za-z0-9_.-]. Claude Code remplace les autres caracteres par `_` ; un outil de plugin devient `mcp__plugin_<plugin>_<serveur>__<outil>` (le matcher de hook doit utiliser ce nom complet).
- ER sous-estime un piege pour `claude -p` : (1) un appel MCP de longue duree que le "backgrounding automatique" deplace en arriere-plan voit son RESULTAT PERDU en `-p` ; (2) `-p` n'attend pas les taches MCP. Pour `vm_pack` (construction longue) : garder chaque appel court (< quelques dizaines de secondes), ou faire la construction par la CLI Python avant la session (`vm dossier` hors MCP), l'outil MCP ne relisant que le resultat. Seuils exacts du backgrounding automatique : UNVERIFIED (page non lue).
- Timeouts : `timeout` par serveur (ms) prime sur `MCP_TOOL_TIMEOUT` ; inactivite 30 min pour stdio (5 min distant) ; demarrage `MCP_TIMEOUT` 30 s.

C. Manque :
- `structuredContent` cote Claude Code (est-il donne au modele, ou seulement le bloc texte ?) : UNVERIFIED, non trouve dans les tranches lues. Conserver donc le doublon texte JSON (la spec le demande de toute facon : "SHOULD also return the serialized JSON in a TextContent block").
- Spec 2026-07-28 : champ `title`, `icons`, `outputSchema` ET `structuredContent` peuvent etre n'importe quelle valeur JSON (tableau compris) ; schema par defaut JSON Schema 2020-12 ; outil sans parametre : `{"type":"object","additionalProperties":false}` recommande ; `x-mcp-header` ne concerne que Streamable HTTP, ignorable en stdio ; outils "stateful" : renvoyer un handle opaque, decrire sa duree de vie dans la description de l'outil creant l'etat, renvoyer une erreur d'execution claire si le handle a expire. Securite serveur : valider les entrees, limiter le debit, assainir les sorties.
- Pour les SKILLS qui nomment des outils : `Serveur:outil` ; dans les regles de permission/hook : `mcp__vm__vm_pack`.
- `--strict-mcp-config` + `--mcp-config` : ne charge que les serveurs donnes (ecarte `.mcp.json` du projet) ; `mcp_server_errors` de `system/init` liste les entrees ecartees (exit 0 quand meme). Sous `--bare`, seuls les serveurs passes en ligne de commande se connectent.
- Programmatic tool calling, tool search tool et context editing (cote API) : https://platform.claude.com/docs/en/agents-and-tools/tool-use/manage-tool-context ; tool search pertinent a partir de 10 outils ou plus. Pour notre serveur a 6-8 outils : inutile cote API ; cote Claude Code, gerer par `alwaysLoad`.
- "Code execution with MCP" (2025-11-04, deja dans ER 3) : aucun fait nouveau trouve ; ne pas le suivre pour ce projet (spec 5.1 le remplace par "le code est l'outil").

---

## 5. Sorties structurees et citations

Sources : https://platform.claude.com/docs/en/build-with-claude/structured-outputs (2026-12-08, tranche 0-100k de 114k) ; https://platform.claude.com/docs/en/build-with-claude/citations (2026-12-08) ; headless doc.

A. Deja correct dans ER 4.2/4.3 : `output_config.format` json_schema et `strict: true` sur outils ; `additionalProperties: false` ; pas de recursion ; `oneOf` interdit (utiliser `anyOf`) ; min/max non appliques par l'API (helpers SDK) ; changer le format invalide le cache de prompt ; citations + structured outputs = erreur 400 ; `--json-schema` -> `structured_output` ; `format` = annotation ; champ absent si pas de sortie valide ; `cited_text` non compte en tokens de sortie ni en entree au tour suivant.

B. A corriger :
- ER ne dit pas que les structured outputs sont maintenant GA sur plusieurs plateformes (API Claude, Bedrock, Google Cloud, Foundry) et listent les modeles : claude-haiku-5-5 et claude-haiku-4-5-20251001, claude-sonnet-5-5 et claude-sonnet-5, claude-opus-5-5, plus Opus 4.5 a 4.8, Sonnet 4.6, Fable, Mythos. Les deux familles de nos seats (Haiku, Sonnet) sont couvertes.
- ER 4.3 laisse croire que le schema est applicable au sous-agent : NON (voir section 2). Il s'applique (a) a un appel Messages API direct depuis Python, (b) au resultat final d'un `claude -p --json-schema`/Agent SDK `output_format`. Un seat Haiku lance par l'outil Agent n'a pas de contrainte de schema ; la garantie est la validation Pydantic du code.

C. Manque :
- Types de schema supportes : objet, tableau, chaine, entier, nombre, booleen, null ; `enum`/`const` ; `anyOf`/`allOf` (sauf cas listes) ; `$ref`/`$defs` (non recursifs) ; `default` ; `required` ; formats de chaine `date-time`, `time`, `date`, `duration`, `email`, `hostname`, `uri`, `ipv4`, `ipv6`, `uuid` ; `minItems` limite a 0 ou 1. Non supporte : recursion, `oneOf`, `not`, `anyOf` dans le meme objet que `type`/`properties`. Liste complete des interdits : page tronquee, UNVERIFIED.
- Latence/cout : premiere requete d'un nouveau schema = compilation de grammaire (cache 24 h depuis la derniere utilisation, invalide si la structure change) ; un prompt systeme supplementaire decrit le format (tokens d'entree en plus). Comportement sur refus et `max_tokens` : non lu, UNVERIFIED.
- API Citations (stable, tous modeles actifs dont Haiku 5.5/4.5 et Sonnet 5.5) : documents `text` (decoupe en phrases, `char_location` 0-indexe), PDF (phrases, `page_location`, pas de citation d'image), `content` personnalise (blocs fournis tels quels, `content_block_location`) ; la doc affirme que les citations "contiennent des pointeurs valides vers les documents fournis" ; compatible avec prompt caching, comptage de tokens, batch ; legere hausse de tokens d'entree ; incompatible avec `output_config.format`. Pour obtenir une valeur citee par champ : prompter une ligne par champ et parser en code (doc).
- Comparaison avec notre verification maison (spec 5.5) : les Citations garantissent un pointeur valide mais pas la regle du labo (>= 40 car., >= 6 mots, section lock), car la granularite est la phrase ou le bloc fourni ; elles ne remplacent donc pas la verification, elles pourraient la doubler (une citation API valide dont le texte echoue encore a la regle = rejet). Elles imposent un appel Messages API direct (cle API) hors du mecanisme "seat Claude Code Read seul avec sha256", donc un changement d'architecture : a ne pas faire en v1 ; a noter comme option v2.
- Un schema valide ne prouve pas la verite du contenu (deja dans ER 4.3) : confirme par la doc, qui ne promet que la forme.

---

## 6. Ingenierie de contexte

Sources : https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents (publie 2025-09-29) ; https://platform.claude.com/docs/en/build-with-claude/context-windows (2026-12-08) ; https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/claude-prompting-best-practices (2026-12-08) ; https://www.anthropic.com/engineering/harness-design-long-running-apps (publie 2026-03-24) ; https://www.anthropic.com/research/components-of-agent-memory (liste du 2026-11-06 ; contenu connu seulement par extraits de moteur de recherche : UNVERIFIED au detail).

A. Deja correct dans ER 7 : "context rot", plus petit ensemble de tokens a fort signal, just-in-time, compaction (rappel puis precision), notes structurees hors contexte, sous-agents renvoyant 1 000-2 000 tokens, fichiers de handoff, CLAUDE.md court, contexte frais par ticker.

B. A corriger :
- ER 7 dit que le billet n'a rien sur le placement des documents longs : exact pour ce billet, mais la page "prompting best practices" (2026-12-08) dit : placer les donnees longues EN HAUT du prompt, au-dessus de la question/instructions/exemples (gain de performance sur tous les modeles) et demander des CITATIONS d'abord ("ground responses in quotes") pour les taches sur documents longs. A appliquer a nos seats : le fichier lot lu par Read est la donnee ; l'instruction courte vient dans le message de tache.
- ER 7 "auto-compact `auto`" : la fenetre de contexte est 1 M tokens pour Sonnet 5.5, Opus 5.5 et Haiku 5.5 (200k pour les autres, ex. Haiku 4.5) ; sur Haiku 5.5 les prompts > 100 000 tokens coutent plus (page context-windows). Nos lots sont bien en dessous ; ne pas viser la fenetre, viser le signal.

C. Manque :
- Memoire/compaction cote API : compaction serveur (beta, modeles 4.6+) est la strategie principale recommandee pour conversations longues ; `context editing` (effacement de resultats d'outils, de blocs de reflexion) ; outil memoire = fichiers cote client. Aucun n'est utile a des runs courts de dossier ; pas de decision a prendre.
- "Harness design for long-running application development" (2026-03-24) : un evaluateur separe du generateur (les agents surestiment leur propre travail) ; les evaluateurs sont clements par defaut : calibrer avec exemples a score detailles ; fichiers de handoff structures pour reprendre ; ne garder que les composants de harnais encore utiles quand les modeles progressent. Lien avec notre conception : l'interpretant ne doit pas auto-evaluer sa verification (deja le cas : le code verifie) ; si un juge LLM est ajoute plus tard (tonalite), le calibrer.
- Billets 2026 a titre seul (contenu NON lu, UNVERIFIED) : "Designing AI-resistant technical evaluations" (2026-01-21), "Quantifying infrastructure noise in agentic coding evals" (2026-02-05), "Eval awareness in Claude Opus 4.6's BrowseComp performance" (2026-03-06), "The components of agent memory" (2026-11-06), "Scaling Managed Agents" (2026-04-08), "How we contain Claude across products" (2026-05-25). Le titre sur le bruit d'infrastructure suggere de fixer l'environnement d'eval ; a lire avant l'eval du lot 2 (section 5.9 de la spec).
- Pas de nouvelle preuve sur une "taille de contexte utile" chiffree : la doc dit seulement que plus de contexte n'est pas automatiquement mieux (context rot). Un seuil en tokens serait UNVERIFIED.

---

## 7. Evals d'agents, skills et sous-agents

Sources : https://www.anthropic.com/engineering/demystifying-evals-for-ai-agents (publie 2026-01-09) ; https://code.claude.com/docs/en/plugin-evals (2026-12-08, tranche lue ~40k de 65k) ; https://code.claude.com/docs/en/skills (section "Run evals with skill-creator", 2026-12-08) ; https://platform.claude.com/docs/en/agents-and-tools/agent-skills/best-practices (2026-12-08).

A. Deja correct dans ER 6.5 : graders code/modele/humain, pass@k vs pass^k (75 % -> ~42 % pour 3 essais), 20-50 taches issues d'echecs reels, cas positifs ET negatifs, capacite vs regression (graduation), noter le resultat plutot que le chemin, credit partiel, lire les transcripts, `claude plugin eval` existe avec baseline et seuil CI.

B. A corriger / preciser (ER disait "lu partiellement") :
- `claude plugin eval` exige Claude Code v2.1.269+ ET un dossier de PLUGIN (`plugin.json`/`.claude-plugin/plugin.json`, ou "skills-directory plugin") ; il ne teste pas un `.claude/skills` nu de projet tel quel. Pour l'utiliser, empaqueter skills et agents du depot en plugin local (ER reco 15 disait "empaqueter seulement pour distribuer" : l'eval est une raison supplementaire).
- Structure : `evals/<cas>/prompt.md` (frontmatter : limites de tours/temps, outils) + `graders/*.md` (frontmatter `type`, `weight`, `arm`). SIX types de graders seulement : `regex`, `tool_used`, `tool_order`, `file_exists` (gratuits, calcules sur transcript/fichiers) ; `llm` et `baseline` (juge modele, `--judge-model`). Il N'Y A PAS de grader en code personnalise : notre verificateur Python ne peut pas etre un grader ; contournement documente : demander dans le prompt d'executer la verification et d'ecrire le resultat dans un fichier, noter ce fichier par `regex`, et prouver l'execution par `tool_used` avec `input_match`.
- 3 runs par cas par defaut (`--runs`), score d'un run = fraction de graders reussis, cas reussi si score moyen >= `--threshold` (1.0 par defaut) ; sortie `--json` versionnee (`schemaVersion: 1`) ; code de sortie 0 = suite reussie, 1 = cas sous le seuil ou erreur ; deux bras avec/sans plugin (`WITH`, `W/OUT`, delta) ; `--ablation none` pour un seul bras ; mocks MCP par fichiers `evals/mocks/<serveur>/<outil>.md` ; `context.history_file`, `context.scaffold_script` (avec `--scaffold`, script lance hors bac a sable). Chaque run et chaque juge = vrais appels payants.
- Un grader `tool_used: Skill` mesure le declenchement du skill ; il est exclu du score en mode deux bras (indicateur seulement). Conseil de la doc : pour une sortie longue, grader par `regex` sur le contenu du fichier ; reserver `llm` aux sorties courtes avec rubrique PASS/FAIL concrete ; un petit juge peut marquer faux une reponse correcte mal formatee.
- `skill-creator` (plugin du marketplace officiel) : `evals/evals.json` propre a lui (format NON interchangeable avec `plugin eval`), un sous-agent par cas, `grading.json`, `benchmark.json` (avec/sans skill), A/B aveugle entre deux versions, reglage de description par prompts "doit/ne doit pas declencher". Format et flux : agentskills.io (hors liste de sources primaires, non lu).

C. Manque :
- Evaluer un SEAT/sous-agent : aucun outil dedie trouve (UNVERIFIED). Methode du depot : harnais Python qui execute le seat sur des fichiers lots figes et passe la sortie au verificateur ; `plugin eval` peut en revanche tester un skill qui le lance (graders `tool_used` sur l'outil Agent + `file_exists`).
- Non-determinisme : plusieurs essais obligatoires (3 par defaut dans `plugin eval`) ; choisir pass^k (tous les essais) pour un outil de decision ; la spec D5 ("meme classement sur au moins 2 lancements sur 3") est un pass@2-sur-3 de stabilite, pas un pass^3 : decision a assumer explicitement.
- Eval de skill vs regression : figer des cas de regression ~100 % (pieges de la spec 5.9) ; cas de capacite = jugement great/good/gruesome.
- La page best-practices recommande 3 evaluations minimum et un test par modele ; `demystifying-evals` recommande 20-50 taches : la spec (20-30) est coherente.
- Taille de jeu pour mesurer une stabilite de 2/3 : trop petit pour une inference statistique (inference, non sourcee) ; le presenter comme garde-fou, pas comme preuve.

---

## Recommandations concretes pour ce projet

1. Spec 5.1 / 5.5 : ne pas faire reposer la verification sur un hook. `onFailure: block` n'agit pas sur Stop/SubagentStop et `--bare` (futur defaut de `-p`) saute les hooks. Garder `vm_verify` / `vm dossier --transcripts` comme verite ; un hook SubagentStop n'est qu'une aide qui renvoie les erreurs une fois (avec test de `stop_hook_active`).
2. Spec 5.1 : au lieu de deviner le dossier de transcripts, journaliser `agent_transcript_path` et `agent_id` depuis un hook `SubagentStop` de `.claude/settings.json` (pas en frontmatter d'agent : `-p` n'accepte pas la confiance) vers `dossiers/<TICKER>/<T>/run_log.jsonl`, puis copier le transcript verifie dans le dossier (suppression a 30 jours par defaut).
3. Spec 5.1 / lot 2 : ajouter au parseur de transcripts le cas `SubagentHandback` (rapport = `tool_input.message`, v2.1.271+) en plus du dernier message texte ; tester sur un transcript reel de la version installee avant de figer le contrat du seat.
4. Spec 5.4 : nouveaux seats (`vm-buffett-interpreter`, `vm-circle-triage`) avec `tools: Read`, `disallowedTools: Bash, Write, Edit`, `omitClaudeMd: true`, `maxTurns` borne, `model` explicite ; ne jamais lister Bash (il permet d'ecrire). Les champs inconnus etant ignores en silence, ajouter un test qui relit le frontmatter et compare aux champs attendus.
5. Spec 5.4 : le JSON des seats reste du texte valide par Pydantic cote code (aucun schema pour sous-agent trouve) ; pas de `--json-schema` pour eux. Ne pas compter sur la grammaire contrainte ; prevoir le cas "texte autour du JSON" et l'echec comme `UNVERIFIED`.
6. Spec 5.4 / 5.8 : avant le lot 3, mesurer sur un `claude -p` reel si les sous-agents Haiku tournent en arriere-plan, si le run attend leurs rapports, et fixer `CLAUDE_CODE_FORK_SUBAGENT` en consequence ; le plafond 10 min de la spec D5 recoupe `CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS`.
7. Spec 5.6 : `vm_pack` ne doit pas etre un appel long (resultat perdu si le backgrounding automatique le deplace en `-p`). Construire le paquet par la CLI Python (`vm dossier`) avant ou hors session, l'outil MCP ne relit/valide que des fichiers ; sinon garder chaque appel court et mesurer.
8. Spec 5.6 : garder le doublon texte JSON a cote de `structuredContent` (le traitement de `structuredContent` par Claude Code est UNVERIFIED) ; renvoyer des erreurs `isError` actionnables ; `alwaysLoad: true` pour le serveur `vm` (6-8 outils) afin de ne pas dependre du tool search en automatisation ; noms d'outils en `[a-z0-9_]` (pas de point).
9. Spec 5.7 : SKILL.md court avec les regles non negociables EN TETE (seuls les 5 000 premiers tokens survivent a la compaction), `description` + `when_to_use` sous 1 536 car. avec le cas d'usage d'abord, et les regles "toujours" (jamais d'avis d'achat, verification obligatoire) repetees dans le code, pas seulement dans le texte. `disable-model-invocation: true` pour le skill automatise ; invocation `/buffett-dossier TICKER` dans `claude -p`.
10. Spec 5.8 : `claude -p` avec `--permission-mode dontAsk`, `--allowedTools` en liste blanche (`mcp__vm__*`, `Read`, `Agent`), `--strict-mcp-config --mcp-config`, `--output-format json` (ou `stream-json` + `--forward-subagent-text` pour reconstruire les rapports), `--max-budget-usd`. Ne pas utiliser `--bare` tant que les hooks de journalisation servent ; si `--bare` devient le defaut, passer explicitement le comportement voulu. Controler `mcp_servers`/`mcp_server_errors` dans `system/init` et traiter un serveur absent comme code 2. Sans `--bare` l'authentification par abonnement reste possible ; avec `--bare` il faut `ANTHROPIC_API_KEY`.
11. Spec 3 / 5.8 (Windows) : hooks en `shell: powershell` ou `powershell.exe -NoProfile -File` si Git Bash est absent ; definir `CLAUDE_CODE_GIT_BASH_PATH` sinon ; exit codes 0 ou 2 seulement ; chemins `/` dans les skills ; tester que le hook se declenche (log) au premier lancement planifie.
12. Spec 5.5 : conserver la verification maison (>= 40 car., >= 6 mots, section lock) ; l'API Citations est incompatible avec le JSON schema contraint et suppose un appel API direct hors seats : option v2 pour doubler la verification, pas v1. Enregistrer la raison dans le REGISTER.
13. Spec 5.9 / D5 : emballer skills + agents en plugin local pour pouvoir lancer `claude plugin eval` (v2.1.269+) : cas de declenchement (`tool_used: Skill`), cas pieges (`regex`/`file_exists` sur les fichiers ecrits, `tool_used` pour prouver que le verificateur a tourne), `--runs 3`, `--threshold 1.0`, `--judge-model` fige. Les graders ne pouvant pas executer du Python, le verificateur reste le juge principal via un fichier de sortie.
14. Spec D5 : preciser pass^3 (3 sur 3) pour les gardes de securite (0 nombre hors paquet, 100 % des citations) et accepter "2 sur 3" seulement pour le classement great/good/gruesome ; consigner le choix dans le REGISTER avant la mesure. Lire (non fait ici) "Designing AI-resistant technical evaluations" et "Quantifying infrastructure noise" avant de figer l'environnement d'eval.
15. Spec 5.1 / 5.3 : dans les fichiers lots, mettre la donnee longue en tete et la consigne courte apres, et demander d'abord des citations (conforme a la page "prompting best practices") ; si un juge LLM est ajoute plus tard (tonalite), le calibrer avec exemples a score detailles (billet 2026-03-24), jamais pour verifier un nombre.

## Ecarts avec la recherche existante

Corrections de faits (ER) :
1. ER 1.4 : "pas d'outil d'eval pour les skills" -> `claude plugin eval` et `skill-creator` existent (la page best-practices de platform est en retard).
2. ER 6.3 / reco 11 : `onFailure: "block"` ne vaut pas pour Stop/SubagentStop ; PreToolUse en liste blanche vaut moins que les permissions (`dontAsk` + `allowedTools`).
3. ER 2.3 / reco 2 : la regle "moins de 10 outils : tout charger d'avance" est celle de l'Agent SDK ; dans Claude Code le tool search est par defaut, `alwaysLoad` force le chargement.
4. ER 4.3 : le schema JSON ne se branche pas sur un sous-agent ; `--json-schema` ne concerne que la session principale.
5. ER 7 : il existe une consigne officielle de placement des documents longs (en haut, citations d'abord), dans la page prompting best practices.
6. ER 1.3 / frontmatter : `allowed-tools` est une pre-approbation, pas une restriction ; liste complete des champs de skill et de sous-agent ci-dessus (dont `omitClaudeMd`, `autoCompactWindow`, `effort`, `disallowedTools`).
7. ER 6.1 : en plus de `--bare`, depuis v2.1.302 `claude -p` demarre en mode Manual sans mode explicite ; `--bare` ne donne pas la liste des skills ; `--bare` deviendra le defaut (risque pour les hooks).

Manques (non couverts dans ER) :
- SubagentHandback (v2.1.271+), `agent_transcript_path`, `last_assistant_message`, `stop_hook_active`, blocage de SubagentStop.
- Sous-agents en arriere-plan par defaut, fork par defaut (v2.1.302), jeu d'outils reduit en arriere-plan, transcripts supprimes a 30 jours.
- Perte du resultat des appels MCP deplaces en arriere-plan en `-p` ; `-p` n'attend pas les taches MCP.
- Hooks de frontmatter de sous-agent de projet : confiance non accordee en `-p`.
- Pieges Windows des hooks (Git Bash, forme exec, `.exe`, codes de sortie hors 0/2).
- Details de `claude plugin eval` : plugin obligatoire, six graders, aucun grader code, 3 runs, seuil, JSON versionne, mocks MCP.
- Billets 2026 recents : harness design (2026-03-24), memoire (2026-11-06, extraits seulement), infrastructure noise, AI-resistant evals (titres seuls).

Points restes UNVERIFIED : traitement de `structuredContent` par Claude Code ; comportement exact des sous-agents d'arriere-plan sous `claude -p` ; conditions d'attribution de SubagentHandback ; seuils du backgrounding automatique MCP ; liste complete des interdits des structured outputs et comportement au refus/max_tokens ; existence d'un schema de sortie pour sous-agent ; contenu des billets 2026 cites par titre seulement ; format agentskills.io.
