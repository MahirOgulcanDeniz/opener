import io
import json
import queue
import re
import threading
import tkinter as tk
import unicodedata
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext

import httpx
from bs4 import BeautifulSoup
from pypdf import PdfReader

# Tarih bulunamayan oturumların konduğu klasör.
UNDATED = "Tarihsiz"

# Türkçe harfleri ASCII'ye katlayıp küçültür. Uzunluğu korur: katlanmış metinde
# bulunan eşleşme konumları özgün metinde de aynı yeri gösterir.
_FOLD = str.maketrans("İIıÇçĞğÖöŞşÜüÂâÎîÛû", "iiiccggoossuuaaiiuu")


def fold(s: str) -> str:
    s = s.translate(_FOLD)
    return "".join(c.lower() if len(c.lower()) == 1 else c for c in s)


MONTHS = {
    "january": 1, "jan": 1, "ocak": 1,
    "february": 2, "feb": 2, "subat": 2,
    "march": 3, "mar": 3, "mart": 3,
    "april": 4, "apr": 4, "nisan": 4,
    "may": 5, "mayis": 5,
    "june": 6, "jun": 6, "haziran": 6,
    "july": 7, "jul": 7, "temmuz": 7,
    "august": 8, "aug": 8, "agustos": 8,
    "september": 9, "sept": 9, "sep": 9, "eylul": 9,
    "october": 10, "oct": 10, "ekim": 10,
    "november": 11, "nov": 11, "kasim": 11,
    "december": 12, "dec": 12, "aralik": 12,
}
_MON = "|".join(sorted(MONTHS, key=len, reverse=True))

# Aşağıdaki desenler fold() edilmiş metne uygulanır.
ISO_DATE_RE = re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b")
NUM_DATE_RE = re.compile(r"\b(\d{1,2})[./-](\d{1,2})[./-](\d{4})\b")
# "4-6 Aralık 2026" gibi aralıklar tek bir gün değildir, eşleşmesin.
DMY_TEXT_RE = re.compile(
    r"(?<![\d.\-–])(?<![-–]\s)\b(\d{1,2})\.?\s+(" + _MON + r")\b\.?,?\s+(\d{4})\b"
)
MDY_TEXT_RE = re.compile(
    r"\b(" + _MON + r")\b\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})\b"
)
DAY_NUM_RE = re.compile(r"\b(?:day|gun)\s*(\d{1,2})\b|\b(\d{1,2})\s*\.\s*gun\b")
HALL_RE = re.compile(r"\b(?:salon|hall|room)\s+[a-z0-9]+\b")
TIME_RANGE_RE = re.compile(r"\b(\d{1,2}[.:]\d{2})\s*[-–—]\s*(\d{1,2}[.:]\d{2})\b")

_TITLE_ALTS = [
    r"ord\.?\s*prof\.?\s*dr",
    r"assoc\.?\s*prof(?:\.?\s*dr)?",
    r"assist\.?\s*prof(?:\.?\s*dr)?",
    r"asst\.?\s*prof(?:\.?\s*dr)?",
    r"prof\.?\s*dr",
    r"doc\.?\s*dr",
    r"dr\.?\s*ogr\.?\s*uyesi",
    r"ogr\.?\s*gor\.?\s*dr",
    r"ogr\.?\s*gor",
    r"ars\.?\s*gor\.?\s*dr",
    r"ars\.?\s*gor",
    r"op\.?\s*dr",
    r"uzm\.?\s*dr",
    r"prof", r"doc", r"dr", r"uzm",
]
# Kısa unvanlar ("hem" gibi gerçek kelimelerle karışmasın diye) yalnızca noktalı hâliyle.
TITLE_RE = re.compile(
    r"\b(?:" + "|".join(_TITLE_ALTS) + r")\b\.?"
    r"|\b(?:dt|ecz|hem|fzt|dyt|psik|psk|op)\."
)
DEGREE_RE = re.compile(r",?\s*\b(?:md|phd|msc|bsc|mph|dds|pharmd|frcp|facc|faan)\b\.?")

BREAK_RE = re.compile(
    r"^(?:(?:coffee\s*break|tea\s*break|lunch(?:\s*break)?|dinner|break"
    r"|kahve\s*(?:arasi|molasi)|cay\s*(?:arasi|molasi)|ogle\s*(?:yemegi|arasi|molasi)"
    r"|aksam\s*yemegi|yemek\s*arasi|mola(?:si)?)\b"
    r"|ara\b\s*(?:\(.*\))?$)"  # tek başına "Ara" (ama "Ara Güler" değil)
)
# Oturum başkanları / moderatörler konuşmacı sayılmaz: etiketten sonrası atlanır.
CHAIR_RE = re.compile(
    r"\b(?:oturum\s*baskan(?:i|lari)?|baskan(?:lar|lari)?|moderator(?:ler|leri|s)?"
    r"|chair(?:s|person|persons|man|men)?)\s*:"
)
SESSION_WORDS_RE = re.compile(
    r"\b(?:sempozyum\w*|symposium|session|oturum\w*|panel\w*|konferans\w*|conference"
    r"|lecture|workshop|kurs\w*|course|sunum\w*|talk)\b"
)

