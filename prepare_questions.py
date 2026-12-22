"""Build a Russian offline question bank from OpenTriviaQA.

Run once with: py prepare_questions.py
The resulting questions_ru.json is then used locally by quiz_bot.py.
"""
import html
import json
import random
import re
import sys
import time
import urllib.request
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUTPUT = ROOT / "questions_ru.json"
WORK = ROOT / "work" / "question_sources"
PICKED_DIR = WORK / "picked"
TRANSLATION_CACHE = WORK / "translation_cache.json"
OPTION_CACHE = WORK / "option_translation_cache.json"
COUNT_PER_TOPIC = 500
SOURCES = {
    "games": ("https://raw.githubusercontent.com/uberspot/OpenTriviaQA/master/categories/video-games", "games.txt"),
    "science": ("https://raw.githubusercontent.com/uberspot/OpenTriviaQA/master/categories/science-technology", "science.txt"),
    "music": ("https://raw.githubusercontent.com/uberspot/OpenTriviaQA/master/categories/music", "music.txt"),
    "cinema": ("https://raw.githubusercontent.com/uberspot/OpenTriviaQA/master/categories/movies", "cinema.txt"),
}
TITLES = {"games": "Игры", "science": "Наука", "music": "Музыка", "cinema": "Кино"}
LYRIC_MARKERS = re.compile(r"\b(lyrics?|verses?|chorus|sing(?:s|ing)?|line from|following line|quote from|words of (?:this|the) song)\b", re.I)
ENTITY_PROMPTS = {
    "games": re.compile(r"\b(who|whose|which character|what character|what is the name|what was the name|name (?:the|of)|what .* called|which (?:game|console|boss|hero|villain))\b", re.I),
    "music": re.compile(r"\b(who|which (?:band|group|artist|singer|song|album)|what (?:band|group|artist|singer|song|album)|what is the name|what was the name|name (?:the|of))\b", re.I),
    "cinema": re.compile(r"\b(who|which (?:actor|actress|character|film|movie)|what (?:actor|actress|character|film|movie)|what is the name|what was the name|name (?:the|of))\b", re.I),
}
GENERIC_ANSWERS = {"both of these", "all of these", "none of these", "nothing of these", "nothing of this", "all of the above", "none of the above"}


def clean(value):
    return " ".join(html.unescape(value).replace("\x00", "").split()).strip()


def norm(value):
    return re.sub(r"[^\w]+", "", value.casefold(), flags=re.UNICODE)


def parse_source(text):
    records = []
    question_lines = []
    answer = None
    options = []

    def finish():
        question = clean(" ".join(question_lines))
        correct = clean(answer or "")
        cleaned_options = [clean(option) for option in options if clean(option)]
        if question and correct and len(cleaned_options) >= 2:
            answer_key = norm(correct)
            option_keys = [norm(option) for option in cleaned_options]
            if answer_key in option_keys:
                ordered = []
                for option in cleaned_options:
                    if norm(option) not in {norm(item) for item in ordered}:
                        ordered.append(option)
                records.append({"question": question, "options": ordered,
                                "answer": next(i for i, value in enumerate(ordered) if norm(value) == answer_key),
                                "multiline": len(question_lines) > 1})

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line.startswith("#Q "):
            if question_lines:
                finish()
            question_lines = [line[3:].strip()]
            answer = None
            options = []
        elif not question_lines:
            continue
        elif line.startswith("^ "):
            answer = line[2:].strip()
        elif re.match(r"^[A-Z] ", line):
            options.append(line[2:].strip())
        elif answer is None and line:
            question_lines.append(line)
    if question_lines:
        finish()
    return records


def download(url):
    request = urllib.request.Request(url, headers={"User-Agent": "QuizPleaseQuestionPrep/1.0"})
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.read().decode("utf-8", errors="replace")


def google_translate(text):
    endpoint = "https://translate.googleapis.com/translate_a/single"
    params = urllib.parse.urlencode({"client": "gtx", "sl": "en", "tl": "ru", "dt": "t", "q": text})
    request = urllib.request.Request(endpoint + "?" + params, headers={"User-Agent": "Mozilla/5.0"})
    for attempt in range(6):
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                payload = json.loads(response.read().decode("utf-8"))
            return "".join(part[0] for part in payload[0] if part and part[0])
        except Exception:
            if attempt == 5:
                raise
            time.sleep(min(30, 2 ** (attempt + 1)))


