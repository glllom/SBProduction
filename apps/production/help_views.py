"""
מרכז עזרה ומדריכים מובנה מתוך תיקיית docs/help/ (RTL, עברית).
תומך בספריית markdown אם מותקנת, וכולל מנוע המרה מובנה ללא תלויות חיצוניות.
"""

from __future__ import annotations

import html
import re
from pathlib import Path
from typing import Any, Dict, List, Tuple

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import render
from django.utils.safestring import mark_safe

HELP_DOCS_DIR = Path(settings.BASE_DIR) / 'docs' / 'help'

# מטא-נתונים וסדר תצוגה קבוע למדריכים הראשיים
ARTICLE_META: Dict[str, Dict[str, str]] = {
    '01_workflow': {
        'title': 'תהליך עבודה ומחזור חיי הזמנה',
        'short_title': 'תהליך עבודה והזמנות',
        'icon': 'bi-diagram-3',
        'summary': 'פתיחת הזמנות, מנות ייצור, התקנה מפוצלת, פרט מיוחד ומחסן.',
    },
    '02_catalog_admin': {
        'title': 'ניהול קטלוג, חומרים ופרזול',
        'short_title': 'קטלוג, חומרים ופרזול',
        'icon': 'bi-box-seam',
        'summary': 'דגמים, סדרות, חומרים חלופיים, פרזול, חוקי מחסן וקסטומייזרים.',
    },
    '03_engineering_rules': {
        'title': 'כללי הנדסה, BOM וגבהים',
        'short_title': 'כללי הנדסה, BOM וגבהים',
        'icon': 'bi-rulers',
        'summary': 'חוקי JSON (כולל rebate), עצי מוצר, גבהי מנעול וצירים, מסלולים ופאזל.',
    },
    '04_customizers_cnc': {
        'title': 'קסטומייזרים, ידיות ומאקרו CNC',
        'short_title': 'קסטומייזרים, ידיות ו-CNC',
        'icon': 'bi-cpu',
        'summary': 'רשימות בחירה, ידיות מיוחדות, סיומות מנעול, Essepigi ו-Accord.',
    },
    '05_stations_printing': {
        'title': 'עמדות ייצור, מדבקות ופתרון תקלות',
        'short_title': 'עמדות, מדבקות ותקלות',
        'icon': 'bi-printer',
        'summary': 'הדפסת BarTender, עמדת קיוסק קנטים, מעקב סריקות ופתרון תקלות נפוצות.',
    },
    '06_products_catalog': {
        'title': 'קטלוג מוצרים, סדרות ודגמים',
        'short_title': 'קטלוג מוצרים וסדרות',
        'icon': 'bi-door-open',
        'summary': 'סקירה למכירות של סדרות העיצוב, משפחות המוצרים והדגמים במערכת.',
    },
}

_HEADING_RE = re.compile(r'^(#{1,4})\s+(.+?)\s*$')
_UL_RE = re.compile(r'^(\s*)[-*]\s+(.+)$')
_OL_RE = re.compile(r'^(\s*)\d+\.\s+(.+)$')
_HR_RE = re.compile(r'^\s*([-*_])\1{2,}\s*$')
_TABLE_SEP_RE = re.compile(r'^\s*\|?(\s*:?-{3,}:?\s*\|)+\s*:?-{3,}:?\s*\|?\s*$')


def _extract_h1(md_text: str, fallback: str) -> str:
    for line in md_text.splitlines():
        if line.startswith('# '):
            return line[2:].strip()
    return fallback


def _slugify_anchor(text: str, index: int) -> str:
    clean = re.sub(r'[^\w\u0590-\u05ff]+', '-', text.strip().lower()).strip('-')
    return f'sec-{index}-{clean}' if clean else f'sec-{index}'


