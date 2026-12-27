from datetime import datetime

from sqlalchemy import JSON, DateTime, Float, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from database import Base, utcnow


class Card(Base):
    __tablename__ = "cards"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    word: Mapped[str] = mapped_column(String, nullable=False, index=True)
    translation: Mapped[str] = mapped_column(String, nullable=False)
    example_sentence: Mapped[str | None] = mapped_column(String, nullable=True)
    gender: Mapped[str | None] = mapped_column(String, nullable=True)  # "m", "f", "mf" for nouns

    # Inflected forms from the dictionary ("maisons", "vais"...) so the reader can match them.
    # NULL means not fetched yet; [] means the dictionary had none.
    forms: Mapped[list[str] | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    # Multi-word cards only: per-token alternatives ("avoir besoin de" -> [[avoir, ai, as, a, …], [besoin], [de, d']]).
    phrase_forms: Mapped[list[list[str]] | None] = mapped_column(JSON(none_as_null=True), nullable=True)

    # Pronunciation and the example sentence's English, from the dictionary and Tatoeba.
    # NULL means not fetched yet; "" means none was found.
    ipa: Mapped[str | None] = mapped_column(String, nullable=True)
    example_translation: Mapped[str | None] = mapped_column(String, nullable=True)
    # "ok" or "loose": whether the example's English and French match closely enough for the
    # Sentences exercise. NULL until checked (see enrichment.screen_examples).
    example_check: Mapped[str | None] = mapped_column(String, nullable=True)

    # Where the card sits on the Lessons page ("Nouns" › "Food & drink"), see app/services/topics.py.
    chapter: Mapped[str | None] = mapped_column(String, nullable=True)
    lesson: Mapped[str | None] = mapped_column(String, nullable=True)
    lesson_order: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # NULL for vocabulary; "conjugation" for grammar drills, which the reader doesn't match against text.
    kind: Mapped[str | None] = mapped_column(String, nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)  # explanation shown on the back

    # When the card was last reviewed; NULL means it's new (never studied).
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    # SM-2 state
    repetitions: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    interval: Mapped[int] = mapped_column(Integer, default=1, nullable=False)  # days
    easiness: Mapped[float] = mapped_column(Float, default=2.5, nullable=False)
    next_review: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False, index=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)


class SavedText(Base):
    """A text saved to the library for reading."""

    __tablename__ = "texts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String, nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)