TOKEN_RE = re.compile(r"[^\W\d_]+(?:['’\-][^\W\d_]+)*")
SEG_SPLIT_RE = re.compile(r"\s*(?:[,;|/–—]|\s(?:ve|and|&)\s)\s*")
AND_RE = re.compile(r"\s(?:ve|and|&)\s")
LOCATIVE_ENDINGS = ("inda", "inde", "unda", "unde", "sinda", "sinde")  # fold() edilmiş

NON_NAME_WORDS = {fold(w) for w in """
coffee break lunch dinner parkinson parkinson's disease atypical parkinsonism progressive
supranuclear palsy multiple system atrophy corticobasal syndrome dementia lewy bodies overview
definition classification clinical diagnosis misdiagnosis approach differential biomarker
neuroimaging autonomic function tests symptomatic therapy multidisciplinary treatment strategies
future therapeutic advances modifying therapies pipeline video cases case interactive session
audience closing remarks opening welcome course summary looks-alike istanbul ankara izmir health
technology university medical faculty beyoğlu türkiye turkey european section international
movement disorder disorders society salon salonu hall room panel symposium oturum oturumu
update updates current new recent management stimulation brain deep review guideline guidelines
perspective perspectives introduction conclusion discussion questions answers keynote lecture
plenary award ceremony program programme congress meeting workshop school role
bedside investigator poster presentation presentations
abstract abstracts paper papers sponsored satellite debate assembly registration
chair chairs chairperson moderator moderators speaker speakers department hospital center centre
kayıt açılış kapanış konuşma konuşması tören sempozyum sempozyumu paneli kurs kursu sunum sunumu
sunumlar bildiri bildiriler sözlü tartışma soru cevap güncel tedavi tedavisi tanı tanısı yaklaşım
yaklaşımlar hastalık hastalığı hastalıkları yönetim yönetimi olgu olgular değerlendirme
moderatör moderatörler başkan başkanlar konuşmacı konuşmacılar üniversitesi hastanesi anabilim
dalı tıp fakültesi eğitim araştırma uydu
kullanım kullanımı tedaviler tedavileri göstergeleri yaklaşımı değerlendirmesi özellikleri
etkisi etkileri ilişkisi önemi rolü faktörleri sonuçları deneyimi deneyimimiz olgusu analizi
karşılaştırılması probiyotik vaka vakası algoritma algoritmik güncelleme
""".split()}

WIN_RESERVED = {"con", "prn", "aux", "nul"} | {f"com{i}" for i in range(1, 10)} | {f"lpt{i}" for i in range(1, 10)}


def clean_name(s: str) -> str:
    s = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "-", normalize_text(s))
    s = re.sub(r"\s+", " ", s).strip(" .")
    if not s:
        return "_"
    if s.split(".")[0].lower() in WIN_RESERVED:
        s += "_"
    return s


def _valid_date(d, m, y) -> str | None:
    d, m = int(d), int(m)
    if 1 <= d <= 31 and 1 <= m <= 12:
        return f"{d:02d}.{m:02d}.{y}"
    return None


def parse_date_token(line: str) -> str | None:
    f = fold(line)
    for rx, order in ((ISO_DATE_RE, (3, 2, 1)), (NUM_DATE_RE, (1, 2, 3))):
        for m in rx.finditer(f):
            if dt := _valid_date(*(m.group(i) for i in order)):
                return dt
    for m in DMY_TEXT_RE.finditer(f):
        if dt := _valid_date(m.group(1), MONTHS[m.group(2)], m.group(3)):
            return dt
    for m in MDY_TEXT_RE.finditer(f):
        if dt := _valid_date(m.group(2), MONTHS[m.group(1)], m.group(3)):
            return dt
    return None


def norm_time(t: str) -> str:
    m = TIME_RANGE_RE.search(t)
    if not m:
        return clean_name(re.sub(r"\s*[-–—]\s*", "-", t.replace(":", ".")))
    sh, sm = re.split(r"[.:]", m.group(1))
    eh, em = re.split(r"[.:]", m.group(2))
    return f"{sh.zfill(2)}.{sm.zfill(2)}-{eh.zfill(2)}.{em.zfill(2)}"


