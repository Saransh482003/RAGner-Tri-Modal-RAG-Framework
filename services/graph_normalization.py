import math
import re
from collections import Counter, defaultdict
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from rapidfuzz import fuzz

STOPWORDS = frozenset("""
a an the and or nor but if then else of to in on at by for with from into onto over under about above below between
through during before after up down out off again further once is are was were be been being am do does did doing
done have has had having it its it's itself this that these those there here their theirs them they he him his she
her hers we us our ours you your yours i me my mine what which who whom whose when where why how all any both each
few more most other some such no not only own same so than too very can could should would will shall may might must
also as just via per vs versus etc e.g i.e within without across among amongst toward towards upon whether while
one ones s t
""".split())

QUERY_FILLER = frozenset("""
according specific specifically mentioned mention listed list described describe tell explain please currently
exact exactly kind kinds type types particular give show detail details information info regarding regard respect
document documents brochure based provided say says said much many does do done main key core primary overall
""".split())

GLOBAL_CUES = (
    "summar", "overview", "main theme", "key theme", "themes", "high level", "high-level", "big picture", "in general",
    "overall", "what is this document", "what are these documents", "tell me about", "describe the", "key takeaways",
    "key points", "main points", "highlights", "core philosophy", "landscape", "everything about",
)

PATH_CUES = ("connected", "connection between", "relationship between", "related to", "relate to", "link between",
             "in common", "relation between", "linked to")

_TOKEN_RE = re.compile(r"\$?[a-z0-9]+(?:[.,][0-9]+)*%?")
_QUOTES = str.maketrans({"\u2019": "'", "\u2018": "'", "\u201c": '"', "\u201d": '"', "\u2013": "-", "\u2014": "-"})
_LEADING_ARTICLES = re.compile(r"^(the|a|an)\s+", re.I)
_PAREN_ALIAS = re.compile(r"^(?P<long>.+?)\s*\((?P<short>[^()]{1,40})\)\s*$")
_DIGITS = re.compile(r"\d+(?:[.,]\d+)*")


def clean_name(name: str) -> str:
    """Trims whitespace/quotes/trailing punctuation from a raw entity surface form."""
    if not isinstance(name, str):
        name = str(name or "")
    name = name.translate(_QUOTES)
    name = re.sub(r"\s+", " ", name).strip()
    name = name.strip(" \"'`*#:;,.-")
    return name


_STEM_EXCEPTIONS = frozenset({"series", "species", "news", "analysis", "basis", "always", "towards", "business", "process",
                              "access", "success", "class", "gross", "loss", "less", "status", "campus", "bonus", "versus"})


def stem(token: str) -> str:
    if len(token) <= 3 or any(c.isdigit() for c in token) or token in _STEM_EXCEPTIONS:
        return token
    if token.endswith("ies") and len(token) > 4:
        return token[:-3] + "y"
    if token.endswith("sses"):
        return token[:-2]
    if token.endswith("s") and not token.endswith(("ss", "us", "is", "as")):
        return token[:-1]
    return token


def tokenize(text: str) -> List[str]:
    text = (text or "").translate(_QUOTES).lower()
    text = re.sub(r"'s\b", "", text)
    text = text.replace("'", "")
    return _TOKEN_RE.findall(text)


def content_tokens(text: str, drop_filler: bool = False) -> List[str]:
    out = []
    for tok in tokenize(text):
        if tok in STOPWORDS or (drop_filler and tok in QUERY_FILLER):
            continue
        if len(tok) == 1 and not tok.isdigit():
            continue
        out.append(stem(tok))
    return out


def normalize_entity_key(name: str) -> str:
    """Canonical comparison key: case/punctuation/possessive/plural-insensitive."""
    name = clean_name(name)
    name = _LEADING_ARTICLES.sub("", name)
    toks = [stem(t) for t in tokenize(name)]
    return " ".join(toks)


def digit_signature(name: str) -> Tuple[str, ...]:
    return tuple(_DIGITS.findall(name or ""))


def acronym_of(name: str) -> str:
    """Initials of a proper name ("Memorial Sloan Kettering" -> "MSK"); empty for descriptive phrases."""
    words = [w for w in re.split(r"[\s\-/&]+", clean_name(name)) if w]
    content = [w for w in words if w.lower() not in STOPWORDS]
    if len(content) < 2 or any(not w[0].isupper() for w in content if w[0].isalpha()):
        return ""
    return "".join(w[0] for w in content if w[0].isalpha()).upper()


def is_acronym(token: str) -> bool:
    return bool(re.fullmatch(r"[A-Z][A-Z0-9&]{1,7}s?", token or ""))


