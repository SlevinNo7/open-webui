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

## OKF / LLM-Wiki

- `backend/open_webui/notes_graph/okf/`: reine Bibliothek für das Open Knowledge Format v0.3
  (Frontmatter mit kleinen Diffs, Links/Pfade, Vertrauensstufe, Veraltung, index.md/log.md,
  Bundle-Validator). Keine DB, keine Notizen; Spezifikation:
  https://github.com/GoogleCloudPlatform/knowledge-catalog/blob/main/okf/SPEC.md
- `[[Wikilinks]]` sind in OKF keine Links. Beim Export werden sie zu relativen Markdown-Links
  (`paths.relative_link`), beim Import zurück.
- Frontmatter wird mit dem YAML-1.2-Core-Schema gelesen (`no`, `on`, Datumswerte bleiben Strings).
- Export (`notes_graph/wiki/export.py`, `GET /api/v1/notes-graph/wikis/{id}/export`): nur lesbare
  Notizen; Pfad aus `wiki_concept.path`, sonst Ordner-/Titel-Slugs. Jedes Konzept trägt
  `x-openwebui-id`, unterhalb der Wurzel `x-openwebui-folder` (echte Ordnernamen); weitere Seiten
  liegen unter `<notiz>/<seite>.md` mit `x-openwebui-page`, die Hauptseite verlinkt sie ab der Zeile
  `<!-- x-openwebui-pages -->`. Linktext: Alias, sonst Titel bzw. `Titel › Seite`; Ziele ohne
  Leserecht werden Text, nicht existierende bleiben `[[…]]`. Der Import liest genau das zurück.

- Autonomie (`wiki.config.autonomy`): `autonomous` schreibt direkt, `suggest` legt jede Änderung als
  `wiki_change` mit Status `pending` an, `draft` schreibt neue Seiten direkt mit `status: draft` und
  schlägt Änderungen an bestehenden Seiten vor. Annehmen macht daraus `applied` (rückgängig machbar),
  Ablehnen `rejected`. Ein Vorschlag für eine neue Seite hat die Platzhalter-`note_id` `proposed:<uuid>`.
  Code: `wiki/agent/review.py`, API `wiki/agent/review_router.py`.
- Neue Seiten unter `/notes/...` müssen auch im Seiten-Tab-Router `chat/Tabs/Page.svelte` eingetragen
  werden (Pfad ohne weitere Segmente, Parameter als Query), sonst landet `/notes/<x>` im Notiz-Editor.

- Wiki im Chat (`notes_graph/wiki/chat.py`): Im `#`-Picker gewählte Wikis hängen als
  `{type: 'wiki', id}` am Chat (`id: '*'` = alle lesbaren Wikis). Ein markierter Aufruf in
  `utils/tools.get_builtin_tools` gibt dem Modell dann `list_wiki_pages`, `search_wiki`,
  `read_wiki_page` (nur lesend, Rechte bei jedem Aufruf neu geprüft). „Ins Wiki übernehmen“ unter
  Antworten ruft den Ingest-Endpunkt `POST /wiki/{id}/sources` mit `kind: 'chat'` auf.

- Lint (`notes_graph/wiki/lint/`): regelbasierte Prüfungen ohne KI, optional ein KI-Durchlauf als
  `wiki_job` vom Typ `lint`; der Bericht landet als Seite „Prüfbericht“ (`pruefbericht`) im Wiki.
  Zeitpläne startet eine Schleife aus dem Lifespan; nur der Worker mit der Sperre
  `lock:wiki_scheduler` in `wiki_settings` arbeitet. `WIKI_SCHEDULER=false` hält einen Worker
  heraus, `WIKI_SCHEDULER_POLL_INTERVAL` (Sekunden, Standard 60) setzt den Takt.
