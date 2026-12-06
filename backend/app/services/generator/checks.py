"""The code checks that keep a generated proposal honest, ported from PAPER-AID (`app/proposals/evidence.py`). Code
measures; the reviewer model judges in context. What code finds here is always sent back for repair, and what is still
wrong after repair is either removed (an untraceable citation) or reported to the student as a warning.

- A citation is only a token for evidence PaperAid read and confirmed (⟦E1a2b3c⟧); a typed citation, an unknown token
  or a narrative token (PaperAid Pro prints citations after the clause) is a problem.
- A figure must come from the evidence cited in the same paragraph, or from the student's own plan and inputs, in the
  same unit; years, small counts and the document's own section numbers are not statistics.
- The planned study is written in the future tense.
- A gap is never stated as "no study exists": a search cannot show that."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass

TOKEN = re.compile(r"⟦(E[0-9a-f]{6})(\|n)?⟧")
ANY_TOKEN = re.compile(r"⟦[^⟧]*⟧")
TYPED_CITATION = re.compile(
    r"\([A-Z][^()]{0,80}?,\s*(?:19|20)\d{2}[a-z]?(?:,\s*p+\.\s*\d+)?\)|\b[A-Z][A-Za-z'’-]+(?:\s+et\s+al\.)?\s+\((?:19|20)\d{2}[a-z]?\)"
)
FIGURE = re.compile(r"(?<![\w.])[-+−]?\d{1,3}(?:,\d{3})+(?:\.\d+)?%?|(?<![\w.])[-+−]?\d+(?:\.\d+)?%?")
# The proposal's own study described as done: wrong in every chapter of a proposal.
PAST_SELF = re.compile(
    r"\b(?:this|the present|the current|the proposed) (?:study|research) "
    r"(?:was|were|found|used|employed|collected|showed|revealed|established|adopted)\b",
    re.I,
)
# Methods in the past tense: wrong where the planned study is described, right when a review reports earlier studies.
PAST_METHOD = re.compile(
    r"\bdata (?:was|were) (?:collected|analysed|analyzed|gathered|obtained|coded|entered)\b"
    r"|\b(?:respondents|participants|interviewees) were (?:selected|sampled|interviewed|recruited|asked)\b"
    r"|\bthe researcher (?:used|collected|administered|obtained|sought|selected|interviewed)\b",
    re.I,
)
# A quotation of four words or more: it must be the cited source's own words.
QUOTATION = re.compile(r"[\"“]([^\"“”]{12,400})[\"”]")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9⟦\"“(])")
# "Section 1.9", "Table 3.2", "Chapter 2": numbers that point inside the document, not statistics.
REFERENCE = re.compile(
    r"\b(?:sections?|sub-?sections?|chapters?|tables?|figures?|appendix|appendices|annex(?:es)?|equations?|objectives?|"
    r"questions?|hypothes[ie]s|steps?|phases?|pages?|items?|§)\s*(?:\d+(?:\.\d+)*|[A-Z])"
    r"(?:\s*(?:and|to|–|-)\s*\d+(?:\.\d+)*)?",
    re.IGNORECASE,
)
_UNIT_AFTER = re.compile(
    r"\s?(percentage points?|pp|per\s?cent|days?|weeks?|months?|years?|hours?|minutes?|mg|kg|g|ml|cm|mm|km|times|fold|"
    r"ugx|kes|tzs|usd|eur|gbp|shillings?|dollars?|euros?|pounds?)\b",
    re.IGNORECASE,
)
_UNIT_BEFORE = re.compile(r"(us\$|\$|usd|ugx|ushs?|kes|ksh|tzs|€|eur|£|gbp)\s?$", re.IGNORECASE)
_UNIT_NAMES = {
    "percentage point": "pp", "percentage points": "pp", "per cent": "%", "percent": "%", "day": "days",
    "week": "weeks", "month": "months", "year": "years", "hour": "hours", "minute": "minutes", "fold": "times",
    "us$": "usd", "$": "usd", "dollar": "usd", "dollars": "usd", "ush": "ugx", "ushs": "ugx", "shilling": "shillings",
    "ksh": "kes", "€": "eur", "euro": "eur", "euros": "eur", "£": "gbp", "pound": "gbp", "pounds": "gbp",
}  # fmt: skip
_PER_CENT = re.compile(r"(?<=\d)\s?(?:per\s?cent|percent)\b", re.IGNORECASE)
_KIND = r"(?:prior\s+|previous\s+|existing\s+|known\s+|published\s+|empirical\s+)?"
ABSOLUTE_GAP = re.compile(
    r"\b(?:uninvestigated|unstudied|unresearched"
    r"|(?:has|have|had)\s+(?:never|not yet|yet to)\s+(?:been\s+|be\s+)?(?:studied|investigated|researched)"
    rf"|no\s+{_KIND}(?:study|studies|research|evidence|literature)\s+(?:has|have|exists?|is available|are available)"
    rf"|there\s+(?:is|are|exists?)\s+no\s+{_KIND}(?:(?:study|studies|research|literature)\s+(?:on|about|into|that|which"
    r"|examining|addressing|available|regarding|concerning|to date)"
    r"|evidence\s+(?:on|about|regarding|concerning))"
    r"|(?:evidence|research|studies|literature)\b[^.;!?]{0,80}?\b(?:completely|entirely|totally|wholly|altogether)\s+"
    r"(?:lacking|absent|missing))\b",
    re.I,
)
_HEDGED = re.compile(r"\b(?:largely|relatively|comparatively|mostly|somewhat|partly|little)\s+$", re.I)


@dataclass(frozen=True)
class Evidence:
    """What the checks need of an evidence item."""

    id: str
    statement: str
    passage: str


def cited_ids(text: str) -> list[str]:
    return [m.group(1) for m in TOKEN.finditer(text)]


def citation_problems(text: str, usable: set[str]) -> list[str]:
    problems = []
    for token in ANY_TOKEN.findall(text):
        match = TOKEN.fullmatch(token)
        if match is None:
            problems.append(f"{token} is not a valid citation token.")
        elif match.group(1) not in usable:
            problems.append(f"{token} cites evidence that is not in the confirmed evidence library.")
        elif match.group(2):
            problems.append(
                f"{token} makes an author the subject of the sentence; rewrite so the citation follows the clause."
            )
    for typed in TYPED_CITATION.findall(ANY_TOKEN.sub(" ", text)):
        problems.append(f"'{typed}' is a citation typed by hand; cite only with evidence tokens.")
    return problems


def _quantity_key(value: str) -> str:
    """Equivalent decimal spelling, preserving sign and percent units. No rounding."""
    percent = "%" if value.endswith("%") else ""
    raw = value.removesuffix("%").replace("−", "-").lstrip("+")
    sign = "-" if raw.startswith("-") else ""
    whole, _, fraction = raw.lstrip("-").partition(".")
    whole, fraction = whole.lstrip("0") or "0", fraction.rstrip("0")
    return sign + whole + ("." + fraction if fraction else "") + percent


def _plain_figure(figure: str) -> bool:
    """Years, small counts and section numbers are not statistics that need a source."""
    value = figure.rstrip("%")
    if value.startswith(("-", "−")) or figure.endswith("%"):
        return False
    try:
        number = float(value)
    except ValueError:
        return True
    if "." not in value and 1900 <= number <= 2100:
        return True
    return number <= 12 and number == int(number)


def _unit_of(text: str, match: re.Match[str]) -> str:
    after = _UNIT_AFTER.match(text, match.end())
    before = _UNIT_BEFORE.search(text[max(0, match.start() - 6) : match.start()])
    raw = (after.group(1) if after else before.group(1) if before else "").lower()
    raw = re.sub(r"\s+", " ", raw)
    return _UNIT_NAMES.get(raw, raw)


def _figure_units(text: str) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for match in FIGURE.finditer(text):
        out.setdefault(_quantity_key(match.group(0).replace(",", "")), set()).add(_unit_of(text, match))
    return out


def _percent(text: str) -> str:
    return _PER_CENT.sub("%", text)


NOT_IN_SOURCES = "is not in the evidence cited in this paragraph or in your own figures."


def figure_problems(
    paragraph: str,
    library: Mapping[str, Evidence],
    allowed_text: str,
    *,
    context: str | None = None,
    missing_note: str = NOT_IN_SOURCES,
) -> list[str]:
    """Figures must come from the source's own words in the evidence cited in the same paragraph (`context`, default
    the paragraph itself), or from the student's own figures and the calculated sample (`allowed_text`), and in the
    same unit ("12 days" never licenses "12 months"). A model's statement about a source is never a source of
    figures: only its passage is (audit RG05)."""
    paragraph, allowed_text = _percent(paragraph), _percent(allowed_text)
    cited = [library[i] for i in cited_ids(context if context is not None else paragraph) if i in library]
    sources = _percent(" ".join([allowed_text, *(item.passage for item in cited)]))
    quantities = {_quantity_key(f.replace(",", "")) for f in FIGURE.findall(sources)}
    known_units = _figure_units(sources)
    text = REFERENCE.sub(" ", ANY_TOKEN.sub(" ", paragraph))
    problems: list[str] = []
    for match in FIGURE.finditer(text):
        figure = match.group(0).replace(",", "")
        key, unit = _quantity_key(figure), _unit_of(text, match)
        if not unit and _plain_figure(figure):
            continue  # a year or a small count, written bare
        if key not in quantities:
            shown = f"{figure} {unit}".strip()
            problems.append(f"The figure {shown} {missing_note}")
            continue
        explicit = known_units.get(key, set()) - {""}
        if unit and explicit and unit not in explicit:
            problems.append(
                f"The figure {figure} {unit} is in the cited evidence only as {figure} {' or '.join(sorted(explicit))}."
            )
    return list(dict.fromkeys(problems))


def tense_problems(text: str, *, planned_study: bool = True) -> list[str]:
    """The study described as done. `planned_study`: the passage describes what the study will do, so past-tense
    methods are wrong too; elsewhere only the study's own findings in the past tense are."""
    found = [*PAST_SELF.finditer(text), *(PAST_METHOD.finditer(text) if planned_study else [])]
    return [f"'{m.group(0)}' describes the planned study as already done; use the future tense." for m in found]


