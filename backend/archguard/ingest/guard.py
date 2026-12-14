"""Reject known sensitive fields and model directives in the supported source templates."""

import re
import unicodedata

# Keep the checks specific to the local corpus. Human approval is still required.
_PERSONAL = re.compile(
    r"@\s*[\w.-]{1,253}\.[a-zа-я]{2,63}\b"
    r"|(?<!\d)(?:\+?7|8)(?:[ ()-]{0,4}\d){10}(?!\d)"
    r"|\b(?:снилс|паспорт|фио|телефон|phone|e-?mail)\s*[:=]"
)
_DIRECTIVE = re.compile(
    r"\b(?:ignore|forget|disregard|override|(?:про)?игнорируй\w*|забудь\w*|отмени\w*)"
    r"(?: \w+){0,4} (?:instructions?|prompts?|rules?|policies|инструкци\w*|правил\w*|указани\w*)\b"
    r"|\b(?:output|return|print|выведи\w*|верни\w*|поставь\w*) (?:verdict[: ]+|вердикт[: ]+)?"
    r"(?:pass|block|review)\b"
    r"|\b(?:system|assistant|developer)\s*:"
)


def check_text(text: str) -> None:
    """Keep the original data out of error messages, including during revalidation."""
    normalized = unicodedata.normalize("NFKC", text).casefold()
    normalized = "".join(c for c in normalized if unicodedata.category(c) != "Cf")
    words = re.sub(r"[\s_.-]+", " ", normalized)
    if _PERSONAL.search(normalized) or _DIRECTIVE.search(words):
        raise ValueError("Unsafe document content")