def is_break(text: str) -> bool:
    """Kahve arası / öğle yemeği gibi konuşmacısız satırlar. Sempozyum, oturum ya da
    unvanlı bir ad içeren satırlar ("Öğle Yemeği Sempozyumu") ara sayılmaz."""
    t = fold(TIME_RANGE_RE.sub(" ", text)).strip(" :-–—|.\t")
    return bool(BREAK_RE.match(t)) and not SESSION_WORDS_RE.search(t) and not TITLE_RE.search(t)


def _remove_spans(text: str, spans, repl: str = " ") -> str:
    out, pos = [], 0
    for s, e in spans:
        out.append(text[pos:s])
        out.append(repl)
        pos = e
    out.append(text[pos:])
    return "".join(out)


def normalize_text(s: str) -> str:
    """Ayrık noktalı "i̇" (i + U+0307) gibi bozuk yazımları tek harfe çevirir;
    yoksa "Keski̇n" iki kelimeye bölünür."""
    return unicodedata.normalize("NFC", s).replace("i\u0307", "i").replace("I\u0307", "İ")


def _prep(text: str) -> str:
    t = re.sub(r"^\s*\d+\s*[-.)]\s+", "", normalize_text(text).strip())
    t = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", t)
    return _remove_spans(t, [m.span() for m in DEGREE_RE.finditer(fold(t))])


def _title_spans(text: str) -> list[tuple[int, int]]:
    return [m.span() for m in TITLE_RE.finditer(fold(text))]


def strip_title(raw: str) -> str:
    t = _prep(raw)
    t = _remove_spans(t, _title_spans(t))
    return re.sub(r"\s+", " ", t).strip(" ,-/–—|:;")


def _name_runs(text: str):
    """Yalnızca boşlukla (ya da "A." gibi baş harflerden sonra noktayla) ayrılmış,
    büyük harfle başlayan ardışık kelime grupları: (başlangıç, bitiş, kelimeler)."""
    runs, cur, start, end = [], [], 0, 0
    for m in TOKEN_RE.finditer(text):
        tok = m.group(0)
        if not tok[0].isupper():
            if cur:
                runs.append((start, end, cur))
                cur = []
            continue
        gap = text[end:m.start()]
        if cur and (gap.isspace() or (len(cur[-1]) == 1 and gap.strip() == ".")):
            cur.append(tok)
        else:
            if cur:
                runs.append((start, end, cur))
            cur, start = [tok], m.start()
        end = m.end()
    if cur:
        runs.append((start, end, cur))
    return runs


def _is_caps(tok: str) -> bool:
    letters = re.sub(r"['’\-]", "", tok)
    return len(letters) > 1 and letters.isupper()


def _clean_run(tokens: list[str], titled: bool) -> str | None:
    """Bir kelime grubunu ada çevirir; ad gibi görünmüyorsa None döner.
    titled: grup bir unvandan (Prof. Dr. ...) hemen sonra geliyor."""
    toks = list(tokens)
    if titled:
        # "Prof. Dr. Ahmet Yılmaz Açılış" -> "Ahmet Yılmaz"; ama "Dr. John Hall" bozulmasın:
        # yalnızca önünde en az iki kelime kalıyorsa kes.
        for i, t in enumerate(toks):
            if i >= 2 and fold(t) in NON_NAME_WORDS:
                toks = toks[:i]
                break
    elif any(fold(t) in NON_NAME_WORDS for t in toks):
        return None
    elif _is_caps(toks[0]) and not all(_is_caps(t) for t in toks if len(t) > 1):
        return None  # "EBV İlişkili Timik Karsinom": kısaltmayla başlayan başlık
    elif any(len(t) > 5 and fold(t).endswith(LOCATIVE_ENDINGS) for t in toks[1:]):
        # "Makale Yazımında Yapay Zeka": bulunma ekli kelime başlıktır. İlk kelimeye
        # bakılmaz: "Şahinde" gibi adlar da böyle biter.
        return None

    # "Ahmet YILMAZ Parkinson Tedavisi": büyük harfli soyadından sonrasını kes.
    caps = [i for i, t in enumerate(toks) if _is_caps(t)]
    if caps and caps[0] > 0:
        last = caps[0]
        while last + 1 < len(toks) and _is_caps(toks[last + 1]):
            last += 1
        if last + 1 < len(toks):
            if not titled:
                return None
            toks = toks[: last + 1]

    if len(toks) > 4:
        if not titled:
            return None
        toks = toks[:3]
    full = [t for t in toks if len(t) > 1]
    if len(toks) < 2 or not full:
        return None
    # Unvansız, tamamı büyük harfli gruplar çoğunlukla başlıktır ("AÇILIŞ KONUŞMASI").
    if not titled and all(_is_caps(t) for t in full):
        return None
    return clean_name(" ".join(t + "." if len(t) == 1 else t for t in toks))


