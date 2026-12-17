"""Нормализация текста и ссылок для слоя L1.

Модуль не выполняет сетевых вызовов и не зависит от внешних сервисов.
"""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache

MAX_TEXT_CHARS = 50_000

CYRILLIC_TO_LATIN_MAP = {
    "а": "a",
    "в": "b",
    "е": "e",
    "к": "k",
    "м": "m",
    "н": "h",
    "о": "o",
    "р": "p",
    "с": "c",
    "т": "t",
    "у": "y",
    "х": "x",
    "і": "i",
    "ѕ": "s",
    "ј": "j",
    "ԁ": "d",
    "ԛ": "q",
    "ԝ": "w",
    "ӏ": "l",
}
LATIN_TO_CYRILLIC_MAP = {
    "a": "а",
    "b": "в",
    "c": "с",
    "e": "е",
    "h": "н",
    "k": "к",
    "m": "м",
    "o": "о",
    "p": "р",
    "t": "т",
    "x": "х",
    "y": "у",
    "i": "і",
    "s": "ѕ",
    "j": "ј",
}
GREEK_CONFUSABLES = {
    "α": "a",
    "β": "b",
    "γ": "y",
    "ε": "e",
    "ζ": "z",
    "η": "n",
    "ι": "i",
    "κ": "k",
    "μ": "m",
    "ν": "v",
    "ο": "o",
    "ρ": "p",
    "σ": "c",
    "τ": "t",
    "υ": "y",
    "χ": "x",
}
CYRILLIC_TRANSLIT_MAP = {
    "а": "a",
    "б": "b",
    "в": "v",
    "г": "g",
    "д": "d",
    "е": "e",
    "ж": "zh",
    "з": "z",
    "и": "i",
    "й": "y",
    "к": "k",
    "л": "l",
    "м": "m",
    "н": "n",
    "о": "o",
    "п": "p",
    "р": "r",
    "с": "s",
    "т": "t",
    "у": "u",
    "ф": "f",
    "х": "h",
    "ц": "c",
    "ч": "ch",
    "ш": "sh",
    "щ": "sch",
    "ъ": "",
    "ы": "y",
    "ь": "",
    "э": "e",
    "ю": "yu",
    "я": "ya",
}
CYRILLIC_TO_LATIN = str.maketrans(CYRILLIC_TO_LATIN_MAP)
CYRILLIC_TO_LATIN_TRANSLIT = str.maketrans(CYRILLIC_TRANSLIT_MAP)
LATIN_TO_CYRILLIC = str.maketrans(LATIN_TO_CYRILLIC_MAP)
GREEK_TO_LATIN = str.maketrans({**GREEK_CONFUSABLES})
GREEK_TO_CYRILLIC = str.maketrans(
    {k: v.translate(LATIN_TO_CYRILLIC) for k, v in GREEK_CONFUSABLES.items()}
)
LEET_CYRILLIC = str.maketrans(
    {"0": "о", "1": "и", "3": "е", "4": "ч", "6": "б", "7": "т", "8": "в", "9": "я"}
)
LEET_LATIN = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "8": "b"})

CYRILLIC_VOWELS = frozenset("аеёиоуыэюя")
LATIN_TO_CYRILLIC_SINGLE = {
    "a": "а",
    "b": "б",
    "v": "в",
    "g": "г",
    "d": "д",
    "e": "е",
    "z": "з",
    "i": "и",
    "k": "к",
    "l": "л",
    "m": "м",
    "n": "н",
    "o": "о",
    "p": "п",
    "r": "р",
    "s": "с",
    "t": "т",
    "u": "у",
    "f": "ф",
    "h": "х",
    "x": "кс",
    "w": "в",
    "q": "к",
    "j": "й",
    "y": "ы",
}
LATIN_TO_CYRILLIC_MULTI: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("shch", ("щ", "сч")),
    ("sch", ("щ", "сч")),
    ("sh", ("ш",)),
    ("ch", ("ч",)),
    ("zh", ("ж",)),
    ("kh", ("х",)),
    ("ts", ("ц",)),
    ("tz", ("ц",)),
    ("ya", ("я",)),
    ("yu", ("ю",)),
    ("yo", ("е",)),
    ("ye", ("е",)),
    ("ja", ("я",)),
    ("ju", ("ю",)),
    ("jo", ("е",)),
    ("je", ("е",)),
    ("ia", ("иа", "я")),
    ("iu", ("иу", "ю")),
    ("io", ("ио", "е")),
)
LATIN_SINGLE_ALTERNATIVES = {"c": ("ц", "к", "с"), "x": ("кс", "х"), "j": ("й", "ж")}
LATIN_ENDING_COMBOS = frozenset({"iy", "ii", "yi", "yy"})
MAX_TRANSLIT_VARIANTS = 24
MAX_TRANSLIT_TOKEN_LENGTH = 64


