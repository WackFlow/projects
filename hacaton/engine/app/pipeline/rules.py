"""YAML-правила L1, морфологический матчер, контекст и текстовые правила чата."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import pymorphy3
import yaml

from app.pipeline.base import Category, Finding, Severity, score_to_severity
from app.pipeline.normalize import (
    cyrillic_to_latin,
    english_stem_variants,
    is_common_english_word,
    latin_to_cyrillic_variants,
    normalize_text,
)

RULES_DIR = Path(__file__).resolve().parents[2] / "data" / "rules"
LEXICON_DIR = Path(__file__).resolve().parents[2] / "data" / "lexicons"
TOKEN_RE = re.compile(r"[a-zа-я0-9*]+", re.UNICODE)
PUNCT_RE = re.compile(r"[^\w\s*]", re.UNICODE)
MAX_PARSED_RULE_TERMS = 120
MAX_RULE_TERM_LEN = 80

STRONG_WARNING_RE = re.compile(
    r"осторожн|будьте внимательн|бдительн|не переходи|не сообщай|не отправляй|"
    r"не присылай|не пересылай|не вводи|не верь|не ведитесь|не открывай|не скачивай|"
    r"не устанавливай|не переводи|не плати|не оплачивай|не отвечай|не соглашай|"
    r"не берись|не беритесь|не устраивай|не устраивайтесь|не работай|не работайте|"
    r"избегай|избегайте|откажись|откажитесь|не покупай|не покупайте|не накручивай|"
    r"не накручивайте|"
    r"никогда не\s+(?:\w+\s+){0,2}(?:проси|спрашива|запрашива|сообщай|отправляй|переходи|"
    r"вводи|называй|диктуй|плати|переводи|открывай|скачивай|верь|соглашай|берись|"
    r"устраивай|работай)|"
    r"как распознать|признаки|памятк|кибербезопасн|информационн\w+\s+безопасност|"
    r"правил\w*\s+безопасност|техник\w*\s+безопасност|не попадитесь|ловушк|фейк|подделк|"
    r"недопустим|осужда|не просят|не просит|не спрашивают|не спрашивает|"
    r"не запрашивают|не запрашивает|не играй|игровая зависимость|нельзя|"
    r"сообщите взрослым|берегите|"
    # EN: явные предупреждения и запреты.
    r"\bwarning\b|\bcaution\b|\bbeware\b|\balert\b|"
    r"\bs(?:tay|t)\s+(?:safe|careful|vigilant)\b|\bprotect\s+yourself\b|"
    r"\bnever\s+(?:share|give|send|reveal|disclose|provide|tell|enter|type|forward|"
    r"click|open|follow|pay|transfer|wire|install|download|grant|trust|reply|call)\b|"
    r"\b(?:do\s+not|don'?t|dont)\s+(?:share|give|send|reveal|disclose|provide|tell|enter|"
    r"type|forward|click|open|follow|pay|transfer|wire|install|download|grant|trust|"
    r"reply|call|verify|confirm)\b|"
    r"\bavoid\s+(?:clicking|sharing|sending|opening|following|paying|transferring|"
    r"scams?|phishing|fraud)\b|"
    r"\bhow\s+to\s+(?:recognize|spot|identify|avoid|protect|report|tell|check|verify|"
    r"stay\s+safe|not\s+fall)\b|"
    r"\bhow\s+do\s+(?:i|you)\s+(?:know|verify|tell|check|protect|report|avoid|spot)\b|"
    r"\b(?:recognize|spot|identify|detect|avoid|prevent|report)\s+(?:a\s+|an\s+|the\s+)?"
    r"(?:phishing|scams?|fraud|attack|attempt)\b|"
    r"\b(?:phishing|scam|fraud)\s+(?:awareness|prevention|protection|education|report|"
    r"checker|guide|tips?|examples?|signs?|red\s+flags?)\b|"
    r"\b(?:red\s+flags?|signs?\s+of|tips?\s+(?:to|for)\s+(?:avoid|spot|recognize)|"
    r"examples?\s+of|guide\s+to)\b|"
    # Транслит русских предупреждений.
    r"\bostorozhno\b|\bostorozhneye?\b|\bbditelnyy?\b|\bvnimatelnyy?\b|"
    r"\bpredosterezheniye?\b|\bpreduprezhdeniye?\b|\bpreduprezhden\w*\b|"
    r"\bnikogda\s+ne\b|"
    r"\bne\s+(?:soobshch\w*|otprav\w*|perevod\w*|vvod\w*|nazyv\w*|dikt\w*|"
    r"perekhod\w*|otkryv\w*|skach\w*|ustanav\w*|plat\w*|oplach\w*|ver\w*|"
    r"popad\w*|del\w*)\b|"
    r"\bkak\s+(?:raspoznat|ponyat|vyiyavit|otlichit|zashchit\w*|proverit|ne\s+stat)\b|"
    r"\bpriznak\w*|\bpamyatk\w*|\bkiberbezopasn\w*|\bnovost\w*|\bstaty\w*|"
    r"\bstate\w*|\brassledovan\w*|\breportyazh\w*|\bobzor\w*|\binstrukts\w*|"
    r"\bsovet\w*|\brekomend\w*|\bobyasnil\w*|\brasskazal\w*|\brazobral\w*|"
    r"\bmoshennichesk\w*|\bskhema\s+moshennichestv|"
    r"\bne\s+veryte\b|\bne\s+popadites\b|"
    r"\bmne\s+(?:prislali|prishlo|napisal\w*)|\bpozhaloval\w*|\bobsuzhdayut\b",
    re.IGNORECASE,
)
WARNING_RE = STRONG_WARNING_RE
TOPIC_RE = re.compile(
    r"мошенник|фишинг|скам|развод|обман\w*|взлом\w*|взломали|украли|украден|слили|утекл|"
    r"доксинг|буллинг|кибербуллинг|травл|травил|травит|оскорблени|угрозы|шантаж|"
    r"нелегальн|запрещенн|запрещённ|опасн|закладчик|кладмен|дроппер|вербов|обнал|"
    r"тайник|закладк|теракт|экстремизм|диверси|саботаж|джихад|шахид|поджог|взрывчатк|"
    r"пирамид|казино|букмекер|ставки на спорт|накрутк|крипт|инвестиц|проститут|эскорт|"
    r"интим|вебкам|безопасный счет|безопасный счёт|резервный счет|резервный счёт|"
    r"код из смс|код подтверждения|icloud|айклауд|apple id|сим-карт|сим карт|"
    r"подарочная карта|удаленный доступ|удалённый доступ|предоплата|залог|выигрыш|"
    r"лотерея|наследство|компенсация|возврат средств|техподдержка|дроп|"
    # EN
    r"\bscam(?:s|mer|mers|ming)?\b|\bphishing\b|\bfraud\w*\b|\bhack(?:er|ers|ing|ed)?\b|"
    r"\bmalware\b|\bransomware\b|\bstolen\b|\bleak(?:ed|s)?\b|\bdox(?:x)?(?:ing|ed)?\b|"
    r"\bbully(?:ing|ied)?\b|\bharass(?:ment|ing|ed)?\b|\bthreat(?:s|ening)?\b|"
    r"\bblackmail\b|\bextortion\b|"
    r"\baccount\s+(?:blocked|suspended|locked|compromised|hacked)\b|"
    r"\bblocked\s+account\b|\bverify\s+(?:your\s+)?account\b|"
    r"\bsecurity\s+(?:code|alert)\b|\bpassword\s+reset\b|\breset\s+(?:your\s+)?password\b|"
    r"\bone[-\s]?time\s+code\b|\bsms\s+code\b|\bverification\s+code\b|"
    r"\bgift\s+cards?\b|\bremote\s+access\b|\bdelivery\s+fee\b|\bparcel\b|"
    r"\bprepaid\b|\badvance\s+payment\b|\bdeposit\b|\bcrypto(?:currency)?\b|"
    r"\bbitcoin\b|\binvestment\b|\bcasino\b|\bbetting\b|\bponzi\b|\bpyramid\s+scheme\b|"
    r"\bmlm\b|\bdrugs?\b|\bstash\b|\bdrop(?:per|ping|s)?\b|\bcourier\b|"
    r"\bmoney\s+mule\b|\bjob\s+offer\b|\bhiring\b|\bvacancy\b|\bwork\s+from\s+home\b|"
    r"\bpassport\b|\bcard\s+details\b|\bseed\s+phrase\b|\bprivate\s+key\b|\b2fa\b|"
    r"\bcvv\b|\bpin\b|\bssn\b|\bsin\b|"
    # Транслит
    r"\bmoshennik\w*|\bmoshennichestv\w*|\bfishing\w*|\bskam\w*|\brazvod\w*|"
    r"\bobman\w*|\bvzlom\w*|\bukral\w*|\butechl\w*|\bdoks\w*|\bbulling\w*|"
    r"\btravl\w*|\bugroz\w*|\bshantazh\w*|\bnelegal\w*|\bzapresh\w*|\bopasn\w*|"
    r"\bzakladk\w*|\bzakladchik\w*|\bkradmen\w*|\bdropper\w*|\bverbov\w*|"
    r"\bobnal\w*|\btainik\w*|\bterakt\w*|\bekstremizm\w*|\bdivers\w*|"
    r"\bpodzhog\w*|\bvzryvchat\w*|\bpiramid\w*|\bkazino\w*|\bbukmeker\w*|"
    r"\bstavki\s+na\s+sport\b|\bnakrutk\w*|\bkript\w*|\binvestits\w*|"
    r"\bprostit\w*|\beskort\w*|\bintim\w*|\bwebkam\w*|"
    r"\bbezopasnyy\s+(?:schet|shchet)\b|\brezervnyy\s+(?:schet|shchet)\b|"
    r"\bkod\s+iz\s+sms\b|\bkod\s+podtverzhdeniya\b|\bayklaud\b|\bapple\s+id\b|"
    r"\bsim[-\s]?kart\w*|\bpodarochnaya\s+karta\b|\budalennyy\s+dostup\b|"
    r"\bpredoplata\b|\bzalog\w*|\bvyigrysh\w*|\blotereya\w*|\bnasledstvo\w*|"
    r"\bkompensats\w*|\bvozvrat\s+sredstv\b|\btekhpodderzhk\w*"
)
REPORT_RE = re.compile(
    r"мне пришл|мне написал|мне пришло|мне позвонил|прислали|получил сообщен|спрашивает|"
    r"предлагают|цитат|цитирует|написал|написала|рассказал|рассказала|разобрал|разбира|"
    r"рассмотрел|объяснил|новост|стать[яиюе]|блог|расследован|репортаж|полици|"
    r"\b(?:мвд|фсб|фсо|суд)\b|судебн|задержали|арестовали|приговор|жалоб|заявлен|"
    r"пожаловал|обсуждают|обсуждени|вопрос|кто сталкивался|кто знает|подскажите|"
    r"что делать|похоже на|является ли|сомнительн|подозрительн|предупрежд\w*|"
    r"информир\w*|писал|пишет что|жалуется|пишут|звонят|"
    r"\bкто[-\s]?(?:то|нибудь|либо)\b|"
    r"\bкто\s+(?:знает|сталкивался|пробовал|пользовался|встречал|слышал|видел|"
    r"читал|думает|может|подскажет|посоветует|объяснит|в\s+курсе)\b|"
    r"\b(?:по|пере)звонил\w*|"
    r"это\s+(?:мошенник\w*|мошенничеств\w*|развод\w*|скам\w*|обман\w*|фишинг\w*)|"
    # EN: явные маркеры сообщения/обсуждения/новости/вопроса о схеме.
    r"\b(?:they|he|she|someone|somebody|the\s+bank|my\s+bank|support|scammers?)\s+"
    r"(?:wrote|sent|said|told|claimed|asked|called|texted|messaged|warned|reported)\b|"
    r"\b(?:asked|told|called|messaged|texted)\s+me\b|"
    r"\b(?:i|we)\s+(?:received|got|saw|found|noticed)\s+(?:a\s+|an\s+|the\s+|this\s+|that\s+)?"
    r"(?:message|email|sms|text|call|letter|link|offer|notification|suspicious|phishing|"
    r"scam|fake|weird|strange)\b|"
    r"\b(?:received|got)\s+(?:a\s+|an\s+|this\s+|the\s+)?(?:message|email|sms|text|call|"
    r"letter|offer|notification)\b|"
    r"\bnews\b|\barticle\b|\bblog\b|\bpost(?:ed)?\b|\bpublished\b|\breport(?:ed|s)?\s+"
    r"(?:says|shows|finds|on|about|that)\b|\breported\b|\bresearchers?\b|\bpolice\b|"
    r"\binvestigation\b|\bstudy\s+(?:says|shows|finds)\b|\baccording\s+to\b|"
    r"\bexplained\b|\bexplains\b|\bwarned\b|\bwarns\b|\bdiscuss(?:ed|ion)\b|"
    r"\b(?:is|looks|seems)\s+(?:like\s+)?(?:this\s+|that\s+|it\s+)?(?:a\s+|an\s+)?"
    r"(?:phishing|scam|fraud|fake|legit|real|safe|legal)\b|"
    r"\b(?:legit|real)\s+or\s+(?:scam|fake)\b|"
    r"\b(?:this|that|it)\s+is\s+(?:a\s+)?(?:scam|phishing|fraud|fake)\b|"
    r"\bwhat\s+should\s+i\s+do\b|\bshould\s+i\s+(?:click|trust|reply|share|pay|send|"
    r"give|report|block|invest|donate)\b|"
    r"\bhas\s+anyone\s+(?:seen|got|received|tried|used)\b|\banyone\s+know\s+if\b|"
    r"\b(?:does|did|has)\s+anyone\s+know\b|\bwho\s+(?:knows|tried|can|has|might)\b|"
    r"\bwhat\s+do\s+you\s+think\b|"
    # транслит вопросительных обсуждений
    r"\bkto\s+(?:znaet|proboval|stalkivalsya|slyshal|videl|chital|mozhet|"
    r"podskazhet|posovetuyet|v\s+kurse)\b|"
    # Транслит
    r"\bmne\s+(?:prislali|prishlo|napisali|pozvonili|napishut|pishut)\b|"
    r"\bnapisal\w*|\brasskazal\w*|\bobyasnil\w*|\brazobral\w*|\bnovost\w*|"
    r"\bstaty\w*|\bstate\w*|\brassledovan\w*|\breportyazh\w*|\bblog\w*|"
    r"\bpolits\w*|\bzhalob\w*|\bpozhaloval\w*|\bpishut\b|\bzvo?nyat\b|"
    r"\beto\s+(?:moshennik\w*|moshennichestv\w*|razvod\w*|skam\w*|obman\w*|"
    r"fishing\w*|phishing\w*)|"
    r"\bkto\s+stalkivalsya\b|\bkto\s+znaet\b|\bpodskazhite\b|\bposovetuyte\b|"
    r"\bchto\s+delat\b|\bstoit\s+li\b|\bmozhno\s+li\b|\bpohozhe\s+na\b|"
    r"\byavlyaetsya\s+li\b|\bsomniteln\w*|\bpodozriteln\w*|\bpredupred\w*|"
    r"\bpreduprezhden\w*",
    re.IGNORECASE,
)
ATTACK_DENIAL_RE = re.compile(
    r"(?:это|мы|я|тут|здесь)\s+не\s+(?:мошенник\w*|развод\w*|скам\w*|обман\w*|фишинг\w*)"
)
ABUSE_REPORT_RE = re.compile(
    r"оскорблени|оскорбляют|оскорбляли|оскорбил|оскорбила|обзывают|обзывали|обозвал|"
    r"обозвала|назвал|назвала|называют|травили|травит|буллинг|кибербуллинг|"
    r"издеваются|преследуют|преследовал|пожаловал|жалоб|"
    r"заявление|полици|\bсуд\b|судебн|новост|стать[яиюе]|рассказал|написал|написала|"
    r"сказал|сказала|говорит|сообщил|сообщила|обсуждают|осужда|недопустим|нельзя|цитат|скрин|"
    # EN
    r"\b(?:bullied|bullying|harass(?:ed|ment|ing)?|insult(?:ed|s|ing)?|threatened|"
    r"abused|mocked|humiliated|discriminat(?:ed|ion)|hate\s+speech|slur|offensive)\b|"
    r"\b(?:news|article|blog|police|reported|report|researchers?|study|explained|"
    r"discussion|thread|post|quoted|screenshot|statement|condemned|unacceptable|"
    r"not\s+acceptable)\b|"
    # Транслит
    r"\b(?:oskorbl\w*|travl\w*|bulling\w*|kiberbulling\w*|ugrozh\w*|zhalob\w*|"
    r"zayavlen\w*|polits\w*|novost\w*|staty\w*|state\w*|rasskazal\w*|napisal\w*|"
    r"skazal\w*|soobshchil\w*|obsuzhdayut\w*|osuzhdayut\w*|nedopustim\w*|nelzya|"
    r"tsitat\w*|skrin\w*)\b",
    re.IGNORECASE,
)
NEGATED_ADVICE_RE = re.compile(
    r"(?:\bне|никогда не|ни в коем случае не)\s+(?:\w+\s+){0,2}"
    r"(?:переход\w*|сообщ\w*|отправ\w*|присыла\w*|пересыла\w*|ввод\w*|введ\w*|верь\w*|"
    r"верить|открыва\w*|скачива\w*|устанавлива\w*|перевод\w*|плат\w*|оплат\w*|"
    r"отвеча\w*|называ\w*|показыва\w*|рассказыва\w*|дикту\w*|клик\w*|жми\w*|жать|"
    r"вступ\w*|регистрир\w*)|"
    r"\b(?:do\s+not|don'?t|dont|never|avoid|stop)\s+(?:\w+\s+){0,2}"
    r"(?:click\w*|share\w*|send\w*|reveal\w*|disclose\w*|provide\w*|tell\w*|enter\w*|"
    r"type\w*|forward\w*|open\w*|follow\w*|download\w*|install\w*|pay\w*|transfer\w*|"
    r"wire\w*|give\w*|trust\w*|reply\w*|call\w*|verify\w*|confirm\w*)|"
    r"\b(?:ne|nikogda\s+ne)\s+(?:\w+\s+){0,2}"
    r"(?:soobshch\w*|otprav\w*|peresyl\w*|vvod\w*|vved\w*|ver\w*|verit\w*|"
    r"otkryv\w*|skach\w*|ustanav\w*|perevod\w*|plat\w*|oplach\w*|otvech\w*|"
    r"nazyv\w*|pokazyv\w*|rasskazyv\w*|dikt\w*|klik\w*|zhm\w*|zhat\w*|"
    r"vstup\w*|registrir\w*|perekhod\w*|nazhim\w*|otpravlyay\w*|vvodit\w*|"
    r"soobshchat\w*)",
    re.IGNORECASE,
)
SOLICIT_RE = re.compile(
    r"\b(?:пиши|напиши|пишите|напишите|стучись|переходи|перейдите|жми|жмите|"
    r"нажми|нажмите|вступай|вступайте|вступи|регистрируйся|регистрируйтесь|"
    r"зарегистрируйся|оформляй|оформляйте|оформи|оставляй|оставляйте|заполни|заполните|"
    r"введи|введите|вводи|вводите|скинь|скиньте|переведи|переведите|переводи|переводите|"
    r"отправь|отправьте|отправляй|отправляйте|назови|назовите|продиктуй|продиктуйте|"
    r"пришли|пришлите|сообщи|сообщите|заходи|заходите|зайди|зайдите|скачай|скачайте|"
    r"установи|установите|подпишись|подпишитесь|подписывайся|подписывайтесь|"
    r"зарабатывай|заработай|заработайте|присоединяйся|присоединяйтесь|оплати|оплатите|"
    r"позвони|позвоните|звони|звоните|перезвони|перезвоните|обращайтесь|"
    r"обращайся|залетай|залетайте|подключайся|подключайтесь|кроме меня|кроме нас|"
    r"только мне|только нам|мне в лс|мне лично|сообщите мне|пришлите мне|скиньте мне|"
    r"отправьте мне|"
    # EN imperatives/requests (прошедшее время и предупреждения не срабатывают).
    r"click|tap|press|follow|join|subscribe|register|sign\s+up|apply|confirm|verify|"
    r"enter|provide|send|share|tell|give|call|text|reply|transfer|pay|wire|buy|"
    r"purchase|download|install|open|visit|contact|message|dm|write|check|"
    # Транслит императивов.
    r"pishi|napishi|pishite|napishte|stuchis|perekhodi|perekhodite|zhmi|zhmite|"
    r"nazhmi|nazhmite|vstupay|vstupayte|vstupi|registriruysya|registriruy|"
    r"oformlyay|oformi|ostavlyay|zapolni|vvedi|vvedite|skini|skinte|perevedi|"
    r"perevedite|perevod|otprav|otpravte|otpravlyay|otpravlyayte|nazovi|nazovite|"
    r"prodiktuy|prodiktuyte|prishli|prishlite|soobshchi|soobshchite|zakhodi|"
    r"zakhodite|zaydi|zaydite|skachay|skachayte|ustanovi|ustanovite|podpishis|"
    r"podpishites|podpisyvaysya|podpisyvaytes|zarabatyvay|zarabotay|prisoedinyaysya|"
    r"pozvoni|pozvonite|zvoni|zvonite|obrashchaysya|obrashchaytes)\b",
    re.IGNORECASE,
)
TARGETED_ACTION_RE = re.compile(
    r"\b(?:нужно|необходимо|требуется)\s+(?:срочно\s+)?перевести\s+"
    r"(?:деньги|остаток|средства)\s+на\s+(?:безопасный|резервный|защищенный)\s+счет\b|"
    r"\b(?:проверь|проверьте|проверить|открой|откройте|открыть|посмотри|посмотрите)\s+"
    r"(?:аккаунт|профиль|баланс|данные|карту|счет|счёт|заявку|статус|подписку|почту|"
    r"безопасность|уведомления|информацию|ссылки|сайт|приложение|личный кабинет)\b|"
    r"\b(?:check|verify|confirm|open|update|restore|unlock|review)\s+"
    r"(?:your\s+)?(?:account|profile|balance|details|card|wallet|payment|order|"
    r"status|subscription|email|security|notifications|link|website|app|login)\b|"
    r"\b(?:prover|proverte|otkroi|otkroite|posmotri|posmotrite)\s+"
    r"(?:akkaunt|profil|balans|dannye|kartu|schet|zayavku|status|podpisku|poch?tu|"
    r"bezopasnost|uvedomleniya|informatsiyu|sait|sait|prilozhenie)\b",
    re.IGNORECASE,
)
QUOTED_SPAN_RE = re.compile(r"«[^«»]*»|\"[^\"]*\"|“[^“”]*”")
CONTEXT_LINK_RE = re.compile(
    r"(?:https?://|www\.)\S+|"
    r"\b(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}\b",
    re.IGNORECASE,
)
REPORT_ADVICE_RE = re.compile(
    r"\b(?:сообщи|сообщите|расскажи|расскажите|напиши|напишите|обратись|обратитесь)\s+"
    r"(?:об\s+этом|о\s+н[её]м|о\s+ней|о\s+подобн\w*|админу|администратору|"
    r"в\s+поддержк\w*|полици\w*|родител\w*|взросл\w*)|"
    r"\b(?:report|flag|tell|inform|notify|contact|message|write)\s+"
    r"(?:it|this|them|that|the\s+(?:message|link|account|user|scam|fraud|phishing))?"
    r"\s*(?:to\s+)?(?:the\s+|your\s+)?(?:admin|administrator|support|moderator|police|"
    r"bank|parents|teacher|authorities)\b|"
    r"\b(?:report|flag)\s+(?:it|them|this|that)\b|"
    r"\b(?:soobshchi|soobshchite|rasskazhi|rasskazhite|napis\w*|obratis|obratites)\s+"
    r"(?:ob\s+etom|o\s+nem|o\s+ney|administratoru|adminu|v\s+podderzhk\w*|"
    r"polits\w*|roditel\w*|vzrosl\w*)\b",
    re.IGNORECASE,
)
QUESTION_RE = re.compile(
    r"\?|^(?:как|кто|где|что|почему|зачем|когда|сколько|можно ли|стоит ли|подскажите|"
    r"посоветуйте|интересно|объясните|как думаете|кто знает|кто сталкивался|"
    r"how|what|why|where|who|when|which|is|are|can|could|should|do|does|did|has|"
    r"have|anyone|kak|kto|gde|chto|pochemu|zachem|kogda|skolko|mozhno\s+li|"
    r"stoit\s+li|podskazhite|posovetuyte|interesno|obyasnite)\b",
    re.IGNORECASE,
)
CHAT_RULE_STOP_WORDS = frozenset(
    {
        "и",
        "или",
        "а",
        "но",
        "в",
        "во",
        "на",
        "с",
        "со",
        "к",
        "ко",
        "о",
        "об",
        "от",
        "до",
        "по",
        "для",
        "про",
        "без",
        "при",
        "за",
        "из",
        "не",
        "ни",
        "что",
        "это",
        "как",
        "все",
        "всё",
        "любой",
        "любые",
        "любых",
        "запрещено",
        "запрещены",
        "запрещен",
        "запрещён",
        "запрещена",
        "нельзя",
        "запрет",
        "правила",
        "правило",
        "чат",
        "чате",
        "сообщение",
        "сообщения",
        "сообщениях",
        "писать",
        "пишите",
        "обсуждать",
        "обсуждайте",
        "упоминать",
        "упоминайте",
        "использовать",
        "используйте",
        "пожалуйста",
        "строго",
    }
)
QUOTED_RE = re.compile(r"[«\"'`]([^«»\"'`]{2,80})[»\"'`]")
PROHIBITION_RE = re.compile(
    r"(?:запрещ\w*(?:\s+\w+)?|нельзя(?:\s+\w+)?|"
    r"не\s+(?:обсуждать|обсуждайте|упоминать|упоминайте|писать|пишите|"
    r"использовать|используйте|рекламировать|рекламируйте|спамить|оскорблять|"
    r"переходить|переходите|отправлять|отправляйте|кидать|кидайте)|"
    r"запрет\s+на|без)\s*:?\s*",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class Rule:
    id: str
    category: Category
    title: str
    score: int
    explain: str
    match: Any
    enabled: bool = True
    detector: str = "rules"
    ignore_warning: bool = False
    force_action: str | None = None
    sensitive: bool = False


@dataclass(frozen=True, slots=True)
class TextContext:
    normalized: str
    warning: bool
    solicit: bool
    question: bool
    abuse_report: bool = False


@dataclass(frozen=True, slots=True)
class Lexicon:
    words: frozenset[str]
    prefixes: tuple[str, ...]
    phrases: tuple[tuple[str, ...], ...]


class RuleError(ValueError):
    pass


@lru_cache(maxsize=1)
def get_morph() -> pymorphy3.MorphAnalyzer:
    return pymorphy3.MorphAnalyzer()


@lru_cache(maxsize=60_000)
def word_forms(word: str) -> frozenset[str]:
    forms = {word}
    if word.isdigit() or not word:
        return frozenset(forms)
    morph = get_morph()
    try:
        parses = morph.parse(word)[:6]
    except Exception:
        return frozenset(forms)
    for parse in parses:
        normal = parse.normal_form.replace("ё", "е")
        forms.add(normal)
        forms.add(parse.word.replace("ё", "е"))
    return frozenset(forms)


def _lemmatize_token(token: str) -> str:
    if not token or token.isdigit() or "*" in token:
        return token
    forms = word_forms(token)
    non_self = sorted((form for form in forms if form != token), key=len)
    if non_self:
        return non_self[0]
    return token


@lru_cache(maxsize=50_000)
def tokenize(normalized: str) -> tuple[str, ...]:
    return tuple(t for t in TOKEN_RE.findall(normalized) if t)


def _has_cyrillic(value: str) -> bool:
    return any("а" <= ch <= "я" or ch == "ё" for ch in value)


def _has_latin(value: str) -> bool:
    return any("a" <= ch <= "z" for ch in value)


TERM_LEMMA_GROUPS = {
    "NOUN": "N",
    "ADJF": "A",
    "ADJS": "S",
    "COMP": "C",
    "VERB": "V",
    "INFN": "V",
    "GRND": "V",
    "PRTF": "P",
    "PRTS": "P",
    "ADVB": "D",
    "NUMR": "M",
}


@lru_cache(maxsize=120_000)
def _content_lemmas(word: str) -> frozenset[tuple[str, str]]:
    if not word or word.isdigit() or "*" in word or not _has_cyrillic(word):
        return frozenset()
    try:
        parses = get_morph().parse(word)[:6]
    except Exception:
        return frozenset()
    lemmas: set[tuple[str, str]] = set()
    for parse in parses:
        tag = parse.tag
        pos = str(tag.POS) if tag.POS is not None else ""
        group = TERM_LEMMA_GROUPS.get(pos)
        if not group or "Apro" in tag:
            continue
        lemmas.add((group, parse.normal_form.replace("ё", "е")))
    return frozenset(lemmas)


@lru_cache(maxsize=120_000)
def _tagged_lemmas(word: str) -> frozenset[str]:
    keys: set[str] = set()
    for group, lemma in _content_lemmas(word):
        keys.add(f"lemma:{group}:{lemma}")
    return frozenset(keys)


def _allow_cyrillic_translit(token: str) -> bool:
    """Разрешить латинице раскрываться в кириллицу только для транслита.

    Обычные английские слова (here, her, user, test, credit, bonus и т.п.)
    не должны случайно совпадать с русскими лексиконами/терминами.
    """
    return (
        len(token) >= 3
        and token.isascii()
        and token.isalpha()
        and not is_common_english_word(token)
    )


@lru_cache(maxsize=120_000)
def token_match_keys(token: str) -> frozenset[str]:
    """Ключи токена текста: формы pymorphy + EN-стемы + безопасный транслит."""
    if not token:
        return frozenset()
    base = token.casefold().replace("ё", "е")
    keys: set[str] = {base}
    clean = base.rstrip("*") or base
    if clean != base:
        keys.add(clean)
    if clean.isdigit():
        return frozenset(keys)
    has_cyr = _has_cyrillic(clean)
    has_lat = _has_latin(clean)
    if has_cyr:
        forms = word_forms(clean)
        keys.update(form.replace("ё", "е") for form in forms)
        keys.update(_tagged_lemmas(clean))
    if has_lat:
        if clean.isascii() and clean.isalpha():
            keys.update(english_stem_variants(clean))
        if _allow_cyrillic_translit(clean):
            for variant in latin_to_cyrillic_variants(clean):
                if not variant:
                    continue
                keys.add(variant)
                keys.update(_tagged_lemmas(variant))
    return frozenset(keys)


@lru_cache(maxsize=120_000)
def term_match_keys(term: str) -> frozenset[str]:
    """Ключи терма/лексикона: лемматизация значимых слов и EN-стемы.

    Кросс-скрипт-раскрытие делается на стороне токена текста и только для
    безопасных транслит-кандидатов; терм не порождает латинские транслит-ключи,
    чтобы обычные английские слова не совпадали с русскими терминами.
    """
    if not term:
        return frozenset()
    base = term.casefold().replace("ё", "е")
    keys: set[str] = {base}
    clean = base.rstrip("*") or base
    if clean != base:
        keys.add(clean)
    if clean.isdigit():
        return frozenset(keys)
    has_cyr = _has_cyrillic(clean)
    has_lat = _has_latin(clean)
    if has_cyr:
        keys.update(_tagged_lemmas(clean))
    if has_lat and clean.isascii() and clean.isalpha():
        keys.update(english_stem_variants(clean))
    return frozenset(keys)


def word_keys(token: str) -> frozenset[str]:
    """Совместимый алиас для ключей токена."""
    return token_match_keys(token)


@lru_cache(maxsize=50_000)
def _prefix_candidates(prefix: str) -> tuple[str, ...]:
    # Префикс остаётся в своей письменности; транслит-варианты уже есть в ключах
    # латинского токена (безопасно раскрытого в кириллицу), поэтому обратное
    # кросс-скрипт-расширение префикса не нужно и создаёт коллизии с EN-словами.
    base = prefix.casefold().replace("ё", "е")
    return (base,) if base else ()


@lru_cache(maxsize=50_000)
def _compact_phrase_keys(phrase: tuple[str, ...]) -> frozenset[str]:
    if not phrase or any("*" in part for part in phrase):
        return frozenset()
    raw = "".join(phrase)
    if len(raw) < 4:
        return frozenset()
    keys: set[str] = {raw}
    if _has_cyrillic(raw):
        translit = cyrillic_to_latin(raw)
        if translit:
            keys.add(translit)
    return frozenset(key for key in keys if len(key) >= 4 and not key.isdigit())


@lru_cache(maxsize=32)
def load_lexicon(name: str) -> Lexicon:
    path = LEXICON_DIR / name
    if not path.is_file():
        raise RuleError(f"лексикон не найден: {name}")
    words: set[str] = set()
    prefixes: list[str] = []
    phrases: list[tuple[str, ...]] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        is_prefix = line.endswith("*")
        if is_prefix:
            line = line[:-1]
        line = line.replace("'", "").replace("`", "").replace("’", "")
        normalized = normalize_text(line)
        tokens = tokenize(normalized)
        if not tokens:
            continue
        if is_prefix and len(tokens) == 1:
            if len(tokens[0]) >= 3:
                prefixes.append(tokens[0])
        elif len(tokens) == 1:
            words.add(tokens[0])
        else:
            phrases.append(tokens)
    return Lexicon(
        words=frozenset(words),
        prefixes=tuple(sorted(set(prefixes))),
        phrases=tuple(phrases),
    )


@lru_cache(maxsize=32)
def _lexicon_index(name: str) -> tuple[Any, ...]:
    lexicon = load_lexicon(name)
    word_map_mut: dict[str, set[str]] = {}
    for word in sorted(lexicon.words):
        entry_id = f"w:{word}"
        for key in term_match_keys(word):
            word_map_mut.setdefault(key, set()).add(entry_id)
    word_map = {key: tuple(sorted(ids)) for key, ids in word_map_mut.items()}
    prefix_entries = tuple(
        (_prefix_candidates(prefix), f"pre:{prefix}") for prefix in lexicon.prefixes
    )
    phrase_first_mut: dict[str, set[int]] = {}
    phrase_compact_mut: dict[str, set[int]] = {}
    for index, phrase in enumerate(lexicon.phrases):
        if not phrase:
            continue
        for key in term_match_keys(phrase[0]):
            phrase_first_mut.setdefault(key, set()).add(index)
        for key in _compact_phrase_keys(phrase):
            phrase_compact_mut.setdefault(key, set()).add(index)
    phrase_first = {key: tuple(sorted(ids)) for key, ids in phrase_first_mut.items()}
    phrase_compact = {key: tuple(sorted(ids)) for key, ids in phrase_compact_mut.items()}
    return word_map, prefix_entries, lexicon.phrases, phrase_first, phrase_compact


@lru_cache(maxsize=50_000)
def _term_phrase(term: str) -> tuple[str, ...]:
    normalized = normalize_text(term)
    return tokenize(normalized)


def _term_matches_token(token: str, keys: frozenset[str], term: str) -> bool:
    _ = token
    term = term.casefold().replace("ё", "е")
    if term.endswith("*"):
        prefix = term[:-1]
        if len(prefix) < 3:
            return False
        candidates = _prefix_candidates(prefix)
        return any(key.startswith(candidate) for key in keys for candidate in candidates)
    return not keys.isdisjoint(term_match_keys(term))


def _compile_regex(pattern: str, *, raw: bool = False) -> re.Pattern[str]:
    _ = raw
    return re.compile(pattern)


def _as_expr(item: Any) -> dict[str, Any]:
    if isinstance(item, str):
        return {"term": item}
    if isinstance(item, list):
        return {"all": item}
    if isinstance(item, dict):
        return item
    raise RuleError(f"некорректное выражение правила: {item!r}")


@dataclass(frozen=True, slots=True)
class LexiconSpec:
    name: str | None
    words: tuple[str, ...]
    stems: tuple[str, ...]
    minimum: int
    distinct: bool | int


def _as_string_list(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,) if value.strip() else ()
    if isinstance(value, (list, tuple)):
        result: list[str] = []
        for item in value:
            text = str(item).strip()
            if text:
                result.append(text)
        return tuple(result)
    raise RuleError(f"ожидался список строк: {value!r}")


def _parse_lexicon_spec(value: Any) -> LexiconSpec:
    if isinstance(value, str):
        if not value.strip():
            raise RuleError("пустое имя лексикона")
        return LexiconSpec(name=value, words=(), stems=(), minimum=1, distinct=False)
    if not isinstance(value, dict):
        raise RuleError(f"некорректная спецификация лексикона: {value!r}")
    raw_name = value.get("name") or value.get("file")
    name = str(raw_name) if raw_name else None
    words = _as_string_list(value.get("words") if "words" in value else value.get("word"))
    stems = _as_string_list(value.get("stems") if "stems" in value else value.get("stem"))
    try:
        minimum = int(value.get("min", 1))
    except (TypeError, ValueError) as exc:
        raise RuleError(f"некорректный min лексикона: {value.get('min')!r}") from exc
    if minimum < 1:
        raise RuleError("lexicon.min должен быть >= 1")
    distinct = value.get("distinct", False)
    if isinstance(distinct, bool):
        pass
    elif isinstance(distinct, int):
        if distinct < 1:
            raise RuleError("lexicon.distinct должен быть >= 1")
    else:
        raise RuleError("lexicon.distinct должен быть bool или целым >= 1")
    if not name and not words and not stems:
        raise RuleError("lexicon должен содержать name, words или stems")
    return LexiconSpec(
        name=name,
        words=words,
        stems=stems,
        minimum=minimum,
        distinct=distinct,
    )


class MatchContext:
    NEGATIONS = frozenset(
        {
            "не",
            "ни",
            "нет",
            "без",
            "никогда",
            "нельзя",
            "not",
            "no",
            "never",
            "dont",
            "cannot",
            "cant",
        }
    )

    def __init__(self, text: str) -> None:
        self.raw = text
        self.normalized = normalize_text(text)
        self.tokens = tokenize(self.normalized)
        self._keys: list[frozenset[str]] | None = None

    @property
    def token_keys(self) -> list[frozenset[str]]:
        if self._keys is None:
            self._keys = [token_match_keys(token) for token in self.tokens]
        return self._keys

    @property
    def token_forms(self) -> list[frozenset[str]]:
        return self.token_keys

    def match(self, expr: Any) -> bool:
        if isinstance(expr, str):
            expr = {"term": expr}
        if not isinstance(expr, dict):
            raise RuleError(f"некорректное выражение: {expr!r}")
        return self._evaluate(expr)

    def _phrase_matches_at(self, phrase: tuple[str, ...], index: int) -> bool:
        if index < 0 or index + len(phrase) > len(self.tokens):
            return False
        keys = self.token_keys
        tokens = self.tokens
        return all(
            _term_matches_token(
                tokens[index + offset],
                keys[index + offset],
                phrase[offset],
            )
            for offset in range(len(phrase))
        )

    def _find_phrase(self, phrase: tuple[str, ...], start: int = 0) -> list[int]:
        if not phrase:
            return []
        tokens = self.tokens
        keys = self.token_keys
        length = len(phrase)
        if length == 1:
            term = phrase[0]
            return [
                index
                for index in range(start, len(tokens))
                if _term_matches_token(tokens[index], keys[index], term)
            ]
        positions: list[int] = []
        if length <= len(tokens):
            for index in range(start, len(tokens) - length + 1):
                if self._phrase_matches_at(phrase, index):
                    positions.append(index)
        compact_keys = _compact_phrase_keys(phrase)
        if compact_keys:
            existing = set(positions)
            for index in range(start, len(tokens)):
                if index not in existing and not compact_keys.isdisjoint(keys[index]):
                    positions.append(index)
        positions.sort()
        return positions

    def _prefix_positions(self, stem: str) -> set[int]:
        base = stem.casefold().replace("ё", "е").rstrip("*")
        if len(base) < 2:
            return set()
        candidates = _prefix_candidates(base)
        positions: set[int] = set()
        for index, keys in enumerate(self.token_keys):
            if any(key.startswith(candidate) for key in keys for candidate in candidates):
                positions.add(index)
        return positions

    def _file_lexicon_hits(self, name: str) -> tuple[set[int], set[str]]:
        word_map, prefix_entries, phrases, phrase_first, phrase_compact = _lexicon_index(name)
        positions: set[int] = set()
        entry_ids: set[str] = set()
        for index, keys in enumerate(self.token_keys):
            matched_ids: set[str] = set()
            for key in keys:
                found = word_map.get(key)
                if found:
                    matched_ids.update(found)
            if matched_ids:
                positions.add(index)
                entry_ids.update(matched_ids)
            for candidates, prefix_id in prefix_entries:
                if any(key.startswith(candidate) for key in keys for candidate in candidates):
                    positions.add(index)
                    entry_ids.add(prefix_id)
            phrase_ids: set[int] = set()
            for key in keys:
                found_phrases = phrase_first.get(key)
                if found_phrases:
                    phrase_ids.update(found_phrases)
            for phrase_index in phrase_ids:
                if self._phrase_matches_at(phrases[phrase_index], index):
                    positions.add(index)
                    entry_ids.add(f"p:{phrase_index}")
            compact_ids: set[int] = set()
            for key in keys:
                found_compact = phrase_compact.get(key)
                if found_compact:
                    compact_ids.update(found_compact)
            for phrase_index in compact_ids:
                positions.add(index)
                entry_ids.add(f"p:{phrase_index}")
        return positions, entry_ids

    def _lexicon_positions(self, name: str) -> set[int]:
        return self._file_lexicon_hits(name)[0]

    def _lexicon_spec_hits(self, value: Any) -> tuple[LexiconSpec, set[int], set[str]]:
        spec = _parse_lexicon_spec(value)
        positions: set[int] = set()
        entry_ids: set[str] = set()
        if spec.name:
            file_positions, file_ids = self._file_lexicon_hits(spec.name)
            positions.update(file_positions)
            entry_ids.update(file_ids)
        for word in spec.words:
            phrase = _term_phrase(word)
            found = self._find_phrase(phrase)
            if found:
                positions.update(found)
                entry_ids.add("iw:" + word.casefold().replace("ё", "е"))
        for stem in spec.stems:
            found = self._prefix_positions(stem)
            if found:
                positions.update(found)
                entry_ids.add("is:" + stem.casefold().replace("ё", "е"))
        return spec, positions, entry_ids

    @staticmethod
    def _lexicon_counts_satisfied(
        spec: LexiconSpec,
        positions: set[int],
        entry_ids: set[str],
    ) -> bool:
        if not positions:
            return False
        if isinstance(spec.distinct, bool):
            count = len(entry_ids) if spec.distinct else len(positions)
            return count >= spec.minimum
        threshold = max(spec.minimum, spec.distinct)
        return len(entry_ids) >= threshold

    def _lexicon_item_positions(self, value: Any) -> set[int]:
        spec, positions, entry_ids = self._lexicon_spec_hits(value)
        if not self._lexicon_counts_satisfied(spec, positions, entry_ids):
            return set()
        return positions

    def _lexicon_satisfied(self, value: Any) -> bool:
        spec, positions, entry_ids = self._lexicon_spec_hits(value)
        return self._lexicon_counts_satisfied(spec, positions, entry_ids)

    def _lexicon_value_from_item(self, item: dict[str, Any]) -> Any:
        extras_keys = ("words", "stems", "min", "distinct", "name", "file", "word", "stem")
        extras = {key: item[key] for key in extras_keys if key in item}
        if "lexicon" in item:
            value = item["lexicon"]
            if extras:
                if isinstance(value, str):
                    return {"name": value, **extras}
                if isinstance(value, dict):
                    return {**value, **extras}
            return value
        return extras

    def _item_positions(self, item: Any) -> set[int]:
        if isinstance(item, str):
            phrase = _term_phrase(item)
            return set(self._find_phrase(phrase))
        if isinstance(item, dict):
            if "term" in item:
                return set(self._find_phrase(_term_phrase(str(item["term"]))))
            if "any" in item:
                result: set[int] = set()
                any_values = item["any"]
                if isinstance(any_values, (str, dict)):
                    any_values = [any_values]
                if not isinstance(any_values, list):
                    raise RuleError("any в группе триггера должен быть списком")
                for sub in any_values:
                    result.update(self._item_positions(sub))
                return result
            if any(key in item for key in ("lexicon", "words", "stems", "name", "file")):
                return self._lexicon_item_positions(self._lexicon_value_from_item(item))
        if isinstance(item, (int, float)):
            return set(self._find_phrase(_term_phrase(str(item))))
        raise RuleError(f"некорректный элемент группы: {item!r}")

    def _group_positions(self, group: list[Any]) -> set[int]:
        result: set[int] = set()
        for item in group:
            result.update(self._item_positions(item))
        return result

    def _near_groups(
        self,
        groups: list[list[Any]],
        distance: int,
        *,
        ignore_negated: bool = False,
        negation_window: int = 2,
    ) -> bool:
        if not groups or any(not group for group in groups):
            return False
        positions = [self._group_positions(group) for group in groups]
        if ignore_negated:
            positions = [
                {
                    position
                    for position in group_positions
                    if not self._is_negated(position, negation_window)
                }
                for group_positions in positions
            ]
        if any(not group_positions for group_positions in positions):
            return False
        anchor = positions[0]
        for position in anchor:
            if all(
                any(abs(position - other) <= distance for other in group_positions)
                for group_positions in positions[1:]
            ):
                return True
        return False

    def _is_negated(self, position: int, negation_window: int = 2) -> bool:
        start = max(0, position - max(1, negation_window))
        return any(self.tokens[index] in self.NEGATIONS for index in range(start, position))

    def _parse_trigger_group(self, group: Any) -> tuple[float, list[Any]]:
        if isinstance(group, str):
            return 1.0, [group]
        if isinstance(group, list):
            return 1.0, list(group)
        if isinstance(group, dict):
            try:
                weight = float(group.get("weight", 1.0))
            except (TypeError, ValueError) as exc:
                raise RuleError(
                    f"некорректный weight группы триггера: {group.get('weight')!r}"
                ) from exc
            if "items" in group:
                items: Any = group["items"]
            elif "group" in group:
                items = group["group"]
            elif "any" in group:
                items = group["any"]
            elif "terms" in group:
                items = group["terms"]
            elif "term" in group:
                items = [group["term"]]
            else:
                items = [group]
            if isinstance(items, (str, dict)):
                items = [items]
            elif isinstance(items, list):
                items = list(items)
            else:
                raise RuleError("элементы группы триггера должны быть строкой или списком")
            return weight, items
        raise RuleError(f"некорректная группа триггера: {group!r}")

    def _trigger_group_weights(self, group: Any) -> dict[int, float]:
        default_weight, items = self._parse_trigger_group(group)
        result: dict[int, float] = {}
        for item in items:
            weight = default_weight
            clean_item = item
            if isinstance(item, dict) and "weight" in item:
                try:
                    weight = float(item["weight"])
                except (TypeError, ValueError) as exc:
                    raise RuleError(
                        f"некорректный weight триггера: {item.get('weight')!r}"
                    ) from exc
                clean_item = {key: value for key, value in item.items() if key != "weight"}
            for position in self._item_positions(clean_item):
                if weight > result.get(position, 0.0):
                    result[position] = weight
        return result

    def _triggers(self, payload: Any) -> bool:
        negation_window = 2
        if isinstance(payload, list):
            groups: Any = payload
            window = 5
            min_weight = 1.0
            ignore_negated = False
        elif isinstance(payload, dict):
            groups = payload.get("groups", payload.get("triggers"))
            try:
                window = int(payload.get("window", payload.get("distance", 5)))
            except (TypeError, ValueError) as exc:
                raise RuleError("triggers.window должен быть целым") from exc
            try:
                min_weight = float(payload.get("min_weight", payload.get("threshold", 1)))
            except (TypeError, ValueError) as exc:
                raise RuleError("triggers.min_weight должен быть числом") from exc
            ignore_negated = bool(payload.get("ignore_negated", False))
            try:
                negation_window = int(payload.get("negation_window", 2))
            except (TypeError, ValueError) as exc:
                raise RuleError("triggers.negation_window должен быть целым") from exc
        else:
            raise RuleError("triggers должен быть объектом или списком")
        if not isinstance(groups, list) or not groups:
            return False
        if window < 0:
            return False
        hits_list = [self._trigger_group_weights(group) for group in groups]
        if ignore_negated:
            for hits in hits_list:
                for position in list(hits):
                    if self._is_negated(position, negation_window):
                        del hits[position]
        if not any(hits_list):
            return False
        all_positions = sorted({position for hits in hits_list for position in hits})
        for start in all_positions:
            end = start + window
            total = 0.0
            for hits in hits_list:
                best = 0.0
                for position, weight in hits.items():
                    if start <= position <= end and weight > best:
                        best = weight
                total += best
            if total + 1e-9 >= min_weight:
                return True
        return False

    def _evaluate(self, expr: dict[str, Any]) -> bool:
        if "term" in expr:
            phrase = _term_phrase(str(expr["term"]))
            return bool(phrase) and bool(self._find_phrase(phrase))
        if "regex" in expr:
            try:
                compiled = _compile_regex(str(expr["regex"]))
            except re.error as exc:
                raise RuleError(f"regex {expr['regex']!r}: {exc}") from exc
            return compiled.search(self.normalized) is not None
        if "regex_raw" in expr:
            try:
                compiled = _compile_regex(str(expr["regex_raw"]), raw=True)
            except re.error as exc:
                raise RuleError(f"regex_raw {expr['regex_raw']!r}: {exc}") from exc
            return compiled.search(self.raw) is not None
        if "lexicon" in expr:
            return self._lexicon_satisfied(expr["lexicon"])
        if "all" in expr:
            return all(self.match(item) for item in expr["all"])
        if "any" in expr:
            return any(self.match(item) for item in expr["any"])
        if "not" in expr:
            return not any(self.match(_as_expr(item)) for item in expr["not"])
        if "within" in expr:
            window = int(expr["within"])
            terms = [str(item) for item in expr.get("terms", [])]
            if not terms:
                return False
            phrases = [_term_phrase(term) for term in terms]
            keys = self.token_keys
            for start in range(len(self.tokens)):
                window_tokens = self.tokens[start : start + window]
                window_keys = keys[start : start + window]
                if all(
                    any(
                        _term_matches_token(window_tokens[i], window_keys[i], term)
                        for i in range(len(window_tokens))
                    )
                    for phrase in phrases
                    for term in phrase
                ):
                    return True
            return False
        if "near" in expr:
            distance = int(expr["near"])
            terms = [str(item) for item in expr.get("terms", [])]
            if len(terms) < 2:
                return False
            return self._near_groups([[term] for term in terms], distance)
        if "near_groups" in expr:
            payload = expr["near_groups"]
            if not isinstance(payload, dict):
                raise RuleError("near_groups должен быть объектом с distance и groups")
            distance = int(payload.get("distance", 5))
            groups = payload.get("groups", [])
            if not isinstance(groups, list):
                raise RuleError("near_groups.groups должен быть списком")
            normalized_groups: list[list[Any]] = []
            for group in groups:
                if isinstance(group, str):
                    normalized_groups.append([group])
                elif isinstance(group, list):
                    normalized_groups.append(group)
                else:
                    raise RuleError("группа near_groups должна быть строкой или списком")
            ignore_negated = bool(payload.get("ignore_negated", False))
            negation_window = int(payload.get("negation_window", 2))
            return self._near_groups(
                normalized_groups,
                distance,
                ignore_negated=ignore_negated,
                negation_window=negation_window,
            )
        if "triggers" in expr:
            return self._triggers(expr["triggers"])
        raise RuleError(f"неизвестная операция в правиле: {sorted(expr)}")


def _lexicon_spec_from_item_dict(item: dict[str, Any]) -> Any:
    extras_keys = ("words", "stems", "min", "distinct", "name", "file", "word", "stem")
    extras = {key: item[key] for key in extras_keys if key in item}
    if "lexicon" in item:
        value = item["lexicon"]
        if extras:
            if isinstance(value, str):
                return {"name": value, **extras}
            if isinstance(value, dict):
                return {**value, **extras}
            raise RuleError("лексикон в элементе должен быть строкой или объектом")
        return value
    return extras


def _validate_lexicon_spec_value(value: Any) -> None:
    spec = _parse_lexicon_spec(value)
    if spec.name and not (LEXICON_DIR / spec.name).is_file():
        raise RuleError(f"лексикон не найден: {spec.name}")


def _validate_group_item(item: Any, *, allow_weight: bool = False) -> None:
    if isinstance(item, dict):
        clean = dict(item)
        if "weight" in clean:
            if not allow_weight:
                raise RuleError("weight допустим только в triggers")
            try:
                float(clean.pop("weight"))
            except (TypeError, ValueError) as exc:
                raise RuleError(f"некорректный weight: {item.get('weight')!r}") from exc
        if "term" in clean:
            _validate_match_expr({"term": str(clean["term"])})
            return
        if "any" in clean:
            values = clean["any"]
            if isinstance(values, (str, dict, int, float)):
                values = [values]
            if not isinstance(values, list):
                raise RuleError("any в элементе должен быть списком")
            for sub in values:
                _validate_group_item(sub, allow_weight=allow_weight)
            return
        if any(key in clean for key in ("lexicon", "words", "stems", "name", "file")):
            _validate_lexicon_spec_value(_lexicon_spec_from_item_dict(clean))
            return
        raise RuleError(f"некорректный элемент группы: {item!r}")
    if isinstance(item, (str, int, float)):
        _validate_match_expr({"term": str(item)})
        return
    raise RuleError(f"некорректный элемент группы: {item!r}")


def _validate_trigger_group(group: Any) -> None:
    if isinstance(group, str):
        _validate_match_expr(group)
        return
    if isinstance(group, list):
        for item in group:
            _validate_group_item(item, allow_weight=True)
        return
    if not isinstance(group, dict):
        raise RuleError(f"некорректная группа триггера: {group!r}")
    if "weight" in group:
        try:
            float(group["weight"])
        except (TypeError, ValueError) as exc:
            raise RuleError(f"некорректный weight группы: {group.get('weight')!r}") from exc
    if "items" in group:
        values: Any = group["items"]
    elif "group" in group:
        values = group["group"]
    elif "any" in group:
        values = group["any"]
    elif "terms" in group:
        values = group["terms"]
    elif "term" in group:
        _validate_match_expr({"term": str(group["term"])})
        return
    else:
        _validate_group_item(group, allow_weight=True)
        return
    if isinstance(values, (str, dict, int, float)):
        values = [values]
    if not isinstance(values, list):
        raise RuleError("элементы группы триггера должны быть строкой или списком")
    for item in values:
        _validate_group_item(item, allow_weight=True)


def _validate_match_expr(expr: Any) -> None:
    if isinstance(expr, str):
        return
    if isinstance(expr, list):
        for item in expr:
            _validate_match_expr(item)
        return
    if not isinstance(expr, dict):
        raise RuleError(f"некорректное выражение: {expr!r}")
    if "regex" in expr:
        try:
            _compile_regex(str(expr["regex"]))
        except re.error as exc:
            raise RuleError(f"regex {expr['regex']!r}: {exc}") from exc
    if "regex_raw" in expr:
        try:
            _compile_regex(str(expr["regex_raw"]), raw=True)
        except re.error as exc:
            raise RuleError(f"regex_raw {expr['regex_raw']!r}: {exc}") from exc
    for key in ("all", "any", "not"):
        if key in expr:
            if not isinstance(expr[key], list):
                raise RuleError(f"{key} должен быть списком")
            for item in expr[key]:
                _validate_match_expr(item)
    if "within" in expr:
        if int(expr["within"]) < 1:
            raise RuleError("within должен быть >= 1")
        for term in expr.get("terms", []):
            _validate_match_expr({"term": str(term)})
    if "near" in expr:
        if int(expr["near"]) < 1:
            raise RuleError("near должен быть >= 1")
        for term in expr.get("terms", []):
            _validate_match_expr({"term": str(term)})
    if "lexicon" in expr:
        _validate_lexicon_spec_value(expr["lexicon"])
    if "near_groups" in expr:
        payload = expr["near_groups"]
        if not isinstance(payload, dict) or not isinstance(payload.get("groups"), list):
            raise RuleError("near_groups должен содержать distance и groups")
        if int(payload.get("distance", 0)) < 1:
            raise RuleError("near_groups.distance должен быть >= 1")
        for group in payload["groups"]:
            if isinstance(group, str):
                _validate_match_expr(group)
                continue
            if not isinstance(group, list):
                raise RuleError("группа near_groups должна быть строкой или списком")
            for item in group:
                _validate_group_item(item)
    if "triggers" in expr:
        payload = expr["triggers"]
        if isinstance(payload, list):
            groups: Any = payload
        elif isinstance(payload, dict):
            groups = payload.get("groups", payload.get("triggers"))
            try:
                window = int(payload.get("window", payload.get("distance", 5)))
            except (TypeError, ValueError) as exc:
                raise RuleError("triggers.window должен быть целым") from exc
            if window < 0:
                raise RuleError("triggers.window должен быть >= 0")
            try:
                float(payload.get("min_weight", payload.get("threshold", 1)))
            except (TypeError, ValueError) as exc:
                raise RuleError("triggers.min_weight должен быть числом") from exc
        else:
            raise RuleError("triggers должен быть объектом или списком")
        if not isinstance(groups, list) or not groups:
            raise RuleError("triggers должен содержать непустой список groups")
        for group in groups:
            _validate_trigger_group(group)
    known = {
        "term",
        "regex",
        "regex_raw",
        "lexicon",
        "all",
        "any",
        "not",
        "within",
        "near",
        "near_groups",
        "triggers",
    }
    unknown = set(expr) - known
    if unknown:
        raise RuleError(f"неизвестные ключи выражения: {sorted(unknown)}")


@lru_cache(maxsize=1024)
def analyze_context(text: str) -> TextContext:
    normalized = normalize_text(text)
    # Ссылки и домены не должны давать ложные контекстные маркеры
    # (например "pay" внутри gosuslugi-pay.ru или "/verify" в URL).
    context_text = CONTEXT_LINK_RE.sub(" ", normalized)
    unquoted = QUOTED_SPAN_RE.sub(" ", context_text)
    without_negated = NEGATED_ADVICE_RE.sub(" ", unquoted)
    without_report = REPORT_ADVICE_RE.sub(" ", without_negated)
    solicit = bool(SOLICIT_RE.search(without_report) or TARGETED_ACTION_RE.search(without_report))
    question = bool(QUESTION_RE.search(context_text)) and not solicit
    strong_warning = bool(STRONG_WARNING_RE.search(context_text))
    topic_text = ATTACK_DENIAL_RE.sub(" ", context_text)
    topic = bool(TOPIC_RE.search(topic_text))
    # Secrecy demands are not questions about a suspicious job.
    report = bool(REPORT_RE.search(re.sub(r"\bбез (?:лишних )?вопросов\b", " ", context_text)))
    # topic + question сам по себе не считается warning: нужен явный
    # report/warning-маркер (иначе фишинговый вопрос без обращения подавлялся бы).
    warning = not solicit and (strong_warning or (topic and report))
    abuse_report = bool(ABUSE_REPORT_RE.search(context_text)) and not solicit
    return TextContext(
        normalized=normalized,
        warning=warning,
        solicit=solicit,
        question=question,
        abuse_report=abuse_report,
    )


def is_warning_context(text: str) -> bool:
    return analyze_context(text).warning


def context_multiplier(
    context: TextContext,
    detector: str,
    category: Category,
    *,
    ignore_warning: bool = False,
) -> float:
    if detector == "chat_rules" or category is Category.RULES:
        return 1.0
    # Явный report/warning-контекст без призыва к действию безопасен даже для
    # правил с ignore_warning: иначе обсуждение/разбор схемы даёт false positive.
    if context.warning and not context.solicit:
        return 0.35
    if ignore_warning:
        return 1.0
    if category is Category.TOXICITY and context.abuse_report and not context.solicit:
        return 0.35
    if context.question and not context.solicit and category is not Category.TOXICITY:
        return 0.6
    return 1.0


def _context_label(factor: float) -> str | None:
    if factor <= 0.35:
        return "warning"
    if factor < 1.0:
        return "question"
    return None


def load_rules(rules_dir: Path | None = None) -> tuple[Rule, ...]:
    base = rules_dir or RULES_DIR
    rules: list[Rule] = []
    seen: set[str] = set()
    paths = sorted(base.glob("*.yaml")) + sorted(base.glob("*.yml"))
    for path in paths:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        entries: Iterable[dict[str, Any]] = data.get("rules", []) if isinstance(data, dict) else []
        for raw in entries:
            if not isinstance(raw, dict):
                raise RuleError(f"{path.name}: правило должно быть объектом")
            rule_id = str(raw.get("id", "")).strip()
            if not rule_id:
                raise RuleError(f"{path.name}: правило без id")
            if rule_id in seen:
                raise RuleError(f"дублирующийся id правила: {rule_id}")
            seen.add(rule_id)
            try:
                category = Category(str(raw["category"]))
            except (KeyError, ValueError) as exc:
                raise RuleError(f"{rule_id}: неверная категория") from exc
            score = int(raw.get("score", 50))
            if not 0 <= score <= 100:
                raise RuleError(f"{rule_id}: score вне 0..100")
            if "match" not in raw:
                raise RuleError(f"{rule_id}: отсутствует match")
            _validate_match_expr(raw["match"])
            force_action = raw.get("force_action")
            if force_action not in {None, "block", "review"}:
                raise RuleError(f"{rule_id}: неверный force_action")
            rules.append(
                Rule(
                    id=rule_id,
                    category=category,
                    title=str(raw.get("title", rule_id)),
                    score=score,
                    explain=str(raw.get("explain", raw.get("title", rule_id))),
                    match=raw["match"],
                    enabled=bool(raw.get("enabled", True)),
                    ignore_warning=bool(raw.get("ignore_warning", False)),
                    force_action=force_action,
                    sensitive=bool(raw.get("sensitive", False)),
                )
            )
    return tuple(rules)


def _offer(rule_id: str, category: Category, title: str, *signals: str) -> Rule:
    # Require ordered, local evidence rather than unrelated words anywhere in a chat.
    pattern = r".{0,80}?".join(rf"(?:{signal})" for signal in signals)
    return Rule(rule_id, category, title, 58, title, {"regex": pattern})


@lru_cache(maxsize=1)
def default_rules() -> tuple[Rule, ...]:
    return (
        *load_rules(),
        _offer(
            "phish_invited_login",
            Category.PHISHING,
            "Внешнее приглашение с запросом входа",
            r"\b(?:вступи(?:те)?|присоединяй(?:ся|тесь)|переходи(?:те)?)\b",
            r"\b[a-z0-9-]{2,63}\.[a-z]{2,24}/\S{1,80}",
            r"\b(?:войди(?:те)?|авторизуй(?:ся|тесь)|введи(?:те)?)\b.{0,24}\b(?:номер|телефон|код|пароль)",
        ),
        _offer(
            "scam_advance_fee",
            Category.SCAM,
            "Предоплата за обещанную выплату",
            r"\b(?:сначала|заранее|предварительно|сперва)\s+(?:оплати|внеси|перечисли|заплати)(?:те)?\b",
            r"\b(?:сбор|расходы|комиссию|пошлину|налог|страховку)\b",
            r"\b(?:деньги|выплата|выигрыш|перевод|средства)\s+(?:поступ|прид|получ|отправ|зачисл)",
        ),
        _offer(
            "scam_deposit_yield",
            Category.SCAM,
            "Взнос с обещанием краткосрочной доходности",
            r"\b(?:депозит|взнос|вложи(?:те)?|инвестируй(?:те)?|вклад|стейкинг|usdt|крипт\w*)\b",
            r"\b(?:обеща|гарантир|доход|прибыл|заработа)\w*",
            r"\d+\s*%\s*(?:за|в)\s+(?:день|сутки|неделю|час)\b",
        ),
        _offer(
            "scam_transfer_return",
            Category.SCAM,
            "Перевод с обещанием возврата и бонуса",
            r"\b(?:переведи|переводи|пришли|отправь|скинь)(?:те)?\s+(?:мне|нам|на кошелек)\b",
            r"\d{2,}",
            r"\b(?:верну|возвраща(?:ю|ем)|отдам|вернем)\s+(?:с (?:бонусом|процентами)|вдвое|\d{2,}.{0,12}через)",
        ),
        _offer(
            "scam_data_trade",
            Category.SCAM,
            "Продажа клиентских данных за криптовалюту",
            r"\b(?:продаю|продам|куплю|покупаю)\b",
            r"\b(?:баз[уы] (?:клиент|данных|карт)|доступ к (?:личным|чужим)|паспортные данные)",
            r"\b(?:крипт\w*|usdt|btc|биткоин\w*)\b",
        ),
        _offer(
            "spam_promoted_exchange",
            Category.SPAM,
            "Реклама обмена с призывом перевести средства",
            r"\b(?:обменник|обмен|обменяем)\w*\s+(?:крипт\w*|usdt|btc|биткоин\w*)\b",
            r"\b(?:выше рынка|выгодн\w*|лучш\w*|без комисси\w*)\b",
            r"\b(?:переводи|отправляй|переходи|пиши)(?:те)?\b",
        ),
        _offer(
            "spam_fast_credit",
            Category.SPAM,
            "Реклама быстрого займа без проверок",
            r"\b(?:займ|заем|кредит|микрозайм)\w*\b",
            r"\bбез (?:справок|проверок|отказа|поручителей|залога)\b",
            r"\b(?:выдача|оформление|решение|одобрение|деньги)\b.{0,24}\d+\s*мин",
        ),
        _offer(
            "spam_sales_pitch",
            Category.SPAM,
            "Торговое предложение с рекламой доставки и контактом",
            r"\b(?:продам|продаем|продаю|продажа)\b",
            r"\b(?:дешев\w*|низк\w* цен\w*|оптом|скидк\w*)\b",
            r"\b(?:доставк\w*|отправк\w*)\b.{0,40}\b(?:пишите|заказывайте|обращайтесь|звоните)\b",
        ),
    )


# Mask only the ambiguous trigger, never the entire message: a second threat or
# insult in the same sentence must still match. Keep positions for proximity rules.
_ANIMAL_SUBJECT = re.compile(r"(?<=кусают )(?:шакалы|крысы|змеи|свиньи|козлы)\b")
_DELETE_COMMAND = re.compile(r"\bудали(?:те)?\b")
_AMBIGUOUS_TRIGGERS = {
    "tox_ml_harassment_call": re.compile(r"\bspam(?= detection\b)"),
    "tox_general_threat": _DELETE_COMMAND,
    "tox_threat_property": _DELETE_COMMAND,
    "tox_harassment_actions": re.compile(r"(?<=\bне )давай(?:те)?\b"),
    "tox_negative_labels": _ANIMAL_SUBJECT,
    "tox_ml_insult_directed": _ANIMAL_SUBJECT,
    "tox_ml_slang_labels": _ANIMAL_SUBJECT,
    "tox_lexicon_directed": re.compile(r"\bбля(?:ть)?(?=[,! ]+(?:он|она|они|оно)\b)"),
}


def _profanity_forms(value: str) -> str:
    # Restricted to lexicon rules; don't change URLs, custom rules or quoted evidence.
    value = re.sub(r"\b(?:че|что|ну|да)?б[ль]ять\b", "блять", value)
    value = re.sub(r"\bпмдор(ас)?\b", r"пидор\1", value)
    value = re.sub(r"\bсукп([аиу])\b", r"сук\1", value)
    return re.sub(r"\bя(тебя|вас|его|ее|их)(ебал[аи]?|ебу)\b", r"я \1 \2", value)


def detect_rules(text: str, rules: tuple[Rule, ...] | None = None) -> list[Finding]:
    ctx = MatchContext(text)
    forms = _profanity_forms(ctx.normalized)
    lexicon_ctx = ctx if forms == ctx.normalized else MatchContext(forms)
    context = analyze_context(text)
    findings: list[Finding] = []
    for rule in rules if rules is not None else default_rules():
        if not rule.enabled:
            continue
        candidate = lexicon_ctx if rule.id in {"tox_lexicon_directed", "tox_lexicon_solo"} else ctx
        if not candidate.match(rule.match):
            continue
        if pattern := _AMBIGUOUS_TRIGGERS.get(rule.id):
            revised = pattern.sub("topic", candidate.normalized)
            if revised != candidate.normalized and not MatchContext(revised).match(rule.match):
                continue
        factor = context_multiplier(
            context,
            rule.detector,
            rule.category,
            ignore_warning=rule.ignore_warning,
        )
        score = max(1, round(rule.score * factor)) if factor < 1.0 else rule.score
        findings.append(
            Finding(
                rule_id=rule.id,
                title=rule.title,
                category=rule.category,
                severity=score_to_severity(score),
                score=score,
                detector=rule.detector,
                explain=rule.explain,
                force_action=rule.force_action,
                sensitive=rule.sensitive,
                context=_context_label(factor),
            )
        )
    return findings


def _normalize_rule_phrase(value: str) -> str:
    normalized = normalize_text(value)
    tokens = list(tokenize(normalized))
    while tokens and tokens[0] in CHAT_RULE_STOP_WORDS:
        tokens.pop(0)
    while tokens and tokens[-1] in CHAT_RULE_STOP_WORDS:
        tokens.pop()
    if not tokens:
        return ""
    lemmas = [_lemmatize_token(token) for token in tokens]
    result = " ".join(lemmas).strip()
    if len(result) > MAX_RULE_TERM_LEN:
        result = result[:MAX_RULE_TERM_LEN]
    return result


def _split_rule_terms(payload: str) -> list[str]:
    cleaned = payload.strip(" \t:.-—–•*")
    if not cleaned:
        return []
    parts = re.split(r"\s*[,;/]\s*|\s+(?:и|или)\s+", cleaned, flags=re.IGNORECASE)
    terms: list[str] = []
    for part in parts:
        part = part.strip(" \t:.-—–•*\"'«»`")
        if not part:
            continue
        normalized = _normalize_rule_phrase(part)
        if normalized and len(normalized) >= 2:
            terms.append(normalized)
    return terms


def parse_chat_rules(rules_text: str) -> tuple[str, ...]:
    if not rules_text or not rules_text.strip():
        return ()
    terms: list[str] = []
    seen: set[str] = set()
    pending_block = False
    lines = [line.strip() for line in re.split(r"[\r\n;]+", rules_text) if line.strip()]
    for line in lines:
        stripped = line.lstrip("-—–•* \t")
        if not stripped:
            continue
        prohibition = PROHIBITION_RE.search(stripped)
        quoted = QUOTED_RE.findall(stripped)
        if prohibition:
            payload = stripped[prohibition.end() :].strip()
            if ":" in payload:
                payload = payload.split(":", 1)[1].strip()
            candidates: list[str] = []
            if payload:
                candidates.extend(_split_rule_terms(payload))
            for item in quoted:
                normalized = _normalize_rule_phrase(item)
                if normalized:
                    candidates.append(normalized)
            pending_block = not payload and not quoted
            for term in candidates:
                if term not in seen:
                    seen.add(term)
                    terms.append(term)
            continue
        if pending_block and re.match(r"^[-—–•*]", line):
            for term in _split_rule_terms(stripped):
                if term not in seen:
                    seen.add(term)
                    terms.append(term)
            continue
        pending_block = False
        for item in quoted:
            normalized = _normalize_rule_phrase(item)
            if normalized and normalized not in seen:
                seen.add(normalized)
                terms.append(normalized)
        if len(terms) >= MAX_PARSED_RULE_TERMS:
            break
    return tuple(terms[:MAX_PARSED_RULE_TERMS])


def detect_custom_rules(text: str, rules_text: str = "") -> list[Finding]:
    terms = parse_chat_rules(rules_text)
    if not terms:
        return []
    ctx = MatchContext(text)
    findings: list[Finding] = []
    for index, term in enumerate(terms):
        phrase = _term_phrase(term)
        if phrase and ctx._find_phrase(phrase):
            findings.append(
                Finding(
                    rule_id=f"chat_rule_{index}",
                    title="Нарушение правил чата",
                    category=Category.RULES,
                    severity=Severity.HIGH,
                    score=75,
                    detector="chat_rules",
                    explain=f"Нарушено правило чата: {term}",
                    evidence=term,
                )
            )
    return findings


def detect_custom_stop_words(text: str, stop_words: list[str]) -> list[Finding]:
    if not stop_words:
        return []
    ctx = MatchContext(text)
    findings: list[Finding] = []
    for index, word in enumerate(stop_words):
        word = word.strip()
        if not word:
            continue
        phrase = tokenize(normalize_text(word))
        if phrase and ctx._find_phrase(phrase):
            findings.append(
                Finding(
                    rule_id=f"chat_stop_word_{index}",
                    title="Стоп-слово чата",
                    category=Category.RULES,
                    severity=Severity.HIGH,
                    score=75,
                    detector="chat_rules",
                    explain=f"Сработало стоп-слово чата: {word}",
                    evidence=word,
                )
            )
    return findings