def _format_inline(raw_text: str) -> str:
    code_tokens: List[str] = []

    def _store_code(match: re.Match) -> str:
        idx = len(code_tokens)
        escaped_code = html.escape(match.group(1))
        code_tokens.append(f'<code dir="ltr">{escaped_code}</code>')
        return f'\x00CODE{idx}\x00'

    text = re.sub(r'`([^`]+)`', _store_code, raw_text)
    text = html.escape(text)
    text = re.sub(r'\*\*(.+?)\*\*', r'<strong>\1</strong>', text)
    text = re.sub(r'(?<!\*)\*([^*]+)\*(?!\*)', r'<em>\1</em>', text)

    for idx, code_html in enumerate(code_tokens):
        text = text.replace(f'\x00CODE{idx}\x00', code_html)

    return text


def _split_table_row(line: str) -> List[str]:
    stripped = line.strip()
    if stripped.startswith('|'):
        stripped = stripped[1:]
    if stripped.endswith('|'):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split('|')]


def _render_markdown(md_text: str) -> Tuple[str, List[Dict[str, Any]]]:
    """
    ממיר Markdown ל-HTML נקי ומחזיר (html_output, toc_items).
    """
    lines = md_text.splitlines()
    out: List[str] = []
    toc: List[Dict[str, Any]] = []
    sec_idx = 0
    i = 0
    total = len(lines)

    while i < total:
        line = lines[i]
        stripped = line.strip()

        if not stripped:
            i += 1
            continue

        # 1. Fenced code blocks
        if stripped.startswith('```'):
            lang = stripped[3:].strip().lower()
            code_lines: List[str] = []
            i += 1
            while i < total and not lines[i].strip().startswith('```'):
                code_lines.append(lines[i])
                i += 1
            if i < total:
                i += 1
            escaped_code = html.escape('\n'.join(code_lines))
            lang_attr = f' data-lang="{html.escape(lang)}"' if lang else ''
            out.append(f'<pre dir="ltr"{lang_attr}><code>{escaped_code}</code></pre>')
            continue

        # 2. Horizontal rule
        if _HR_RE.match(stripped):
            out.append('<hr>')
            i += 1
            continue

        # 3. Headings
        hm = _HEADING_RE.match(line)
        if hm:
            level = len(hm.group(1))
            raw_title = hm.group(2).strip()
            sec_idx += 1
            anchor_id = _slugify_anchor(raw_title, sec_idx)
            if level in (2, 3):
                toc.append({'id': anchor_id, 'title': raw_title, 'level': level})
            out.append(f'<h{level} id="{anchor_id}">{_format_inline(raw_title)}</h{level}>')
            i += 1
            continue

        # 4. Blockquote
        if stripped.startswith('>'):
            quote_lines: List[str] = []
            while i < total and lines[i].strip().startswith('>'):
                quote_lines.append(lines[i].strip().lstrip('>').strip())
                i += 1
            inner = '<br>'.join(_format_inline(q) for q in quote_lines if q)
            out.append(f'<blockquote>{inner}</blockquote>')
            continue

        # 5. Table
        if '|' in line and (i + 1) < total and _TABLE_SEP_RE.match(lines[i + 1]):
            headers = _split_table_row(line)
            i += 2
            rows: List[List[str]] = []
            while i < total and lines[i].strip() and '|' in lines[i]:
                rows.append(_split_table_row(lines[i]))
                i += 1

            thead = ''.join(f'<th>{_format_inline(h)}</th>' for h in headers)
            tbody_rows = []
            for row in rows:
                padded = row + [''] * max(0, len(headers) - len(row))
                tds = ''.join(f'<td>{_format_inline(c)}</td>' for c in padded[:len(headers)])
                tbody_rows.append(f'<tr>{tds}</tr>')
            out.append(
                '<div class="table-responsive">'
                '<table class="table table-bordered table-hover table-sm align-middle">'
                f'<thead><tr>{thead}</tr></thead>'
                f'<tbody>{"".join(tbody_rows)}</tbody>'
                '</table></div>'
            )
            continue

        # 6. Lists (unordered / ordered)
        ul_m = _UL_RE.match(line)
        ol_m = _OL_RE.match(line)
        if ul_m or ol_m:
            list_tag = 'ul' if ul_m else 'ol'
            pattern = _UL_RE if ul_m else _OL_RE
            items_html: List[str] = []
            while i < total:
                m = pattern.match(lines[i])
                if not m:
                    break
                items_html.append(f'<li>{_format_inline(m.group(2).strip())}</li>')
                i += 1
            out.append(f'<{list_tag}>{"".join(items_html)}</{list_tag}>')
            continue

        # 7. Paragraph
        para_lines: List[str] = []
        while i < total:
            cur = lines[i]
            cur_s = cur.strip()
            if (
                    not cur_s
                    or cur_s.startswith(('```', '>', '#'))
                    or _HR_RE.match(cur_s)
                    or _UL_RE.match(cur)
                    or _OL_RE.match(cur)
                    or ('|' in cur and (i + 1) < total and _TABLE_SEP_RE.match(lines[i + 1]))
            ):
                break
            para_lines.append(cur_s)
            i += 1
        out.append(f'<p>{_format_inline(" ".join(para_lines))}</p>')

    return '\n'.join(out), toc


