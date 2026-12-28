"""Zero-GPU deterministic BM25 sparse lexical encoder for Qdrant ``Modifier.IDF`` hybrid search.

Implements Section 4.2 of ``docs/specs/05-ingestion-and-rag.md`` with legal/technical compound
tokenization (e.g., ``Art. 37, § 6º`` -> ``art_37``, ``par_6``) and stable blake2b bucket hashing.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections import Counter

from scholia.ai.retrieval.protocol import SparseVectorData

DEFAULT_VOCAB_BUCKETS = 2_000_000
DEFAULT_BM25_K1 = 1.2
DEFAULT_BM25_B = 0.75
DEFAULT_BM25_AVG_LEN = 250.0

STOPWORDS: frozenset[str] = frozenset(
    {
        # Compact Portuguese stopwords
        "a",
        "ao",
        "aos",
        "as",
        "ate",
        "com",
        "como",
        "da",
        "das",
        "de",
        "do",
        "dos",
        "e",
        "em",
        "entre",
        "era",
        "essa",
        "esse",
        "esta",
        "este",
        "foi",
        "ha",
        "isso",
        "mas",
        "na",
        "nas",
        "no",
        "nos",
        "o",
        "os",
        "ou",
        "para",
        "pela",
        "pelas",
        "pelo",
        "pelos",
        "por",
        "qual",
        "que",
        "se",
        "sem",
        "ser",
        "seu",
        "seus",
        "sua",
        "suas",
        "tambem",
        "um",
        "uma",
        "umas",
        "uns",
        # Compact English stopwords
        "an",
        "and",
        "are",
        "at",
        "be",
        "by",
        "for",
        "from",
        "in",
        "is",
        "it",
        "of",
        "on",
        "or",
        "that",
        "the",
        "this",
        "to",
        "was",
        "with",
    }
)

_ARTICLE_RE = re.compile(r"\b(?:artigos?|arts?)\.?\s*(\d+[a-z]?)(?:[oº°])?\b", re.IGNORECASE)
_PARAGRAPH_RE = re.compile(r"(?:§+|paragrafos?)\s*(\d+)(?:[oº°])?", re.IGNORECASE)
_INCISO_RE = re.compile(r"\b(?:incisos?|inc)\.?\s*([ivxlcdm]+|\d+)\b", re.IGNORECASE)
_LAW_CODE_RE = re.compile(
    r"\b(lc|lei|rfc|ec|mp|cf|cpc|cpp|ctn|clt)\s*[-nº°./]*\s*(\d+(?:[./]\d+)*)\b"
)
_WORD_RE = re.compile(r"[a-z0-9]+(?:_[a-z0-9]+)*")


def _strip_accents_and_lower(text: str) -> str:
    """Normalize text with NFKC, strip diacritical marks, and lowercase."""
    normalized = unicodedata.normalize("NFKC", text)
    decomposed = unicodedata.normalize("NFKD", normalized)
    without_accents = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return without_accents.lower()


def tokenize_lexical(text: str) -> list[str]:
    """Tokenize text preserving legal citations, technical codes, and normalized words.

    Extracts compound tokens for articles (``art_37``), paragraphs (``par_6``), clauses
    (``inc_iv``), and normative codes (``lc_101_2000``, ``rfc_9457``) alongside standard
    alphanumeric tokens after removing compact PT-BR/EN stopwords.

    Args:
        text (str): Raw text from a document chunk, syllabus topic, question, or search query.

    Returns:
        list[str]: Ordered list of normalized lexical tokens (may contain duplicates for TF).
    """
    if not text or not text.strip():
        return []

    lowered = _strip_accents_and_lower(text)
    tokens: list[str] = []

    for match in _ARTICLE_RE.finditer(lowered):
        tokens.append(f"art_{match.group(1)}")

    for match in _PARAGRAPH_RE.finditer(lowered):
        tokens.append(f"par_{match.group(1)}")

    for match in _INCISO_RE.finditer(lowered):
        tokens.append(f"inc_{match.group(1)}")

    for match in _LAW_CODE_RE.finditer(lowered):
        prefix = match.group(1)
        code = re.sub(r"[./]+", "_", match.group(2))
        tokens.append(f"{prefix}_{code}")

    for word in _WORD_RE.findall(lowered):
        if word in STOPWORDS:
            continue
        if len(word) == 1 and not word.isdigit():
            continue
        tokens.append(word)

    return tokens


def hash_term_to_bucket(term: str, *, num_buckets: int = DEFAULT_VOCAB_BUCKETS) -> int:
    """Map a normalized lexical token to a deterministic non-negative Qdrant sparse index.

    Args:
        term (str): Normalized lexical token.
        num_buckets (int, optional): Hash space modulus. Defaults to ``2_000_000``.

    Returns:
        int: Stable bucket index in ``[0, num_buckets - 1]``.
    """
    digest = hashlib.blake2b(term.encode("utf-8"), digest_size=4).digest()
    return int.from_bytes(digest, "big") % num_buckets


class SparseBM25Encoder:
    """Deterministic zero-RAM-vocabulary BM25 TF sparse encoder paired with Qdrant ``Modifier.IDF``.

    Attributes:
        num_buckets (int): Sparse feature hashing space size.
        k1 (float): BM25 term-frequency saturation parameter.
        b (float): BM25 document-length normalization parameter.
        avg_len (float): Reference average document token length.
    """

    def __init__(
        self,
        *,
        num_buckets: int = DEFAULT_VOCAB_BUCKETS,
        k1: float = DEFAULT_BM25_K1,
        b: float = DEFAULT_BM25_B,
        avg_len: float = DEFAULT_BM25_AVG_LEN,
    ) -> None:
        """Initialize BM25 sparse weighting hyperparameters.

        Args:
            num_buckets (int, optional): Hash space size. Defaults to ``2_000_000``.
            k1 (float, optional): TF saturation factor. Defaults to ``1.2``.
            b (float, optional): Length normalization factor. Defaults to ``0.75``.
            avg_len (float, optional): Average document length in tokens. Defaults to ``250.0``.
        """
        self.num_buckets = num_buckets
        self.k1 = k1
        self.b = b
        self.avg_len = avg_len

    def encode_document(self, text: str) -> SparseVectorData:
        """Encode a document chunk, syllabus topic, or past question into a BM25 sparse vector.

        Args:
            text (str): Source text to encode.

        Returns:
            SparseVectorData: Sorted unique bucket indices and BM25 TF-saturated weights.
        """
        tokens = tokenize_lexical(text)
        if not tokens:
            return SparseVectorData(indices=[], values=[])

        doc_len = float(len(tokens))
        counts = Counter(tokens)
        weights_by_bucket: dict[int, float] = {}

        norm_denom_base = self.k1 * (1.0 - self.b + self.b * (doc_len / self.avg_len))
        for term, tf in counts.items():
            tf_float = float(tf)
            weight = (tf_float * (self.k1 + 1.0)) / (tf_float + norm_denom_base)
            bucket = hash_term_to_bucket(term, num_buckets=self.num_buckets)
            weights_by_bucket[bucket] = weights_by_bucket.get(bucket, 0.0) + weight

        sorted_items = sorted(weights_by_bucket.items(), key=lambda pair: pair[0])
        return SparseVectorData(
            indices=[idx for idx, _ in sorted_items],
            values=[val for _, val in sorted_items],
        )

    def encode_query(self, text: str) -> SparseVectorData:
        """Encode a retrieval query into a sparse vector without document-length dampening.

        Args:
            text (str): Search query text.

        Returns:
            SparseVectorData: Sorted unique bucket indices and query term weights.
        """
        tokens = tokenize_lexical(text)
        if not tokens:
            return SparseVectorData(indices=[], values=[])

        counts = Counter(tokens)
        weights_by_bucket: dict[int, float] = {}
        for term, tf in counts.items():
            tf_float = float(tf)
            weight = (tf_float * (self.k1 + 1.0)) / (tf_float + self.k1)
            bucket = hash_term_to_bucket(term, num_buckets=self.num_buckets)
            weights_by_bucket[bucket] = weights_by_bucket.get(bucket, 0.0) + weight

        sorted_items = sorted(weights_by_bucket.items(), key=lambda pair: pair[0])
        return SparseVectorData(
            indices=[idx for idx, _ in sorted_items],
            values=[val for _, val in sorted_items],
        )
