# Recherche : systeme agentique Claude Code / Agent SDK pour dossiers d'investissement (methode Buffett)

Date de la recherche : 2026-12-08. Sources primaires consultees le jour meme (docs "vivantes" : la date de consultation fait foi ; les billets d'ingenierie ont une date de publication fixe).
Convention : **UNVERIFIED** = non confirme dans une source primaire lue pendant cette session.

Contexte observe dans les docs (utile pour dater) : spec MCP la plus recente = **2026-07-28** ; modeles cites dans les docs API = famille Claude 5.x (claude-opus-5-5, claude-sonnet-5-5, claude-haiku-5-5, plus claude-haiku-4-5-20251001, claude-opus-4-8, etc.) ; SDK Python MCP : doc v2 "stable release line" mais la doc v1 dit de pinner `mcp>=1.28,<2`.

---

## 1. Skill vs subagent vs serveur MCP vs script CLI vs plugin

### 1.1 Qui fait quoi (synthese sourcee)

| Brique | Role | Quand l'utiliser | Cout contexte |
|---|---|---|---|
| Script CLI Python (appele via Bash) | Calcul/collecte deterministe | Prototype, pipeline planifie, usage humain aussi. "Prefer CLI tools when available : plus efficaces en contexte que les serveurs MCP car pas de listing par outil" (code.claude.com/docs/en/costs, consulte 2026-12-08) | Quasi nul (seule la sortie compte) |
| Serveur MCP (stdio local) | Interface typee/outillee vers le code deterministe | Quand plusieurs agents/clients doivent appeler les memes fonctions avec schema, annotations (readOnly), sortie structuree, controle par hooks (`mcp__server__tool`) | Definitions differees par defaut (tool search) : seuls noms + instructions en contexte (costs, mcp) |
| Skill (SKILL.md) | Procedure / savoir-faire charge a la demande | Workflow reproductible ("methode Buffett en 6 etapes"), gabarits de sortie, regles de verification ; peut embarquer des scripts executes sans etre lus | Metadonnees seules au demarrage ; corps charge si pertinent ; fichiers lies a la demande |
| Subagent | Contexte isole + outils limites + modele choisi | Tache volumineuse dont seul le resume compte ; extraction sur un document ; moindre privilege (`tools:`), `model: haiku`, `maxTurns` | Contexte propre ; seul le resume revient (sub-agents docs) |
| Plugin | Paquet distribuable (skills + agents + hooks + MCP) | Packager et versionner l'ensemble, installer sur plusieurs projets/machines | Les descriptions de tout ce qui est invocable sont dans le contexte a chaque tour (plugins overview) |

Sources : https://code.claude.com/docs/en/sub-agents (living doc, consulte 2026-12-08) : "Subagent : quand une tache annexe remplirait le contexte principal ; Skill : prompt/workflow reutilisable qui s'execute dans le contexte principal ; conversation principale : va-et-vient frequent". https://code.claude.com/docs/en/plugins (consulte 2026-12-08) : "Skills, subagents, hooks, MCP fonctionnent seuls sans plugin ; plugin quand on veut les empaqueter comme une unite".

### 1.2 Composition

- Un subagent peut **precharger des skills** (`skills:` jusqu'a 32, contenu complet injecte au demarrage) et recevoir des serveurs MCP (`mcpServers`), des hooks scopes (`hooks`), une memoire persistante (`memory: project`) (sub-agents doc).
- Un skill peut s'executer **dans un subagent** (`context: fork` + `agent: <type>`), le corps du SKILL.md devient le prompt ; le subagent ne voit pas l'historique, donc le skill doit etre autonome (skills doc, https://code.claude.com/docs/en/skills).
- Skill avec `disable-model-invocation: true` = declenchement manuel uniquement ; bloque aussi le prechargement dans un subagent (skills doc).
- Un skill peut piloter des outils MCP en les nommant `Serveur:outil` (nom pleinement qualifie, sinon "tool not found") (https://platform.claude.com/docs/en/agents-and-tools/agent-skills/best-practices).
- Les sous-agents peuvent en lancer d'autres jusqu'a 3 niveaux (`CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH`) ; retirer `Agent` de `tools` pour l'interdire (sub-agents doc).
- Billet Anthropic "Equipping agents for the real world with Agent Skills" (2025-10-16, MAJ 2025-12-18 : Agent Skills publie comme standard ouvert) : https://www.anthropic.com/engineering/equipping-agents-for-the-real-world-with-agent-skills ; "le code convient mieux aux taches deterministes que des tokens generes" ; le script de formulaire PDF s'execute sans charger script ni PDF en contexte.

### 1.3 Progressive disclosure dans les Skills

Trois niveaux : (1) `name` + `description` pre-charges dans le prompt systeme ; (2) corps de SKILL.md lu si pertinent ; (3) fichiers lies (reference.md, scripts/) lus/executes a la demande (billet 2025-10-16 + best practices).

Frontmatter (Claude Code) : tous champs optionnels sauf recommandation `description` ; `name`, `description`, `when_to_use`, `allowed-tools`, `disallowed-tools`, `model`, `effort`, `context: fork`, `agent`, `hooks`, `paths`, `disable-model-invocation`, `user-invocable`, `shell`... Hors Claude Code (API, claude.ai) seuls `name, description, license, compatibility, metadata, allowed-tools` sont acceptes (https://code.claude.com/docs/en/skills, 2026-12-08). `description` + `when_to_use` tronques a **1 536 caracteres** dans le listing.

### 1.4 Bonnes pratiques d'ecriture de Skills (best practices officielles)

Source : https://platform.claude.com/docs/en/agents-and-tools/agent-skills/best-practices (consulte 2026-12-08)
- `name` : <= 64 car., minuscules/chiffres/tirets, pas de mots reserves `anthropic`/`claude` ; `description` <= 1 024 car. (API), a la troisieme personne, "ce que ca fait + quand l'utiliser" ; privilegier la forme gerondif (`analyzing-10k-filings`).
- Corps de SKILL.md < **500 lignes** ; references a **un seul niveau** de profondeur depuis SKILL.md ; table des matieres pour fichiers > 100 lignes.
- "Concis" : ne pas expliquer ce que Claude sait deja ; degres de liberte : faible liberte (script exact) pour operations fragiles, haute liberte pour jugement.
- Scripts utilitaires > code genere : plus fiables, economisent des tokens ; preciser "executer" vs "lire comme reference" ; gerer les erreurs dans le script, pas "laisser Claude se debrouiller" ; pas de constantes magiques.
- Pattern **plan -> valider -> executer** et boucles de retour (validateur -> corriger -> relancer) ; messages d'erreur de validation verbeux et specifiques (ex. liste des champs disponibles).
- Evaluations d'abord : au moins 3 scenarios, baseline sans skill, tester avec Haiku/Sonnet/Opus ; iterer avec "Claude A" (auteur) / "Claude B" (utilisateur). Pas d'outil d'eval integre pour les skills dans ce doc (mais voir `claude plugin eval`, section 6).
- Eviter : chemins Windows (`\`), trop d'options, informations datees, terminologie incoherente.
- Securite : n'installer que des skills de confiance ; auditer scripts/dependances (billet 2025-10-16).

---

## 2. Conception d'outils MCP pour agents

### 2.1 Principes Anthropic ("Writing effective tools for agents", 2025-09-11)
https://www.anthropic.com/engineering/writing-tools-for-agents
- Peu d'outils bien choisis, orientes workflow (consolider les appels multi-etapes), pas un outil par endpoint API. Objectif distinct par outil ; "si un humain ne sait pas quel outil choisir, l'agent non plus" (aussi dans "Effective context engineering", 2025-09-29).
- Nommage : prefixes par service/ressource (`asana_search`) ; tester prefixe vs suffixe ; parametres non ambigus (`user_id` pas `user`).
- Reponses : parametre `response_format` enum `CONCISE`/`DETAILED` (exemple Slack : concis ~1/3 des tokens) ; noms lisibles plutot qu'ID opaques, IDs en mode detaille quand utiles a l'appel suivant ; tester JSON/XML/Markdown.
- Pagination, filtrage, troncature avec valeurs par defaut raisonnables ; Claude Code plafonne les reponses a 25 000 tokens par defaut ; en cas de troncature, dire a l'agent comment affiner.
- Erreurs : specifiques et actionnables, pas de traceback brut.
- Descriptions : ecrites comme pour un nouveau collegue ; schemas stricts ; annotations MCP (open-world, destructive).
- Methode : prototype local, eval sur taches realistes multi-etapes avec resultat verifiable, held-out set, suivre precision/temps/nb d'appels/tokens/erreurs, analyser les transcripts avec Claude.
- "Building effective agents" (2024-12-19) : https://www.anthropic.com/engineering/building-effective-agents - ACI : "poka-yoke" (rendre les erreurs difficiles, ex. chemins absolus obligatoires), exemples d'usage, limites claires entre outils proches.
- "Advanced tool use" (2025-11-24) : https://www.anthropic.com/engineering/advanced-tool-use - exemples d'appels dans les definitions : precision sur parametres complexes 72% -> 90% (chiffres Anthropic, interne).

### 2.2 Spec MCP (version 2026-07-28) - points utiles
https://modelcontextprotocol.io/specification/2026-07-28/server/tools et .../changelog (consultes 2026-12-08)
- `outputSchema` + `structuredContent` : si outputSchema fourni, le serveur DOIT renvoyer un resultat conforme ; le client DEVRAIT valider ; pour compatibilite un outil renvoyant du structure DEVRAIT aussi serialiser le JSON dans un bloc texte. 2026-07-28 : schemas JSON Schema 2020-12 complets, `structuredContent` peut etre n'importe quelle valeur JSON.
- Deux types d'erreurs : protocole (JSON-RPC) vs **erreurs d'execution d'outil** (`isError: true` + texte actionnable) ; les clients DEVRAIENT donner ces dernieres au LLM pour auto-correction.
- Securite serveur : MUST valider les entrees, controler les acces, limiter le debit, **assainir les sorties** ; clients : confirmer les operations sensibles, valider les resultats, journaliser. Annotations d'outils = non fiables sauf serveur de confiance.
- Noms : 1-128 car., [A-Za-z0-9_.-], uniques par serveur ; ordre de `tools/list` SHOULD etre deterministe (cache client + cache de prompt LLM).
- 2026-07-28 : protocole sans etat (suppression handshake `initialize` et sessions ; etat via "handles" explicites passes en arguments), `server/discover`, `ttlMs`/`cacheScope` sur listes et `resources/read`, **Roots/Sampling/Logging deprecies** (journaliser sur stderr en stdio ou OpenTelemetry), elicitation remplacee par le motif MRTR (`input_required`). Impact pour nous : serveur stdio local en lecture seule, sans besoin d'elicitation ni de sampling ; rien a coder de ces nouveautes.
- Ressources vs outils : ressources = donnees adressables par URI (lecture), outils = actions/requetes parametrees ; un outil peut renvoyer un `resource_link` (pointeur) au lieu de gros contenus (spec tools). Recommendation de conception "resources pour gros artefacts, outil pour resume + lien" = inference, **UNVERIFIED** comme guideline officielle ; le mecanisme `resource_link` est, lui, dans la spec.

### 2.3 Limites de sortie cote Claude Code
https://code.claude.com/docs/en/mcp (consulte 2026-12-08)
- Avertissement a 10 000 tokens ; defaut max 25 000 tokens (`MAX_MCP_OUTPUT_TOKENS`) ; au-dela le resultat est ecrit dans un fichier et remplace par un chemin ; seuil de 50 000 caracteres de texte ; `_meta["anthropic/maxResultSizeChars"]` (plafond dur 500 000) pour un outil precis.
- Erreurs `isError` : texte > ~11 000 car. tronque (5 000 premiers + 5 000 derniers).
- Tool search active par defaut : definitions MCP differees ; billet "Advanced tool use" : ~77K -> ~8,7K tokens de definitions (-85%) (Anthropic, interne). Agent SDK doc : 50 outils = 10-20K tokens ; precision de selection se degrade au-dela de 30-50 outils ; pour < ~10 outils, tout charger d'avance est typiquement plus rapide (https://code.claude.com/docs/en/agent-sdk/tool-search).
- `claude -p` et Agent SDK : les serveurs `.mcp.json` du projet se chargent **sans demande d'approbation** (mcp doc) ; utiliser `disabledMcpjsonServers` / `--bare` + `--mcp-config` explicite pour une execution maitrisee.

### 2.4 Serveur stdio Python
- Package officiel `mcp` (https://github.com/modelcontextprotocol/python-sdk) : `uv add "mcp[cli]"`, Python >= 3.11, stdio/Streamable HTTP. Le README actuel montre `MCPServer` (v2) ; la doc v1 (https://py.sdk.modelcontextprotocol.io/v1/) montre `from mcp.server.fastmcp import FastMCP` et conseille de pinner `mcp>=1.28,<2`. **Decision a prendre** : pinner v1 (FastMCP) ou migrer v2 - API v2 detail non lu (UNVERIFIED).
- Annotations de type -> schema d'entree ("`a: int, b: int` is the schema") confirme. Generation automatique d'outputSchema depuis annotations de retour (Pydantic/TypedDict) : **UNVERIFIED** dans les pages lues (non couvert par les pages d'accueil).
- Ne jamais ecrire sur stdout dans un serveur stdio (corrompt le flux JSON-RPC) : pratique connue, non confirmee dans les pages lues -> **UNVERIFIED** ; la spec 2026-07-28 dit de journaliser sur stderr.
- Agent SDK "outils maison" in-process (`@tool`, `create_sdk_mcp_server`) : en Python le decorateur ne transmet que `content` et `is_error` ; **`structuredContent` n'est pas renvoye** -> "pour renvoyer structuredContent depuis Python, utiliser un serveur MCP autonome" (https://code.claude.com/docs/en/agent-sdk/custom-tools, 2026-12-08). Argument pour un vrai serveur stdio plutot que in-process si on veut outputSchema.
- `readOnlyHint: true` permet l'appel en parallele avec d'autres outils lecture seule ; annotations = metadonnees, pas une application de politique (agent-sdk custom-tools).
- Securite : lecture seule (pas d'ecriture hors dossier de sortie dedie), aucune cle dans les sorties/erreurs, cles lues via variables d'environnement du processus serveur (`claude mcp add --env`), validation stricte des tickers/periodes en entree, limites de debit et cache disque cote serveur.

---

## 3. "Code execution with MCP" / outils-comme-code

Source : https://www.anthropic.com/engineering/code-execution-with-mcp (2025-11-04)
- Charger tous les outils d'avance + faire transiter les resultats intermediaires par le modele coute cher. Alternative : presenter les serveurs MCP comme API de code ; l'agent ecrit du code qui filtre/agrege avant de renvoyer au modele. Exemple : 150 000 -> ~2 000 tokens (-98,7%) (chiffre Anthropic, cas Drive->Salesforce).
- Motifs : divulgation progressive (arbre de fichiers/`search_tools`), filtrage dans le code (10 000 lignes -> quelques lignes), flux de controle dans le code, protection des donnees (tokenisation PII), persistance d'etat dans des fichiers, **sauvegarde de code reutilisable en skills**.
- Mises en garde : bac a sable, limites de ressources, supervision = surcout operationnel.
- "Advanced tool use" (2025-11-24) : Programmatic Tool Calling : -37% de tokens (43 588 -> 27 297 en moyenne, taches de recherche complexes) (Anthropic, interne).

**Application a notre cas** : on n'a pas besoin du "code execution" cote agent. Notre variante, plus sure : **le code deterministe EST l'outil** ; un script/outil "dossier" fait toute la collecte + calcul + extraction de passages en code, ecrit un fichier JSON compact, et l'LLM ne lit qu'un "evidence pack" borne. Cela reprend le principe (filtrer/agreger hors contexte) sans laisser l'LLM generer du code arbitraire (pas de shell pour les agents, regle projet 2).

---

## 4. Anti-hallucination pour l'interpretation de chiffres

### 4.1 Guidance officielle
https://platform.claude.com/docs/en/test-and-evaluate/strengthen-guardrails/reduce-hallucinations (URL via recherche ; la page a ete resumee par la recherche, non lue en entier) : autoriser "je ne sais pas" ; extraire d'abord des citations mot a mot pour documents longs (> ~20k tokens) ; exiger une citation par affirmation et retirer les affirmations sans support ; best-of-N ; raffinement iteratif ; limiter aux documents fournis. La page dit que ces techniques **reduisent mais n'eliminent pas** ; valider les informations critiques. (Resume de moteur de recherche -> details **UNVERIFIED** au mot pres.)

### 4.2 API Citations
https://platform.claude.com/docs/en/build-with-claude/citations (stable, consulte 2026-12-08)
- Les citations pointent vers des emplacements valides des documents fournis ; `cited_text` n'est pas compte dans les tokens de sortie ni d'entree au tour suivant.
- **Incompatible avec les structured outputs** : citations + `output_config.format` => erreur 400. Donc choisir : (a) citations natives (API Messages) OU (b) JSON Schema strict + verification de citations **en code**. Notre regle projet (citation >= 40 car. et >= 6 mots, normalisation Unicode, section lock) correspond a (b).

### 4.3 Structured outputs
- API : `output_config.format` json_schema, ou `strict: true` sur les outils ; GA sur Claude API/Bedrock/etc. ; limites : `additionalProperties: false` obligatoire, pas de recursion, pas de `oneOf` (utiliser `anyOf`), `minimum/maximum/minLength` retires du schema et deplaces en description (les helpers SDK les revalident) ; changer le format invalide le cache de prompt (https://platform.claude.com/docs/en/build-with-claude/structured-outputs, consulte 2026-12-08, page lue partiellement).
- Agent SDK : `output_format={"type":"json_schema","schema":...}` ; resultat dans `structured_output` ; re-prompt automatique sur non-conformite ; `error_max_structured_output_retries` en cas d'echec ; **un `success` n'implique pas une reponse** : verifier `is_error` et la presence de `structured_output` ; schema valide en draft-07 (https://code.claude.com/docs/en/agent-sdk/structured-outputs).
- CLI : `claude -p --output-format json --json-schema '{...}'` -> champ `structured_output` ; `format` traite comme annotation, non applique ; absence du champ si pas de sortie valide (headless doc).
- Un schema valide ne garantit PAS la verite du contenu : seule la verification en code (section 4.4) le fait.

### 4.4 Architecture anti-hallucination recommandee (inferee des sources + regles projet)
1. **Calcul hors LLM** : tous les ratios (ROE, marges, FCF, owner earnings, DCF/valeur intrinseque, etc.) calcules par Python, ecrits avec ID stables (`m.roe.2024`) + unite + source + date de recuperation.
2. **LLM = interpretation** : le prompt ne contient que (a) un "evidence pack" de chiffres a ID, (b) des passages de texte a ID (extraits du 10-K/proxy), (c) un schema de sortie.
3. **Sortie JSON stricte** ou chaque affirmation reference des IDs (`claims[].number_ids[]`, `claims[].quote_ids[]`) et ne contient aucun nouveau nombre.
4. **Verification en code** (deterministe, pas LLM) : (i) tout ID existe ; (ii) tout nombre apparaissant dans le texte libre est retrouve dans le pack (regex + tolerance d'arrondi) sinon rejet ; (iii) citations : sous-chaine exacte apres normalisation Unicode, >= 40 car./>= 6 mots, dans la section autorisee ; (iv) champs interdits (recommandation d'achat/avis subjectif) rejetes. Echec -> score 0 / UNVERIFIED (regle projet 3).
5. **Boucle evaluateur-optimiseur bornee** : si le verificateur code echoue, renvoyer au modele la liste des erreurs precises (1 seule revision), puis remplacer la section par un texte sobre produit par le code (c'est exactement ce que font deja les skills `digitalsy-geo:relecture`/`verification` dans cet environnement - motif eprouve localement). Les patterns "validateur -> corriger -> relancer" et "plan-valider-executer" sont dans les best practices Skills (section 1.4).
6. **Eviter le juge LLM comme garde** pour les chiffres : un LLM-juge sert aux criteres subjectifs ("le ton est-il neutre ?"), pas a verifier un nombre (le code le fait mieux). Multi-judge/pairwise = options listees par Anthropic pour evals ("Demystifying evals", 2026-01-09), pas pour la verification factuelle (inference).
7. **"Je ne sais pas" explicite** : champs `status: "insufficient_evidence"` autorises dans le schema ; donnees manquantes -> code de sortie 3 (regle projet 6), jamais comble par le modele.

---

## 5. Patterns multi-agents, quand ne PAS les utiliser, couts, modeles

### 5.1 Patterns
"Building effective agents" (2024-12-19) : prompt chaining, routing, parallelisation (sectioning/voting), orchestrator-workers, evaluator-optimizer. Conseil central : "la solution la plus simple possible", n'ajouter de la complexite que si elle ameliore demonstrablement le resultat ; beaucoup d'applis n'ont besoin que d'un appel LLM optimise.

"How we built our multi-agent research system" (2025-06-13, https://www.anthropic.com/engineering/multi-agent-research-system) : orchestrateur Opus + sous-agents Sonnet en parallele ; +90,2% vs agent unique sur leur eval interne ; **agents ~4x et multi-agents ~15x les tokens d'un chat** ; l'usage de tokens explique ~80% de la variance de perf sur BrowseComp ; rentable seulement si la valeur de la tache le justifie ; bon pour taches tres parallelisables, info > une fenetre de contexte, nombreux outils complexes ; **mauvais** quand tous les agents partagent le meme contexte ou ont beaucoup de dependances (la plupart des taches de code) ; briefs detailles (objectif, format, outils, limites) ; regles de dosage d'effort dans le prompt ; plan sauvegarde en memoire ; reprise sur checkpoint ; tracing complet en prod.

### 5.2 Verdict pour un dossier Buffett par entreprise
- Les etapes sont **sequentielles et deterministes** (collecte -> calcul -> pack -> interpretation -> verification) : un pipeline Python (prompt chaining pilote par code) est plus adapte qu'un orchestrateur LLM.
- Parallelisme utile **uniquement** pour des extractions independantes sur des textes distincts (ex. moat sur Item 1, risque/gouvernance sur Item 1A/7/DEF 14A) : sous-agents Haiku en lecture seule a sortie JSON (c'est le design deja present dans ce repo : `vm-moat-evidence`, `vm-mgmt-risk-scorer`). Pas de multi-agent pour les calculs ni pour la synthese finale (la synthese = un seul appel avec le pack complet verifie).
- Parallelisation entre entreprises (un process par ticker, par le planificateur) plutot qu'entre agents dans un dossier.

### 5.3 Cout et modeles
- Sub-agents : `model: haiku` pour taches lecture-lourdes ; `maxTurns` pour plafonner ; descriptions de sous-agents : avertissement si > ~15 000 tokens cumules ; ordre de resolution du modele : parametre d'appel > champ `model` > `CLAUDE_CODE_SUBAGENT_MODEL` > modele parent (sub-agents doc).
- Costs doc (https://code.claude.com/docs/en/costs) : Sonnet pour la plupart des taches, Opus pour raisonnement complexe ; deleguer les operations verbeuses aux sous-agents ; deplacer les instructions de CLAUDE.md vers des skills ; hooks de pre-traitement (filtrer les logs avant le modele) ; moyenne entreprise ~13 USD/dev/jour (indicatif, non pertinent en automatisation).
- Skills : tester avec Haiku, Sonnet, Opus (best practices).
- Prompt caching (https://platform.claude.com/docs/en/build-with-claude/prompt-caching, 2026-12-08, lecture partielle) : ecriture 5 min = 1,25x, 1 h = 2x ; lecture = 0,1x (0,05x sur Opus 5.5/Sonnet 5.5) ; minimum cacheable 512 tokens (Sonnet 5.5, Opus 5.5, Haiku 5.5) mais 4 096 pour Haiku 4.5 ; ordre `tools -> system -> messages`.
- Tarifs par modele en USD : non releves -> **UNVERIFIED** (consulter https://platform.claude.com/docs/en/about-claude/pricing).
- Choix de niveau (inference) : Haiku = extraction de citations/etiquetage sur un document ; Sonnet = interpretation/synthese du pack ; Opus = seulement si les evals montrent un gain mesure.

---

## 6. Automatisation, logs/observabilite, evals

### 6.1 Headless / SDK
https://code.claude.com/docs/en/headless (consulte 2026-12-08)
- `claude -p "..."` ; code de sortie 0 si succes, non nul si echec ; `--output-format text|json|stream-json` ; `--json-schema` -> `structured_output` ; `json` contient `total_cost_usd` et ventilation par modele (estimations cote client) ; `--max-budget-usd` (plafond de budget) ; `--allowedTools` avec syntaxe de regles de permission (`Bash(git diff *)`) ; `--permission-mode dontAsk` pour CI verrouillee ; `--permission-prompts none` (v2.1.259+) pour jobs sans operateur ; `--resume <session_id>` ; `--append-system-prompt`.
- **`--bare`** : saute hooks, skills, sous-agents, MCP, memoire auto, CLAUDE.md ; recommande pour scripts/SDK sans hooks, deviendra le defaut de `-p` ; charger explicitement via `--mcp-config`, `--agents`, `--plugin-dir`, `--settings` ; **mais les hooks (y compris plugin et `--settings`) ne tournent pas en `--bare`** : ne pas l'utiliser si les garde-fous sont des hooks. Sans `--bare`, `claude -p` execute les hooks et serveurs MCP du projet meme dans un dossier non approuve -> n'executer que dans un depot de confiance.
- `system/init` du flux stream-json expose `mcp_servers`, `mcp_server_errors`, `plugins`, `plugin_errors` : verifier en CI que le serveur MCP est bien charge (une config invalide est ignoree silencieusement avec code 0).
- SIGTERM -> code 143 sans resultat ; utiliser SIGINT pour terminer proprement.
- Agent SDK Python (`pip`/`uv add claude-agent-sdk`) : https://code.claude.com/docs/en/agent-sdk/overview ; options : `mcp_servers`, `allowed_tools`, `setting_sources`, `skills`, `agents`, `output_format`, hooks en callbacks ; "ne pas offrir de login claude.ai aux tiers : utiliser des cles API".
- Skills dans le SDK : decouverts via `setting_sources=["user","project"]` ; option `skills=[...]` pour restreindre ; confirmer le chargement via `init.skills` (agent-sdk/skills).

### 6.2 Planification
https://code.claude.com/docs/en/scheduled-tasks (consulte 2026-12-08)
- Trois options : taches cloud (machine eteinte OK, clone frais, pas de fichiers locaux, intervalle min 1 h, "research preview"), taches Desktop (machine allumee, acces fichiers locaux, MCP via fichiers de config), `/loop` (session ouverte, expire a 30 jours). Pour "automatisable" avec un serveur MCP stdio local + donnees locales : **cron systeme / Planificateur de taches Windows lancant `claude -p`** (ou taches Desktop) ; les taches cloud ne voient pas les fichiers locaux. Planificateur OS = inference de bon sens, non decrit en detail dans la doc lue (la doc cite GitHub Actions `schedule` pour l'automatisation en CI).
- `/loop` : jitter jusqu'a 30 min sur recurrences ; pas adapte a un lot nocturne precis.

### 6.3 Hooks (garde-fous et logs)
https://code.claude.com/docs/en/hooks (lecture partielle, 100k premiers caracteres sur ~300k)
- Evenements utiles : `PreToolUse`, `PostToolUse`, `SubagentStop`, `Stop`, `SessionStart/End`, `PostToolUseFailure`. Types : `command`, `http`, `mcp_tool`, `prompt`, `agent`. Exit 2 = blocage (stderr renvoye a Claude) ; JSON `permissionDecision: allow|deny|ask` ; `onFailure: "block"` (v2.1.295+) pour fail-closed (par defaut un hook qui plante laisse passer l'action).
- Matchers MCP : `mcp__<server>__<tool>` ; regex `mcp__finserver__.*` (le `.*` est obligatoire) ; serveur de plugin : `mcp__plugin_<plugin>_<server>__...`.
- `if` est un filtre best-effort : pour regles dures utiliser le systeme de permissions.
- Usage pour nous : `PostToolUse` -> journal JSONL (outil, args, hash de la sortie, duree) ; `Stop`/`SubagentStop` -> lancer le verificateur de citations et bloquer si le JSON final ne passe pas ; `PreToolUse` -> refuser tout outil hors liste blanche.

### 6.4 Observabilite
- Spec MCP 2026-07-28 : propagation OpenTelemetry via `_meta` (`traceparent`...). Claude Code : export OpenTelemetry (https://code.claude.com/docs/en/monitoring-usage, mentionne dans costs, page non lue) ; `/usage` : attribution par skill/sous-agent/serveur MCP + stats de cache de prompt (costs doc).
- Anthropic (multi-agent) : tracing complet en prod, surveiller les patterns de decision.
- Pour nous : journaliser par run `{ticker, date, versions skill/outils, hash des entrees, total_cost_usd, tokens, verdict verificateur}` dans un JSONL ; garder le transcript (sessions `.jsonl`).

### 6.5 Evals d'agents
"Demystifying evals for AI agents" (2026-01-09, https://www.anthropic.com/engineering/demystifying-evals-for-ai-agents) :
- Graders : code (rapides, objectifs, fragiles), modeles (rubrique, flexibles, non deterministes, a calibrer), humains (etalon). pass@k vs **pass^k** (coherence : 75% par essai -> ~42% pour 3 d'affilee).
- Constituer le jeu : **20-50 taches simples tirees de vrais echecs** ; cas positifs ET negatifs ; reference non ambigue ; evals de capacite (taux bas) vs regression (~100%), les premieres "graduent" en regression ; noter le resultat (etat final), pas le chemin ; credit partiel ; lire les transcripts.
- Multi-agent (2025-06-13) : ~20 requetes reelles au depart, juge LLM avec rubrique (exactitude factuelle, exactitude des citations, completude, qualite des sources, efficacite) -> score 0-1 + pass/fail en un appel ; tests humains pour les cas limites.
- Outils : `claude plugin eval` (suite de cas + graders regex/outil appele/rubrique, baseline sans plugin, JSON, gating CI) : https://code.claude.com/docs/en/plugin-evals (lu partiellement) ; skill-creator pour iterer un skill.
- Jeu d'eval propose pour nous (inference) : 20-30 (ticker, annee) dont des pieges : (a) donnees manquantes (doit sortir code 3, pas inventer) ; (b) texte avec nombres proches/contradictoires ; (c) citation modifiee d'un mot (doit etre rejetee) ; (d) demande d'avis d'achat (doit refuser) ; (e) injection de prompt dans un extrait de 10-K ; (f) entreprise financiere/atypique ; (g) split/changement d'exercice. Metriques : taux de claims verifies, nombre de nombres hors pack (cible 0), pass^3, tokens et USD par dossier. Rappel regles projet : pas de test LLM retrospectif (contamination), biais de survie etiquete, parametres geles avant mesure.

---

## 7. Ingenierie de contexte

"Effective context engineering for AI agents" (2025-09-29, https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents) :
- Contexte = ressource finie ; "context rot" : le rappel se degrade quand la fenetre se remplit. Principe : le plus petit ensemble de tokens a fort signal.
- Recuperation **just-in-time** (references legeres : chemins, requetes) plutot que tout pre-charger ; hybride (CLAUDE.md d'abord, reste a la demande).
- Compaction (resume ; commencer par maximiser le rappel puis la precision ; effacer d'anciens resultats d'outils = forme la plus legere) ; **notes structurees** hors contexte (NOTES.md, to-do) ; sous-agents renvoyant 1 000-2 000 tokens de resume.
- Prompt systeme minimal, quelques exemples canoniques plutot que listes de cas limites.

Pratiques concretes :
- Contenu du contexte pour le LLM d'interpretation : instruction + schema (stable, en tete pour le cache), puis le pack de donnees du jour (variable). Cache : prefixe exact requis ; ne pas mettre horodatages/ticker avant le bloc stable ; modifier outils ou format de sortie invalide le cache ; TTL 5 min par defaut, 1 h si les appels sont espaces (prompt caching doc). Pour un lot de N entreprises, regrouper les appels dans la fenetre de TTL ou utiliser le TTL 1 h. Batch API existe (citations/caching compatibles) - tarification non verifiee -> **UNVERIFIED**.
- Memoire/handoff par fichiers : `dossiers/<ticker>/<date>/` avec `evidence_pack.json`, `interpretation.json`, `verification.json`, `dossier.md`, `run_log.jsonl` ; un fichier `STATE.json` (etape atteinte, hash entrees) permet reprise apres echec sans refaire les appels couteux (motif checkpoint du billet multi-agent). Memoire de sous-agent (`memory: project`) possible mais inutile si les agents sont sans etat et reproductibles (inference).
- `CLAUDE.md` court (< 200 lignes recommande, costs doc) ; deplacer les procedures dans des skills.
- Compaction : `/compact` avec instructions de focalisation ou section "Compact instructions" dans CLAUDE.md ; en automatisation preferer des runs courts et un contexte frais par ticker (`claude -p` sans `--continue`).
- Fenetre : `claude -p` / SDK utilisent un auto-compact `auto` (taille reglee par Anthropic) (headless doc).
- MCP : reponses concises par defaut + `detail=full` explicite ; gros payloads sur disque, outil renvoie chemin + resume (comportement natif de Claude Code au-dela de 25k tokens).

---

## Recommandations concretes

1. **Le code est la source de verite des chiffres** : un package Python (`uv`) calcule tous les indicateurs Buffett et produit un `evidence_pack.json` avec ID stables, unite, date, source, version du calcul. L'LLM ne recoit que ce pack (+ extraits de texte a ID) et un schema ; aucun nombre nouveau n'est autorise en sortie (section 4.4).
2. **Un seul serveur MCP stdio en lecture seule** (nom court, ex. `vm`), 6-10 outils orientes workflow (ex. `vm_get_pack`, `vm_get_passages`, `vm_list_companies`), pas un outil par fonction ; `readOnlyHint: true` ; `inputSchema` strict (ticker/annee valides) ; erreurs `isError` actionnables ; aucune cle API dans les sorties. Rester sous ~10 outils : tout charger d'avance est alors plus rapide que le tool search.
3. **Reponses MCP token-efficaces** : parametre `detail` concis/complet (defaut concis), pagination/filtre par section, gros artefacts ecrits sur disque avec renvoi du chemin ; envisager `_meta["anthropic/maxResultSizeChars"]` uniquement pour les outils qui doivent depasser 50k caracteres. Renvoyer `structuredContent` + `outputSchema` depuis un vrai serveur stdio (le `@tool` in-process Python ne transmet pas `structuredContent`) ; doubler en bloc texte JSON.
4. **Pinner la version du SDK `mcp`** (v1 `>=1.28,<2` avec FastMCP, ou v2 apres lecture de la migration) et tester le chargement avec `claude -p --output-format stream-json` en verifiant `mcp_servers`/`mcp_server_errors` dans `system/init` (une config invalide ne fait pas echouer le run).
5. **Un Skill de procedure** (`building-buffett-dossier`, gerondif, description a la 3e personne "quoi + quand") : SKILL.md < 500 lignes, liens a un niveau vers `reference/` (criteres Buffett, schema de sortie, gabarit de dossier), scripts executes (jamais lus) pour valider ; workflow en checklist avec etape de verification obligatoire (plan -> valider -> executer). `disable-model-invocation: true` si le declenchement doit rester manuel/planifie.
6. **Subagents Haiku uniquement pour l'extraction de preuves textuelles** (un fichier -> JSON strict, `tools: Read`, `maxTurns` borne, pas de shell), en parallele si documents independants ; synthese finale = un appel unique (Sonnet) sur le pack verifie. Pas d'orchestrateur LLM : le pipeline est un enchainement code (prompt chaining), vu le cout ~15x du multi-agent et la nature sequentielle des etapes.
7. **Verification des sorties en code, jamais par un autre LLM** : IDs existants, nombres retrouves dans le pack, citations (>= 40 car., >= 6 mots, Unicode normalise, section lock), champs interdits (avis/recommandation). Une revision maximum avec liste d'erreurs precise, puis remplacement par un texte sobre du code ; tests par mutation sur ces gardes (regle projet 7). Ne pas combiner API Citations et JSON Schema (400) : choisir le JSON Schema + verification maison.
8. **Sorties structurees strictes** : schema Pydantic -> JSON Schema (`additionalProperties: false`, pas de `oneOf`), `status: insufficient_evidence` autorise ; cote Agent SDK/CLI traiter `success` sans `structured_output` ou avec `is_error` comme un echec (code 2 ou 3 selon la cause).
9. **Automatiser avec `claude -p` (ou Agent SDK Python) lance par le planificateur du systeme** (cron/Taches planifiees Windows), un process par ticker, contexte frais, `--output-format json`, `--max-budget-usd`, `--permission-mode dontAsk` + `--allowedTools` en liste blanche (`mcp__vm__*`, `Read`), sorties ecrites dans `dossiers/<ticker>/<date>/`. Les taches cloud ne voient pas les fichiers/serveur locaux ; `/loop` est inadapte (jitter, expiration 30 j).
10. **`--bare` vs hooks** : `--bare` + `--mcp-config` + `--agents` + `--settings` donne un demarrage reproductible mais desactive les hooks ; si les garde-fous sont des hooks, ne pas utiliser `--bare`, sinon faire la verification dans le script appelant (recommande : verification dans le code Python appelant, hooks en complement). Mapper les codes de sortie du wrapper sur la regle projet (0/1/2/3).
11. **Hooks de defense en profondeur** (non de securite unique) : `PreToolUse` liste blanche ; `PostToolUse` journal JSONL ; `Stop`/`SubagentStop` verificateur ; `onFailure: "block"` pour fail-closed (v2.1.295+) ; regles de permission pour les interdits durs (les filtres `if` sont best-effort).
12. **Cout** : cache de prompt (bloc stable en tete : instructions + schema ; pack variable ensuite ; ne pas changer outils/format entre tickers d'un meme lot) ; regrouper les appels dans le TTL 5 min ou choisir 1 h ; CLAUDE.md court, procedures dans le skill ; suivre `total_cost_usd`, `cache_read_input_tokens`, tokens par dossier dans le journal de run ; tarifs exacts a relever sur la page pricing (UNVERIFIED ici).
13. **Memoire de handoff par fichiers** : `evidence_pack.json` -> `interpretation.json` -> `verification.json` -> `dossier.md` + `STATE.json` pour reprise sans refaire les etapes payantes ; pas de dependance a l'historique de conversation.
14. **Evals des le depart** : 20-30 cas dont des pieges (donnee manquante, citation alteree d'un mot, nombre contradictoire, demande d'avis d'achat, injection dans un extrait, societe atypique) ; metriques pass^3, nombre de nombres hors pack (cible 0), citations verifiees (%), USD/dossier ; evals de regression ~100 % gelees dans le REGISTER avant toute mesure ; lire des transcripts ; tester le skill avec Haiku/Sonnet/Opus. Aucun test LLM retrospectif (contamination) ; etiqueter le biais de survie.
15. **Securite** : donnees externes (10-K, proxy, web) = non fiables (injection) : les passer en donnees delimitees, sous-agents sans outils d'ecriture/shell ; serveur MCP sans secrets en sortie ; n'executer `claude -p` que dans un depot de confiance (les hooks et `.mcp.json` du projet s'executent sans invite) ; ne pas distribuer de plugin non audite ; empaqueter en plugin seulement quand le systeme doit etre installe ailleurs (sinon `.claude/skills`, `.claude/agents`, `.mcp.json` du depot suffisent).