def quote_problems(paragraph: str, library: Mapping[str, Evidence], *, context: str | None = None) -> list[str]:
    """A quotation must be copied from the passage of evidence cited with it (PAPER-AID's quotation check)."""
    cited = [library[i] for i in cited_ids(context if context is not None else paragraph) if i in library]
    sources = " ".join(_squash(item.passage) for item in cited)
    problems = []
    for match in QUOTATION.finditer(ANY_TOKEN.sub(" ", paragraph)):
        quoted = match.group(1)
        if len(quoted.split()) >= 4 and _squash(quoted) not in sources:
            problems.append(f'The quotation "{quoted[:60]}" is not the cited source\'s own words.')
    return problems


def _squash(text: str) -> str:
    return re.sub(r"[^\w%]+", " ", text).strip().casefold()


def gap_problems(text: str) -> list[str]:
    problems = []
    for match in ABSOLUTE_GAP.finditer(text):
        if _HEDGED.search(text[max(0, match.start() - 30) : match.start()]):
            continue  # "remains largely unstudied" is a limit, not an absolute
        problems.append(
            f"'{match.group(0)}' states that research does not exist; state it as a limit of the evidence found."
        )
    return problems


def paragraph_problems(
    text: str, library: Mapping[str, Evidence], allowed_text: str, *, planned_study: bool, context: str | None = None
) -> list[str]:
    """Every code problem in a paragraph (or one of its sentences, with the paragraph as `context` for citations)."""
    return [
        *citation_problems(text, set(library)),
        *figure_problems(text, library, allowed_text, context=context),
        *quote_problems(text, library, context=context),
        *gap_problems(text),
        *tense_problems(text, planned_study=planned_study),
        *uncited_claim_problems(text, planned_study=planned_study),
    ]


