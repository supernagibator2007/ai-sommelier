"""Извлечение явных характеристик из русскоязычных описаний вин."""
import re

# Для каждого признака указаны формулировки слабой, средней и высокой интенсивности.
LEVELS = {
    "acidity": (r"кислотност\w*", "низк|слаб", "средн|умеренн", "высок|ярк|выраженн"),
    "tannin_intensity": (r"тан{1,2}ин\w*", "слаб|низк", "средн|умеренн", "мощн|высок|выраженн"),
    "body": (r"тел(?:о|ом|а)|вкус(?:ом)?", "л[её]гк", "средн", "полн|плотн"),
    "aroma_intensity": (r"аромат(?:ом)?", "слаб|л[её]гк", "умеренн|средн", "интенсивн|ярк|насыщенн"),
    "aftertaste_length": (r"послевкуси\w*|финиш\w*", "коротк|непродолжительн", "средн", "долг|длительн|продолжительн"),
    "perceived_sweetness": (r"сладост\w*", "л[её]гк|слаб", "умеренн|средн", "высок|выраженн"),
}
ENDING = r"(?:ий|ый|ое|ее|ие|ые|ая|яя|ой|ей|ую|юю|им|ым|ыми|ими|ого|его|ом|ем|их|ых)"
PATTERNS = {}
for key, (noun, low, medium, high) in LEVELS.items():
    degree = rf"(?:очень\s+)?(?:{low}|{medium}|{high}){ENDING}"
    pattern = rf"\b(?:({degree})\s+(?:{noun})|(?:{noun})\s+({degree}))\b"
    PATTERNS[key] = re.compile(pattern, re.I)

TEXTURE = re.compile(r"\b(?:мягк|бархат|шелковист|округл|гладк|шероховат|мелкозернист)\w*\s+тан{1,2}ин(?:ы|ами|ов|ом)?\b", re.I)
AGING = re.compile(r"\bвыдерж(?:к[аиу]|ивалось|ивался|ано|анное|ивается)\b[^.!?\n]{0,130}", re.I)
SECTION = re.compile(r"\b(аромат(?:е|ом|а|ы)?|букет\w*|вкус(?:е|ом|а|у)?|послевкуси\w*|финиш\w*)\b", re.I)
NOTE = re.compile(
    r"\b(?:вишн|черешн|малин|клубни[кч]|земляни[кч]|смородин|ежеви[кч]|черни[кч]|"
    r"клюкв|брусни[кч]|слив(?:а|ы|ой|у|ов)|ябло[кч]|груш|персик|абрикос|айв|ананас|"
    r"манго|банан|маракуй|дын[яи]|цитрус|лимон|лайм|грейпфрут|апельсин|мандарин|"
    r"ягод|фрукт|цветочн|цвет(?:ы|ов|ами)|роз(?:а|ы|ой|у)|фиалк|жасмин|акаци|"
    r"травян|мят[аыу]|эвкалипт|м[её]д(?:а|ом|ов\w*)?\b|орех|миндал|ванил|шоколад|кофе|"
    r"карамел|прян|специ[ияй]|пер(?:ец|ц)|кориц|гвоздик|табак|дуб(?:а|ом|ов\w*)?\b|"
    r"чернослив|сухофрукт|минеральн|сливочн|выпечк|бриош)\w*(?:[-‑]\w+)*\b", re.I
)


def negated(text, start):
    return re.search(r"\b(?:не|без|нет)(?:\s+\w+)?\s+$", text[max(0, start-24):start], re.I)


def extract_fast(text):
    result = {}
    for key, pattern in PATTERNS.items():
        values = {}
        for match in pattern.finditer(text):
            if negated(text, match.start()):
                continue
            words = (match[1] or match[2]).lower().split()
            score = next(i for i, stems in enumerate(LEVELS[key][1:], 2)
                         if re.fullmatch(f"(?:{stems}){ENDING}", words[-1]))
            if words[0] == "очень":
                score = {2: 1, 4: 5}.get(score, score)
            values[score] = match[0]
        if len(values) == 1:
            score, quote = values.popitem()
            result[key] = {"score": score, "evidence": quote}
    if "aftertaste_length" not in result:
        medium = re.search(r"\bпослевкуси\w* средней (?:длины|продолжительности)\b", text, re.I)
        if medium and not negated(text, medium.start()):
            result["aftertaste_length"] = {"score": 3, "evidence": medium[0]}
    for key, pattern in (("tannin_texture", TEXTURE), ("aging_text", AGING)):
        match = pattern.search(text)
        if match and not negated(text, match.start()):
            if key == "aging_text" and not re.search(r"боч|дуб|мес|год|лет|дн|стали|осадк|бутыл|ёмкост|емкост", match[0], re.I):
                continue
            result[key] = match[0].strip()
    for sentence in re.split(r"[.!?;\n]", text):
        parts = SECTION.split(sentence)
        for label, fragment in zip(parts[1::2], parts[2::2]):
            label = label.lower()
            key = "taste_tags" if label.startswith("вкус") else (
                "aftertaste_tags" if label.startswith(("послевкус", "финиш")) else "aroma_tags")
            tags = result.get(key, [])
            for note in NOTE.finditer(fragment):
                word = note[0].lower()
                if len(tags) < 6 and word not in tags and not negated(fragment, note.start()):
                    tags.append(word)
            if tags:
                result[key] = tags
    return result
