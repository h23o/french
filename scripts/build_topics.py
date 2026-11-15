"""Build app/data/topics.json: a chapter and lesson for every word in the word lists.

Chapters follow the part of speech (Nouns, Verbs, Adjectives…). Nouns are split into
topic lessons (Food & drink, Transport, Family…) using WordNet: the French Open
Multilingual Wordnet (WOLF) links each noun to English synsets, the most frequent of
which decides the topic. Other chapters are split into numbered lessons, most frequent
words first. Within each lesson the words also come most frequent first, and lessons
hold at most LESSON_SIZE words; bigger topics are numbered ("Food & drink 2").

Words in the 5,000 most frequent and the A1 list get those lessons; the rest of the
graded list (A2–C2) goes into a "more" lesson per topic.

Needs nltk, which the app itself doesn't use:

    pip install nltk
    python scripts/build_topics.py
"""

import json
from collections import defaultdict
from pathlib import Path

import nltk
from nltk.corpus import wordnet as wn

DATA_DIR = Path(__file__).resolve().parent.parent / "app" / "data"
LESSON_SIZE = 25

CHAPTERS = {
    "noun": "Nouns",
    "verb": "Verbs",
    "adjective": "Adjectives",
    "adverb": "Adverbs",
    "pronoun": "Pronouns",
    "article": "Articles & determiners",
    "determiner": "Articles & determiners",
    "preposition": "Prepositions",
    "conjunction": "Conjunctions",
    "interjection": "Expressions",
    "number": "Numbers",
}

NUMBERS = set(
    "zéro un une deux trois quatre cinq six sept huit neuf dix onze douze treize quatorze quinze seize "
    "vingt trente quarante cinquante soixante cent cents mille million milliard "
    "premier première deuxième troisième quatrième cinquième dixième centième dernier second seconde "
    "douzaine centaine millier moitié tiers quart".split()
)
NOT_NUMBERS = {"un", "une"}  # mainly the article

# Topic lessons for nouns, in the order they're listed. A noun gets the first topic whose
# anchor synsets are among its sense's hypernyms (or are the sense itself).
TOPICS = [
    ("Family", ["relative.n.01", "spouse.n.01", "kin.n.01", "family.n.01", "family.n.02"]),
    ("Jobs & work", ["worker.n.01", "professional.n.01", "occupation.n.01", "employee.n.01", "employer.n.01",
                     "leader.n.01", "workplace.n.01", "military_officer.n.01", "serviceman.n.01"]),
    ("People", ["person.n.01", "people.n.01"]),
    ("Food & drink", ["food.n.01", "food.n.02", "beverage.n.01", "meal.n.01", "tableware.n.01", "dish.n.02"]),
    ("Animals", ["animal.n.01"]),
    ("Body & health", ["body_part.n.01", "body.n.01", "illness.n.01", "drug.n.01", "injury.n.01",
                       "medical_care.n.01", "health.n.01", "physical_condition.n.01", "symptom.n.01"]),
    ("Clothing", ["clothing.n.01", "garment.n.01", "footwear.n.01", "headdress.n.01", "jewelry.n.01", "bag.n.04"]),
    ("Transport & travel", ["conveyance.n.03", "vehicle.n.01", "road.n.01", "way.n.06", "station.n.01",
                            "journey.n.01", "travel.n.01", "airport.n.01", "port.n.01"]),
    ("Home", ["housing.n.01", "dwelling.n.01", "room.n.01", "furniture.n.01", "home_appliance.n.01",
              "kitchen_utensil.n.01", "furnishing.n.02", "door.n.01", "window.n.01", "bed.n.01", "garden.n.01"]),
    ("School & learning", ["educational_institution.n.01", "school.n.01", "education.n.01", "learning.n.01",
                           "student.n.01", "educator.n.01", "lesson.n.01", "course.n.01", "examination.n.02"]),
    ("Time & calendar", ["time_period.n.01", "time_unit.n.01", "calendar_month.n.01", "day_of_the_week.n.01",
                         "season.n.02", "time.n.05", "clock_time.n.01", "point.n.06", "holiday.n.01"]),
    ("Nature & weather", ["plant.n.02", "natural_object.n.01", "geological_formation.n.01", "body_of_water.n.01",
                          "weather.n.01", "atmospheric_phenomenon.n.01", "natural_phenomenon.n.01",
                          "celestial_body.n.01", "land.n.04", "land.n.02", "earth.n.02", "sky.n.01"]),
    ("Places & buildings", ["building.n.01", "structure.n.01", "geographical_area.n.01", "region.n.03",
                            "location.n.01", "establishment.n.04", "point.n.02"]),
    ("Money & shopping", ["money.n.01", "money.n.02", "monetary_unit.n.01", "price.n.01", "payment.n.01",
                          "commerce.n.01", "store.n.01", "possession.n.02", "financial_gain.n.01"]),
    ("Sport & leisure", ["sport.n.01", "game.n.01", "diversion.n.01", "recreation.n.01", "play.n.08",
                         "vacation.n.01", "party.n.02"]),
    ("Arts & media", ["art.n.01", "music.n.01", "creation.n.02", "work.n.02", "literary_composition.n.01",
                      "performance.n.02", "show.n.03", "film.n.01", "medium.n.01", "publication.n.01"]),
    ("Technology", ["telephone.n.01", "computer.n.01", "electronic_equipment.n.01", "electrical_device.n.01",
                    "machine.n.01", "camera.n.01", "television_receiver.n.01"]),
    ("Communication & language", ["communication.n.02", "language.n.01", "message.n.02", "writing.n.02"]),
    ("Feelings", ["feeling.n.01", "emotion.n.01"]),
    ("Society & politics", ["social_group.n.01", "organization.n.01", "government.n.01", "politics.n.01",
                            "law.n.02", "crime.n.01", "war.n.01", "religion.n.01", "nation.n.02", "society.n.01"]),
    ("Objects & materials", ["device.n.01", "weapon.n.01", "artifact.n.01", "substance.n.01", "material.n.01", "object.n.01"]),
    ("Actions & events", ["act.n.02", "event.n.01", "activity.n.01"]),
    ("Ideas & thinking", ["cognition.n.01", "psychological_feature.n.01"]),
    ("Qualities & amounts", ["attribute.n.02", "measure.n.02", "relation.n.01", "abstraction.n.06"]),
]
OTHER_NOUNS = "Other nouns"
TOPIC_ORDER = [name for name, _ in TOPICS] + [OTHER_NOUNS]