def fetch_opentdb_games(existing):
    """Top up the video-game category; OpenTriviaQA has fewer than 500 clean rows."""
    token_request = urllib.request.Request(
        "https://opentdb.com/api_token.php?command=request",
        headers={"User-Agent": "QuizPleaseQuestionPrep/1.0"},
    )
    with urllib.request.urlopen(token_request, timeout=30) as response:
        token_payload = json.loads(response.read().decode("utf-8"))
    if token_payload.get("response_code") != 0:
        raise RuntimeError("Open Trivia DB не выдал токен сессии.")
    token = token_payload["token"]
    seen = {norm(row["question"]) for row in existing}
    results = list(existing)
    calls = 0
    while len(results) < COUNT_PER_TOPIC + 50 and calls < 10:
        if calls:
            time.sleep(5.2)  # OpenTDB allows at most one request every five seconds.
        url = "https://opentdb.com/api.php?amount=50&category=15&type=multiple&encode=url3986&token=" + urllib.parse.quote(token)
        request = urllib.request.Request(url, headers={"User-Agent": "QuizPleaseQuestionPrep/1.0"})
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = json.loads(response.read().decode("utf-8"))
        calls += 1
        if payload.get("response_code") == 4:
            break
        if payload.get("response_code") != 0:
            raise RuntimeError(f"Open Trivia DB вернул код {payload.get('response_code')}.")
        for item in payload.get("results", []):
            question = clean(urllib.parse.unquote(item.get("question", "")))
            answer = clean(urllib.parse.unquote(item.get("correct_answer", "")))
            options = [clean(urllib.parse.unquote(value)) for value in item.get("incorrect_answers", [])]
            options.append(answer)
            key = norm(question)
            if key in seen or not question or not answer or len(options) != 4:
                continue
            seen.add(key)
            random.shuffle(options)
            results.append({"question": question, "options": options,
                            "answer": next(i for i, value in enumerate(options) if norm(value) == norm(answer)),
                            "multiline": False})
    return results


def candidates(category, text):
    found = parse_source(text)
    result, seen = [], set()
    for record in found:
        question = record["question"]
        key = norm(question)
        if key in seen or not 15 <= len(question) <= 400:
            continue
        if len(record["options"]) < 4 or len(record["options"]) > 8:
            continue
        if category == "music" and (record["multiline"] or LYRIC_MARKERS.search(question) or len(question) > 240):
            continue
        seen.add(key)
        result.append(record)
    return result


def should_keep_entity_options_in_english(category, record):
    """Keep proper names/titles in their source form instead of translating them."""
    prompt = ENTITY_PROMPTS.get(category)
    if not prompt or not prompt.search(record["question"]):
        return False
    answer = record["options"][record["answer"]].strip()
    if not answer or answer.casefold() in GENERIC_ANSWERS or not answer[0].isupper():
        return False
    words = re.findall(r"[A-Za-z][A-Za-z'’-]*", answer)
    if not words or re.match(r"^(?:\d|one\b|two\b|three\b|four\b|five\b|six\b|seven\b|eight\b|nine\b|ten\b|twenty[- ]\d)\s*", answer, re.I):
        return False
    title_tokens = sum(
        1 for word in words[1:]
        if word[0].isupper() and word.casefold() not in {"of", "the", "and", "in", "on", "for", "to", "a", "an", "at", "by", "from", "with"}
    )
    explicit_name = re.search(r"\b(name|called|who or what)\b", record["question"], re.I)
    return title_tokens > 0 or len(words) == 1 or bool(explicit_name)


