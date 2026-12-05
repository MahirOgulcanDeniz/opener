import json
from pathlib import Path
import re
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext
from bs4 import BeautifulSoup
import httpx
from pypdf import PdfReader

MONTHS = {
    "january": "01", "ocak": "01",
    "february": "02", "şubat": "02", "subat": "02",
    "march": "03", "mart": "03",
    "april": "04", "nisan": "04",
    "may": "05", "mayıs": "05", "mayis": "05",
    "june": "06", "haziran": "06",
    "july": "07", "temmuz": "07",
    "august": "08", "ağustos": "08", "agustos": "08",
    "september": "09", "eylül": "09", "eylul": "09",
    "october": "10", "ekim": "10",
    "november": "11", "kasım": "11", "kasim": "11",
    "december": "12", "aralık": "12", "aralik": "12",
}

TITLES = re.compile(
    r"\b(?:ord\.?\s*prof\.?\s*dr\.?|prof\.?\s*dr\.?|doç\.?\s*dr\.?|dr\.?\s*öğr\.?\s*üyesi|"
    r"öğr\.?\s*gör\.?\s*dr\.?|öğr\.?\s*gör\.?|op\.?\s*dr\.?|uzm\.?\s*dr\.?|arş\.?\s*gör\.?|"
    r"dt\.?|ecz\.?|hem\.?|fzt\.?|dyt\.?|psik\.?|assoc\.?\s*prof\.?\s*dr\.?|assist\.?\s*prof\.?\s*dr\.?|prof\.?|dr\.)\b\.?",
    re.I,
)
NUM_DATE_RE = re.compile(r"\b(\d{1,2})[./-](\d{1,2})[./-](\d{4})\b")
TEXT_DATE_RE = re.compile(
    r"\b(\d{1,2})\s+(january|february|march|april|may|june|july|august|september|october|november|december|"
    r"ocak|şubat|subat|mart|nisan|mayıs|mayis|haziran|temmuz|ağustos|agustos|eylül|eylul|ekim|kasım|kasim|aralık|aralik)\s+(\d{4})\b",
    re.I,
)
DAY_NUM_RE = re.compile(r"\bday\s*(\d+)\b", re.I)
HALL_RE = re.compile(r"\b(salon\s+[a-z0-9ğüşıöç]+|hall\s+[a-z0-9]+)\b", re.I)
TIME_RANGE_RE = re.compile(r"\b(\d{1,2}[.:]\d{2})\s*[-–—]\s*(\d{1,2}[.:]\d{2})\b")
BREAK_RE = re.compile(
    r"\b(?:coffee\s*break|lunch|break|kahve\s*aras[ıi]|öğle\s*yemeğ[ıi]|ogle\s*yemegi|ara)\b",
    re.I,
)
NAME_RE = re.compile(
    r"\b([A-ZÇĞİÖŞÜ][a-zçğıöşü]+(?:\s+[A-ZÇĞİÖŞÜ][a-zçğıöşü]+){1,2})\b"
)
NON_NAME_WORDS = {
    "coffee", "break", "lunch", "parkinson", "parkinson's", "disease", "atypical",
    "parkinsonism", "progressive", "supranuclear", "palsy", "multiple", "system",
    "atrophy", "corticobasal", "syndrome", "dementia", "lewy", "bodies", "overview",
    "definition", "classification", "clinical", "diagnosis", "misdiagnosis", "approach",
    "differential", "biomarker", "neuroimaging", "autonomic", "function", "tests",
    "symptomatic", "therapy", "multidisciplinary", "treatment", "strategies", "future",
    "therapeutic", "advances", "modifying", "therapies", "pipeline", "video", "cases",
    "interactive", "session", "audience", "closing", "remarks", "opening", "welcome",
    "course", "summary", "looks-alike", "istanbul", "health", "technology", "university",
    "medical", "faculty", "beyoğlu", "beyoglu", "türkiye", "turkiye", "european",
    "section", "international", "movement", "disorder", "society", "salon", "hall",
    "panel", "symposium", "oturum",
}


def clean_name(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r'[\\/:*?"<>|]', "-", s.strip())).strip(" .")


