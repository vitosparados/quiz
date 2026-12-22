"""Read the locally prepared Russian question bank."""
import json
import random
from functools import lru_cache
from pathlib import Path


CATEGORIES = {
    "games": {"title": "Игры", "emoji": "🎮"},
    "science": {"title": "Наука", "emoji": "🔬"},
    "music": {"title": "Музыка", "emoji": "🎵"},
    "cinema": {"title": "Кино", "emoji": "🎬"},
}
BANK_PATH = Path(__file__).with_name("questions_ru.json")
MINIMUM_PER_CATEGORY = 500


@lru_cache(maxsize=1)
def load_question_pools():
    if not BANK_PATH.exists():
        return {}
    try:
        bank = json.loads(BANK_PATH.read_text(encoding="utf-8"))
        pools = bank.get("questions", {})
        return {key: rows for key, rows in pools.items() if key in CATEGORIES and isinstance(rows, list)}
    except (OSError, json.JSONDecodeError, AttributeError):
        return {}


def question_pool_size(category):
    return len(load_question_pools().get(category, []))


def make_quiz_questions(category, count=10):
    pool = load_question_pools().get(category, [])
    if len(pool) < MINIMUM_PER_CATEGORY:
        raise ValueError(f"Для темы «{CATEGORIES[category]['title']}» подготовлено только {len(pool)} из {MINIMUM_PER_CATEGORY} вопросов.")
    return [
        (row["question"], row["options"], row["answer"])
        for row in random.sample(pool, min(count, len(pool)))
    ]
