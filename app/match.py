"""Which entries are about the same film.

One steelbook turns up many times: Blu-ray.com lists every edition and store
exclusive as its own product, and each shop in app/shops.py names it in its own way.
Nothing they publish says that two entries belong together, so the film's title is
all there is to go by:

    Blu-ray.com   "Wildwood 4K" + edition "Limited Edition" + year 2026
    Gruv          "Wildwood (Limited Edition 4K Ultra HD Steelbook + Blu-ray)"
    HD Report     "Wildwood (2026) Is Up For Pre-order On 4k UHD, Blu-ray, ..."

Titles are cut down to the film's name and have to be equal, never merely alike. A
missed match costs one alert too many; a wrong one hides a steelbook the owner wants.
So sequels, seasons and box sets are different films, and so are remakes: on 2026-12-28
the owner had bought the 2025 "Dracula", while Gruv's "Dracula" was Universal's. See Bought.
"""

import re
import unicodedata
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache


@dataclass(frozen=True)
class Film:
    name: str  # the bare title, e.g. "spider man brand new day"; empty when there is none
    year: int | None = None
    studio: str | None = None  # one word: "warner" for Warner Bros., HBO and DC Studios


NUMBERS = {word: str(n) for n, words in enumerate((
    "one first i", "two second ii", "three third iii", "four fourth iv", "five fifth v",
    "six sixth vi", "seven seventh vii", "eight eighth viii", "nine ninth ix", "ten tenth x",
), start=1) for word in words.split()}
# Roman numerals that are one wherever they stand: "Rocky IV", but not "Malcolm X" or "V for Vendetta".
ROMAN = re.compile(r"\b(ii|iii|iv|vi|vii|viii|ix)\b")
COUNTED = re.compile(rf"\b(part|vol|volume|chapter|episode|season|book) ({'|'.join(NUMBERS)})\b")
SEASON = re.compile(rf"\b(?:the )?(?:complete )?(?:season (\d+)|({'|'.join(NUMBERS)}|\d+(?:st|nd|rd|th)) season)\b")

# Where a title stops and the description of the product begins.
PRODUCT = re.compile(
    r"\b(?:4k|uhd|ultra ?hd|steel ?books?|blu ?rays?"
    r"|(?:the )?\d+(?:st|nd|rd|th) anniversary"
    r"|(?:the )?(?:limited|collectors?|special|deluxe|ultimate|standard|definitive|extended|unrated"
    r"|anniversary|remastered) edition|anniversary collection"
    r"|(?:the )?(?:directors|final|extended|theatrical|unrated) cut"
    r"|(?:(?:extended|theatrical) and )?(?:extended|theatrical) versions?"
    r"|(?:blue |green |red )?glow in the dark)\b")
TRAILING = re.compile(r" (?:exclusive|pre ?order|reprint|reissue)$")
# Said in the description, these still make it something else than the film alone.
INSTALMENT = re.compile(r"\b(?:part|vol|chapter|episode) \d+\b")
BOX_SET = re.compile(r"\b(?:trilogy|quadrilogy|(?:double|triple) feature|complete (?:series|collection)"
                     r"|\d+ (?:film|movie)s?|(?:film|movie) collection)\b")
YEAR = re.compile(r"[(\[]((?:19|20)\d\d)[)\]]")
BRACKETS = re.compile(r"\([^()]*\)|\[[^\[\]]*\]")
# Labels of one house. Blu-ray.com names the distributor, a shop sometimes the label.
STUDIOS = {"hbo": "warner", "dc": "warner", "dreamworks": "universal", "walt": "disney", "columbia": "sony"}
# How a headline goes on once it has named the film: "Wildwood Is Up For Pre-order On 4k ...".
NEWS_VERBS = {"is", "are", "has", "gets", "release", "releases", "releasing", "arrives", "celebrates",
              "coming", "now", "on", "up", "pre", "preorder", "sold", "dvd"}


def _plain(text: str) -> str:
    """Lower-case words with single spaces: no accents, punctuation or trademark signs."""
    text = re.sub("[®™©]", "", text)
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch)).lower()
    text = re.sub("['’‘`]", "", text).replace("&", " and ")
    text = " ".join(re.sub(r"[^a-z0-9]+", " ", text).split())
    text = COUNTED.sub(lambda m: f"{m[1]} {NUMBERS[m[2]]}", text)
    text = ROMAN.sub(lambda m: NUMBERS[m[1]], text)
    return re.sub(r"\bvolume (?=\d)", "vol ", text)