def anchors():
    return [(name, {wn.synset(s) for s in synsets}) for name, synsets in TOPICS]


def noun_topic(word: str, topic_anchors) -> str:
    senses = wn.synsets(word.replace(" ", "_"), lang="fra", pos="n")
    if not senses:
        return OTHER_NOUNS
    # WOLF doesn't order senses, so take the one used most in English (summed lemma counts).
    sense = max(senses, key=lambda s: (sum(lemma.count() for lemma in s.lemmas()), -senses.index(s)))
    family = {sense} | set(sense.closure(lambda s: s.hypernyms() + s.instance_hypernyms()))
    return next((name for name, synsets in topic_anchors if family & synsets), OTHER_NOUNS)


def chapter_of(entry: dict) -> str:
    if entry["word"] in NUMBERS and entry["word"] not in NOT_NUMBERS:
        return CHAPTERS["number"]
    return CHAPTERS.get(entry["pos"][0], "Other")


def build() -> dict:
    bank = json.loads((DATA_DIR / "word_bank.json").read_text(encoding="utf-8"))
    levels = json.loads((DATA_DIR / "levels.json").read_text(encoding="utf-8"))
    topic_anchors = anchors()

    # Most frequent first: the common words, then A1 words not among them, then the rest of the graded list.
    core, seen = [], set()
    for entry in bank + [w for w in levels if w["level"] == "A1"]:
        if entry["word"] not in seen:
            seen.add(entry["word"])
            core.append(entry)
    extra = [w for w in levels if w["word"] not in seen]

    def group(entry):
        chapter = chapter_of(entry)
        return chapter, noun_topic(entry["word"], topic_anchors) if chapter == "Nouns" else None

    topics = {}
    in_group = defaultdict(int)
    for entry in core:
        chapter, topic = group(entry)
        n = in_group[(chapter, topic)]
        in_group[(chapter, topic)] += 1
        part = n // LESSON_SIZE + 1
        if topic:
            lesson = topic if part == 1 else f"{topic} {part}"
            order = TOPIC_ORDER.index(topic) * 100 + part
        else:
            lesson, order = f"Lesson {part}", part
        topics[entry["word"]] = [chapter, lesson, order]
    for entry in extra:
        chapter, topic = group(entry)
        if topic:
            topics[entry["word"]] = [chapter, f"{topic}: more", TOPIC_ORDER.index(topic) * 100 + 99]
        else:
            topics[entry["word"]] = [chapter, "More", 9999]
    return topics


def main() -> None:
    for corpus in ("wordnet", "omw-1.4", "omw-2.0"):
        nltk.download(corpus, quiet=True)
    topics = build()
    path = DATA_DIR / "topics.json"
    path.write_text(json.dumps(topics, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"Wrote topics for {len(topics)} words to {path}")


if __name__ == "__main__":
    main()