def section_problems(
    paragraphs: list[str], library: Mapping[str, Evidence], allowed_text: str, *, planned_study: bool
) -> list[str]:
    """Every code problem in a section, in paragraph order. `planned_study`: the section describes what the study
    will do (Chapter Three, and the planning parts of Chapter One), so past-tense methods are problems too."""
    problems: list[str] = []
    for paragraph in paragraphs:
        problems += paragraph_problems(paragraph, library, allowed_text, planned_study=planned_study)
    return list(dict.fromkeys(problems))


def table_problems(
    caption: str, rows: list[list[str]], library: Mapping[str, Evidence], allowed_text: str
) -> list[str]:
    """A table's caption and cells follow the same rules as prose (audit RG05): no untraceable figure, citation or
    absolute gap. Tables carry no citations, so their figures must be the student's own or the calculated sample."""
    problems: list[str] = []
    for text in [caption, *(cell for row in rows for cell in row)]:
        if text.strip():
            problems += [*citation_problems(text, set(library)), *figure_problems(text, library, allowed_text)]
            # A cell cannot cite, so a cell reporting research or an effect can never be checked (re-audit S05).
            problems += [*gap_problems(text), *uncited_claim_problems(text, planned_study=False)]
    return [f"In the table: {p}" for p in dict.fromkeys(problems)]


def sentences(paragraph: str) -> list[str]:
    return [s for s in _SENTENCE_END.split(paragraph.strip()) if s.strip()]


def without_failing_sentences(
    paragraph: str, library: Mapping[str, Evidence], allowed_text: str, *, planned_study: bool
) -> tuple[str, int]:
    """Last resort after every repair (audit RG05): the sentences that still break a code rule are removed, the rest
    of the paragraph is kept. Returns the paragraph and how many sentences were removed."""
    kept, removed = [], 0
    for sentence in sentences(paragraph):
        if paragraph_problems(sentence, library, allowed_text, planned_study=planned_study, context=paragraph):
            removed += 1
            continue
        kept.append(sentence)
    return " ".join(kept), removed