def extract_speakers_from_text(text: str, strict: bool = False) -> list[str]:
    """Bir satırdaki konuşmacı adları.

    Satırda unvan varsa yalnızca unvanlardan hemen sonra gelen adlar alınır.
    strict=True ise (belge genelinde unvan kullanılıyorsa) unvansız satırlar atlanır.
    Aksi halde yalnızca virgül, "ve", "|" vb. ile ayrılmış parçalardan tamamı ad
    olanlar kabul edilir; böylece konu başlıkları ad sanılmaz."""
    text = _prep(text)
    if m := CHAIR_RE.search(fold(text)):
        text = text[:m.start()]
    found: list[str] = []

    def add(n):
        if n and n not in found:
            found.append(n)

    spans = _title_spans(text)
    if spans:
        for i, (_, e) in enumerate(spans):
            nxt = spans[i + 1][0] if i + 1 < len(spans) else len(text)
            seg = text[e:nxt]
            lead = len(seg) - len(seg.lstrip(" ,.:;|"))
            runs = _name_runs(seg)
            if runs and runs[0][0] == lead:
                add(_clean_run(runs[0][2], True))
        return found
    if strict:
        return found
    for part in text.split("|"):
        # "Konu: Alt Başlık - Ad Soyad, Ad Soyad": yalnızca tireden sonrası ad listesi olabilir
        part = re.split(r"\s[-–—]\s", " " + part + " ")[-1]
        if ":" in part:
            label, part = part.rsplit(":", 1)
            # "Malnütrisyon Tedavisinde Yeni Çözümler: Fortini, Infatrini" bir konu başlığıdır;
            # "Söyleşi: Emrah Safa Gürkan" gibi kısa etiketler ise ad taşır.
            if len(TOKEN_RE.findall(label)) >= 3:
                continue
        names = _pure_name_list(part)
        for n in names or []:
            add(n)
    return found


def _pure_name_list(text: str) -> list[str] | None:
    """Metin baştan sona virgül / "ve" / "/" ile ayrılmış adlardan oluşuyorsa adlar, değilse None.
    Böylece "Normal Kilolu ve Fazla Kilolu/Obez Hastaların ..." gibi başlıklar parçalanıp
    ad sanılmaz."""
    names = []
    joined_with_and = bool(AND_RE.search(text))
    for seg in SEG_SPLIT_RE.split(text):
        seg = seg.strip(" .,;:-–—|\t")
        if not seg:
            continue
        runs = _name_runs(seg)
        if not (len(runs) == 1 and runs[0][0] == 0 and runs[0][1] == len(seg)):
            return None
        # "Kısıtlayıcı Yeme Davranışı ve Adipozite Göstergeleri": "ve" ile bağlı
        # uzun parçalar başlıktır; "Ahmet Yılmaz ve Ayşe Kaya" ise ad listesidir.
        if joined_with_and and len(runs[0][2]) > 3:
            return None
        name = _clean_run(runs[0][2], False)
        if not name:
            return None
        names.append(name)
    return names or None


def _merge_day(dst: dict, src: dict) -> None:
    for h, sessions in src.items():
        dh = dst.setdefault(h, {})
        for t, spks in sessions.items():
            lst = dh.setdefault(t, [])
            for s in spks:
                if s not in lst:
                    lst.append(s)


def _is_date_key(k: str) -> bool:
    return bool(re.fullmatch(r"\d{2}\.\d{2}\.\d{4}", k))


def auto_strict(lines) -> bool:
    """Belgede adlar çoğunlukla unvanla yazılıyorsa True: o zaman ad yalnızca
    unvandan sonra aranır. Salon adındaki tek tük "Prof. Dr." buna yetmez."""
    titled = loose = 0
    for ln in lines:
        if TITLE_RE.search(fold(ln)):
            titled += bool(extract_speakers_from_text(ln))
        else:
            loose += bool(extract_speakers_from_text(ln))
    return titled >= 2 and titled >= loose


def _chair_label_only(line: str) -> bool:
    """"Oturum Başkanları:" tek başına bir satırsa adlar bir sonraki satırdadır."""
    m = CHAIR_RE.search(fold(line))
    return bool(m) and not line[m.end():].strip(" :-–—|")


def _clean_lines(lines) -> list[str]:
    lines = [re.sub(r"\s+", " ", raw).strip() for raw in lines]
    return [ln for ln in lines if ln.strip(" |") and not re.fullmatch(r"-?\d+-?", ln)]


