"""Agent runtime of the LLM wiki (fork:notes-graph).

The model maintains a wiki through a small set of tools (``tools``) in a tool loop
(``runtime``). Every run is a ``wiki_job``; every write is a ``wiki_change`` with the
state before and after, so it can be undone (``workspace.undo_change``). The agent never
has more rights than the user who started the job: every tool goes through
``WikiWorkspace``, which filters notes with ``Notes._has_permission``.
"""