def cyrillic_to_latin(text: str) -> str:
    """Каноническая транслитерация кириллицы латиницей (для ключей матчинга)."""
    if not text:
        return ""
    return text.casefold().replace("ё", "е").translate(CYRILLIC_TO_LATIN_TRANSLIT)


@lru_cache(maxsize=120_000)
def latin_to_cyrillic_variants(token: str) -> tuple[str, ...]:
    value = token.casefold().replace("ё", "е")
    if len(value) > MAX_TRANSLIT_TOKEN_LENGTH or not any("a" <= ch <= "z" for ch in value):
        return (value,)
    results: list[str] = []
    seen: set[str] = set()

    def add(result: str) -> None:
        if result not in seen:
            seen.add(result)
            results.append(result)

    def dfs(pos: int, out: str) -> None:
        if len(results) >= MAX_TRANSLIT_VARIANTS:
            return
        if pos >= len(value):
            add(out)
            return
        ch = value[pos]
        # Однозначные/неоднозначные окончания -yi/-ii/-yy/-iy: "ый" или "ий".
        if pos + 2 == len(value) and value[pos : pos + 2] in LATIN_ENDING_COMBOS:
            for ending in ("ый", "ий"):
                dfs(pos + 2, out + ending)
            return
        if not ("a" <= ch <= "z"):
            dfs(pos + 1, out + ch)
            return
        for pattern, replacements in LATIN_TO_CYRILLIC_MULTI:
            if value.startswith(pattern, pos):
                # Не схлопываем "yy" в диграф: обрабатываем как конец слова выше.
                for replacement in replacements:
                    dfs(pos + len(pattern), out + replacement)
                # Сохраняем и раздельное чтение j: ju → ю, йу или жу (jurnal).
                if ch == "j":
                    break
                return
        if ch in LATIN_SINGLE_ALTERNATIVES:
            for replacement in LATIN_SINGLE_ALTERNATIVES[ch]:
                dfs(pos + 1, out + replacement)
            return
        if ch == "i" and pos + 1 == len(value) and out and out[-1] in CYRILLIC_VOWELS:
            dfs(pos + 1, out + "й")
        if ch == "y":
            prev = out[-1] if out else ""
            if prev in CYRILLIC_VOWELS:
                dfs(pos + 1, out + "й")
            else:
                dfs(pos + 1, out + "ы")
            return
        replacement = LATIN_TO_CYRILLIC_SINGLE.get(ch, ch)
        dfs(pos + 1, out + replacement)

    dfs(0, "")
    return tuple(results) or (value,)


def english_stem_variants(word: str) -> frozenset[str]:
    """Простые английские основы (s/es/ies/ed/ing/ly) без внешних зависимостей."""
    if not word or not word.isascii() or not word.isalpha() or len(word) <= 2:
        return frozenset({word}) if word else frozenset()
    w = word.casefold()
    stems: set[str] = {w}
    if w.endswith("ies") and len(w) > 4:
        stems.add(w[:-3] + "y")
    elif w.endswith(("sses", "shes", "ches", "xes", "zes", "oes")) and len(w) > 4:
        stems.add(w[:-2])
    elif w.endswith("s") and not w.endswith(("ss", "us", "is")) and len(w) > 3:
        stems.add(w[:-1])
    if w.endswith("es") and len(w) > 4:
        stems.add(w[:-2])
    if w.endswith("ing") and len(w) >= 5:
        base = w[:-3]
        if len(base) >= 3:
            stems.add(base)
            if base[-1] == base[-2] and base[-1] not in "lsz":
                candidate = base[:-1]
                # Не схлопываем "dogging" до короткого "dog" и похожие бытовые слова.
                if len(candidate) >= 4:
                    stems.add(candidate)
            if base[-1] not in "aeiouy":
                candidate = base + "e"
                if len(candidate) >= 4:
                    stems.add(candidate)
    if w.endswith("ied") and len(w) > 4:
        stems.add(w[:-3] + "y")
    elif w.endswith("ed") and not w.endswith("eed") and len(w) >= 4:
        base = w[:-2]
        if len(base) >= 2:
            stems.add(base)
            if len(base) >= 3 and base[-1] == base[-2] and base[-1] not in "lsz":
                candidate = base[:-1]
                if len(candidate) >= 4:
                    stems.add(candidate)
            if len(base) >= 3 and base[-1] not in "aeiouy":
                candidate = base + "e"
                if len(candidate) >= 4:
                    stems.add(candidate)
    if w.endswith("ly") and len(w) > 5:
        base = w[:-2]
        if len(base) >= 3:
            stems.add(base)
    return frozenset(stem for stem in stems if len(stem) >= 2)


