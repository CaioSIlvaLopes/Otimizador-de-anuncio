"""Serviço determinístico de Diff Visual Palavra por Palavra usando difflib.SequenceMatcher (Item 31)."""
import difflib
import re
from typing import Any


class WordDiffResult(list):
    """
    Lista de segmentos {'kind': 'equal' | 'add' | 'del', 'text': '...'} que também expõe
    métricas agregadas (added_words, removed_words, unchanged_words) como atributos.
    """

    def __init__(
        self,
        segments: list[dict[str, str]],
        added_words: int = 0,
        removed_words: int = 0,
        unchanged_words: int = 0,
    ) -> None:
        super().__init__(segments)
        self.segments = segments
        self.added_words = added_words
        self.removed_words = removed_words
        self.unchanged_words = unchanged_words

    def as_dict(self) -> dict[str, Any]:
        """Retorna representação dicionário com segmentos e métricas."""
        return {
            "segments": list(self),
            "added_words": self.added_words,
            "removed_words": self.removed_words,
            "unchanged_words": self.unchanged_words,
        }


def _tokenize_preserving_whitespace(text: str) -> list[str]:
    """Divide o texto em tokens de palavras e blocos de espaço/quebra de linha."""
    if not text:
        return []
    return re.findall(r"\S+|\s+", str(text))


def _count_non_whitespace(tokens: list[str]) -> int:
    """Conta apenas tokens reais (não vazios após strip)."""
    return sum(1 for tok in tokens if tok.strip())


def build_word_diff(old_text: str, new_text: str) -> WordDiffResult:
    """
    Compara old_text e new_text palavra por palavra preservando espaços e quebras de linha.

    Retorna WordDiffResult (subclasse de list[dict]) onde cada item é:
      {"kind": "equal" | "add" | "del", "text": "..."}
    e possui os atributos .added_words, .removed_words e .unchanged_words.
    """
    old_tokens = _tokenize_preserving_whitespace(old_text or "")
    new_tokens = _tokenize_preserving_whitespace(new_text or "")

    matcher = difflib.SequenceMatcher(
        None,
        old_tokens,
        new_tokens,
        autojunk=False,
    )

    segments: list[dict[str, str]] = []
    added_words = 0
    removed_words = 0
    unchanged_words = 0

    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            chunk = old_tokens[i1:i2]
            text_val = "".join(chunk)
            if text_val:
                segments.append({"kind": "equal", "text": text_val})
                unchanged_words += _count_non_whitespace(chunk)
        elif tag == "delete":
            chunk = old_tokens[i1:i2]
            text_val = "".join(chunk)
            if text_val:
                segments.append({"kind": "del", "text": text_val})
                removed_words += _count_non_whitespace(chunk)
        elif tag == "insert":
            chunk = new_tokens[j1:j2]
            text_val = "".join(chunk)
            if text_val:
                segments.append({"kind": "add", "text": text_val})
                added_words += _count_non_whitespace(chunk)
        elif tag == "replace":
            del_chunk = old_tokens[i1:i2]
            add_chunk = new_tokens[j1:j2]
            del_text = "".join(del_chunk)
            add_text = "".join(add_chunk)
            if del_text:
                segments.append({"kind": "del", "text": del_text})
                removed_words += _count_non_whitespace(del_chunk)
            if add_text:
                segments.append({"kind": "add", "text": add_text})
                added_words += _count_non_whitespace(add_chunk)

    return WordDiffResult(
        segments=segments,
        added_words=added_words,
        removed_words=removed_words,
        unchanged_words=unchanged_words,
    )