def _load_all_articles() -> List[Dict[str, Any]]:
    if not HELP_DOCS_DIR.exists():
        return []

    articles: List[Dict[str, Any]] = []
    for path in sorted(HELP_DOCS_DIR.glob('*.md'), key=lambda p: p.name.lower()):
        slug = path.stem
        try:
            raw_text = path.read_text(encoding='utf-8')
        except OSError:
            continue

        meta = ARTICLE_META.get(slug, {})
        h1_title = _extract_h1(raw_text, fallback=slug)
        articles.append({
            'slug': slug,
            'title': meta.get('title') or h1_title,
            'short_title': meta.get('short_title') or h1_title,
            'icon': meta.get('icon', 'bi-file-text'),
            'summary': meta.get('summary', ''),
            'raw_text': raw_text,
        })
    return articles


def _search_articles(articles: List[Dict[str, Any]], query: str) -> List[Dict[str, Any]]:
    q_low = query.strip().lower()
    if not q_low:
        return []

    results: List[Dict[str, Any]] = []
    for art in articles:
        lines = art['raw_text'].splitlines()
        snippets: List[str] = []
        for line in lines:
            clean_line = re.sub(r'[#*`>|]+', ' ', line).strip()
            if q_low in clean_line.lower():
                if len(clean_line) > 150:
                    pos = clean_line.lower().find(q_low)
                    start = max(0, pos - 45)
                    end = min(len(clean_line), pos + len(q_low) + 85)
                    clean_line = ('…' if start > 0 else '') + clean_line[start:end] + (
                        '…' if end < len(clean_line) else '')
                snippets.append(clean_line)
                if len(snippets) >= 3:
                    break

        if snippets or q_low in art['title'].lower():
            results.append({
                'slug': art['slug'],
                'title': art['title'],
                'icon': art['icon'],
                'snippets': snippets,
            })
    return results


@login_required
def help_center_view(request, slug: str | None = None):
    """עמוד מרכז העזרה והמדריכים הפנימי של SBProduction."""
    articles = _load_all_articles()
    search_query = (request.GET.get('q') or '').strip()
    search_results = _search_articles(articles, search_query) if search_query else []

    active_article = None
    active_index = -1
    if articles:
        if slug:
            for idx, art in enumerate(articles):
                if art['slug'] == slug:
                    active_article = art
                    active_index = idx
                    break
            if active_article is None:
                raise Http404('המדריך המבוקש לא נמצא.')
        else:
            active_article = articles[0]
            active_index = 0

    rendered_html = ''
    toc: List[Dict[str, Any]] = []
    prev_article = None
    next_article = None

    if active_article:
        rendered_html, toc = _render_markdown(active_article['raw_text'])
        if active_index > 0:
            prev_article = articles[active_index - 1]
        if active_index + 1 < len(articles):
            next_article = articles[active_index + 1]

    context = {
        'articles': articles,
        'active_article': active_article,
        'rendered_html': mark_safe(rendered_html),
        'toc': toc,
        'prev_article': prev_article,
        'next_article': next_article,
        'search_query': search_query,
        'search_results': search_results,
    }
    return render(request, 'production/help_center.html', context)
