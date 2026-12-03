"""Lint of the LLM wiki: checks, report and schedule (fork:notes-graph).

``checks`` runs the rule-based checks without a model (OKF validator, broken wikilinks,
orphans, stale and deprecated pages, pages changed since their last verification,
unlinked mentions). ``runner`` runs a lint job: the checks, optionally an agent pass that
looks for contradictions, missing pages and links, and writes the report as a page of the
wiki. ``scheduler`` starts lint jobs per wiki (off, daily, weekly) from one loop that only
one worker runs at a time, guarded by a lease in the database.
"""
