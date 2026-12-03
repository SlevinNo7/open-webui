"""Link index between notes (fork:notes-graph).

One row per link target on one page of a source note. The rows of a note are
replaced as a whole whenever the note is saved, so they never need diffing.
"""

from typing import Optional

from open_webui.internal.db import Base
from pydantic import BaseModel, ConfigDict
from sqlalchemy import BigInteger, Column, Index, Integer, Text


class NoteLink(Base):
    __tablename__ = 'note_link'

    id = Column(Text, primary_key=True)
    source_note_id = Column(Text, nullable=False)
    source_page_id = Column(Text, nullable=False, default='main')
    # NULL while the link points at a title no readable note carries yet.
    target_note_id = Column(Text, nullable=True)
    target_page_id = Column(Text, nullable=True)
    # Page title written after '#', kept so the page resolves once the target exists.
    target_page_title = Column(Text, nullable=True)
    target_title = Column(Text, nullable=False)
    # Normalized title used to resolve links written without a note id.
    target_key = Column(Text, nullable=False)
    alias = Column(Text, nullable=True)
    occurrences = Column(Integer, nullable=False, default=1)
    created_at = Column(BigInteger, nullable=False)

    __table_args__ = (
        Index('ix_note_link_source_note_id', 'source_note_id'),
        Index('ix_note_link_target_note_id', 'target_note_id'),
        Index('ix_note_link_target_key', 'target_key'),
    )


class NoteLinkModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    source_note_id: str
    source_page_id: str = 'main'
    target_note_id: Optional[str] = None
    target_page_id: Optional[str] = None
    target_page_title: Optional[str] = None
    target_title: str
    target_key: str
    alias: Optional[str] = None
    occurrences: int = 1
    created_at: int


class NoteGraphMeta(Base):
    """Small key-value store of the notes graph, e.g. which index version is built."""

    __tablename__ = 'note_graph_meta'

    key = Column(Text, primary_key=True)
    value = Column(Text, nullable=True)
    updated_at = Column(BigInteger, nullable=False)