@lru_cache(maxsize=8192)
def film(title: str, edition: str | None = None, year: str | None = None,
         studio: str | None = None) -> Film:
    """The film an entry is about. ``edition``, ``year`` and ``studio`` are what the source
    says next to the title; a year in the title itself is found as well."""
    named = YEAR.search(title)
    known = re.search(r"\d{4}", year or "") or (named and re.match(r"\d{4}", named[1]))
    about = [edition or ""]
    if named and named.start() > 0:  # "Wildwood (2026) Is Up For Pre-order": the title ends there
        about.append(title[named.end():])
        title = title[:named.start()]
    while BRACKETS.search(title):
        about += [m[0] for m in BRACKETS.finditer(title)]
        title = BRACKETS.sub(" ", title)
    article = re.fullmatch(r"\s*(.+), (the|a|an)\s*", title, re.IGNORECASE)  # "Burbs, The"
    name = _plain(f"{article[2]} {article[1]}" if article else title)
    while cut := PRODUCT.search(name):
        if cut.start() == 0:  # "4K SteelBook: Akira"
            name = name[cut.end():].strip()
            continue
        about.append(name[cut.start():])
        name = name[:cut.start()].strip()
    while TRAILING.search(name):
        name = TRAILING.sub("", name)

    described = " ".join(_plain(part) for part in about)
    season = SEASON.search(name) or SEASON.search(described)
    if name and season:
        number = season[1] or NUMBERS.get(season[2]) or re.match(r"\d+", season[2])[0]
        name = f"{SEASON.sub(' ', name).strip()} season {number}".strip()
    for extra in (INSTALMENT, BOX_SET):
        if name and (found := extra.search(described)) and found[0] not in name:
            name = f"{name} {found[0]}"
    house = (_plain(studio or "").split() or [None])[0]
    return Film(" ".join(name.split()), int(known[0]) if known else None, STUDIOS.get(house, house))


def film_of(row) -> Film:
    """The film of a row of the releases table, or of shop_items (no edition, no year)."""
    has = row.keys()
    return film(row["title"], row["edition"] if "edition" in has else None,
                row["year"] if "year" in has else None, row["studio"])


class Bought:
    """The films the owner has bought, to recognise other entries for them.

    Two entries match when the film's name is the same and the years agree (sources
    differ by one now and then). Shops hardly ever give a year. Without one, the name is
    enough unless something says it may be another film of that name: a different studio,
    or two films of that name among the entries the tracker knows. Then it is left alone.
    """

    def __init__(self, bought: Iterable[tuple[Film, str]], known: Iterable[Film]):
        self._bought: dict[str, list[tuple[Film, str]]] = defaultdict(list)
        for f, label in bought:
            if f.name:
                self._bought[f.name].append((f, label))
        years: dict[str, set[int]] = defaultdict(set)
        for f in known:
            if f.year:
                years[f.name].add(f.year)
        self._remade = {name for name, seen in years.items() if max(seen) - min(seen) > 1}

    def entry(self, f: Film) -> str | None:
        """What was bought of this film, as a label to show; None if nothing was."""
        for own, label in self._bought.get(f.name, ()):
            if f.year and own.year:
                if abs(f.year - own.year) <= 1:
                    return label
            elif f.name not in self._remade and (not f.studio or not own.studio or f.studio == own.studio):
                return label
        return None

    def headline(self, title: str) -> str | None:
        """The same for a news headline, which has to open with the film's name:
        "Wildwood Is Up For Pre-order ...", but not "Wildwood, Clayface & More ..."."""
        f = film(title)
        season = (re.findall(r" season \d+$", f.name) or [""])[0]  # film() puts it last
        words = f.name.removesuffix(season).split()
        for end in range(len(words), 0, -1):
            if end == len(words) or words[end] in NEWS_VERBS:
                label = self.entry(Film(" ".join(words[:end]) + season, f.year))
                if label:
                    return label
        return None
