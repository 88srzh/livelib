#!/usr/bin/env python3
"""
livelib2obsidian — превращает выгрузку книг с livelib.ru (CSV или JSON)
в заметки Obsidian с YAML-frontmatter.

Где взять файл выгрузки:
  https://chimildic.github.io/livelib-backup/  (JSON или CSV)

Примеры:
  python livelib2obsidian.py books.json -o ~/Vault/Книги
  python livelib2obsidian.py read.csv -o ~/Vault/Книги --status прочитано --index
  python livelib2obsidian.py books.json -o ~/Vault/Книги --dry-run

Зависимости: только стандартная библиотека Python 3.9+.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import unicodedata
from datetime import date, datetime
from pathlib import Path

# --- сопоставление колонок выгрузки с полями заметки -----------------------
# ключ — наше поле, значение — варианты заголовков (в нижнем регистре)
FIELD_ALIASES = {
    "title": ["название", "книга", "title", "name"],
    "author": ["автор", "авторы", "author", "authors"],
    "rating": ["оценка", "моя оценка", "рейтинг", "rating", "my rating"],
    "avg_rating": ["средняя оценка", "рейтинг livelib", "average rating"],
    "read_date": ["дата прочтения", "прочитано", "date read", "readdate", "date"],
    "isbn": ["isbn", "isbn13"],
    "publisher": ["издательство", "publisher"],
    "year": ["год", "год издания", "year", "publication year"],
    "pages": ["страниц", "страницы", "pages", "page count"],
    "genres": ["жанр", "жанры", "genres", "tags"],
    "series": ["серия", "цикл", "series"],
    "url": ["ссылка", "url", "link", "href"],
    "cover": ["обложка", "cover", "image"],
    "status": ["статус", "полка", "status", "shelf", "bookshelves"],
    "review": ["рецензия", "отзыв", "review", "комментарий"],
    "description": ["описание", "аннотация", "о книге", "description",
                    "annotation", "about", "summary"],
}

MONTHS_RU = {
    "янв": 1, "фев": 2, "мар": 3, "апр": 4, "мая": 5, "май": 5, "июн": 6,
    "июл": 7, "авг": 8, "сен": 9, "окт": 10, "ноя": 11, "дек": 12,
}

STATUS_TAGS = {
    "прочитано": "книги/прочитано",
    "прочитал": "книги/прочитано",
    "read": "книги/прочитано",
    "читаю": "книги/читаю",
    "читаю сейчас": "книги/читаю",
    "хочу прочитать": "книги/хочу-прочитать",
    "не дочитал": "книги/не-дочитал",
    "не дочитано": "книги/не-дочитал",
}

INVALID_FS_CHARS = r'[\\/:*?"<>|#^\[\]]'


# --- утилиты ----------------------------------------------------------------

def norm_key(k: str) -> str:
    return re.sub(r"\s+", " ", (k or "").strip().lower())


def build_column_map(headers) -> dict:
    """headers -> {наше_поле: реальный_заголовок}"""
    mapping = {}
    normalized = {norm_key(h): h for h in headers if h}
    for field, aliases in FIELD_ALIASES.items():
        for alias in aliases:
            if alias in normalized:
                mapping[field] = normalized[alias]
                break
        else:
            # частичное совпадение: "Автор(ы)", "Дата прочтения (полная)"
            for nh, orig in normalized.items():
                if any(nh.startswith(a) or a in nh for a in aliases):
                    mapping[field] = orig
                    break
    return mapping


def clean(value) -> str:
    """Приводит значение к строке. Объекты вида {'name': ..., 'href': ...}
    (так livelib-backup отдаёт авторов) разворачиваются в человеческое имя."""
    if value is None:
        return ""
    if isinstance(value, dict):
        for key in ("name", "title", "label", "text", "value", "href", "url"):
            if value.get(key):
                return clean(value[key])
        return ""
    if isinstance(value, (list, tuple)):
        return ", ".join(x for x in (clean(v) for v in value) if x)
    return re.sub(r"\s+", " ", str(value)).strip()


def as_names(raw) -> list:
    """Список имён из значения любого вида: строка, объект, список объектов."""
    if raw is None or raw == "":
        return []
    if isinstance(raw, dict):
        raw = [raw]
    if isinstance(raw, (list, tuple)):
        return [x for x in (clean(v) for v in raw) if x]
    return split_multi(clean(raw))


def parse_date(raw) -> str:
    """Приводит дату к ISO YYYY-MM-DD, насколько это возможно."""
    if raw is None or raw == "":
        return ""
    if isinstance(raw, dict):
        keys = {norm_key(k): k for k in raw}
        # собранная дата из отдельных полей
        if "year" in keys or "год" in keys:
            y = clean(raw.get(keys.get("year") or keys.get("год")))
            mo_raw = clean(raw.get(keys.get("month") or keys.get("месяц"), ""))
            d = clean(raw.get(keys.get("day") or keys.get("день"), ""))
            mo = ""
            if mo_raw.isdigit():
                mo = f"{int(mo_raw):02d}"
            elif mo_raw:
                num = MONTHS_RU.get(mo_raw[:3].lower())
                mo = f"{num:02d}" if num else ""
            if y and mo and d.isdigit():
                return f"{y}-{mo}-{int(d):02d}"
            if y and mo:
                return f"{y}-{mo}"
            if y:
                return y
        for key in ("date", "read", "value", "text", "start", "end", "finish"):
            if key in keys:
                got = parse_date(raw[keys[key]])
                if got:
                    return got
        for v in raw.values():
            got = parse_date(v)
            if got:
                return got
        return ""
    if isinstance(raw, (list, tuple)):
        for v in raw:
            got = parse_date(v)
            if got:
                return got
        return ""
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        ts = float(raw)
        if ts > 1e11:
            ts /= 1000
        if ts > 1e8:
            try:
                return datetime.utcfromtimestamp(ts).date().isoformat()
            except (OverflowError, OSError, ValueError):
                return ""
        return ""

    s = clean(raw)
    if not s:
        return ""
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        return m.group(0)
    m = re.search(r"(\d{4})[.\-/](\d{1,2})[.\-/](\d{1,2})\b", s)
    if m:
        y, mo, d = m.groups()
        return f"{y}-{int(mo):02d}-{int(d):02d}"
    m = re.search(r"\b(\d{1,2})[.\-/](\d{1,2})[.\-/](\d{2,4})\b", s)
    if m:
        d, mo, y = m.groups()
        if len(y) == 2:
            y = "20" + y
        return f"{y}-{int(mo):02d}-{int(d):02d}"
    m = re.search(r"\b(\d{1,2})\s+([А-Яа-яё]+),?\s+(\d{4})", s)
    if m:
        d, mon, y = m.groups()
        mo = MONTHS_RU.get(mon[:3].lower())
        if mo:
            return f"{y}-{mo:02d}-{int(d):02d}"
    m = re.search(r"([А-Яа-яё]+)\s+(\d{4})", s)
    if m:
        mo = MONTHS_RU.get(m.group(1)[:3].lower())
        if mo:
            return f"{m.group(2)}-{mo:02d}"
    m = re.fullmatch(r"(\d{4})", s)
    if m:
        return m.group(1)
    return s


def parse_rating(raw) -> str:
    """Число-оценка из строки, объекта или списка.
    Понимает варианты вида {"user": 4, "avg": 4.2} — своя оценка в приоритете."""
    if raw is None or raw == "":
        return ""
    if isinstance(raw, (int, float)):
        return _fmt_rating(float(raw))
    if isinstance(raw, dict):
        keys = {norm_key(k).replace("_", ""): k for k in raw}
        # своя оценка: если такой ключ есть, доверяем только ему (0 = не оценено)
        for key in ("user", "my", "mine", "self", "own", "userrating",
                    "myrating", "score", "value", "rating"):
            if key in keys:
                return parse_rating(raw[keys[key]])
        for key in ("avg", "average", "avgrating"):
            if key in keys:
                return parse_rating(raw[keys[key]])
        for v in raw.values():
            got = parse_rating(v)
            if got:
                return got
        return ""
    if isinstance(raw, (list, tuple)):
        for v in raw:
            got = parse_rating(v)
            if got:
                return got
        return ""

    s = clean(raw).replace(",", ".")
    m = re.search(r"\d+(\.\d+)?", s)
    if not m:
        return ""
    return _fmt_rating(float(m.group(0)))


def parse_avg(raw) -> str:
    """Средняя оценка сайта, если она лежит внутри объекта рейтинга."""
    if isinstance(raw, dict):
        keys = {norm_key(k).replace("_", ""): k for k in raw}
        for key in ("avg", "average", "avgrating", "livelib", "site", "total"):
            if key in keys:
                return parse_rating(raw[keys[key]])
    return ""


def _fmt_rating(val: float) -> str:
    if val <= 0:
        return ""
    return str(int(val)) if val.is_integer() else str(val)


def slugify_filename(title: str, author: str, pattern: str) -> str:
    name = pattern.format(title=title or "Без названия", author=author or "Без автора")
    name = unicodedata.normalize("NFC", name)
    name = re.sub(INVALID_FS_CHARS, "", name)
    name = re.sub(r"\s+", " ", name).strip(" .")
    return (name[:120].strip() or "Без названия") + ".md"


def yaml_scalar(value: str) -> str:
    """Безопасная YAML-строка."""
    s = clean(value)
    if s == "":
        return '""'
    if re.fullmatch(r"-?\d+(\.\d+)?", s) or re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return s
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def yaml_list(items) -> str:
    items = [clean(i) for i in items if clean(i)]
    if not items:
        return "[]"
    return "[" + ", ".join(yaml_scalar(i) for i in items) + "]"


def split_multi(value: str) -> list:
    s = clean(value)
    if not s:
        return []
    parts = re.split(r"\s*[;,/|]\s*|\s+и\s+", s)
    return [p for p in (x.strip() for x in parts) if p]


# --- чтение входных данных --------------------------------------------------

def read_rows(path: Path) -> list:
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    if path.suffix.lower() == ".json" or text.lstrip()[:1] in "[{":
        data = json.loads(text)
        if isinstance(data, dict):
            for key in ("books", "items", "data", "read"):
                if isinstance(data.get(key), list):
                    data = data[key]
                    break
            else:
                data = [data]
        return [r for r in data if isinstance(r, dict)]

    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        counts = {d: sample.count(d) for d in ",;\t|"}
        best = max(counts, key=counts.get)
        dialect = csv.excel
        dialect.delimiter = best
    return list(csv.DictReader(text.splitlines(), dialect=dialect))


def extract_book(row: dict, colmap: dict, default_status: str) -> dict:
    def get(field):
        col = colmap.get(field)
        return clean(row.get(col)) if col else ""

    def raw(field):
        col = colmap.get(field)
        return row.get(col) if col else None

    authors = as_names(raw("author"))
    genres = as_names(raw("genres"))
    status = get("status") or default_status
    return {
        "title": get("title"),
        "authors": authors,
        "rating": parse_rating(raw("rating")),
        "avg_rating": parse_rating(raw("avg_rating")) or parse_avg(raw("rating")),
        "read_date": parse_date(raw("read_date")),
        "read_text": clean(raw("read_date"))[:60],
        "isbn": get("isbn"),
        "publisher": get("publisher"),
        "year": clean(get("year")),
        "pages": re.sub(r"\D", "", get("pages")),
        "genres": genres,
        "series": get("series"),
        "url": get("url"),
        "cover": get("cover"),
        "description": get("description"),
        "status": status,
        "review": get("review"),
    }


# --- генерация заметок ------------------------------------------------------

def make_frontmatter(book: dict, extra_tags: list) -> str:
    tags = ["книга"]
    st = clean(book["status"]).lower()
    tags.append(STATUS_TAGS.get(st, "книги/" + re.sub(r"\s+", "-", st)) if st else "книги")
    tags += extra_tags
    seen, uniq = set(), []
    for t in tags:
        if t and t not in seen:
            seen.add(t)
            uniq.append(t)

    lines = ["---", f"title: {yaml_scalar(book['title'])}"]
    lines.append(f"author: {yaml_list(book['authors'])}")
    if book["series"]:
        lines.append(f"series: {yaml_scalar(book['series'])}")
    if book["rating"]:
        lines.append(f"rating: {book['rating']}")
    if book["avg_rating"]:
        lines.append(f"livelib_rating: {book['avg_rating']}")
    if book["read_date"]:
        lines.append(f"read: {yaml_scalar(book['read_date'])}")
    if book["read_text"] and book["read_text"] != book["read_date"]:
        lines.append(f"read_text: {yaml_scalar(book['read_text'])}")
    if book["status"]:
        lines.append(f"status: {yaml_scalar(book['status'])}")
    if book["year"]:
        lines.append(f"year: {yaml_scalar(book['year'])}")
    if book["publisher"]:
        lines.append(f"publisher: {yaml_scalar(book['publisher'])}")
    if book["pages"]:
        lines.append(f"pages: {book['pages']}")
    if book["isbn"]:
        lines.append(f"isbn: {yaml_scalar(book['isbn'])}")
    if book["genres"]:
        lines.append(f"genres: {yaml_list(book['genres'])}")
    if book["url"]:
        lines.append(f"livelib: {yaml_scalar(book['url'])}")
    if book["cover"]:
        lines.append(f"cover: {yaml_scalar(book['cover'])}")
    if book["description"]:
        lines.append(f"description: {yaml_scalar(book['description'][:600])}")
    lines.append(f"tags: {yaml_list(uniq)}")
    lines.append(f"imported: {date.today().isoformat()}")
    lines.append("---")
    return "\n".join(lines)


def make_body(book: dict, link_authors: bool) -> str:
    parts = [f"\n# {book['title'] or 'Без названия'}\n"]
    if book["authors"]:
        authors = ", ".join(f"[[{a}]]" for a in book["authors"]) if link_authors \
            else ", ".join(book["authors"])
        parts.append(f"**Автор:** {authors}")
    if book["cover"]:
        parts.append(f"\n![обложка|150]({book['cover']})")
    if book["description"]:
        parts.append(f"\n> [!abstract] Аннотация\n> {book['description']}\n")
    parts.append("\n## Заметки\n\n")
    if book["review"]:
        parts.append(f"## Моя рецензия с LiveLib\n\n{book['review']}\n")
    return "\n".join(parts)


def split_note(text: str):
    """Возвращает (frontmatter, тело) существующей заметки."""
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            nl = text.find("\n", end + 1)
            return text[:nl if nl != -1 else len(text)], text[nl + 1:] if nl != -1 else ""
    return "", text


INDEX_CARDS = '''```dataviewjs
// Карточки книг с переключением полок. Требует включённой опции Dataview:
// Настройки → Dataview → Enable JavaScript Queries.
const FOLDER = "%FOLDER%";

const ORDER = ["прочитано", "прочитал", "читаю", "читаю сейчас",
               "хочу прочитать", "не дочитал", "брошено"];

const MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня",
                "июля", "августа", "сентября", "октября", "ноября", "декабря"];

const pages = dv.pages(`"${FOLDER}"`)
  .where(p => p.title && p.file.path !== dv.current().file.path)
  .array();

const norm = s => String(s ?? "без статуса").trim().toLowerCase();
const cap = s => s.charAt(0).toUpperCase() + s.slice(1);

const groups = new Map();
for (const p of pages) {
  const key = norm(p.status);
  if (!groups.has(key)) groups.set(key, []);
  groups.get(key).push(p);
}

const rank = k => { const i = ORDER.indexOf(k); return i === -1 ? 99 : i; };
const keys = [...groups.keys()].sort((a, b) => rank(a) - rank(b) || a.localeCompare(b));
const tabs = [["все", pages], ...keys.map(k => [k, groups.get(k)])];

const bar = dv.el("div", "", { cls: "lib-tabs" });
const target = dv.el("div", "", { cls: "lib-cards" });
target.style.maxWidth = "%WIDTH%";   // ширина списка: "50%", "700px", "100%"
target.style.setProperty("--lib-cover-width", "110px");

const fmtDate = p => {
  // приоритет — исходной строке из выгрузки, она точнее разобранной даты
  if (p.read_text) return String(p.read_text);
  const v = p.read;
  if (!v) return "";
  if (v.month && v.year) return `${v.day ?? ""} ${MONTHS[v.month - 1]} ${v.year}`.trim();
  return String(v);
};

const sortKey = p => {
  const v = p.read;
  if (!v) return "";
  return typeof v.toISO === "function" ? v.toISO() : String(v);
};

function card(p, isLast) {
  const el = target.createDiv({ cls: "lib-card" });
  el.style.padding = "18px 0";
  el.style.borderBottom = isLast ? "none" : "1px solid var(--background-modifier-border)";

  // раскладку задаём инлайном, чтобы она работала и без CSS-сниппета
  const row = el.createDiv({ cls: "lib-row" });
  row.style.display = "flex";
  row.style.flexDirection = "row";
  row.style.gap = "16px";
  row.style.alignItems = "flex-start";

  const cover = row.createDiv({ cls: "lib-cover" });
  cover.style.flex = "0 0 110px";
  cover.style.width = "110px";
  if (p.cover) {
    const img = cover.createEl("img", { attr: { src: p.cover, alt: "", loading: "lazy" } });
    img.style.width = "100%";
    img.style.display = "block";
    img.style.borderRadius = "4px";
  } else {
    const stub = cover.createDiv({ cls: "lib-cover-empty", text: String(p.title ?? "?").slice(0, 1) });
    stub.style.aspectRatio = "2 / 3";
  }

  const info = row.createDiv({ cls: "lib-info" });
  info.style.flex = "1 1 auto";
  info.style.minWidth = "0";

  dv.el("div", dv.fileLink(p.file.path, false, p.title ?? p.file.name),
        { container: info, cls: "lib-title" });

  const authors = (Array.isArray(p.author) ? p.author : [p.author]).filter(Boolean);
  if (authors.length) info.createDiv({ cls: "lib-author", text: authors.join(", ") });

  if (p.livelib_rating || p.rating) {
    const rr = info.createDiv({ cls: "lib-ratings" });
    if (p.livelib_rating) rr.createSpan({ cls: "lib-avg", text: `★ ${p.livelib_rating}` });
    if (p.rating) rr.createSpan({ cls: "lib-mine", text: `★ ${p.rating}` });
  }

  const when = fmtDate(p);
  if (when) info.createDiv({ cls: "lib-date", text: `Прочитано: ${when}` });

  if (p.publisher) info.createDiv({ cls: "lib-meta", text: `Издательство: ${p.publisher}` });
  if (p.year) info.createDiv({ cls: "lib-meta", text: `Год издания: ${p.year}` });
  if (p.description) {
    const desc = info.createDiv({ cls: "lib-desc", text: p.description });
    const clamp = on => {
      if (on) {
        desc.style.display = "-webkit-box";
        desc.style.setProperty("-webkit-line-clamp", "2");
        desc.style.setProperty("-webkit-box-orient", "vertical");
        desc.style.overflow = "hidden";
      } else {
        desc.style.display = "block";
        desc.style.removeProperty("-webkit-line-clamp");
        desc.style.overflow = "visible";
      }
      more.setText(on ? "Ещё" : "Свернуть");
    };
    const more = info.createEl("a", { cls: "lib-more", text: "Ещё", href: "#" });
    more.style.fontSize = "0.85em";
    more.style.cursor = "pointer";
    let collapsed = true;
    clamp(true);
    more.onclick = e => { e.preventDefault(); collapsed = !collapsed; clamp(collapsed); };
    // если текст и так короткий, кнопка не нужна
    if (desc.scrollHeight <= desc.clientHeight + 1) more.remove();
  }
  if (p.status) info.createDiv({ cls: "lib-status", text: `✓ ${cap(String(p.status))}` });
}

function draw(list) {
  target.replaceChildren();
  const sorted = [...list].sort((a, b) => sortKey(b).localeCompare(sortKey(a)));
  if (!sorted.length) { dv.el("p", "Здесь пока пусто.", { container: target }); return; }
  sorted.forEach((p, i) => card(p, i === sorted.length - 1));
}

tabs.forEach(([key, list], i) => {
  const btn = bar.createEl("button", { text: `${cap(key)} · ${list.length}` });
  btn.onclick = () => {
    bar.querySelectorAll("button").forEach(b => b.removeClass("is-active"));
    btn.addClass("is-active");
    draw(list);
  };
  if (i === 0) { btn.addClass("is-active"); draw(list); }
});
```'''


INDEX_JS = '''```dataviewjs
// Переключатель полок. Требует включённой опции Dataview:
// Настройки → Dataview → Enable JavaScript Queries.
const FOLDER = "%FOLDER%";

// порядок вкладок; статусы, которых нет в заметках, просто не появятся
const ORDER = ["прочитано", "прочитал", "читаю", "читаю сейчас",
               "хочу прочитать", "не дочитал", "брошено"];

const pages = dv.pages(`"${FOLDER}"`)
  .where(p => p.title && p.file.path !== dv.current().file.path)
  .array();

const norm = s => String(s ?? "без статуса").trim().toLowerCase();
const groups = new Map();
for (const p of pages) {
  const key = norm(p.status);
  if (!groups.has(key)) groups.set(key, []);
  groups.get(key).push(p);
}

const rank = k => { const i = ORDER.indexOf(k); return i === -1 ? 99 : i; };
const keys = [...groups.keys()].sort((a, b) => rank(a) - rank(b) || a.localeCompare(b));
const tabs = [["все", pages], ...keys.map(k => [k, groups.get(k)])];

const bar = dv.el("div", "", { cls: "lib-tabs" });
const target = dv.el("div", "", { cls: "lib-table" });
target.style.maxWidth = "%WIDTH%";

const cap = s => s.charAt(0).toUpperCase() + s.slice(1);

const fmtDate = p => {
  if (p.read_text) return String(p.read_text);
  const v = p.read;
  if (!v) return "";
  if (typeof v.toFormat === "function") return v.toFormat("dd.MM.yyyy");
  return String(v);
};

const sortKey = p => {
  const v = p.read;
  if (!v) return "";
  return typeof v.toISO === "function" ? v.toISO() : String(v);
};

function draw(list) {
  target.replaceChildren();
  const rows = [...list]
    .sort((a, b) => sortKey(b).localeCompare(sortKey(a)))
    .map(p => [
      dv.fileLink(p.file.path, false, p.title ?? p.file.name),
      (Array.isArray(p.author) ? p.author : [p.author]).filter(Boolean).join(", "),
      p.rating ?? "",
      fmtDate(p),
    ]);
  const prev = dv.container;
  dv.container = target;
  try {
    if (rows.length) dv.table(["Книга", "Автор", "Оценка", "Прочитано"], rows);
    else dv.paragraph("Здесь пока пусто.");
  } finally {
    dv.container = prev;
  }
}

tabs.forEach(([key, list], i) => {
  const btn = bar.createEl("button", { text: `${cap(key)} · ${list.length}` });
  btn.onclick = () => {
    bar.querySelectorAll("button").forEach(b => b.removeClass("is-active"));
    btn.addClass("is-active");
    draw(list);
  };
  if (i === 0) { btn.addClass("is-active"); draw(list); }
});
```'''


def build_index(books: list, folder_name: str, view: str = "cards",
                width: str = "50%") -> str:
    head = ("---\n"
            "tags: [книги, moc]\n"
            "cssclasses: [wide-table]\n"
            "---\n\n"
            "# Библиотека\n\n")
    tail = "\n"

    if view == "cards":
        return head + INDEX_CARDS.replace("%FOLDER%", folder_name) \
                                 .replace("%WIDTH%", width) + tail
    if view == "table":
        return head + INDEX_JS.replace("%FOLDER%", folder_name) \
                              .replace("%WIDTH%", width) + tail

    # запасной вариант без JS: свой сворачиваемый раздел на каждую полку
    statuses = []
    for b in books:
        st = clean(b["status"])
        if st and st not in statuses:
            statuses.append(st)
    blocks = []
    for st in statuses or ["прочитано"]:
        blocks.append(
            f"## {st.capitalize()}\n\n"
            "```dataview\n"
            "TABLE WITHOUT ID\n"
            '  link(file.path, title) AS "Книга",\n'
            '  join(author, ", ") AS "Автор",\n'
            '  rating AS "Оценка",\n'
            '  dateformat(date(read), "dd.MM.yyyy") AS "Прочитано"\n'
            f'FROM "{folder_name}"\n'
            f'WHERE contains(tags, "книга") AND lower(string(status)) = "{st.lower()}"\n'
            "SORT read DESC\n"
            "```"
        )
    return head + "\n\n".join(blocks) + tail


# --- main -------------------------------------------------------------------

def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        description="Конвертирует выгрузку книг с livelib.ru (CSV/JSON) в заметки Obsidian."
    )
    p.add_argument("input", type=Path, help="файл выгрузки (.csv или .json)")
    p.add_argument("-o", "--output", type=Path, required=True,
                   help="папка внутри хранилища Obsidian")
    p.add_argument("--status", default="", help="статус по умолчанию, если его нет в файле")
    p.add_argument("--tag", action="append", default=[], help="дополнительный тег (можно несколько)")
    p.add_argument("--filename", default="{author} — {title}",
                   help="шаблон имени файла: {author}, {title}")
    p.add_argument("--no-author-links", action="store_true",
                   help="не оборачивать авторов в [[вики-ссылки]]")
    p.add_argument("--overwrite", action="store_true",
                   help="перезаписывать заметки целиком (по умолчанию обновляется только frontmatter)")
    p.add_argument("--index", action="store_true", help="создать заметку-оглавление")
    p.add_argument("--index-view", choices=["cards", "table", "static"], default="cards",
                   help="вид оглавления: карточки с обложками (по умолчанию), "
                        "таблица с переключателем или разделы без JS")
    p.add_argument("--index-width", default="50%",
                   help="ширина списка в оглавлении: 50%% (по умолчанию), 700px, 100%%")
    p.add_argument("--date-field", default="",
                   help="имя колонки с датой прочтения, если она определилась неверно")
    p.add_argument("--show-sample", action="store_true",
                   help="показать первую запись выгрузки как есть и выйти (для диагностики)")
    p.add_argument("--dry-run", action="store_true", help="ничего не писать, только показать план")
    args = p.parse_args(argv)

    if not args.input.exists():
        print(f"Файл не найден: {args.input}", file=sys.stderr)
        return 1

    rows = read_rows(args.input)
    if not rows:
        print("В файле не найдено ни одной записи.", file=sys.stderr)
        return 1

    colmap = build_column_map(rows[0].keys())
    if args.show_sample:
        print(json.dumps(rows[0], ensure_ascii=False, indent=2)[:4000])
        print("\nРаспознаны поля: " + ", ".join(f"{k} ← {v}" for k, v in colmap.items()))
        return 0
    if "title" not in colmap:
        print("Не удалось определить колонку с названием книги.", file=sys.stderr)
        print("Найденные колонки: " + ", ".join(str(k) for k in rows[0].keys()), file=sys.stderr)
        return 1
    if args.date_field:
        wanted = norm_key(args.date_field)
        match = next((h for h in rows[0] if norm_key(str(h)) == wanted), None)
        if not match:
            print(f"Колонка «{args.date_field}» не найдена. Есть: "
                  + ", ".join(str(k) for k in rows[0]), file=sys.stderr)
            return 1
        colmap["read_date"] = match
    print("Распознаны поля: " + ", ".join(f"{k} ← {v}" for k, v in colmap.items()))

    created = updated = skipped = 0
    books = []
    for row in rows:
        book = extract_book(row, colmap, args.status)
        if not book["title"]:
            skipped += 1
            continue
        books.append(book)

        fname = slugify_filename(book["title"], ", ".join(book["authors"]), args.filename)
        path = args.output / fname
        fm = make_frontmatter(book, args.tag)

        if args.dry_run:
            print(("[обновить] " if path.exists() else "[создать]  ") + str(path))
            continue

        args.output.mkdir(parents=True, exist_ok=True)
        if path.exists() and not args.overwrite:
            old = path.read_text(encoding="utf-8")
            _, body = split_note(old)
            path.write_text(fm + "\n" + body, encoding="utf-8")
            updated += 1
        else:
            body = make_body(book, not args.no_author_links)
            path.write_text(fm + body, encoding="utf-8")
            created += 1

    if args.index and not args.dry_run:
        (args.output / "Библиотека.md").write_text(
            build_index(books, args.output.name, view=args.index_view,
                        width=args.index_width),
            encoding="utf-8")

    if args.dry_run:
        print(f"\nВсего книг: {len(books)}, пропущено записей без названия: {skipped}")
    else:
        print(f"Создано: {created}, обновлено: {updated}, пропущено: {skipped}")
        print(f"Папка: {args.output.resolve()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
