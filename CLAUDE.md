# CLAUDE.md – Open WebUI Fork „Obsidian-Notes“

Fork von open-webui/open-webui (Basis: v0.13.5, Commit 926f826). Ziel: das Notes-Feature
zu einem Obsidian-ähnlichen Wissenssystem ausbauen (Wikilinks, Backlinks, Graph, Ordner/Tags,
Notizen als Chat-Kontext). Upstream-Merges müssen einfach bleiben.

## Goldene Regeln

- Neuer Code gehört in die Fork-Module, nicht in Upstream-Dateien:
  - Backend: `backend/open_webui/notes_graph/`
  - Frontend: `src/lib/components/notes-graph/`, `src/lib/apis/notes-graph/`,
    `src/routes/(app)/notes/graph/`
- Jeder Eingriff in eine Upstream-Datei wird mit einem Kommentar `fork:notes-graph` markiert
  und so klein wie möglich gehalten (Hook-Aufruf, Import, Prop). `git grep -n fork:notes-graph`
  muss alle Eingriffe zeigen.
- Keine Upstream-Dateien umformatieren, umbenennen oder „nebenbei“ aufräumen.
- RBAC: Jede Notiz, die eine neue API ausliefert (Backlinks, Graph, Vorschläge, Chat-Kontext),
  wird serverseitig über `Notes._has_permission(..., 'read')` bzw. `has_note_access` gefiltert.
  Nicht lesbare Notizen erscheinen nirgends, auch nicht als Titel oder Kante.
- Migrationen des Forks laufen in einer eigenen Alembic-Umgebung
  (`notes_graph/migrations`, Versionstabelle `alembic_version_notes_graph`), nie in
  `backend/open_webui/migrations/versions`.
- Branding („Open WebUI“) nicht verändern (siehe LICENSE).

## Branches

- `main`: unveränderter Spiegel von upstream (`git merge --ff-only upstream/main`)
- `obsidian`: Fork-Hauptzweig; Feature-Branches gehen per PR nach `obsidian`
- Upstream-Sync: `main` fast-forward, dann `main` in `obsidian` mergen (kein Rebase)

## Lokale Entwicklung

Voraussetzungen: Node 18.13–22, Python 3.11–3.12, optional `uv`.

```bash
git remote add upstream https://github.com/open-webui/open-webui.git

# Frontend (Port 5173)
npm install            # schlägt der CUDA-Download von onnxruntime fehl: --onnxruntime-node-install-cuda=skip
npm run dev            # führt vorher crypto:verify und pyodide:fetch aus

# Backend (Port 8080, zweites Terminal)
cd backend
python -m venv .venv && source .venv/bin/activate   # oder: uv venv && source .venv/bin/activate
pip install -r requirements.txt                       # oder: uv pip install -r requirements.txt
sh dev.sh              # uvicorn mit --reload; Migrationen laufen beim Start automatisch
```

Schlanke Variante ohne ML-Pakete (reicht für die Notes-Arbeit, auch in Cloud-Sessions):

```bash
cd backend
uv venv -p 3.12 .venv && VIRTUAL_ENV=.venv uv pip install -r requirements-slim.txt pytest pytest-asyncio
export USE_SLIM_DOCKER=true WEBUI_SECRET_KEY=dev-secret-dev-secret DATA_DIR=/tmp/owdata
.venv/bin/python -c "import open_webui.main"   # schneller Importtest des Backends
```

Für Tests im Browser gegen `http://127.0.0.1:5173` muss das Backend diesen Origin erlauben, sonst
scheitert der Socket (und damit das Speichern von Notizen):
`CORS_ALLOW_ORIGIN="http://localhost:5173;http://127.0.0.1:5173"`.

Datei-Uploads (Datei-Quellen, Wissensbasen) brauchen in der Slim-Variante pgvector. Lokal:
`apt-get install postgresql-16-pgvector`, Cluster mit `initdb`/`pg_ctl` starten, `create extension vector`,
dann `VECTOR_DB=pgvector PGVECTOR_DB_URL=postgresql://…` und für Embeddings ohne ML-Pakete
`RAG_EMBEDDING_ENGINE=openai RAG_OPENAI_API_BASE_URL=… RAG_EMBEDDING_MODEL=…` (ein Fake-Server mit
`/v1/embeddings` reicht für Tests).