# Частые английские слова и слова, случайная транслитерация которых совпадает
# с русскими лексиконами/терминами (here -> "хере" -> "хер", test -> "тест").
# Для таких токенов кросс-скрипт-транслит отключён, чтобы обычный EN-текст не
# матчил русские правила; нативная английская лемматизация/стемминг работают.
_COMMON_ENGLISH_WORDS_RAW = """
a ability able abort about above abstract academic accept accepted access accessories accommodation
according account accounting accounts across act action actions active activities activity actual
actually ada adam add added addition additional address admin administration administrator ads adult
advance advanced advertise advertising advice africa african after again against age agencies agency
agent agents ago agree agreement aid air airport al album all allow allowed allows almost alone
along already also alternative although always am amateur amazon america american among amount an
anal analysis and angeles animal animals anime announcements annual another answer answers anti anus
any anyone anything apartments apparel appear apple application applications applied apply approach
appropriate approved apr april architecture archive archives are area areas argument arizona army
around art article articles artist artists arts as asia asian ask asked ass assessment assistance
associated associates association at attention attorney auction auctions audio aug august australia
australian author authority authors auto automotive availability available average award awards away
baby back background bad bag balance bald ball ban band bank bar bare base based basic basis basket
battery bay be beach beautiful beauty because become bed been before begin beginning behind being
believe below benefit benefits best better between beyond bible bid big bill bin bio bit black block
blog blogger blogs blood blue board boards bob body bog bomb bonus book books born boston bot both
bottom box boy boys brand brands bray break breast brenda bring british broker brought brown browse
browser budget bug build building built bus bush business businesses bust busty but button buy buyer
buying by cable cake cal calendar california call called calls came camera cameras campus can canada
canadian canal cancer canon capacity capital capsule car card cards care career careers carolina
cars cart carte case cases cash casino cat categories category cause cd cell cells cen center
central centre century certain certificate chair chance change changed changes channel chapter
character characters charge charles chase chat cheap check chem chemical chicago chief child
children china chinese choice choose chris christian christmas church cine cities city civil clad
claim class classes classic classifieds classy clean clear click client clients clinical close
closed clothing club co coast coca cocaine cod code cody coffee coke cold coli collection collective
collector college colorado columbia com coma come comes coming command comment comments commerce
commercial commission committee common communication communications communist communities community
companies company compare competition complete completed complex component components computer
computers condition conditions conference congress connect connection consider considered
construction consumer contact contains content contents context continue continued contract control
convert cool coordinate coordinator copy copyright core corporate corporation correct cost costs
could council count countries country county couple course courses court cover coverage crane create
created creating creative credit creditor crime criminal critical cross cultural culture cum cup
curator currency current currently curse curve custom customer customers cut daily dali dam dan dana
dance dark dat data database date dating dave david day days de dead deal deals death debt dec
december decision deem deep default defined definition degree del delay delivery demand department
described description design designed desktop detail detailed details determine develop developed
developing development device devices dew diagnostic diamond dice dictionary did die diet difference
different difficult digital direct directions directly director directory disclaimer discount
discuss discussion disease display distance distribution district division do docs doctor document
documentation documents does dog doing dollar dollars dom domain dome done door double down download
downloads drive driver driving drop drug drugs due dur during each early earth easily east eastern
easy ebay economic economy edge edit edition editor education educational effect effective effects
effort ego either electric electronic electronics elements eli else email emergency employee
employees employment emu enable end ending energy engine engineering england english enjoy enough
ensure enter enterprise entertainment entire entry environment environmental equipment error
especially est established estate etc eur europe european evaluation even event events ever every
everyone everything evidence example excellent except exchange executive exercise existing expected
experience express external extra eye eyes face facilities facility fact factor factors faculty fair
fall families family fan fantasy far farm farming fashion fast fat father fax feature featured
features feb february federal fee feed feedback feel fees feet female feminist fetish few fiction
field fields fig figure file files film filter final finally finance financial find fine fire firm
first fish fishing fit fitness five fixed flash flat flight floor florida flow flowers focus follow
following food foot football for force ford foreign forest form format former forms forum forums
forward found foundation four frame france francisco free freedom french fresh fri friday friend
friendly friends from front fuck fucking fuel full fully fun function functional functions fund
funding funds furniture further future galleries gallery game games garden gas gay gear gee general
generally generation genocide george georgia german germany get gets getting gift gifts girl girls
give given gives giving glass glaze global go goal god goes going gold golf good goods google got
government grade graduate grand grant graphics great greater green ground group groups growing
growth guarantee guest guide guidelines guides guy had hair half hall hand hands happy hard hardcore
hardware has have having he head health hear heard hearing heart heat held help helpful her here
high higher highest highly hill him himself his historical history hit hits hold holiday holidays
home homepage homes hope horse hospital host hostel hosting hot hotel hotels hour hours house
housing how however hue huge human i ice id idea ideas idiot if ii iii illinois image images impact
implementation important improve in inc incest include included includes including income increase
increased independent index india indian individual individuals industrial industry info information
initial inn input inside install installation instead institute instructions instruments insurance
int intensive interest interested interesting interests interface internal international internet
into introduction invalid invest investment involved iraq ireland is island islands israel issue
issues it italian italy item items its itself jack james jan january japan japanese java jersey jim
job jobs john johnson join joined joint jones journal jul july jump jun june just justice kansas
kart keep key keyword keywords kids kind king kingdom kit kitchen know knowledge known la label lake
land language large larger largest las last late later latest law laws lead leader leading league
learn learning least leather leave led lee left legal legion length lesbian less let letter letters
level levels liberal library license life light like likely limited line lines link links linux list
listed listen listing listings lists literature little live lives living loan loans local located
location locations log login logo london long longer look looking looks lord los loss lost lot lots
love low lower lowest ltd lyrics mac machine made magazine magazines mail mailing main maintenance
major make makes making male mama man management manager mandy manual manufacturer manufacturing
many map maps mar march mark market marketing markets martin mary mass master mastery match mater
material materials matter mature max maximum may maybe me mean means measures media medical medicine
medium medley meet meeting meetings mem member members membership meme memory men menu message
messages met metal method methods metro mexico michael michigan microsoft mid middle might migrant
mike miles milf military million min mind mini minimum minister minute minutes miss mission mobile
mode model models moderator modern modified module mon monday monet money monitor monitoring month
monthly months more morning mortgage most mother motion motor mountain move movie movies moving much
mud multi multiple museum music musical must my naked nam name names nash nation national natural
nature navigation near necessary nee need needed needs net network networking networks never new
news newsletter next nice niche night no nokia non none nor normal north northern nos nose not note
notes nothing notice nov november now nude number numbers object oct october of off offer offered
offers office officer official often ohio oil old older on once one online only open operating
operation operations operator opinion opportunities opportunity opt option optional options or oral
order orders organization organizations original other others otherwise our out outdoor output
outside over overall overview own owner owners ozone pacific pack package packages page pages paid
pain palm panel pap papa paper paperback papers parent parents paris park parole part particular
particularly parties partner partners parts party pass password past patch path patient patients
patron paul pay payment paypal pc peace penis people per percent perfect performance perhaps period
permission person personal persons pet peter phase phone phones photo photography photos physical
pick pics picture pictures piece pilot pin pine pink place places plan planning plans plant plat
plata plate platform play player players playing please plus pm pocket pod point points poker police
policies policy political politics pool poor pop popular population pore porn porno port position
positive possible post posted poster posts pot potential pots power powered practice premium present
presented president press pressure pretty prev previous prey price prices pricing primary prime
print printer prior privacy private prize pro probably problem problems procedures process processes
processing produced product production products professional professor profile program programme
programming programs progress project projects properties property proposed protection protein
protest provide provided provider providers provides providing public publication publications
published publisher publishing purchase purpose purposes pussy put quality question questions quick
quickly quite quote quotes race radio rake random range rape rate rated rates rather rating ratings
re read reader reading ready real really reason receive received recent recently recommend
recommended record records red reduce reference references regarding region regional register
registered registration regular regulations related relations relationship release released releases
relevant religion remember remote remove rent rental rentals repair replies reply report reported
reports republic request require required requirements requires research reserved resolution resort
resource resources respect respective response responsibility responsible rest restaurant
restaurants result results retail return returns review reviews richard right rights ring ringtones
risk risky river road robert robot rock rod role room rooms root rose rot round royal rub ruby rule
rules run running russian safe safety said saint sale sales sam same sample san santa sat satellite
saturday sauna save saw say says scale schedule school schools science sciences scientific score
scott screen sea search searches season sec second seconds secret secretary secs section sections
sector secure security see seems seen select selected selection self sell seller sellers selling
semi send senior sense sent sep september serial series server servers service services session set
sets setting settings seven several sex sexy shall share she sheet ship shipping ships shirt shoes
shop shopping short shot should show showing shown shows sic sid side sign signal significant silver
sim similar simple simply since single sip site sites situation six size skills skin skip slim slot
slow small smith so social society soft software sold solution solutions some someone something
sometimes son song songs sony soon sort sound source sources south southern space spain spam spanish
spas special species specific specified speed sperm spin spine sponsored sport sports spring square
st staff stage stand standard standards star stars start started starting state statement states
station statistics status stay steel step steve still stock stone stop storage store stores stories
story strategy stream street string strong structure student students studies studio study stuff
style sub subject subjects submit submitted subscribe success successful such sud suite summary
summer sun sunday super supplies supply support supported sure surface surgery survey switch syn
system systems table take taken takes taking talk target task tax teacher teachers teaching team
tech technical techniques technologies technology teen teens tel telephone television tell
temperature ten ter term terms terrorist test testing tests texas text than thank thanks that the
their them themselves then theory therapy there therefore these they thing things think thinking
third this thomas those though thought thousands thread three through throughout thu thursday thus
tickets time times tips title titles to today together token told tom too took tool tools top topic
topics total tour town toxin toys track trade trademarks trading traditional traffic training trans
transfer transport transportation travel treatment tree trek trial trip true trust try trying tue
tuesday turn two type types under understand understanding union unique unit united units university
unknown unless until up update updated updates upgrade upon us use used useful user username users
uses using usually vacation vagina vale valid valley value values van variety various vegas vehicle
version very via viagra video videos view views village vine virginia virtual virus vision visit
visitors visual voice vol volume vote wait walk wall wan want wanted war warning was wash washington
waste watch watches water way ways we weather web webcam webinar website websites wed wedding
wednesday week weekly weeks weight welcome well went were west western what when where whether which
while white who whole whose why wide wife wild will william win wind window windows wine winter
wireless wish with within without woman women won wood word words work workers working works world
worldwide worth would write writing written wrong wrote xii xxx yahoo year years yellow yes yet york
you young your yourself youth zealand zip zone
"""
COMMON_ENGLISH_WORDS = frozenset(_COMMON_ENGLISH_WORDS_RAW.split())