def split_parenthetical_alias(name: str) -> Tuple[str, Optional[str]]:
    """'Scaler Entrance Test (SET)' -> ('Scaler Entrance Test', 'SET')."""
    m = _PAREN_ALIAS.match(clean_name(name))
    if not m:
        return clean_name(name), None
    long_form, short = m.group("long").strip(), m.group("short").strip()
    if is_acronym(short) or acronym_of(long_form) == short.upper():
        return long_form, short
    if is_acronym(long_form.replace(" ", "")) and len(short.split()) >= 2:
        return short, long_form
    return clean_name(name), None


def name_aliases(name: str) -> List[str]:
    long_form, short = split_parenthetical_alias(name)
    aliases = []
    if short:
        aliases.extend([long_form, short])
    return [a for a in aliases if a and a != name]


def find_text_aliases(text: str) -> List[Tuple[str, str]]:
    """Finds 'Long Form (ACR)' definitions inside free text."""
    pairs = []
    for m in re.finditer(r"((?:[A-Z][\w&.\-]*\s+){1,7}[A-Z][\w&.\-]*)\s*\(([A-Z][A-Z0-9&\-]{1,9}s?)\)", text or ""):
        long_form, short = m.group(1).strip(), m.group(2).strip()
        words = [w for w in long_form.split() if w.lower() not in STOPWORDS]
        initials = "".join(w[0] for w in words).upper()
        short_core = short.rstrip("s")
        if short_core and (initials.endswith(short_core) or short_core in initials):
            k = len(short_core)
            trimmed = " ".join(words[-k:]) if len(words) > k and initials.endswith(short_core) else long_form
            pairs.append((trimmed, short))
    return pairs


def canonical_relation(relation: str, ontology: Optional[Sequence[str]] = None) -> str:
    rel = clean_name(relation or "").lower()
    rel = re.sub(r"[^a-z0-9]+", "_", rel).strip("_")
    rel = re.sub(r"_+", "_", rel)[:48] or "related_to"
    if ontology:
        if rel in ontology:
            return rel
        best, best_score = None, 0.0
        for cand in ontology:
            score = fuzz.ratio(rel, cand)
            if score > best_score:
                best, best_score = cand, score
        if best is not None and best_score >= 86:
            return best
    return rel


def relation_tokens(relation: str) -> List[str]:
    return content_tokens((relation or "").replace("_", " "))


def _better_canonical(a: str, b: str, counts: Dict[str, int], existing: set) -> str:
    def rank(x):
        return (x in existing, counts.get(x, 0), not x.islower(), -abs(len(x) - 24), x)
    return max(a, b, key=rank)


def resolve_entity_names(
    names: Iterable[str],
    existing: Iterable[str] = (),
    fuzzy_threshold: float = 93.0,
    alias_pairs: Iterable[Tuple[str, str]] = (),
) -> Tuple[Dict[str, str], Dict[str, List[str]]]:
    """
    Maps raw entity names to canonical names. Merges only on strong evidence:
    identical normalised key, parenthetical alias/acronym definitions and very high fuzzy similarity
    with identical numbers. Never merges by substring (that produced wrong hubs in the legacy graph).
    Returns (mapping raw->canonical, aliases canonical->[surface forms]).
    """
    existing = [clean_name(e) for e in existing if clean_name(e)]
    existing_set = set(existing)
    raw = [clean_name(n) for n in names if clean_name(n)]
    counts = Counter(raw)
    universe = list(dict.fromkeys(existing + raw))

    parent: Dict[str, str] = {n: n for n in universe}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra == rb:
            return
        keep = _better_canonical(ra, rb, counts, existing_set)
        drop = rb if keep == ra else ra
        parent[drop] = keep

    by_key = defaultdict(list)
    for n in universe:
        key = normalize_entity_key(n)
        if key:
            by_key[key].append(n)
    for group in by_key.values():
        for other in group[1:]:
            union(group[0], other)

    key_index = {k: v[0] for k, v in by_key.items()}
    for n in universe:
        long_form, short = split_parenthetical_alias(n)
        if not short:
            continue
        for form in (long_form, short):
            hit = key_index.get(normalize_entity_key(form))
            if hit and hit != n:
                union(n, hit)

    extra_aliases: Dict[str, List[str]] = defaultdict(list)
    for long_form, short in alias_pairs:
        a = key_index.get(normalize_entity_key(long_form))
        b = key_index.get(normalize_entity_key(short))
        if a and b:
            union(a, b)
        elif a:
            extra_aliases[a].append(clean_name(short))
        elif b:
            extra_aliases[b].append(clean_name(long_form))

    acr_index = defaultdict(list)
    for n in universe:
        a = acronym_of(n)
        if len(a) >= 3:
            acr_index[a].append(n)
    for n in universe:
        if is_acronym(n) and len(n.rstrip("s")) >= 3:
            cands = {find(c) for c in acr_index.get(n.rstrip("s").upper(), [])}
            if len(cands) == 1:
                union(n, cands.pop())

    by_first = defaultdict(list)
    for n in universe:
        toks = normalize_entity_key(n).split()
        if toks:
            by_first[toks[0]].append(n)
    for group in by_first.values():
        if len(group) < 2:
            continue
        for i, a in enumerate(group):
            ka = normalize_entity_key(a)
            for b in group[i + 1:]:
                if find(a) == find(b):
                    continue
                kb = normalize_entity_key(b)
                if min(len(ka), len(kb)) < 8 or digit_signature(a) != digit_signature(b):
                    continue
                if fuzz.token_sort_ratio(ka, kb) >= fuzzy_threshold:
                    union(a, b)

    mapping = {n: find(n) for n in universe}
    aliases: Dict[str, List[str]] = defaultdict(list)
    for n, canon in mapping.items():
        if n != canon and n not in aliases[canon]:
            aliases[canon].append(n)
        for extra in name_aliases(n) + extra_aliases.get(n, []):
            if extra not in aliases[canon] and extra != canon:
                aliases[canon].append(extra)
    return mapping, {k: v for k, v in aliases.items() if v}