Daten liegen standardmäßig in `backend/data` (SQLite `webui.db`). Für PostgreSQL
`DATABASE_URL` setzen. Der erste angelegte Account wird Admin.

## Prüfen

```bash
npm run check                 # svelte-check / Typen
npm run lint:frontend         # eslint --fix
npm run test:frontend         # vitest
npm run format                # prettier
npm run format:backend        # ruff format
cd backend && pytest open_webui/notes_graph/tests   # Fork-Tests (Upstream hat keine Backend-Tests)
cd backend && pytest open_webui/notes_graph/okf/tests   # OKF-Bibliothek, braucht nur PyYAML
npm run i18n:parse            # nach neuen $i18n.t(...)-Texten
```

## Wichtige Upstream-Stellen (nur lesen, Eingriffe minimal)

- `backend/open_webui/models/notes.py`: Tabelle `note`, Seiten in `data.pages[]`
  (`content.json|md|html`), Schreibpfade `insert_new_note`, `update_note_by_id`
  (CAS über `updated_at`, Bulk-UPDATE → keine Mapper-Events), `delete_note_by_id`
- `backend/open_webui/routers/notes.py`: CRUD, `/search`, Tags, Ordner, Freigaben
- `backend/open_webui/socket/main.py`: Yjs-Kollaboration, `document_save_handler`
- `backend/open_webui/retrieval/utils.py`: Notizen als Chat-Kontext (`type: 'note'`) inkl. Rechteprüfung
- `backend/open_webui/models/tags.py`: `resource_tag` (chat/note)
- `src/lib/components/notes/NoteEditor.svelte`, `NotePanel.svelte`, `Notes.svelte`
- `src/lib/components/common/RichTextInput.svelte`: TipTap 3, Props `extensions`, `suggestions`
- `src/lib/components/chat/MessageInput/Commands/Knowledge.svelte`: `#`-Picker im Chat

## Wikilink-Format

- Markdown: `[[Titel]]`, `[[Titel#Seite]]`, `[[Titel|Alias]]`
- TipTap-Node `wikiLink` mit Attributen `noteId`, `pageId`, `title`, `alias`;
  HTML: `<span data-type="wikilink" data-note-id="…">[[Titel]]</span>`
- Index: Tabelle `note_link`, wird bei jedem Speichern einer Notiz komplett ersetzt
- Notizen ohne HTML (KI, Import, API: nur `content.md`) rendert der Editor über
  `notes-graph/noteMarkdown.ts` (eigene `Marked`-Instanz, auch für die Yjs-Erstbefüllung via
  `setCollaborationMarkdownRenderer`): `[[…]]` wird zum `wikiLink`-Node, Fußnoten `[^key]` und
  `[^key]: Text` zum `footnote`-Node (`Footnote.ts`). Beide Nodes geben ihre Markdown-Syntax als
  HTML-Text aus, so schreibt Turndown sie beim Speichern unverändert zurück.

## OKF / LLM-Wiki

Karpathys LLM-Wiki nach dem Open Knowledge Format (OKF v0.3), eingebaut in Open WebUI: ein
Notizordner wird zum Wiki, ein KI-Modell pflegt ihn, alles ist protokolliert und rückgängig machbar.

**Grundlagen**

- `backend/open_webui/notes_graph/okf/`: reine Bibliothek für das Open Knowledge Format v0.3
  (Frontmatter mit kleinen Diffs, Links/Pfade, Vertrauensstufe, Veraltung, index.md/log.md,
  Bundle-Validator). Keine DB, keine Notizen; Spezifikation:
  https://github.com/GoogleCloudPlatform/knowledge-catalog/blob/main/okf/SPEC.md
- Frontmatter wird mit dem YAML-1.2-Core-Schema gelesen (`no`, `on`, Datumswerte bleiben Strings).
- Tabellen (Migration `ng0003`, Fork-Alembic): `wiki`, `wiki_concept`, `wiki_source`, `wiki_job`,
  `wiki_change`, `wiki_log`, `wiki_settings`; Zugriff über `Wikis` in `notes_graph/wiki/models.py`.
  Zeitstempel der Zeilen sind Epoch-**Nanosekunden**; `stale_after` und
  `wiki_source.last_modified` sind Sekunden. Keine Fremdschlüssel, `delete_wiki_by_id` löscht selbst.