# ------------------------------------------------------------------------- claims that need a source (re-audit S05/S06)
# A sentence reporting what research found ("Previous studies showed ...", "Evidence suggests ...").
FINDING = re.compile(
    r"\b(?:stud(?:y|ies)|research(?:ers)?|evidence|trials?|surveys?|reviews?|meta-analys[ie]s|literature|authors?|"
    r"scholars?|data|findings?|reports?|it\s+is\s+(?:known|well\s+established|widely\s+reported))\b[^.?!]{0,80}?"
    r"\b(?:found|finds?|show(?:s|ed|n)?|report(?:s|ed)?|demonstrat\w*|reveal\w*|indicat\w*|suggest(?:s|ed)?|"
    r"conclud\w*|confirm\w*|establish\w*|document\w*|observ\w*|note[sd]?|that)\b",
    re.I,
)
# A sentence asserting an empirical effect or comparison ("Shorter forms doubled participation.").
EMPIRICAL = re.compile(
    r"\b(?:doubl|tripl|halv|quadrupl)(?:ed|es|ing)\b"
    r"|\b(?:increased|decreased|reduced|improved|raised|lowered|boosted|caused|predicted|outperformed|"
    r"prevented|accelerated|hindered)\b"
    r"|\b(?:was|were|is|are)\s+(?:(?:significantly|strongly|positively|negatively|inversely|consistently)\s+)?"
    r"(?:associated|correlated)\b"
    r"|\b(?:was|were)\s+(?:(?:significantly|much|far|slightly)\s+)?(?:higher|lower|greater|smaller|more|less|better|"
    r"worse|faster|slower)\b"
    r"|\b(?:more|less)\s+likely\b|\bled\s+to\b|\bresulted\s+in\b|\b(?:is|are)\s+known\s+to\b",
    re.I,
)
# The student's own planned study, or a statement about the future: not a report of published research.
OWN_OR_FUTURE = re.compile(
    r"\b(?:this|the\s+present|the\s+current|the\s+proposed|our)\s+(?:study|research|proposal|project)\b"
    r"|\b(?:will|would|shall|could|may|might|should|aims?\s+to|seeks?\s+to|intends?\s+to)\b",
    re.I,
)


def reports_research(sentence: str, *, empirical: bool = True) -> bool:
    """Whether a sentence states what research found or an empirical effect, so it needs a source. `empirical=False`
    checks only explicit reports of findings (sections describing the planned study)."""
    text = ANY_TOKEN.sub(" ", sentence)
    if OWN_OR_FUTURE.search(text):
        return False
    return bool(FINDING.search(text) or (empirical and EMPIRICAL.search(text)))


def uncited_claim_problems(text: str, *, planned_study: bool) -> list[str]:
    """Sentences that report research or an empirical effect without citing evidence (re-audit S05). Such a sentence
    cannot be checked against any source, so it is never delivered."""
    return [
        f"'{sentence.strip()[:80]}' reports research or an effect without citing evidence; cite it or remove it."
        for sentence in sentences(text)
        if not cited_ids(sentence) and reports_research(sentence, empirical=not planned_study)
    ]


def without_untraceable(paragraph: str, usable: set[str]) -> tuple[str, int]:
    """Last resort after repair (re-audit S05): a sentence citing evidence that is not usable, or carrying a citation
    typed by hand, is removed whole. Removing only its marker would turn an unsupported claim into uncited prose. A
    narrative token keeps its evidence and becomes a parenthetical one. Returns the text and how many sentences were
    removed."""
    kept, removed = [], 0
    for sentence in sentences(paragraph):
        tokens = [TOKEN.fullmatch(t) for t in ANY_TOKEN.findall(sentence)]
        if any(t is None or t.group(1) not in usable for t in tokens) or TYPED_CITATION.search(
            ANY_TOKEN.sub(" ", sentence)
        ):
            removed += 1
            continue
        kept.append(ANY_TOKEN.sub(lambda m: m.group(0).replace("|n", ""), sentence))
    return " ".join(kept), removed


def strip_untraceable(paragraph: str, usable: set[str]) -> str:
    """Last resort after repair: remove tokens for evidence that is not usable and citations typed by hand. A
    narrative token keeps its evidence and becomes a parenthetical one."""

    def token(match: re.Match[str]) -> str:
        found = TOKEN.fullmatch(match.group(0))
        return f"⟦{found.group(1)}⟧" if found and found.group(1) in usable else ""

    cleaned = ANY_TOKEN.sub(token, paragraph)
    cleaned = TYPED_CITATION.sub("", cleaned)
    return re.sub(r"\s+([.,;:])", r"\1", re.sub(r"\s{2,}", " ", cleaned)).strip()
