"""Step 2 S5: deterministic check that an extracted value is supported by its own verbatim quote.

The merge already checks that the quote occurs in the source text. This module checks the value against the
quote, so a value that carries facts from elsewhere (or from nowhere) is not passed on as if the quote proved it:

  numbers     every number in the value (with its unit, if any) must occur in the quote
  entities    acronyms, mixed-case names, letter-digit tokens and URLs in the value must occur in the quote,
              literally (case, hyphens and spaces ignored), as a known expansion (OCTA = optical coherence
              tomography angiography, 3D = three-dimensional ...) or, for 4+ letters, as the initials of
              consecutive Capitalised quote words
  categories  for a field whose protocol definition lists options ("OCTA / D-OCT / capillaroscopy / other"),
              every option the value names must be supported by the quote

Text the extractor wrote about what the source does NOT say ("(not OCTA)", "sizes not given in abstract",
"no numeric values in abstract") is removed before the checks: it is a note, not a claim.

check(field, value, quote, categories) -> (ok, reason)
"""
from __future__ import annotations

import re

NUMBER_WORDS = {"one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6", "seven": "7",
                "eight": "8", "nine": "9", "ten": "10", "eleven": "11", "twelve": "12", "fifteen": "15",
                "thirteen": "13", "fourteen": "14", "sixteen": "16", "seventeen": "17", "eighteen": "18",
                "nineteen": "19", "twenty": "20", "thirty": "30", "forty": "40", "fifty": "50", "sixty": "60",
                "seventy": "70", "eighty": "80", "ninety": "90", "hundred": "100", "single": "1",
                "both": "2", "pair": "2", "twice": "2", "dozen": "12"}
UNITS = {"mm", "cm", "nm", "um", "µm", "μm", "m", "s", "ms", "min", "h", "hz", "khz", "mhz", "db", "px", "pixels",
         "voxels", "%", "deg", "°", "mw", "ghz", "years", "months", "weeks", "days"}
# a unit and the spellings that state it ("45°" = "45 degrees"; "5 years" = "five-year")
UNIT_SPELLINGS = {"deg": ["°", "deg", "degree", "degrees"], "years": ["year", "years", "yr", "yrs"],
                  "months": ["month", "months", "mo"], "weeks": ["week", "weeks", "wk"], "days": ["day", "days"],
                  "pixels": ["pixel", "pixels", "px"], "px": ["px", "pixel", "pixels"], "voxels": ["voxel", "voxels"],
                  "min": ["min", "mins", "minute", "minutes"], "s": ["s", "sec", "second", "seconds"],
                  "h": ["h", "hr", "hrs", "hour", "hours"], "um": ["um", "micron", "microns", "micrometre",
                                                                    "micrometer", "micrometres", "micrometers"]}
UNIT_ALIASES = {"°": "deg", "degree": "deg", "degrees": "deg", "year": "years", "yr": "years", "yrs": "years",
                "month": "months", "week": "weeks", "day": "days", "pixel": "pixels", "voxel": "voxels",
                "µm": "um", "μm": "um", "minutes": "min", "minute": "min", "hours": "h", "hour": "h"}