- Ein Wiki ist genau ein Ordner (`wiki.root_folder_id`) samt Unterordnern. Rechte kommen vom Ordner:
  `access.require_wiki` (lesen/schreiben), `access.get_wiki_for_folder` (zu welchem Wiki gehört ein
  Ordner), `access.check_wiki_feature` (Admin-Schalter, Gruppen, Notizen und Ordner an). Jede neue
  Wiki-API ruft `check_wiki_feature` auf.
- Konfiguration: global in `wiki_settings` (`wiki/settings.py`, Admin-Tab), pro Wiki in `wiki.config`
  (flach: `autonomy`, `model`, `instructions`, `types`, `lint_schedule`, …; verschachtelt
  `config.export`). `effective_config` füllt Standardwerte auf; `config.model = null` heißt
  Standardmodell des Admins.

**API** (alles unter `/api/v1/notes-graph/wiki`, Router in `wiki/router.py`, Teilrouter dort eingehängt)

- Einrichten/Einstellungen (W3): `/`, `/create`, `/folder/{folder_id}`, `/{id}`, `/{id}/update`,
  `/{id}/delete`, `/settings`, `/config`
- Aufträge und Verlauf: `/{id}/jobs…`, `/{id}/changes…`, `/{id}/history`, `/{id}/review`,
  `/notes/{note_id}/history` (W7, W9)
- Quellen (W8): `/{id}/sources`, `/{id}/sources/sync`; Prüfung (W11): `/{id}/lint…`
- Export (W5): `GET /{id}/export`; Import (W6): `POST /import/preview`, `POST /import`
- OKF-Eigenschaften einer Notiz (W4): `/api/v1/notes-graph/notes/{id}/concept` (+ `/verify`)

**Änderungen, Autonomie, Rückgängig**

- Jeder Schreibvorgang (KI, Eigenschaftsleiste, Import, Prüfbericht) erzeugt einen `wiki_change`.
  `before`/`after` haben immer das Format von `agent.workspace.snapshot`:
  `{title, md, folder_id, concept}` (Import zusätzlich `pages`). Nur so funktionieren Verlauf,
  Diff und Rückgängig (`workspace.undo_change`, `undo_job`). Rückgängig stellt nur die Hauptseite
  wieder her, weitere Seiten einer Notiz nicht.
- Akteure in `wiki_change.actor`: `human:<user id>` für Menschen, `okf.agent_actor(...)`
  (`open-webui/<modell>`, siehe `runtime.agent_actor`) für die KI, `process:wiki-lint` für
  den Prüfbericht.
  In OKF-Frontmatter (`generated`, `verified`) steht dagegen `human:<username>` (§7).
- Autonomie (`wiki.config.autonomy`): `autonomous` schreibt direkt, `suggest` legt jede Änderung als
  `wiki_change` mit Status `pending` an, `draft` schreibt neue Seiten direkt mit `status: draft` und
  schlägt Änderungen an bestehenden Seiten vor. Annehmen macht daraus `applied` (rückgängig machbar),
  Ablehnen `rejected`. Ein Vorschlag für eine neue Seite hat die Platzhalter-`note_id`
  `proposed:<uuid>` (nicht als `/notes/<id>` verlinken, sondern auf die Prüfliste).
  Code: `wiki/agent/review.py`, API `wiki/agent/review_router.py`. Der Prüfbericht des Lints und
  Eigenschaftsänderungen von Menschen gehen immer direkt, unabhängig von der Autonomie.
- Agenten-Laufzeit (W7, `wiki/agent/`): ein `wiki_job` läuft als Tool-Schleife gegen das gewählte
  Modell; Werkzeuge in `agent/tools.py`. Weitere Schritte hängen eigene Werkzeuge per
  `tools.register_tool(spec, handler, condition)` an (z. B. `read_source` beim Ingest).

**Ein- und Ausgänge**