def is_common_english_word(token: str) -> bool:
    """True для частых английских слов, которым нельзя разрешать транслит-матчинг."""
    return token.casefold() in COMMON_ENGLISH_WORDS


TOKEN_RE = re.compile(r"\w+", re.UNICODE)
LETTER_SEPARATORS = " .-_*"
SPACED_LETTERS_RE = re.compile(r"(?<![\w])(?:[^\W\d_][ .\-_*]){3,}[^\W\d_](?![\w])", re.UNICODE)
REPEATS_RE = re.compile(r"(\w)\1{2,}", re.UNICODE)
BRACKET_DOT_RE = re.compile(r"\s*[\[({<]\s*[.。．]\s*[\])}>]\s*")
HXXP_RE = re.compile(r"\bhxxp(s?)", re.IGNORECASE)
DOT_WORD_RE = re.compile(
    r"(?<=[\w])\s*(?:[\[({<]\s*)?(?:dot|точка)(?:\s*[\])}>])?\s*(?=[\w])",
    re.IGNORECASE,
)
SPACED_DOT_RE = re.compile(r"(?<=[\w])\s+\.\s+(?=[\w])")
SPACED_SLASH_RE = re.compile(r"\s*/\s*")
# Keep the left boundary: removing it turns a mention into an email local part.
SPACED_AT_RE = re.compile(r"@\s*")
DEFANGED_AT_RE = re.compile(r"(?<!\w)[\[({]\s*(?:at|@|собака)\s*[\])}]\s*", re.I)
SPACED_SCHEME_RE = re.compile(r"\bh\s*([tx])\s*\1\s*p\s*(s?)\s*:\s*/\s*/\s*", re.I)
TG_SHORT_RE = re.compile(r"(?<![\w.])[tтτ]\s*\.\s*[mмμ]\s*[eеε](?=\s*/)", re.I)
SPACED_HANDLE_RE = re.compile(
    r"(?:(?<!\w)@|\bt\.me/)([a-z](?: [a-z0-9_]){4,31})(?!\w|\.[\w-])", re.I
)
INVITE_PLUS_SPACE_RE = re.compile(r"(?i:(t\.me|telegram\.me|telegram\.dog))/\+\s+(?=[\w-])")
IDEOGRAPHIC_DOTS = "。｡．"
ZERO_WIDTH_AND_BIDI = {
    "\u00ad",
    "\u061c",
    "\u180e",
    "\u200b",
    "\u200c",
    "\u200d",
    "\u200e",
    "\u200f",
    "\u202a",
    "\u202b",
    "\u202c",
    "\u202d",
    "\u202e",
    "\u2060",
    "\u2066",
    "\u2067",
    "\u2068",
    "\u2069",
    "\ufeff",
}


