"""Compatibility entry point for existing OCR, policy and grouping validators."""
from ai_providers import DEFAULT_TIMEOUT, EXTRACTION_LOCK, MODEL
from ai_providers.privacy import FIELDS, SCHEMA, INSTRUCTIONS, IDENTIFIER_LABEL, IDENTIFIER_NUMBER, CLINICAL_LABEL, filtered_source
import ai_providers


def structured(data, schema, instructions, timeout=DEFAULT_TIMEOUT):
    return ai_providers.structured(data, schema, instructions, timeout)


def extract(text, kind, timeout=DEFAULT_TIMEOUT, patient_hint=""):
    try:
        source = filtered_source(text, patient_hint)
        from ai_providers.prompts import get_prompt
        task = "receipt" if kind == "receipt" else "prescription" if kind == "prescription" else "medical"
        return structured({"kind": kind, "source": source}, SCHEMA, get_prompt(task), timeout) if source else {}
    except Exception:
        return {}