_TENS = r"(twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)"
_ONES = r"(one|two|three|four|five|six|seven|eight|nine)"
# known expansions; each key is a normalised entity, each value a list of normalised quote phrases
EXPANSIONS = {
    "octa": ["optical coherence tomography angiography", "oct angiography", "oct angiogram", "oct a",
             "coherence tomography system with angiography"],
    "oct": ["optical coherence tomography", "octa", "oct angiography"],
    "doct": ["dynamic optical coherence tomography", "dynamic oct"],
    "ssoct": ["swept source optical coherence tomography", "swept source oct"],
    "rsom": ["raster scan optoacoustic mesoscopy", "raster scanning optoacoustic mesoscopy"],
    "cvd": ["chronic venous disease", "chronic venous disorder", "chronic venous disorders"],
    "cvi": ["chronic venous insufficiency"],
    "2d": ["two dimensional", "2 d", "en face", "enface", "planar", "projection"],
    "3d": ["three dimensional", "3 d", "volumetric", "volume", "volumes", "depth resolved"],
    "dl": ["deep learning"], "ml": ["machine learning"], "cnn": ["convolutional neural network"],
    "auc": ["area under the curve", "area under the receiver", "auroc"], "roc": ["receiver operating"],
    "icc": ["intraclass correlation", "intra class correlation"], "sd": ["standard deviation"],
    "ci": ["confidence interval"], "mip": ["maximum intensity projection"],
    "ct": ["computed tomography"], "mri": ["magnetic resonance imaging"], "mra": ["magnetic resonance angiography"],
    "cta": ["computed tomography angiography"], "tof": ["time of flight"],
    "svm": ["support vector machine"], "gan": ["generative adversarial network"], "rnn": ["recurrent neural network"],
    "vit": ["vision transformer"], "mlp": ["multilayer perceptron", "multi layer perceptron"],
    "rf": ["random forest"], "vcss": ["venous clinical severity score"],
    "ceap": ["clinical etiology anatomic pathophysiologic", "clinical etiologic anatomic pathophysiologic"], "knn": ["nearest neighbor", "nearest neighbour"],
}
# acronyms of this length or longer may be read from the initials of consecutive quote words; shorter ones need a
# literal occurrence, a "(XYZ)" definition in the quote or a known expansion (review v0.7.1: ROSE, SVM and GAN
# passed from unrelated words)
INITIALS_MIN = 4
# notes about absence: "(not OCTA)", "not given in abstract", "no numeric values", "n/a". Only the note itself is
# removed (review v0.7.1: removing the whole clause let "1200 patients of unspecified age" pass): the note phrase
# and the one word it qualifies ("unspecified age", "unclear split"); a parenthesis only when it holds no number.
_NOTE_PAREN = re.compile(r"\((?:[^()\d]*\b(?:not|no|none|n/a|unclear|unknown|unspecified)\b[^()\d]*)\)", re.I)
_NOTE_CLAUSE = re.compile(r"\b(?:not (?:given|stated|reported|named|described|specified|mentioned|available)"
                          r"(?: in (?:the )?(?:abstract|text|paper))?|not in (?:the )?(?:abstract|text)|"
                          r"no (?:numeric|numerical|formal|specific)(?:[\s-]+[A-Za-z]+)?|n/a|"
                          r"(?:unclear|unknown|unspecified|not specified)(?:[\s-]+(?!\d)[A-Za-z]+)?)", re.I)
_NOT_PHRASE = re.compile(r"\b(?:not|no|without|non)[\s-]+([A-Za-z0-9/\-]+)", re.I)
_URL = re.compile(r"(?:https?://|www\.)[^\s,;)\]]+|\b(?:github|gitlab|zenodo|figshare|osf)\.(?:com|org|io)/[^\s,;)\]]+",
                  re.I)
# a number not glued to a name: OCTA-500 and C57BL/6J are names, but range ends and alternatives count
# ("aged 20-99", "AUC 0.91/0.99"; review v0.7.1)
_NUM = re.compile(r"(?<![A-Za-z0-9.])(?<![A-Za-z][\-/])(\d+(?:[.,]\d+)*)(?:\s*(%|°|[A-Za-zµμ]{1,7}\b))?")
_ENTITY = re.compile(r"[A-Za-z0-9][A-Za-z0-9\-_/.]*[A-Za-z0-9]|[A-Z]")


def words_to_digits(s: str) -> str:
    """'thirty-two' -> '32', 'five' -> '5' (compound tens first, so 'thirty-two' is not 30 and 2)."""
    ones = {k: int(v) for k, v in NUMBER_WORDS.items() if k in _ONES}
    s = re.sub(rf"\b{_TENS}[\s-]+{_ONES}\b",
               lambda m: str(int(NUMBER_WORDS[m.group(1).lower()]) + ones[m.group(2).lower()]), s or "", flags=re.I)
    return re.sub(r"\b(" + "|".join(NUMBER_WORDS) + r")\b", lambda m: NUMBER_WORDS[m.group(1).lower()], s,
                  flags=re.I)