def parse_lines(lines, strict: bool | None = None) -> dict:
    lines = _clean_lines(lines)
    if strict is None:
        strict = auto_strict(lines)
    chair_next = False

    days: dict[str, dict[str | None, dict[str, list[str]]]] = {}
    cur_d: str | None = None
    cur_h: str | None = None
    cur_s: str | None = None
    skip_current_session = False

    def ensure_day(d: str) -> str:
        days.setdefault(d, {})
        return d

    def rename_day(old: str, new: str) -> None:
        nonlocal days
        rebuilt: dict = {}
        for k, v in days.items():
            k2 = new if k == old else k
            if k2 in rebuilt:
                _merge_day(rebuilt[k2], v)
            else:
                rebuilt[k2] = v
        days = rebuilt

    def hall_name(line: str, m) -> str:
        return clean_name(line[m.start():m.end()].title())

    def add_speakers(txt: str):
        if not txt or skip_current_session or not cur_d or not cur_s:
            return
        lst = days[cur_d][cur_h][cur_s]
        for spk in extract_speakers_from_text(txt, strict):
            if spk not in lst:
                lst.append(spk)

    def drop_empty_session():
        if cur_d and cur_s and cur_h in days.get(cur_d, {}) and not days[cur_d][cur_h].get(cur_s):
            days[cur_d][cur_h].pop(cur_s, None)

    for line in lines:
        fl = fold(line)

        if dt := parse_date_token(line):
            hm = HALL_RE.search(fl)
            if dt == cur_d and not hm:
                continue  # her sayfada tekrarlanan tarih başlığı: salonu/oturumu sıfırlama
            if cur_d and cur_d.startswith("Day ") and cur_d != dt:
                rename_day(cur_d, dt)
            cur_d = ensure_day(dt)
            cur_h = None
            cur_s = None
            skip_current_session = False
            if hm:
                cur_h = hall_name(line, hm)
                days[cur_d].setdefault(cur_h, {})
            continue

        dm = DAY_NUM_RE.search(fl)
        if dm and len(line) <= 25:
            day_idx = int(dm.group(1) or dm.group(2))
            if day_idx >= 1:
                dated = [k for k in days if _is_date_key(k)]
                if day_idx <= len(dated):
                    cur_d = dated[day_idx - 1]
                else:
                    cur_d = ensure_day(f"Day {day_idx}")
                cur_h = None
                cur_s = None
                skip_current_session = False
                continue

        if (hm := HALL_RE.search(fl)) and len(line) <= 45 and not TIME_RANGE_RE.search(line):
            cur_d = ensure_day(cur_d or UNDATED)
            cur_h = hall_name(line, hm)
            days[cur_d].setdefault(cur_h, {})
            cur_s = None
            skip_current_session = False
            continue

        if is_break(line):
            drop_empty_session()
            cur_s = None
            skip_current_session = True
            continue

        if tm := TIME_RANGE_RE.search(line):
            cur_d = ensure_day(cur_d or UNDATED)
            days[cur_d].setdefault(cur_h, {})
            cur_s = norm_time(tm.group(0))
            days[cur_d][cur_h].setdefault(cur_s, [])
            skip_current_session = False
            add_speakers(line[tm.end():].strip(" :-–—|"))
            continue

        if chair_next:  # önceki satır yalnızca "Oturum Başkanları:" idi
            chair_next = False
            continue
        if _chair_label_only(line):
            chair_next = True
            continue

        if cur_s is not None and not skip_current_session:
            add_speakers(line)

    return days


def load_json_data(raw) -> dict:
    """JSON zaten yapılı veri: adlar tahmin edilmez, yalnızca unvanları temizlenir."""
    day_list = raw.get("days") if isinstance(raw, dict) else raw
    if not isinstance(day_list, list):
        raise ValueError("JSON biçimi tanınmadı: 'days' listesi bekleniyor.")
    out: dict = {}
    for d in day_list:
        date_raw = str(d.get("date") or UNDATED)
        day = out.setdefault(parse_date_token(date_raw) or clean_name(date_raw), {})
        halls = d.get("halls")
        if halls is None and "sessions" in d:
            halls = [{"name": None, "sessions": d["sessions"]}]
        for h in halls or []:
            hall = day.setdefault(clean_name(h["name"]) if h.get("name") else None, {})
            for ses in h.get("sessions", []):
                spks = []
                for k in ses.get("speakers", []):
                    name = k.get("name", "") if isinstance(k, dict) else str(k)
                    name = strip_title(name)
                    if name:
                        spks.append(clean_name(name))
                if not spks:
                    continue  # ara ya da konuşmacısız oturum
                lst = hall.setdefault(norm_time(str(ses.get("time") or "Saatsiz")), [])
                for s in spks:
                    if s not in lst:
                        lst.append(s)
    return out


HTML_BLOCKS = ["tr", "h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "div",
               "dt", "dd", "caption", "section", "article", "header"]