- `[[Wikilinks]]` sind in OKF keine Links. Beim Export werden sie zu relativen Markdown-Links
  (`paths.relative_link`), beim Import zurück.
- Export (`wiki/export.py`): nur lesbare Notizen; Pfad aus `wiki_concept.path`, sonst
  Ordner-/Titel-Slugs. Jedes Konzept trägt `x-openwebui-id`, unterhalb der Wurzel
  `x-openwebui-folder` (echte Ordnernamen); weitere Seiten liegen unter `<notiz>/<seite>.md` mit
  `x-openwebui-page`, die Hauptseite verlinkt sie ab der Zeile `<!-- x-openwebui-pages -->`.
  Linktext: Alias, sonst Titel bzw. `Titel › Seite`; Ziele ohne Leserecht werden Text, nicht
  existierende bleiben `[[…]]`. Der Import (`wiki/okf_import.py`) liest genau das zurück;
  `x-openwebui-id` trifft nur Notizen im Zielwiki bzw. Zielordner, sonst entsteht eine Kopie;
  `tests/test_wiki_roundtrip.py` sichert Export → Import → Export mit dem Bundle aus Anhang A.
- Quellen (W8, `wiki/ingest/`): Datei, Wissensbasis, URL, Chat, Notiz; gleicher Text wird
  übersprungen (`force` erzwingt). Abonnierte Wissensbasen werden über einen Event-Sink
  automatisch aufgenommen. Der Zeitpunkt des Abonnements steht in
  `config.knowledge_since` und wird beim Setzen von `knowledge_ids` über die API gestempelt
  (`ingest.auto.subscription_changes`); nur danach verknüpfte Dateien laufen automatisch.
- Wiki im Chat (`wiki/chat.py`): Im `#`-Picker gewählte Wikis hängen als
  `{type: 'wiki', id}` am Chat (`id: '*'` = alle lesbaren Wikis). Ein markierter Aufruf in
  `utils/tools.get_builtin_tools` gibt dem Modell dann `list_wiki_pages`, `search_wiki`,
  `read_wiki_page` (nur lesend, Rechte bei jedem Aufruf neu geprüft). „Ins Wiki übernehmen“ unter
  Antworten ruft den Ingest-Endpunkt `POST /wiki/{id}/sources` mit `kind: 'chat'` auf.
- Lint (`wiki/lint/`): regelbasierte Prüfungen ohne KI, optional ein KI-Durchlauf als
  `wiki_job` vom Typ `lint`; der Bericht landet als Seite „Prüfbericht“ (`pruefbericht`) im Wiki.
  Zeitpläne startet eine Schleife aus dem Lifespan; nur der Worker mit der Sperre
  `lock:wiki_scheduler` in `wiki_settings` arbeitet. `WIKI_SCHEDULER=false` hält einen Worker
  heraus, `WIKI_SCHEDULER_POLL_INTERVAL` (Sekunden, Standard 60) setzt den Takt.

**Oberfläche** (`src/lib/components/notes-graph/` und `…/wiki/`)

- Ordnerbaum: Gehirn-Symbol am Ordner = Wiki einrichten/Einstellungen (`WikiFolderButton`,
  `WikiSettingsModal` mit „Jetzt prüfen“ und „Exportieren“ in `WikiMaintenancePanel`),
  Funken = Quelle hinzufügen (`WikiSourceModal`), Pfeil = OKF-Bundle importieren (`WikiImportModal`).
- Notiz-Editor: Eigenschaftsleiste (`NoteWikiProperties`), Verlaufsknopf (`WikiNoteHistoryButton`).
- Verlauf und Prüfliste: `/notes/wiki-history?wiki=…[&note=…][&tab=review]`. Neue Seiten unter
  `/notes/...` müssen auch im Seiten-Tab-Router `chat/Tabs/Page.svelte` eingetragen werden (Pfad
  ohne weitere Segmente, Parameter als Query), sonst landet `/notes/<x>` im Notiz-Editor.
- Admin: Einstellungen › Wiki (`AdminWikiSettings`).
- Übersetzungen: nur `de-DE` von Hand pflegen; `npm run i18n:parse` schreibt alle 64 Sprachdateien
  um und erzeugt Merge-Konflikte.