def norm(s: str) -> str:
    s = (s or "").lower().replace("µ", "u").replace("μ", "u").replace("–", "-").replace("—", "-").replace("°", " deg ")
    s = words_to_digits(s)
    return " " + " ".join(w.strip(".") for w in re.sub(r"[^a-z0-9%.]+", " ", s).split() if w.strip(".")) + " "


_NOT_STATED = re.compile(r"^not (?:given|stated|reported|named|described|specified|mentioned|available)|^not in ",
                         re.I)


def strip_notes(value: str) -> str:
    """Remove notes about what the source does not say. For 'X not stated (in abstract)' the subject X goes too,
    but only when it carries no number ('2D vs 3D not stated' is a note; '1200 patients not stated' keeps 1200)."""
    v = _NOTE_PAREN.sub(" ", value or "")
    out, pos = [], 0
    for m in _NOTE_CLAUSE.finditer(v):
        before = v[pos:m.start()]
        if _NOT_STATED.match(m.group(0)):
            # the subject: back to the last clause break (';', ',', '(' or a sentence-ending '. ')
            cut = max(before.rfind(";"), before.rfind(","), before.rfind("("), before.rfind(". "))
            subject = before[cut + 1:]
            if subject.strip() and not numbers(subject):
                before = before[:cut + 1]
        out.append(before + " ")
        pos = m.end()
    v = "".join(out) + v[pos:]
    return _NOT_PHRASE.sub(" ", v)


def defined_in_value(claim: str) -> dict[str, str]:
    """Acronyms the value defines itself: 'Betti matching error (BM)' -> {'BM': 'Betti matching error'}. The acronym
    is then supported when its defining words are (the words are the claim, the letters only abbreviate them)."""
    out: dict[str, str] = {}
    for m in re.finditer(r"\(([A-Za-z]{2,8})\)", claim or ""):
        acro = m.group(1)
        words = re.findall(r"[A-Za-z][A-Za-z0-9]*", claim[:m.start()])
        words = [w for w in words if w.lower() not in ("of", "and", "the", "for", "in", "a", "on", "with", "to")]
        for k in (len(acro), len(acro) + 1):  # the definition may run one word longer ("Betti matching error")
            run = words[-k:] if k <= len(words) else []
            if run and "".join(w[0] for w in run).lower().startswith(acro.lower()):
                out[acro] = " ".join(run)
                break
    return out


def source_definitions(text: str) -> dict[str, str]:
    """Acronyms the paper itself defines anywhere in its abstract or full text ('vessel area density (VAD)'):
    {'VAD': 'vessel area density'}. A value may then use the acronym when its quote carries the defining words
    (follow-up 2026-12-03: values abbreviated terms the quote spells out, e.g. VAD, FAZ, PORH)."""
    out: dict[str, str] = {}
    for m in re.finditer(r"\(([A-Za-z][A-Za-z0-9]{1,7})s?\)", text or ""):
        acro = m.group(1)
        if acro in out or not any(c.isupper() for c in acro):
            continue
        d = defined_in_value(text[max(0, m.start() - 160):m.start()] + f"({acro})")
        if acro in d:
            out[acro] = d[acro]
    return out


def _num_key(n: str) -> str:
    n = n.replace(",", "") if re.fullmatch(r"\d{1,3}(,\d{3})+", n) else n.replace(",", ".")
    try:
        f = float(n)
    except ValueError:
        return n
    return str(int(f)) if f == int(f) else repr(f)


def numbers(text: str) -> list[tuple[str, str]]:
    """(number, unit) pairs; unit '' when none. Numbers inside names (OCTA-500, C57BL/6J, 3D) are not numbers."""
    out = []
    for m in _NUM.finditer(text or ""):
        unit = (m.group(2) or "").lower().replace("µ", "u").replace("μ", "u")
        unit = UNIT_ALIASES.get(unit, unit)
        if unit in ("d",) or text[m.end():m.end() + 2].lower() in ("-d", "d ") or \
                re.match(r"\s*[x×]\s*\d", text[m.end():m.end() + 4]):  # 2D, 3-D: entities; 3x3: a size
            if unit not in ("d",) and re.match(r"\s*[x×]\s*\d", text[m.end():m.end() + 4]):
                out.append((_num_key(m.group(1)), ""))
            continue
        out.append((_num_key(m.group(1)), unit if unit in UNITS or unit in UNIT_SPELLINGS else ""))
    return out


