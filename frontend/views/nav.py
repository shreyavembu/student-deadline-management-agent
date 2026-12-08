"""Registry of the app's pages, filled in by app.py, so any page can link to another
with st.page_link(nav.PAGES["planner"], ...)."""
PAGES: dict = {}


def link(name: str, label: str, icon: str | None = ":material/arrow_forward:") -> None:
    import streamlit as st

    if name in PAGES:
        st.page_link(PAGES[name], label=label, icon=icon)
