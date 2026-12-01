"""Bounded syntax repair only. Never invent fields, coerce types, or repair evidence."""
import ast
import json
import math
import re

LIMIT = 2 * 1024 * 1024

def _constant(_):
    raise ValueError('non-finite JSON number')



def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError('duplicate JSON key')
        result[key] = value
    return result


def _trailing_commas(raw):
    result, quote, escaped = [], None, False
    for index, char in enumerate(raw):
        if quote is None and char == ',':
            following = index + 1
            while following < len(raw) and raw[following].isspace():
                following += 1
            if following < len(raw) and raw[following] in '}]':
                continue
        result.append(char)
        if escaped:
            escaped = False
        elif char == "\\" and quote is not None:
            escaped = True
        elif quote is None and char in ("'", '"'):
            quote = char
        elif char == quote:
            quote = None
    return ''.join(result)


def parse_object(raw):
    if not isinstance(raw, str) or len(raw) > LIMIT:
        raise ValueError('invalid JSON response')
    raw = raw.strip().lstrip('\ufeff')
    fence = re.fullmatch(r'```(?:json)?\s*\n?([\s\S]*?)\n?```', raw, re.I)
    if fence:
        raw = fence.group(1).strip()
    try:
        value = json.loads(raw, object_pairs_hook=_pairs, parse_constant=_constant)
    except json.JSONDecodeError:
        # Permit explanatory text around exactly one JSON object, never multiple answers.
        start, end = raw.find('{'), raw.rfind('}')
        if start < 0 or end < start or any(c in raw[:start] + raw[end + 1:] for c in '{}[]'):
            raise ValueError('ambiguous JSON response') from None
        candidate = _trailing_commas(raw[start:end + 1])
        try:
            value = json.loads(candidate, object_pairs_hook=_pairs, parse_constant=_constant)
        except json.JSONDecodeError:
            # Literal single-quoted strings only; ast never executes code. Duplicate keys rejected.
            tree = ast.parse(candidate, mode='eval')
            for node in ast.walk(tree):
                if isinstance(node, ast.Dict):
                    keys = [ast.literal_eval(k) for k in node.keys]
                    if len(keys) != len(set(keys)):
                        raise ValueError('duplicate literal key')
            value = ast.literal_eval(tree)
    def finite(item):
        if isinstance(item, float) and not math.isfinite(item):
            raise ValueError('non-finite number')
        if isinstance(item, dict):
            for child in item.values():
                finite(child)
        elif isinstance(item, (list, tuple)):
            for child in item:
                finite(child)
    finite(value)
    if not isinstance(value, dict):
        raise ValueError('JSON object required')
    return value