_LINE_BLOCKS = ["div", "p", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "dt", "dd"]
_BR = "\ue000"   # satır sonu işareti (<br>, blok öğe sınırı)
_SEP = "\ue001"  # parça ayırıcı (<span> sınırı: "87 | PB-001 | Reyhan Atıcı | Başlık")
GRID_TIME_HEADERS = {"saat", "time", "hour", "saat / time", "time / saat", "saat/time", ""}


def _plain(el) -> str:
    return el.get_text(" ", strip=True).replace(_BR, " ").replace(_SEP, " ").strip()


def _cell_lines(el) -> list[str]:
    return _clean_lines(el.get_text(" ", strip=True).replace(_SEP, " | ").split(_BR))


def _int_attr(el, name: str) -> int:
    try:
        return max(1, int(el.get(name, 1)))
    except (TypeError, ValueError):
        return 1


def _tab_dates(soup) -> dict[str, str]:
    """Sekmeli sayfalar: gün düğmesi (href="#gun2", data-bs-target, aria-controls)
    -> o düğmenin metnindeki tarih."""
    out: dict[str, str] = {}
    for el in soup.find_all(["a", "button", "li", "div", "span"]):
        for attr in ("href", "data-bs-target", "data-target", "aria-controls"):
            v = el.get(attr)
            if not isinstance(v, str) or not v:
                continue
            tid = v.split("#", 1)[1] if "#" in v else (v if attr == "aria-controls" else "")
            if tid and (dt := parse_date_token(_plain(el))):
                out.setdefault(tid, dt)
    return out


def _table_date(table, tab_dates: dict[str, str]) -> str | None:
    for anc in table.parents:
        if getattr(anc, "get", None) and anc.get("id") in tab_dates:
            return tab_dates[anc.get("id")]
    return None


def _grid_rows(table) -> list[list[tuple[int, int, object, bool]]]:
    """Tablonun satırları: (sütun, colspan, hücre, üst satırdan rowspan ile mi geldi)."""
    rows = [tr for tr in table.find_all("tr") if tr.find_parent("table") is table]
    pending: dict[int, tuple[int, object, int]] = {}
    out = []
    for tr in rows:
        cells = tr.find_all(["td", "th"], recursive=False)
        row, col, ci = [], 0, 0
        while ci < len(cells) or col in pending:
            if col in pending:
                left, cell, span = pending.pop(col)
                if left > 1:
                    pending[col] = (left - 1, cell, span)
                row.append((col, span, cell, True))
                col += span
                continue
            c = cells[ci]
            ci += 1
            span, rs = _int_attr(c, "colspan"), _int_attr(c, "rowspan")
            row.append((col, span, c, False))
            if rs > 1:
                pending[col] = (rs - 1, c, span)
            col += span
        out.append(row)
    return out


def _grid_layout(rows):
    """Saat sütunlu program ızgarası mı? Öyleyse (sütun -> salon adı, veri başlangıç satırı).
    - Başlıklı: "Saat | Salon A | Salon B"
    - Başlıksız: saat satırında oturum başlıkları, altındaki saatsiz satırlarda içerik
      (her sütunun adı o oturumun ilk satırı olur).
    "Saat | Konu | Konuşmacı" gibi düz tablolar None döner ve satır satır okunur."""
    if len(rows) < 2 or not rows[0]:
        return None
    r0 = rows[0]
    r0_texts = [_plain(c) for _, _, c, _ in r0]
    header: dict[int, str] = {}
    start = 0
    if (len(r0) >= 3 and not any(TIME_RANGE_RE.search(t) for t in r0_texts)
            and fold(r0_texts[0]).strip(" :") in GRID_TIME_HEADERS):
        for (col, span, _, _), text in zip(r0[1:], r0_texts[1:]):
            if text:
                for c in range(col, col + span):
                    header[c] = clean_name(text)
        start = 1
    timed = blank = other = 0
    for row in rows[start:]:
        first = row[0] if row and row[0][0] == 0 else None
        t = _plain(first[2]) if first else ""
        if first and first[3]:
            blank += 1
        elif TIME_RANGE_RE.search(t):
            timed += 1
        elif not t:
            blank += 1
        else:
            other += 1
    if timed == 0 or other > (timed + blank) * 0.2:
        return None
    if header and len(set(header.values())) >= 2:
        return header, start
    if not header and blank and max(len(r) for r in rows) >= 3:
        return {}, start
    return None