def parse_date_token(line: str) -> str | None:
    if m := NUM_DATE_RE.search(line):
        return f"{m.group(1).zfill(2)}.{m.group(2).zfill(2)}.{m.group(3)}"
    if m := TEXT_DATE_RE.search(line):
        mon = MONTHS.get(m.group(2).lower())
        if mon:
            return f"{m.group(1).zfill(2)}.{mon}.{m.group(3)}"
    return None


def norm_time(t: str) -> str:
    m = TIME_RANGE_RE.search(t)
    if not m:
        return clean_name(re.sub(r"\s*[-–—]\s*", "-", t.replace(":", ".")))
    sh, sm = re.split(r"[.:]", m.group(1))
    eh, em = re.split(r"[.:]", m.group(2))
    return f"{sh.zfill(2)}.{sm.zfill(2)}-{eh.zfill(2)}.{em.zfill(2)}"


def strip_title(raw: str) -> str:
    t = re.sub(r"^\s*\d+\s*[-.)]\s*", "", raw.strip())
    t = re.sub(r"\([^)]*\)", " ", t)
    t = TITLES.sub(" ", t)
    return re.sub(r"\s+", " ", t).strip(" ,-/–—|")


def extract_speakers_from_text(text: str) -> list[str]:
    if BREAK_RE.search(text):
        return []
    cleaned = strip_title(text)
    found = []
    for m in NAME_RE.finditer(cleaned):
        cand = clean_name(m.group(1))
        words = [w.lower() for w in cand.split()]
        if any(w in NON_NAME_WORDS for w in words):
            continue
        if cand not in found:
            found.append(cand)
    return found


def parse_lines(lines) -> dict:
    days: dict[str, dict[str | None, dict[str, list[str]]]] = {}
    day_order: list[str] = []
    cur_d: str | None = None
    cur_h: str | None = None
    cur_s: str | None = None
    skip_current_session = False

    def ensure_day(d: str) -> str:
        if d not in days:
            days[d] = {}
            day_order.append(d)
        return d

    def add_speakers(txt: str):
        if not txt or skip_current_session or not cur_d or not cur_s:
            return
        for spk in extract_speakers_from_text(txt):
            lst = days[cur_d][cur_h][cur_s]
            if spk not in lst:
                lst.append(spk)

    for raw in lines:
        line = re.sub(r"\s+", " ", raw).strip()
        if not line or line == "|" or re.fullmatch(r"-\d+-", line):
            continue

        if dt := parse_date_token(line):
            if cur_d and cur_d.startswith("Day ") and cur_d in days and cur_d != dt:
                old_data = days.pop(cur_d)
                day_order = [dt if x == cur_d else x for x in day_order]
                days.setdefault(dt, {}).update(old_data)
            cur_d = ensure_day(dt)
            cur_h = None
            cur_s = None
            skip_current_session = False
            if hm := HALL_RE.search(line):
                cur_h = clean_name(hm.group(1).title())
                days[cur_d].setdefault(cur_h, {})
            continue

        if DAY_NUM_RE.search(line) and len(line) <= 25:
            day_idx = int(DAY_NUM_RE.search(line).group(1))
            if day_idx <= len(day_order):
                cur_d = day_order[day_idx - 1]
            else:
                cur_d = ensure_day(f"Day {day_idx}")
            cur_h = None
            cur_s = None
            skip_current_session = False
            continue

        if (hm := HALL_RE.search(line)) and len(line) <= 45 and not TIME_RANGE_RE.search(line):
            cur_d = ensure_day(cur_d or "04.12.2026")
            cur_h = clean_name(hm.group(1).title())
            days[cur_d].setdefault(cur_h, {})
            cur_s = None
            skip_current_session = False
            continue

        if BREAK_RE.search(line):
            if cur_d and cur_h is not None and cur_s and not days[cur_d][cur_h].get(cur_s):
                days[cur_d][cur_h].pop(cur_s, None)
            cur_s = None
            skip_current_session = True
            continue

        if tm := TIME_RANGE_RE.search(line):
            tail = line[tm.end():].strip(" :-–—|")
            if BREAK_RE.search(tail):
                cur_s = None
                skip_current_session = True
                continue

            cur_d = ensure_day(cur_d or "04.12.2026")
            days[cur_d].setdefault(cur_h, {})
            cur_s = norm_time(tm.group(0))
            days[cur_d][cur_h].setdefault(cur_s, [])
            skip_current_session = False
            add_speakers(tail)
            continue

        if cur_s is not None and not skip_current_session:
            add_speakers(line)

    return days