def anchor_heads(name: str, with_kind: bool = False) -> List:
    """
    Proper-noun heads embedded in descriptive entity names, e.g. "Straive's AI-powered omnichannel CX solutions"
    -> ["Straive"], "MSK iHub teams" -> ["MSK"]. Used to re-attach phrase-like nodes to their organisation hub.
    With `with_kind=True` returns (head, "possessive" | "leading") tuples.
    """
    cleaned = clean_name(name).translate(_QUOTES)
    heads = []
    m = re.match(r"^([A-Z][\w.&\-]*(?:\s+[A-Z][\w.&\-]*){0,3})'s?\s+\S", cleaned)
    if m:
        heads.append((m.group(1), "possessive"))
    elif " " in cleaned:
        first = cleaned.split(" ")[0].strip(",;:")
        if first and (is_acronym(first) or (first[:1].isupper() and first[1:].isalpha() and first[1:].islower() and len(first) >= 4)):
            heads.append((first, "leading"))
    heads = [(h, k) for h, k in heads if h.lower() not in STOPWORDS and h.lower() not in GENERIC_HEADS]
    return heads if with_kind else [h for h, _ in heads]


GENERIC_HEADS = frozenset("""
ai ml data the this our their its new global real advanced senior junior ex former key core total diluted non gross
operating net other customer enterprise agentic generative machine deep digital smart cloud industry industrial
""".split())


def with_bigrams(tokens: Sequence[str]) -> List[str]:
    return list(tokens) + [f"{a}_{b}" for a, b in zip(tokens, tokens[1:])]


class BM25:
    """Small Okapi BM25 scorer over pre-tokenised documents."""

    def __init__(self, docs_tokens: List[List[str]], k1: float = 1.4, b: float = 0.7):
        self.k1, self.b = k1, b
        self.docs = [Counter(toks) for toks in docs_tokens]
        self.lens = [len(toks) for toks in docs_tokens]
        self.avg = (sum(self.lens) / len(self.lens)) if self.lens else 0.0
        df = Counter()
        for c in self.docs:
            df.update(c.keys())
        n = len(self.docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def score(self, query_tokens: Sequence[str], idx: int) -> float:
        doc, dl = self.docs[idx], self.lens[idx]
        s = 0.0
        for t in set(query_tokens):
            f = doc.get(t)
            if not f:
                continue
            denom = f + self.k1 * (1 - self.b + self.b * dl / (self.avg or 1))
            s += self.idf.get(t, 0.0) * f * (self.k1 + 1) / denom
        return s

    def coverage(self, query_tokens: Sequence[str], idx: int) -> float:
        terms = set(query_tokens)
        total = sum(self.idf.get(t, 0.0) for t in terms)
        if total <= 0:
            return 0.0
        doc = self.docs[idx]
        return sum(self.idf.get(t, 0.0) for t in terms if t in doc) / total

    def scores(self, query_tokens: Sequence[str]) -> List[float]:
        return [self.score(query_tokens, i) for i in range(len(self.docs))]