def translate_records(records, category, cache):
    cache_keys = [f"{category}:{norm(record['question'])}" for record in records]
    missing = [(index, record) for index, record in enumerate(records)
               if cache_keys[index] not in cache or not cache[cache_keys[index]].get("question")
               or not cache[cache_keys[index]].get("answer")
               or not re.search(r"[А-Яа-яЁё]", cache[cache_keys[index]].get("question", ""))]
    batch_size = 8

    def translate_group(group):
        markers = []
        parts = []
        for index, record in group:
            qmark = f"ZXQ{index}QXZ"
            amark = f"ZXA{index}AXZ"
            markers.append((qmark, amark))
            parts.append(f"{qmark} {record['question']} {amark} {record['options'][record['answer']]}")
        result = google_translate(" ".join(parts))
        if not result or any(qmark not in result or amark not in result for qmark, amark in markers):
            if len(group) > 1:
                middle = len(group) // 2
                translate_group(group[:middle])
                translate_group(group[middle:])
                return
            raise RuntimeError(f"Переводчик не сохранил разделители для вопроса {group[0][0] + 1}.")
        for offset, (index, record) in enumerate(group):
            qmark, amark = markers[offset]
            next_qmark = markers[offset + 1][0] if offset + 1 < len(markers) else None
            section = result.split(qmark, 1)[1]
            question_ru, remainder = section.split(amark, 1)
            answer_ru = remainder.split(next_qmark, 1)[0] if next_qmark else remainder
            question_ru, answer_ru = clean(question_ru), clean(answer_ru)
            if not re.search(r"[А-Яа-яЁё]", question_ru):
                question_ru = clean(google_translate(record["question"]))
            if not answer_ru:
                answer_ru = clean(google_translate(record["options"][record["answer"]]))
                if answer_ru and question_ru.endswith(answer_ru):
                    question_ru = clean(question_ru[:-len(answer_ru)])
            cache[cache_keys[index]] = {"question": question_ru, "answer": answer_ru}
        TRANSLATION_CACHE.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")

    for start in range(0, len(missing), batch_size):
        group = missing[start:start + batch_size]
        translate_group(group)
        done = min(start + batch_size, len(missing))
        if done % 100 < batch_size or done == len(missing):
            print(f"  переведено {len(records) - len(missing) + done}/{len(records)}", flush=True)
        if done < len(missing):
            time.sleep(0.25)
    return [(cache[key]["question"], cache[key]["answer"]) for key in cache_keys]


def translate_options(records, category, option_cache):
    """Translate each source question's own answers so choices stay relevant."""
    cache_keys = [f"{category}:{norm(record['question'])}" for record in records]
    missing = [(index, record) for index, record in enumerate(records)
               if cache_keys[index] not in option_cache or len(option_cache[cache_keys[index]]) != len(record["options"])]
    batch_size = 4

    def translate_group(group):
        marker_rows = []
        parts = []
        for index, record in group:
            row_markers = []
            for option_index, option in enumerate(record["options"]):
                marker = f"ZXO{index}I{option_index}OXZ"
                row_markers.append(marker)
                parts.append(f"{marker} {option}")
            marker_rows.append((index, record, row_markers))
        result = google_translate(" ".join(parts))
        markers = [marker for _, _, row_markers in marker_rows for marker in row_markers]
        if not result or any(marker not in result for marker in markers):
            if len(group) > 1:
                middle = len(group) // 2
                translate_group(group[:middle])
                translate_group(group[middle:])
                return
            raise RuntimeError(f"Переводчик не сохранил варианты ответа для вопроса {group[0][0] + 1}.")
        for question_index, record, row_markers in marker_rows:
            options_ru = []
            for option_index, marker in enumerate(row_markers):
                next_marker = markers[markers.index(marker) + 1] if markers.index(marker) + 1 < len(markers) else None
                section = result.split(marker, 1)[1]
                value = section.split(next_marker, 1)[0] if next_marker else section
                value = clean(value)
                if not value:
                    value = clean(google_translate(record["options"][option_index]))
                options_ru.append(value)
            option_cache[cache_keys[question_index]] = options_ru
        OPTION_CACHE.write_text(json.dumps(option_cache, ensure_ascii=False), encoding="utf-8")

    for start in range(0, len(missing), batch_size):
        group = missing[start:start + batch_size]
        translate_group(group)
        done = min(start + batch_size, len(missing))
        if done % 100 < batch_size or done == len(missing):
            print(f"  переведено вариантов: {len(records) - len(missing) + done}/{len(records)}", flush=True)
        if done < len(missing):
            time.sleep(0.25)

    rows = []
    for index, record in enumerate(records):
        options_ru = option_cache[cache_keys[index]]
        if should_keep_entity_options_in_english(category, record):
            options_ru = record["options"]
        correct_index = record["answer"]
        correct_answer = options_ru[correct_index]
        wrong_options, seen = [], {norm(correct_answer)}
        for option_index, translated_option in enumerate(options_ru):
            if option_index == correct_index:
                continue
            candidate = translated_option
            if not candidate or norm(candidate) in seen:
                candidate = record["options"][option_index]
            if norm(candidate) not in seen:
                seen.add(norm(candidate))
                wrong_options.append(candidate)
        if len(wrong_options) < 3:
            raise RuntimeError(f"Не удалось подобрать 3 различных варианта к вопросу {index + 1} в теме {category}.")
        choices = random.sample(wrong_options, 3) + [correct_answer]
        random.shuffle(choices)
        rows.append({"question": "", "options": choices, "answer": choices.index(correct_answer)})
    return rows


