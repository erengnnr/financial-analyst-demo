"""Combine the stored embedding rank with literal financial terms and years."""

from collections import Counter, defaultdict
from math import log
import re
import unicodedata

from financial_analyst.documents import ReportChunk


_YEAR = re.compile(r"(?<![\w.,])(?:19|20|21)\d{2}(?!\w|[.,]\d)")
_STOP_WORDS = set("""
ve veya ile icin bu bir hangi ne nedir nelerdir neyi nedir neye kadar kadardir
kac kacmis yil yili yilinda yilindaki yilda tarihinde doneminde tutar tutari deger
degeri olarak tek istenen yaz yaziniz soyle var mi rapor raporda rapordaki gore
tl try lira lirasi bin milyon milyar sayfa donemde olan gibi aralik ocak
a an and are as at be for from how in is it of on or the to what when where which
described statement report
""".split())
_ALIASES = {
    "gelir": "hasılat", "geliri": "hasılat", "gelirler": "hasılat", "gelirleri": "hasılat",
    "hasilat": "hasılat", "hasilati": "hasılat", "revenue": "hasılat", "revenues": "hasılat",
    "satislar": "hasılat", "kar": "kâr", "kari": "kâr", "karinin": "kâr",
    "profit": "kâr", "faaliyeti": "faaliyet", "operating": "faaliyet",
    "consolidated": "konsolide",
}


def normalize_text(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.casefold().replace("ı", "i"))
    return "".join(char for char in text if not unicodedata.combining(char))


def _terms(text: str) -> set[str]:
    words = re.findall(r"[^\W\d_]+", normalize_text(text))
    return {_ALIASES.get(word, word) for word in words if len(word) > 1 and word not in _STOP_WORDS}


def rank_anchors(
    chunks: list[ReportChunk], question: str, similarities: list[float], limit: int = 4,
) -> list[int]:
    """Use rank fusion so cosine and keyword scores need no shared scale."""
    semantic = sorted(range(len(chunks)), key=lambda index: similarities[index], reverse=True)
    query_terms = _terms(question)
    if not query_terms:
        return semantic[:limit]
    query_years = set(_YEAR.findall(question))
    hits = []
    page_years: dict[int, set[str]] = defaultdict(set)
    frequencies: Counter[str] = Counter()
    for index, chunk in enumerate(chunks):
        terms = query_terms & _terms(chunk.text)
        if query_years:
            page_years[chunk.page_number].update(_YEAR.findall(chunk.text))
        if terms:
            frequencies.update(terms)
            hits.append((index, terms))
    if not hits:
        return semantic[:limit]

    weights = {
        term: 1 + log((len(chunks) + 1) / (count + 1)) for term, count in frequencies.items()
    }

    def lexical_score(hit: tuple[int, set[str]]) -> float:
        index, terms = hit
        relevance = sum(weights[term] for term in sorted(terms))
        year_match = query_years & page_years[chunks[index].page_number]
        return relevance + len(year_match)

    lexical = sorted(hits, key=lexical_score, reverse=True)
    fusion = {index: 1 / (20 + rank) for rank, index in enumerate(semantic, 1)}
    for rank, (index, _) in enumerate(lexical, 1):
        fusion[index] += 0.75 / (20 + rank)
    anchors = sorted(semantic, key=fusion.__getitem__, reverse=True)[:limit]
    if anchors and semantic[0] not in anchors:
        anchors[-1] = semantic[0]
    return anchors