def _cap(text: str) -> str:
    return text[:MAX_TEXT_CHARS] if len(text) > MAX_TEXT_CHARS else text


def strip_invisible(text: str) -> str:
    result: list[str] = []
    for ch in text:
        if ch in ZERO_WIDTH_AND_BIDI:
            continue
        category = unicodedata.category(ch)
        if category in {"Cf", "Mn", "Me"}:
            continue
        if category in {"Cc", "Zl", "Zp"} or ch in "\u00a0\u2028\u2029\u202f\u205f":
            result.append(" ")
            continue
        result.append(ch)
    return "".join(result)


def _scripts(token: str) -> tuple[int, int, int]:
    cyrillic = 0
    latin = 0
    greek = 0
    for ch in token:
        low = ch.lower()
        if "а" <= low <= "я" or low == "ё":
            cyrillic += 1
        elif "a" <= low <= "z":
            latin += 1
        elif low in GREEK_CONFUSABLES:
            greek += 1
    return cyrillic, latin, greek


def _decode_token(token: str) -> str:
    cyrillic, latin, greek = _scripts(token)
    if not cyrillic and not latin and not greek:
        return token
    value = token
    foreign = latin + greek
    if cyrillic and foreign:
        if cyrillic >= foreign:
            value = value.translate(LATIN_TO_CYRILLIC).translate(GREEK_TO_CYRILLIC)
            value = value.translate(LEET_CYRILLIC)
        else:
            value = value.translate(CYRILLIC_TO_LATIN).translate(GREEK_TO_LATIN)
            value = value.translate(LEET_LATIN)
    elif cyrillic:
        value = value.translate(LEET_CYRILLIC)
    elif latin:
        value = (
            value.translate(GREEK_TO_LATIN).translate(LEET_LATIN)
            if greek
            else value.translate(LEET_LATIN)
        )
    elif greek:
        value = value.translate(GREEK_TO_LATIN).translate(LEET_LATIN)
    letters = sum(1 for ch in value if ch.isalpha())
    digits = sum(1 for ch in value if ch.isdigit())
    if letters < 2 or letters * 2 < len(value) or (digits and letters == 1):
        return token
    return REPEATS_RE.sub(r"\1", value)