def _quote_numbers(quote: str) -> set[str]:
    q = words_to_digits(quote or "")
    found = {_num_key(n) for n, _ in numbers(q)}
    # numbers glued to letters in the quote ("n=32", "P=0.0015", "1340nm") still count as stated there
    found |= {_num_key(x) for x in re.findall(r"\d+(?:\.\d+)?", q)}
    return found


def entities(text: str) -> list[str]:
    """Acronyms (>= 2 capitals), mixed case (clDice, VesselVio), letter-digit tokens (C6, OCTA-500, 3D) and URLs."""
    out = [u.rstrip(".") for u in _URL.findall(text or "")]
    rest = _URL.sub(" ", text or "")
    for tok in _ENTITY.findall(rest):
        tok = tok.strip("-_/.")
        if not tok or re.fullmatch(r"[\d.,]+", tok):
            continue
        caps = sum(c.isupper() for c in tok)
        mixed = bool(re.search(r"[a-z][A-Z]", tok))
        alnum = bool(re.search(r"[A-Za-z]", tok)) and bool(re.search(r"\d", tok))
        if caps >= 2 or mixed or alnum:
            if "/" in tok and not alnum:  # "OCT/OCTA", "SD/mean": check each part
                out += [p for p in tok.split("/") if p]
            else:
                out.append(tok)
    return list(dict.fromkeys(out))


def unit_stated(unit: str, quote: str) -> bool:
    """The unit, or one of its spellings, occurs in the quote, also glued to a number or a hyphen ('1340nm',
    'five-year', '45°')."""
    q = (quote or "").lower().replace("µ", "u").replace("μ", "u")
    for sp in UNIT_SPELLINGS.get(unit, [unit]):
        if sp == "°":
            if "°" in q:
                return True
        elif re.search(rf"(?<![a-z]){re.escape(sp)}(?![a-z])", q):
            return True
    return False


def _initials_match(acro: str, quote: str) -> bool:
    """A 4+ letter acronym spelled by the initials of consecutive Capitalised quote words ('Retinal OCTA
    SEgmentation' -> ROSE); stop words may sit between them. Lower-case words never spell an acronym."""
    if not INITIALS_MIN <= len(acro) <= 8 or not acro.isalpha():
        return False
    stop = {"of", "and", "the", "for", "in", "a", "on", "with", "to"}
    words = [w for w in re.findall(r"[A-Za-z][A-Za-z0-9]*", quote or "") if w.lower() not in stop]
    for i in range(len(words) - len(acro) + 1):
        run = words[i:i + len(acro)]
        if all(w[0].isupper() for w in run) and "".join(w[0] for w in run).lower() == acro:
            return True
    return False


def _joined_windows(words: list[str], n: int = 4) -> set[str]:
    """Every run of 1..n consecutive words joined without spaces (word boundaries kept): 'soft cl dice' ->
    {'soft', 'softcl', 'softcldice', ...}."""
    return {"".join(words[i:i + k]) for k in range(1, n + 1) for i in range(len(words) - k + 1)}


def entity_supported(ent: str, quote: str) -> bool:
    qn = norm(quote)
    e = norm(ent).strip()
    if not e:
        return True
    key = e.replace(" ", "")
    if f" {e} " in qn or key in _joined_windows(qn.split()):
        return True
    # a one- or two-letter prefix on the quote's token: pOCTA, sOCT, mIoU
    if len(key) >= 3 and any(w.endswith(key) and len(w) - len(key) <= 2 for w in qn.split()):
        return True
    plural = key[:-1] if key.endswith("s") and len(key) > 3 else None
    for k in filter(None, (key, plural)):
        if f" {k} " in qn or (len(k) >= 3 and f" {k}s " in qn):
            return True
        if any(norm(x).rstrip() in qn for x in EXPANSIONS.get(k, [])):
            return True
        if _initials_match(k, quote):
            return True
    if _URL.fullmatch(ent):
        bare = re.sub(r"^(https?://)?(www\.)?", "", ent.lower()).rstrip("/.")
        return bare in (quote or "").lower()
    return False


