"""Streamlit entry point.

Run from the project root:  ./start.sh   (or: streamlit run frontend/app.py)
"""
import sys
from pathlib import Path

# Streamlit puts frontend/ on sys.path; add the project root so `frontend.*` imports work.
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import streamlit as st  # noqa: E402

from frontend import api_client as api  # noqa: E402
from frontend.views import chat, dashboard, nav, planner, preferences, progress, tasks  # noqa: E402
from frontend.views.theme import inject_css  # noqa: E402

ASSETS = ROOT / "frontend" / "assets"

st.set_page_config(page_title="Deadline Agent", page_icon=str(ASSETS / "icon.svg"), layout="wide")
inject_css()
st.logo(str(ASSETS / "logo.svg"), size="small", icon_image=str(ASSETS / "icon.svg"))


def _page(name, render):
    """Wrap a page so it records itself in the URL (?page=name).

    Workaround: with a custom theme, Streamlit 1.46 opens the default page when a
    sub-page URL such as /chat is loaded fresh (e.g. on browser refresh). The
    ?page= query parameter survives, so we use it to return to the right page.
    """
    def run():
        st.query_params["page"] = name
        render()
    return run


# Plain text navigation: no icons, short labels.
SPEC = [
    ("dashboard", dashboard.render, "Today"),
    ("tasks", tasks.render, "Tasks"),
    ("planner", planner.render, "Planner"),
    ("chat", chat.render, "Chat"),
    ("preferences", preferences.render, "Preferences"),
    ("progress", progress.render, "Progress"),
]
nav.PAGES.update({name: st.Page(_page(name, fn), title=title, url_path=name, default=name == "dashboard")
                  for name, fn, title in SPEC})
navigation = st.navigation(list(nav.PAGES.values()), position="sidebar")

# After a refresh, go back to the page named in ?page= (once per browser session).
wanted = st.query_params.get("page")
if wanted in nav.PAGES and navigation is not nav.PAGES[wanted] and not st.session_state.get("_page_restored"):
    st.session_state["_page_restored"] = True
    st.switch_page(nav.PAGES[wanted])
st.session_state["_page_restored"] = True

# Connection check. Nothing technical is shown in the sidebar: the status is kept in
# session_state and shown under Preferences → Technical details; pages explain
# problems only when they affect what the student is doing.
backend_error = None
try:
    h = api.health()
    st.session_state["health"] = h
    st.session_state["llm_ready"] = h["llm_configured"]
    st.session_state["llm_model"] = h.get("llm_model")
except api.ApiError as exc:
    st.session_state["llm_ready"] = False
    st.session_state.pop("health", None)
    backend_error = exc

if backend_error is not None:
    from frontend.views.components import show_error
    from frontend.views.theme import page_header

    page_header("Backend offline", "The page is running, but the FastAPI backend is not answering.")
    show_error(backend_error)
    st.stop()

navigation.run()