def _join_spaced_letters(text: str) -> str:
    return SPACED_LETTERS_RE.sub(
        lambda match: "".join(ch for ch in match.group(0) if ch not in LETTER_SEPARATORS),
        text,
    )


def _fold_text(text: str) -> str:
    value = unicodedata.normalize("NFKC", _cap(text)).casefold().replace("ё", "е")
    # Decompose Latin accents only: decomposing all scripts would turn й into и.
    value = re.sub(
        r"[\u00c0-\u024f\u1e00-\u1eff]",
        lambda match: unicodedata.normalize("NFD", match.group()),
        value,
    )
    return strip_invisible(value)


def normalize_text(text: str) -> str:
    if not text:
        return ""
    value = _fold_text(text)
    value = _join_spaced_letters(value)
    value = TOKEN_RE.sub(lambda match: _decode_token(match.group(0)), value)
    return re.sub(r"\s+", " ", value).strip()


def latin_skeleton(text: str, *, deleet: bool = False) -> str:
    if not text:
        return ""
    value = _fold_text(text)
    value = value.translate(CYRILLIC_TO_LATIN_TRANSLIT).translate(GREEK_TO_LATIN)
    if deleet:
        value = value.translate(LEET_LATIN)
    return re.sub(r"\s+", " ", value).strip()


