"""Visual design system: editorial minimalism.

Principles: typography does the work; whitespace separates sections; hairline
dividers instead of boxes; colour only when it carries meaning (overdue,
at risk, missed, completed). One typeface (Geist, falling back to Inter and
the system font) in two weights, 400 and 500.

Streamlit's own theme lives in .streamlit/config.toml. This module adds the
layout styles and small HTML helpers that every page uses.
"""
from __future__ import annotations

from html import escape

import streamlit as st

# Type scale (px): title 28 · lead 16 · item 15 · body 15 · label/meta 13 · small 12
CSS = """
<style>
@import url('https://fonts.googleapis.com/css2?family=Geist:wght@400;500&display=swap');

:root {
  --bg: #FAFAF8; --text: #202124; --text-2: #55565A; --muted: #858585; --faint: #B4B4B4;
  --line: #EAEAEA; --hover: #F2F2EF; --soft: #F2F1F9;
  --accent: #8580CC; --accent-text: #6F69B5;
  --red: #B5554C; --amber: #B07F2E; --green: #3F8F67;
  --font: Geist, Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", "Helvetica Neue", Arial, sans-serif;
}

/* ---------- Frame ---------- */
.block-container { max-width: 820px; padding-top: 4.2rem; padding-bottom: 8rem; }
[data-testid="stDecoration"] { display: none; }
[data-testid="stHeader"] { background: transparent; }
.stApp p, .stApp li { line-height: 1.6; }
.stApp strong { font-weight: 500; }

/* ---------- Typography ---------- */
.eyebrow { font-size: 13px; color: var(--muted); margin-bottom: 10px; font-variant-numeric: tabular-nums; }
.title { font-size: 28px; font-weight: 500; letter-spacing: -0.025em; line-height: 1.15; color: var(--text); }
.lead { font-size: 16px; color: var(--muted); margin-top: 10px; max-width: 620px; line-height: 1.55; }
.lead b { color: var(--text); font-weight: 500; }
.label { font-size: 13px; font-weight: 500; color: var(--muted); margin: 52px 0 6px; }
.label.first { margin-top: 6px; }
.meta { font-size: 13px; color: var(--muted); }
.small { font-size: 12px; color: var(--muted); }
.num { font-variant-numeric: tabular-nums; }
.text-red { color: var(--red); } .text-amber { color: var(--amber); } .text-green { color: var(--green); }
.text-accent { color: var(--accent-text); }

/* ---------- Rows: the main building block (no cards) ---------- */
.rows { border-top: 1px solid var(--line); }
.row { display: flex; align-items: baseline; gap: 16px; padding: 12px 0; border-bottom: 1px solid var(--line); }
.row-main { flex: 1; min-width: 0; }
.row-title { font-size: 15px; font-weight: 500; color: var(--text); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.row-sub { font-size: 13px; color: var(--muted); margin-top: 2px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.row-sub.wrap { white-space: normal; }
.row-side { font-size: 13px; color: var(--text-2); text-align: right; white-space: nowrap; font-variant-numeric: tabular-nums; }
.row-time { width: 96px; flex: none; font-size: 13px; color: var(--text-2); font-variant-numeric: tabular-nums; }
.row-rank { width: 22px; flex: none; font-size: 13px; color: var(--faint); font-variant-numeric: tabular-nums; }

/* Rows that contain Streamlit buttons: each row is a container keyed "line-...",
   the list around them is keyed "lines-...". Hairline below each row, no boxes. */
[class*="st-key-lines-"] { border-top: 1px solid var(--line); gap: 0 !important; }
[class*="st-key-line-"] { border-bottom: 1px solid var(--line); padding: 10px 0; gap: 0 !important; }
[class*="st-key-line-"] [data-testid="stHorizontalBlock"] { gap: .5rem; align-items: center; }
[class*="st-key-line-"] [data-testid="stMarkdownContainer"],
[class*="st-key-line-"] [data-testid="stMarkdownContainer"] p { margin-bottom: 0 !important; }
[class*="st-key-line-"] .stButton button[kind="tertiary"] { color: var(--faint); min-height: 0; padding: 2px 4px; }
[class*="st-key-line-"] .stButton button[kind="tertiary"]:hover { color: var(--text); }
.cell { display: flex; align-items: baseline; gap: 16px; }
/* Secondary row actions (edit, delete, missed, undo) appear on hover or keyboard focus. */
[class*="st-key-line-"] .quiet-actions, [class*="st-key-line-"] [class*="st-key-edit-"],
[class*="st-key-line-"] [class*="st-key-del-"], [class*="st-key-line-"] [class*="-miss-"],
[class*="st-key-line-"] [class*="-undo-"] { opacity: 0; transition: opacity .12s; }
[class*="st-key-line-"]:hover [class*="st-key-edit-"], [class*="st-key-line-"]:focus-within [class*="st-key-edit-"],
[class*="st-key-line-"]:hover [class*="st-key-del-"], [class*="st-key-line-"]:focus-within [class*="st-key-del-"],
[class*="st-key-line-"]:hover [class*="-miss-"], [class*="st-key-line-"]:focus-within [class*="-miss-"],
[class*="st-key-line-"]:hover [class*="-undo-"], [class*="st-key-line-"]:focus-within [class*="-undo-"] { opacity: 1; }
@media (hover: none) { [class*="st-key-line-"] [class*="st-key-"] { opacity: 1 !important; } }
/* Agenda: time · task · duration */
.agenda { border-top: 1px solid var(--line); }
.ag { display: grid; grid-template-columns: 104px minmax(0, 1fr) auto; gap: 16px; align-items: baseline; }
.ag .tm { font-size: 14px; color: var(--muted); font-variant-numeric: tabular-nums; }
.ag .tk { font-size: 16px; color: var(--text); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ag .du { font-size: 13px; color: var(--muted); font-variant-numeric: tabular-nums; text-align: right; }
.ag.completed .tk { color: var(--muted); text-decoration: line-through; text-decoration-color: var(--faint); }
.ag.missed .du { color: var(--red); }

/* Priority / status dots: the only colour in most lists */
.dot { display: inline-block; width: 6px; height: 6px; border-radius: 50%; margin-right: 9px; vertical-align: 2px; flex: none; }
.p-critical { background: var(--red); } .p-high { background: var(--amber); }
.p-medium { background: var(--accent); } .p-low { background: #D2D2D2; }
.s-ok { background: var(--green); } .s-warn { background: var(--amber); } .s-bad { background: var(--red); }

/* ---------- Figures (numbers without cards) ---------- */
.figs { display: flex; flex-wrap: wrap; gap: 20px 56px; margin-top: 4px; }
.fig .v { font-size: 28px; font-weight: 400; letter-spacing: -0.02em; color: var(--text); font-variant-numeric: tabular-nums; line-height: 1.2; }
.fig .k { font-size: 13px; color: var(--muted); margin-top: 2px; }

/* Thin progress line */
.meter { height: 2px; background: var(--line); border-radius: 2px; overflow: hidden; }
.meter > span { display: block; height: 100%; background: var(--text); }
.meter.accent > span { background: var(--accent); }
.meter-row { display: grid; grid-template-columns: minmax(0, 1.6fr) minmax(0, 1fr) 72px; gap: 20px; align-items: center;
             padding: 11px 0; border-bottom: 1px solid var(--line); }
.meter-row .name { font-size: 14px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.meter-row .fig2 { font-size: 13px; color: var(--muted); text-align: right; font-variant-numeric: tabular-nums; }
@media (max-width: 700px) { .meter-row { grid-template-columns: 1fr 64px; } .meter-row .meter { grid-column: 1 / -1; grid-row: 2; } }

/* ---------- Notices: text first, colour only for warnings and errors ---------- */
.note { font-size: 14px; color: var(--text-2); padding: 2px 0 2px 14px; border-left: 2px solid var(--line); }
.note b { color: var(--text); font-weight: 500; }
.note .nb { color: var(--muted); font-size: 13px; margin-top: 2px; }
.note.warn { border-left-color: var(--amber); } .note.error { border-left-color: var(--red); }
.note.ok { border-left-color: var(--green); }
.empty { font-size: 14px; color: var(--muted); padding: 6px 0; }

/* ---------- Week calendar: the planner's centre ---------- */
.wk { display: grid; border-top: 1px solid var(--line); border-bottom: 1px solid var(--line); }
.wk-day { padding: 14px 10px 18px 10px; border-left: 1px solid var(--line); min-height: 230px; }
.wk-day:first-child { border-left: 0; padding-left: 0; }
.wk-head { display: flex; align-items: baseline; gap: 7px; margin-bottom: 16px; }
.wk-dow { font-size: 12px; color: var(--muted); }
.wk-num { font-size: 20px; font-weight: 400; letter-spacing: -0.02em; color: var(--text); font-variant-numeric: tabular-nums; }
.wk-day.today .wk-num { color: var(--accent-text); font-weight: 500; }
.wk-day.today .wk-dow::after { content: " · today"; color: var(--accent-text); }
.ss { padding: 6px 8px; margin-bottom: 6px; border-radius: 5px; background: var(--soft); }
.ss .t { font-size: 11.5px; color: var(--muted); font-variant-numeric: tabular-nums; }
.ss .n { font-size: 12.5px; font-weight: 500; color: var(--text); line-height: 1.3; overflow: hidden;
         display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; }
.ss.proposed { background: transparent; box-shadow: inset 0 0 0 1px #D9D6EE; }
.ss.completed { background: transparent; }
.ss.completed .n { color: var(--muted); text-decoration: line-through; text-decoration-color: var(--faint); font-weight: 400; }
.ss.completed .t::before { content: "✓ "; color: var(--green); }
.ss.missed { background: transparent; }
.ss.missed .t::before { content: "● "; color: var(--red); font-size: 8px; vertical-align: 1px; }
.wk-free { font-size: 12px; color: var(--faint); }
.wk-total { font-size: 11.5px; color: var(--faint); margin-top: 10px; font-variant-numeric: tabular-nums; }
.key { display: flex; flex-wrap: wrap; gap: 20px; font-size: 12px; color: var(--muted); margin: 0 0 12px; }
.key i { display: inline-block; width: 16px; height: 9px; border-radius: 3px; margin-right: 7px; vertical-align: 0; }
@media (max-width: 900px) { .wk { grid-template-columns: repeat(2, minmax(0, 1fr)) !important; }
  .wk-day { border-left: 0; padding-left: 0; border-top: 1px solid var(--line); min-height: 0; } }

/* ---------- Agent trace (discreet) ---------- */
.trace { font-size: 12.5px; color: var(--muted); }
.trace div { display: grid; grid-template-columns: 18px 112px 1fr; gap: 8px; padding: 3px 0; }
.trace .n { color: var(--faint); font-variant-numeric: tabular-nums; }
.trace .node { color: var(--text-2); font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; }

/* ---------- Loading ---------- */
.working { display: inline-flex; align-items: center; gap: 10px; font-size: 14px; color: var(--text-2); padding: 4px 0; }
.working .w-sub { color: var(--muted); font-size: 13px; }
.working .dots { display: inline-flex; gap: 4px; }
.working .dots i { width: 5px; height: 5px; border-radius: 50%; background: var(--accent); opacity: .25;
                   animation: pulse 1.4s infinite ease-in-out; }
.working .dots i:nth-child(2) { animation-delay: .18s; } .working .dots i:nth-child(3) { animation-delay: .36s; }
@keyframes pulse { 0%, 80%, 100% { opacity: .2; } 40% { opacity: 1; } }
@media (prefers-reduced-motion: reduce) { .working .dots i { animation: none; opacity: .6; } }

/* ---------- Sidebar: narrow, text only ---------- */
section[data-testid="stSidebar"] { width: 196px !important; min-width: 196px !important; }
[data-testid="stSidebarHeader"] { padding-bottom: 22px; }
[data-testid="stSidebarHeader"] img { opacity: .8; }
[data-testid="stSidebarNavLink"] { background: transparent !important; border-radius: 6px; padding: 2px 10px; margin: 0; min-height: 30px; }
[data-testid="stSidebarNavLink"]:hover { background: var(--hover) !important; }
[data-testid="stSidebarNavLink"] span { font-size: 14px; color: var(--muted); font-weight: 400; }
[data-testid="stSidebarNavLink"][aria-current="page"] span { color: var(--text); font-weight: 500; }
[data-testid="stSidebarNavSeparator"] { display: none; }

/* ---------- Streamlit widgets, quietened ---------- */
.stButton > button, .stFormSubmitButton > button { font-weight: 500; font-size: 14px; }
.stButton > button[kind="tertiary"] { color: var(--muted); }
.stButton > button[kind="tertiary"]:hover { color: var(--text); }
[data-testid="stPageLink"] a { padding-left: 0; }
[data-testid="stPageLink"] a p { color: var(--accent-text); font-size: 14px; }
[data-testid="stWidgetLabel"] p { font-size: 13px; color: var(--muted); font-weight: 400; }
[data-testid="stForm"] { border: 0; padding: 0; }
[data-testid="stTabs"] [data-baseweb="tab-list"] { gap: 28px; }
[data-testid="stTabs"] button[role="tab"] { padding-left: 0; padding-right: 0; }
[data-testid="stTabs"] button[role="tab"] p { font-size: 14px; font-weight: 400; color: var(--muted); }
[data-testid="stTabs"] button[role="tab"][aria-selected="true"] p { color: var(--text); font-weight: 500; }
[data-testid="stTabs"] [data-baseweb="tab-highlight"] { background: var(--text); height: 1px; }
[data-testid="stTabs"] [data-baseweb="tab-border"] { background: var(--line); height: 1px; }
[data-testid="stExpander"] details { border: 0; border-top: 1px solid var(--line); border-radius: 0; background: transparent; }
[data-testid="stExpander"] summary { padding-left: 0; padding-right: 0; }
[data-testid="stExpander"] summary p { font-size: 13px; color: var(--muted); }
[data-testid="stExpander"] summary:hover p { color: var(--text); }
[data-testid="stExpanderDetails"] { padding-left: 0; padding-right: 0; }
[data-testid="stSliderTickBarMin"], [data-testid="stSliderTickBarMax"], [data-testid="stSliderThumbValue"] { font-family: var(--font) !important; }
hr { border-color: var(--line) !important; margin: 2rem 0 !important; }
div[data-testid="stDialog"] div[role="dialog"] { border-radius: 12px; }

/* ---------- Chat ---------- */
[data-testid="stChatMessage"] { background: transparent; padding: 6px 0; gap: 14px; }
[data-testid="stChatMessageAvatarUser"] { display: none; }
[data-testid="stChatMessage"]:has([data-testid="stChatMessageAvatarUser"]) { justify-content: flex-end; }
[data-testid="stChatMessage"]:has([data-testid="stChatMessageAvatarUser"]) [data-testid="stChatMessageContent"] {
  background: var(--hover); border-radius: 14px; padding: 9px 14px; flex: 0 1 auto; max-width: 72%; margin-left: auto !important; margin-right: 0 !important; }
[data-testid="stChatMessageAvatarAssistant"] { background: transparent; border: 0 !important; width: 22px; height: 22px; }
[data-testid="stChatMessageAvatarAssistant"] svg { color: var(--accent-text); width: 15px; height: 15px; }
[data-testid="stChatMessage"]:has([data-testid="stChatMessageAvatarAssistant"]) [data-testid="stChatMessageContent"] {
  padding: 1px 0 0 0; max-width: 680px; }
[data-testid="stChatMessageContent"] h1, [data-testid="stChatMessageContent"] h2,
[data-testid="stChatMessageContent"] h3, [data-testid="stChatMessageContent"] h4,
.st-key-explanation h1, .st-key-explanation h2, .st-key-explanation h3, .st-key-explanation h4 {
  font-size: 15px !important; font-weight: 500 !important; margin: 18px 0 4px !important; padding: 0 !important; letter-spacing: 0 !important; }
[data-testid="stChatMessageContent"] hr, .st-key-explanation hr { margin: 12px 0 !important; }
[data-testid="stBottomBlockContainer"] { background: var(--bg); padding-bottom: 28px; }
[data-testid="stChatInput"] { border-radius: 12px; background: #FFFFFF; }
</style>
"""