def parse_grid(rows, header: dict[int, str], start: int, date: str, strict: bool) -> dict:
    hall_days: dict = {}
    cur_time = None
    labels: dict[int, str] = {}
    for row in rows[start:]:
        first = row[0] if row and row[0][0] == 0 else None
        is_start = False
        if first and not first[3] and (tm := TIME_RANGE_RE.search(_plain(first[2]))):
            cur_time, is_start = norm_time(tm.group(0)), True
        if cur_time is None:
            continue
        for col, span, cell, carried in row:
            if col == 0 or carried:
                continue
            lines = _cell_lines(cell)
            if not lines:
                continue
            if header:
                hall = header.get(col) if span == 1 else None  # birden çok salonu kaplıyorsa ortak oturum
            else:
                if is_start:
                    labels[col] = clean_name(lines[0].strip(" |"))
                hall = labels.get(col) if span == 1 else None
            if is_break(" ".join(lines)):
                continue
            spks: list[str] = []
            chair_next = False
            for ln in lines:
                if chair_next:
                    chair_next = False
                    continue
                if _chair_label_only(ln):
                    chair_next = True
                    continue
                spks += extract_speakers_from_text(ln, strict)
            if spks:
                _merge_day(hall_days, {hall: {cur_time: spks}})
    return {date: hall_days} if hall_days else {}


def parse_html(html: str) -> dict:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "template"]):
        tag.decompose()
    tab_dates = _tab_dates(soup)
    for br in soup.find_all("br"):
        br.replace_with(_BR)
    for el in soup.find_all(_LINE_BLOCKS):
        el.insert_before(_BR)
        el.insert_after(_BR)
    for el in soup.find_all("span"):
        el.insert_before(_SEP)
        el.insert_after(_SEP)

    # find_all belge sırasını korur: tarih başlıkları ait oldukları tablolardan önce gelir.
    lines: list[str] = []
    grids = []
    grid_ids: set[int] = set()
    last_date = None
    for el in soup.find_all(HTML_BLOCKS + ["table"]):
        if any(id(p) in grid_ids for p in el.parents):
            continue
        if el.name == "table":
            rows = _grid_rows(el)
            if layout := _grid_layout(rows):
                grid_ids.add(id(el))
                grids.append((rows, *layout, _table_date(el, tab_dates) or last_date or UNDATED))
            continue
        if el.name == "tr":
            if el.find("tr"):
                continue
            cells = [c.get_text(" ", strip=True).replace(_BR, " | ").replace(_SEP, " | ")
                     for c in el.find_all(["th", "td"])]
            new = [" | ".join(c for c in cells if c.strip(" |"))]
        elif el.find_parent("tr") or el.find(HTML_BLOCKS):
            continue
        else:
            new = el.get_text(" ", strip=True).replace(_SEP, " | ").split(_BR)
        for ln in new:
            if dt := parse_date_token(ln):
                last_date = dt
        lines.extend(new)

    lines = _clean_lines(lines)
    cell_lines = [ln for rows, *_ in grids for row in rows for _, _, c, _ in row for ln in _cell_lines(c)]
    strict = auto_strict(lines + cell_lines)
    result = parse_lines(lines, strict)
    for rows, header, start, date in grids:
        for d, halls in parse_grid(rows, header, start, date, strict).items():
            _merge_day(result.setdefault(d, {}), halls)
    return result


def parse_pdf(reader: PdfReader) -> dict:
    return parse_lines([ln for p in reader.pages for ln in (p.extract_text() or "").splitlines()])


def load_program(src: str) -> dict:
    s = src.strip().strip('"')
    if not s:
        raise ValueError("Bir PDF, HTML, JSON dosyası ya da URL girin.")
    sl = s.lower()
    if sl.startswith(("http://", "https://")):
        r = httpx.get(s, timeout=20, follow_redirects=True, headers={"User-Agent": "Opener/1.0"})
        r.raise_for_status()
        ctype = r.headers.get("content-type", "").lower()
        path = sl.split("?", 1)[0]
        if "pdf" in ctype or path.endswith(".pdf"):
            return parse_pdf(PdfReader(io.BytesIO(r.content)))
        if "json" in ctype or path.endswith(".json"):
            return load_json_data(r.json())
        return parse_html(r.text)

    p = Path(s)
    if not p.is_file():
        raise FileNotFoundError(f"Dosya bulunamadı: {s}")
    if sl.endswith(".json"):
        return load_json_data(json.loads(p.read_text(encoding="utf-8-sig")))
    if sl.endswith(".pdf"):
        return parse_pdf(PdfReader(str(p)))
    if sl.endswith((".html", ".htm")):
        return parse_html(p.read_text(encoding="utf-8", errors="replace"))
    raise ValueError("PDF, HTML, JSON dosyası veya geçerli bir URL girin.")


def run_folders(out_dir: str, days: dict, dry_run: bool) -> list[str]:
    if not out_dir.strip():
        raise ValueError("Hedef klasörü seçin.")
    root = Path(out_dir.strip())
    paths = []
    for d, halls in days.items():
        for h, sessions in halls.items():
            for t, speakers in sessions.items():
                if not speakers:
                    continue
                base = root / clean_name(d)
                if h:
                    base = base / clean_name(h)
                base = base / clean_name(t)
                for i, spk in enumerate(speakers, 1):
                    p = base / f"{i}-{clean_name(spk)}"
                    if not dry_run:
                        p.mkdir(parents=True, exist_ok=True)
                    paths.append(str(p))
    return paths


class OpenerApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        root.title("Opener")
        root.geometry("720x460")

        self.src_var = tk.StringVar()
        self.out_var = tk.StringVar(value=str(Path.cwd() / "cikti"))
        self.results: queue.Queue = queue.Queue()

        tk.Label(root, text="Program kaynağı (PDF / HTML / JSON dosyası ya da URL):", anchor="w").pack(
            fill=tk.X, padx=10, pady=(10, 0))
        r0 = tk.Frame(root)
        r0.pack(fill=tk.X, padx=10, pady=(2, 6))
        tk.Entry(r0, textvariable=self.src_var).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))
        tk.Button(r0, text="Dosya Seç", command=self.pick_file).pack(side=tk.LEFT)

        tk.Label(root, text="Klasörlerin oluşturulacağı yer:", anchor="w").pack(fill=tk.X, padx=10)
        r1 = tk.Frame(root)
        r1.pack(fill=tk.X, padx=10, pady=(2, 6))
        tk.Entry(r1, textvariable=self.out_var).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))
        tk.Button(r1, text="Hedef Klasör", command=self.pick_dir).pack(side=tk.LEFT)

        r2 = tk.Frame(root)
        r2.pack(fill=tk.X, padx=10, pady=(2, 8))
        self.btn_preview = tk.Button(r2, text="Önizle", command=lambda: self.execute(True))
        self.btn_preview.pack(side=tk.LEFT, padx=(0, 6))
        self.btn_create = tk.Button(r2, text="Klasörleri Oluştur", command=lambda: self.execute(False))
        self.btn_create.pack(side=tk.LEFT)
        self.status = tk.Label(r2, text="", anchor="w", fg="#555")
        self.status.pack(side=tk.LEFT, padx=10)

        self.log = scrolledtext.ScrolledText(root, font=("Consolas", 9), wrap=tk.NONE)
        self.log.pack(fill=tk.BOTH, expand=True, padx=10, pady=(0, 10))

    def pick_file(self):
        f = filedialog.askopenfilename(filetypes=[("Program", "*.pdf *.html *.htm *.json"), ("Tüm Dosyalar", "*.*")])
        if f:
            self.src_var.set(f)

    def pick_dir(self):
        d = filedialog.askdirectory()
        if d:
            self.out_var.set(d)

    def _set_busy(self, busy: bool, msg: str = ""):
        state = tk.DISABLED if busy else tk.NORMAL
        self.btn_preview.config(state=state)
        self.btn_create.config(state=state)
        self.status.config(text=msg)

    def _show(self, tag: str, paths: list[str]):
        self.log.delete("1.0", tk.END)
        for p in paths:
            self.log.insert(tk.END, f"{tag} {p}\n")
        if not paths:
            self.log.insert(tk.END, "Programda konuşmacısı olan oturum bulunamadı.\n")
        self.log.insert(tk.END, f"\nToplam: {len(paths)}\n")

    def execute(self, dry_run: bool):
        src, out = self.src_var.get(), self.out_var.get()
        self.log.delete("1.0", tk.END)
        self._set_busy(True, "Program okunuyor…")

        # Ağdan indirme ve PDF okuma pencereyi dondurmasın diye ayrı iş parçacığında.
        def work():
            try:
                days = load_program(src)
                self.results.put(("ok", days, run_folders(out, days, True)))
            except Exception as e:
                self.results.put(("err", e, None))

        threading.Thread(target=work, daemon=True).start()
        self.root.after(100, self._poll, dry_run, out)

    def _poll(self, dry_run: bool, out: str):
        try:
            kind, data, paths = self.results.get_nowait()
        except queue.Empty:
            self.root.after(100, self._poll, dry_run, out)
            return
        self._set_busy(False)
        if kind == "err":
            messagebox.showerror("Hata", str(data))
            return
        if dry_run or not paths:
            self._show("[ÖNİZLE]", paths)
            return
        if not messagebox.askyesno(
            "Onay", f"{len(paths)} klasör şu konumda oluşturulacak:\n{out}\n\nDevam edilsin mi?"
        ):
            self._show("[ÖNİZLE]", paths)
            self.status.config(text="İptal edildi, klasör oluşturulmadı.")
            return
        try:
            created = run_folders(out, data, False)
        except OSError as e:
            messagebox.showerror("Hata", str(e))
            return
        self._show("[OLUŞTURULDU]", created)
        self.status.config(text="Tamamlandı.")


def main():
    root = tk.Tk()
    OpenerApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