def load_program(src: str) -> dict:
    s = src.strip()
    sl = s.lower()
    if sl.endswith(".json"):
        raw = json.loads(Path(s).read_text(encoding="utf-8"))
        out = {}
        for d in raw.get("days", []):
            dn = parse_date_token(d["date"]) or clean_name(d["date"])
            out[dn] = {}
            for h in d.get("halls", []):
                hn = clean_name(h["name"]) if h.get("name") else None
                out[dn].setdefault(hn, {})
                for ses in h.get("sessions", []):
                    if BREAK_RE.search(ses.get("time", "")):
                        continue
                    sn = norm_time(ses["time"])
                    spks = []
                    for k in ses.get("speakers", []):
                        spks.extend(extract_speakers_from_text(k))
                    out[dn][hn][sn] = spks
        return out
    if sl.endswith(".pdf"):
        reader = PdfReader(s)
        lines = [ln for p in reader.pages for ln in (p.extract_text() or "").splitlines()]
        return parse_lines(lines)
    if s.startswith(("http://", "https://")) or sl.endswith((".html", ".htm")):
        html = httpx.get(s, timeout=20, follow_redirects=True).text if s.startswith("http") else Path(s).read_text(encoding="utf-8")
        soup = BeautifulSoup(html, "html.parser")
        for tag in soup(["script", "style", "noscript"]):
            tag.decompose()
        lines = [" | ".join(c.get_text(" ", strip=True) for c in tr.find_all(["th", "td"]) if c.get_text(strip=True)) for tr in soup.find_all("tr")]
        lines += [el.get_text(" ", strip=True) for el in soup.find_all(["h1", "h2", "h3", "h4", "p", "li", "div"]) if not el.find(["h1", "h2", "h3", "h4", "p", "li", "table", "tr"])]
        return parse_lines(lines)
    raise ValueError("PDF, HTML, JSON dosyası veya geçerli bir URL girin.")


def run_folders(out_dir: str, days: dict, dry_run: bool) -> list[str]:
    root = Path(out_dir)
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
        root.geometry("680x440")

        self.src_var = tk.StringVar()
        self.out_var = tk.StringVar(value=str(Path.cwd() / "cikti"))

        tk.Entry(root, textvariable=self.src_var).pack(fill=tk.X, padx=10, pady=(10, 4))
        r1 = tk.Frame(root)
        r1.pack(fill=tk.X, padx=10)
        tk.Button(r1, text="Dosya Seç", command=self.pick_file).pack(side=tk.LEFT)
        tk.Entry(r1, textvariable=self.out_var).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=6)
        tk.Button(r1, text="Hedef Klasör", command=self.pick_dir).pack(side=tk.LEFT)

        r2 = tk.Frame(root)
        r2.pack(fill=tk.X, padx=10, pady=8)
        tk.Button(r2, text="Önizle", command=lambda: self.execute(True)).pack(side=tk.LEFT, padx=(0, 6))
        tk.Button(r2, text="Klasör Aç", command=lambda: self.execute(False)).pack(side=tk.LEFT)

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

    def execute(self, dry_run: bool):
        self.log.delete("1.0", tk.END)
        try:
            days = load_program(self.src_var.get())
            paths = run_folders(self.out_var.get(), days, dry_run)
            tag = "[ÖNİZLE]" if dry_run else "[AÇILDI]"
            for p in paths:
                self.log.insert(tk.END, f"{tag} {p}\n")
            self.log.insert(tk.END, f"\nToplam: {len(paths)}\n")
        except Exception as e:
            messagebox.showerror("Hata", str(e))


if __name__ == "__main__":
    tk.Tk().withdraw()
    win = tk.Toplevel()
    OpenerApp(win)
    win.protocol("WM_DELETE_WINDOW", win.quit)
    win.mainloop()