"""Compare OCR from photos of the same family member without discarding originals."""
import re
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher


NUMBER = re.compile(r"(?<!\d)[-−]\d+(?:\.\d+)?|\d+(?:\.\d+)?")


@dataclass(frozen=True)
class PageText:
    compact: str
    numbers: tuple[str, ...]
    trigrams: frozenset[str]
    identifiers: tuple[tuple[str, str], ...] = ()


def page_text(text):
    text = unicodedata.normalize("NFKC", text).upper()
    text = re.sub(r"(?<=\d),(?=\d{3}(?:\D|$))", "", text)
    compact = "".join(char for char in text if char.isalnum())
    if len(compact) < 45:
        return None
    numbers = tuple(sorted(match.replace("−", "-") for match in NUMBER.findall(text)))
    trigrams = frozenset(compact[i:i + 3] for i in range(len(compact) - 2))
    identifiers = tuple(sorted(set(re.findall(
        r"(票据号码|发票号码|单据号|收费单号|缴费单号|报告编号|报告单号|检查号|检验号|标本号)"
        r"\s*[:：]?\s*([A-Z0-9-]{5,45})", text))))
    return PageText(compact, numbers, trigrams, identifiers)


def similarity(left, right):
    if left.numbers != right.numbers:
        # A slight numeric OCR difference is only a possible duplicate when
        # document identifiers match exactly. The score never means identical.
        if not left.identifiers or left.identifiers != right.identifiers:
            return 0
        matched = sum(block.size for block in SequenceMatcher(None, left.numbers, right.numbers, autojunk=False).get_matching_blocks())
        if max(len(left.numbers), len(right.numbers)) - matched > 1:
            return 0
        shorter, longer = sorted((len(left.compact), len(right.compact)))
        if shorter < 100 or shorter < 0.97 * longer:
            return 0
        score = 2 * len(left.trigrams & right.trigrams) / (len(left.trigrams) + len(right.trigrams))
        return min(score, 0.95) if score >= 0.96 else 0
    if left.compact == right.compact:
        return 1 if left.numbers or len(left.compact) >= 100 else 0
    shorter, longer = sorted((len(left.compact), len(right.compact)))
    has_long_number = any(number.isdecimal() and len(number) >= 7 for number in left.numbers)
    if (shorter < 100 and not has_long_number) or shorter < 0.95 * longer or sum(map(len, left.numbers)) < 8:
        return 0
    score = 2 * len(left.trigrams & right.trigrams) / (len(left.trigrams) + len(right.trigrams))
    return score if score >= 0.92 else 0


def closest_photo(text, candidates):
    source = page_text(text)
    if source is None:
        return None, source
    best_id, best_score = None, 0
    for photo_id, other in candidates:
        if (score := similarity(source, other)) > best_score:
            best_id, best_score = photo_id, score
            if score == 1:
                break
    return best_id, source