def inject_css() -> None:
    st.markdown(CSS, unsafe_allow_html=True)


def html(markup: str) -> None:
    st.markdown(markup, unsafe_allow_html=True)


def page_header(title: str, lead: str = "", eyebrow: str = "") -> None:
    """Eyebrow (date or context), title, and one sentence of plain-language context.
    `lead` may contain <b> tags, so callers escape any user text they put in it."""
    html(f"{f'<div class=eyebrow>{escape(eyebrow)}</div>' if eyebrow else ''}"
         f"<div class='title' role='heading' aria-level='1'>{escape(title)}</div>"
         f"{f'<div class=lead>{lead}</div>' if lead else ''}")


def label(text: str, first: bool = False) -> None:
    """Small grey section label; the whitespace above it does the separating."""
    html(f"<div class='label{' first' if first else ''}'>{escape(text)}</div>")


def dot(cls: str) -> str:
    return f"<span class='dot {cls}'></span>"


def figures(items: list[tuple]) -> None:
    """A row of numbers with small labels, no boxes. items: (value, label)."""
    html("<div class='figs'>" + "".join(
        f"<div class='fig'><div class='v'>{escape(str(v))}</div><div class='k'>{escape(k)}</div></div>"
        for v, k in items) + "</div>")


def meter(fraction: float, tone: str = "") -> str:
    pct = max(0.0, min(1.0, fraction)) * 100
    return f"<div class='meter {tone}'><span style='width:{pct:.1f}%'></span></div>"


def empty(text: str) -> None:
    html(f"<div class='empty'>{escape(text)}</div>")


def note(title: str, body: str = "", tone: str = "") -> None:
    """A quiet notice: a hairline on the left, coloured only for ok / warn / error."""
    html(f"<div class='note {tone}'><b>{escape(title)}</b>"
         f"{f'<div class=nb>{escape(body)}</div>' if body else ''}</div>")


def working(title: str, sub: str = "") -> None:
    html(f"<div class='working'><span class='dots'><i></i><i></i><i></i></span>"
         f"<span>{escape(title)}</span><span class='w-sub'>{escape(sub)}</span></div>")