def normalize_link_text(text: str, *, casefold: bool = True, translit: bool = True) -> str:
    if not text:
        return ""
    value = unicodedata.normalize("NFKC", _cap(text))
    value = strip_invisible(value)
    value = re.sub(r"\s+", " ", value)
    for dot in IDEOGRAPHIC_DOTS:
        value = value.replace(dot, ".")
    value = SPACED_SCHEME_RE.sub(r"http\2://", value)
    value = HXXP_RE.sub(lambda match: "http" + match.group(1), value)
    value = BRACKET_DOT_RE.sub(".", value)
    value = DOT_WORD_RE.sub(".", value)
    value = TG_SHORT_RE.sub("t.me", value)
    value = SPACED_DOT_RE.sub(".", value)
    value = SPACED_SLASH_RE.sub("/", value)
    value = DEFANGED_AT_RE.sub("@", value)
    value = SPACED_AT_RE.sub("@", value)
    value = SPACED_HANDLE_RE.sub(lambda match: match.group().replace(" ", ""), value)
    value = INVITE_PLUS_SPACE_RE.sub(lambda match: f"{match.group(1)}/+", value)
    value = re.sub(r"\s+", " ", value)
    if casefold:
        value = value.casefold()
    if translit:
        value = value.translate(CYRILLIC_TO_LATIN)
    return value.strip()


def _looks_like_leet(token: str) -> bool:
    letters = sum(1 for ch in token if ch.isalpha())
    if letters < 2:
        return False
    return bool(re.search(r"[^\W\d_][0-9]+[^\W\d_]", token, re.UNICODE))


def has_obfuscation(text: str) -> bool:
    if not text:
        return False
    text = unicodedata.normalize("NFC", text)
    if any(
        ch in ZERO_WIDTH_AND_BIDI or unicodedata.category(ch) in {"Cf", "Mn", "Me"} for ch in text
    ):
        return True
    if BRACKET_DOT_RE.search(text) or HXXP_RE.search(text):
        return True
    if any(dot in text for dot in IDEOGRAPHIC_DOTS):
        return True
    if SPACED_DOT_RE.search(text):
        return True
    if SPACED_LETTERS_RE.search(text):
        return True
    if re.search(r"\b(?:hxxp|hxxps)\b", text, re.IGNORECASE):
        return True
    for token in TOKEN_RE.findall(unicodedata.normalize("NFKC", text)):
        cyrillic, latin, greek = _scripts(token)
        if (cyrillic and (latin or greek)) or (latin and greek):
            return True
        if _looks_like_leet(token):
            return True
    return False


# Bound both sides so a long non-address cannot trigger repeated unbounded scans.
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,253}\.[A-Za-z]{2,63}\b")


def mask_pii(text: str) -> str:
    value = EMAIL_RE.sub("[EMAIL]", text)
    value = re.sub(r"(?<!\d)(?:\d[ -]?){16}(?!\d)", "[CARD]", value)
    value = re.sub(
        r"(?<!\d)(?:\+?7|8)[\s(-]?\d{3}[\s)-]?\d{3}[\s-]?\d{2}[\s-]?\d{2}(?!\d)",
        "[PHONE]",
        value,
    )
    value = re.sub(r"(?<!\d)\b\d{3}-\d{2}-\d{3}-\d{2}\b(?!\d)", "[SNILS]", value)
    return value