def protocol_categories(fields_md: str) -> dict[str, list[str]]:
    """Field key -> option list for rows of fields.md whose definition lists options with ' / ' (or quoted words
    joined by ' / '): 'modality | OCTA / D-OCT / capillaroscopy / RSOM / other; 2D en face or 3D'."""
    out: dict[str, list[str]] = {}
    for ln in (fields_md or "").splitlines():
        cells = [c.strip() for c in ln.strip().strip("|").split("|")] if ln.strip().startswith("|") else []
        if len(cells) < 2 or " / " not in cells[1]:
            continue
        key = re.sub(r"[^a-z0-9]+", "_", cells[0].lower()).strip("_")
        opts = []
        for part in re.split(r";", cells[1]):
            if " / " in part or " or " in part:
                opts += [o.strip(" \"'.") for o in re.split(r"\s+/\s+|\s+or\s+", part) if o.strip(" \"'.")]
        out[key] = [o for o in opts if o]
    return out


def _option_named(option: str, text: str) -> bool:
    """A protocol option such as '2D en face' is named when the whole phrase, or one of its parts ('2D', 'en face'),
    occurs in the text."""
    if entity_supported(option, text):
        return True
    ents = entities(option)
    rest = option
    for e in ents:
        rest = rest.replace(e, " ")
    parts = ents + ([rest.strip()] if len(rest.strip()) >= 4 else [])
    return len(parts) > 1 and any(entity_supported(p, text) for p in parts)


_SKIP_OPTIONS = {"other", "no", "none", "url", "yes", "on request", "unknown"}


_NAME_SUFFIX = re.compile(r"^(.+?)-(based|derived|like|type|treated|style)$", re.I)


def check(field: str, value: str, quote: str, categories: list[str] | None = None, title: str = "",
          abstract: str = "", defs: dict[str, str] | None = None) -> tuple[bool, str]:
    """(supported, reason). reason names what the quote does not contain. Names that occur in the paper's own
    title or abstract (the method, dataset or modality the paper is about) count as context; so does an acronym
    the paper defines (`defs`, from source_definitions) when the quote carries its defining words. Numbers and
    protocol categories never come from context: they must be in the quote."""
    defs = defs or {}

    def named_in_paper(ent: str) -> bool:
        base = _NAME_SUFFIX.match(ent)
        for e in filter(None, (ent, base.group(1) if base else None)):
            if entity_supported(e, quote) or (title and entity_supported(e, title)):
                return True
            if abstract and f" {norm(e).strip()} " in norm(abstract):
                return True
            k = e[:-1] if e.endswith("s") and e[:-1] in defs else e
            if k in defs and f" {norm(defs[k]).strip()} " in norm(quote):
                return True
        return False

    claim = strip_notes(value)
    if not claim.strip(" ;,.-"):
        return True, ""
    problems = []
    qnums = _quote_numbers(quote)
    qn = norm(quote)
    for n, unit in numbers(claim):
        if n not in qnums:
            problems.append(f"number {n}{(' ' + unit) if unit else ''} not in quote")
        elif unit and unit != "%" and not unit_stated(unit, quote):
            problems.append(f"unit {unit} not in quote")
    own = defined_in_value(claim)
    for ent in entities(claim):
        if ent in own and (f" {norm(own[ent]).strip()} " in qn or (title and f" {norm(own[ent]).strip()} " in norm(title))):
            continue
        if not named_in_paper(ent):
            problems.append(f"'{ent}' not in quote")
    if categories:
        named = [o for o in categories if o.lower() not in _SKIP_OPTIONS and _option_named(o, claim)]
        for o in named:
            if not _option_named(o, quote) and not any(o.lower() in p.lower() for p in problems):
                problems.append(f"category '{o}' not in quote")
    problems = list(dict.fromkeys(problems))
    return (not problems), "; ".join(problems[:6])