def main():
    random.seed(20261210)
    count_only = "--count-only" in sys.argv
    PICKED_DIR.mkdir(parents=True, exist_ok=True)
    cache = {}
    if TRANSLATION_CACHE.exists():
        try:
            cache = json.loads(TRANSLATION_CACHE.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            cache = {}
    option_cache = {}
    if OPTION_CACHE.exists():
        try:
            option_cache = json.loads(OPTION_CACHE.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            option_cache = {}
    output = {"sources": [
        {"name": "OpenTriviaQA (uberspot)", "url": "https://github.com/uberspot/OpenTriviaQA"},
        {"name": "Open Trivia DB", "url": "https://opentdb.com/"},
    ], "license": "CC BY-SA 4.0 — https://creativecommons.org/licenses/by-sa/4.0/",
        "changes": "Вопросы и исходные варианты ответа переведены на русский.",
        "questions": {}}

    for category, url in SOURCES.items():
        print(f"Загружаю тему «{TITLES[category]}»…", flush=True)
        source_url, source_file = url
        local_source = WORK / source_file
        picked_file = PICKED_DIR / f"{category}.json"
        if not count_only and picked_file.exists():
            pool = json.loads(picked_file.read_text(encoding="utf-8"))
        else:
            try:
                source = local_source.read_text(encoding="utf-8", errors="replace") if local_source.exists() else download(source_url)
            except Exception as exc:
                raise SystemExit(f"Не удалось загрузить источник {category}: {exc}")
            pool = candidates(category, source)
            if category == "games" and not count_only and len(pool) < COUNT_PER_TOPIC + 50:
                print("Дополняю тему «Игры» из Open Trivia DB…", flush=True)
                try:
                    pool = fetch_opentdb_games(pool)
                except Exception as exc:
                    raise SystemExit(f"Не удалось дополнить тему «Игры» из Open Trivia DB: {exc}")
        if count_only:
            print(f"После очистки: {len(pool)} уникальных вопросов.", flush=True)
            continue
        if len(pool) < COUNT_PER_TOPIC:
            raise SystemExit(f"В теме «{TITLES[category]}» после очистки найдено только {len(pool)} вопросов; нужно {COUNT_PER_TOPIC}.")
        if not picked_file.exists():
            random.shuffle(pool)
            pool = pool[:min(len(pool), COUNT_PER_TOPIC + 75)]
            picked_file.write_text(json.dumps(pool, ensure_ascii=False), encoding="utf-8")
        print(f"Перевожу {len(pool)} вопросов…", flush=True)
        translated = translate_records(pool, category, cache)
        if len(translated) != len(pool) or any(not question or not answer for question, answer in translated):
            raise SystemExit(f"Перевод темы «{TITLES[category]}» вернул неполный результат.")

        selected = []
        seen_ru = set()
        for record, (question_ru, answer_ru) in zip(pool, translated):
            key = norm(question_ru)
            if not question_ru or not answer_ru or key in seen_ru:
                continue
            seen_ru.add(key)
            selected.append((record, question_ru))
            if len(selected) == COUNT_PER_TOPIC:
                break
        if len(selected) < COUNT_PER_TOPIC:
            raise SystemExit(f"После перевода в теме «{TITLES[category]}» осталось {len(selected)} уникальных вопросов; нужно {COUNT_PER_TOPIC}.")
        rows = translate_options([record for record, _ in selected], category, option_cache)
        for row, (_, question_ru) in zip(rows, selected):
            row["question"] = question_ru
        output["questions"][category] = rows
        print(f"Готово: {len(rows)} вопросов, формулировки уникальны.", flush=True)

    if count_only:
        return
    OUTPUT.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"База сохранена: {OUTPUT}", flush=True)


if __name__ == "__main__":
    main()
