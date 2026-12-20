"""Local Streamlit dashboard for the Canada internship tracker."""
from datetime import datetime, timedelta, timezone

import streamlit as st

from tracker import (
    STATUSES, TERMS, add_manual_job, csv_text, read_jobs, read_source_runs,
    refresh, source_config, update_application,
)

st.set_page_config(page_title="Canada Internship Tracker", page_icon="🇨🇦", layout="wide")
st.title("Canada Internship Tracker")
st.caption("Summer 2027 · Software engineering, AI / ML, data and related technical roles")

if st.session_state.get("message"):
    st.success(st.session_state.pop("message"))

sources = source_config()
with st.sidebar:
    st.header("Collection")
    automated = [s for s in sources if s["provider"] != "manual" and s.get("enabled", True)]
    st.caption(f"{len(automated)} enabled automated company boards")
    if st.button("Refresh jobs", type="primary", width="stretch"):
        with st.spinner("Checking company job boards…"):
            results = refresh()
        successful = sum(r["outcome"] == "OK" for r in results)
        st.session_state.message = f"Refresh complete: {successful}/{len(results)} sources succeeded. Check Sources for details."
        st.rerun()

    st.divider()
    st.header("Filters")
    search = st.text_input("Search company, title or location")
    active_only = st.checkbox("Active postings only", value=True)
    selected_terms = st.multiselect("Term confidence", list(TERMS), default=list(TERMS))
    selected_statuses = st.multiselect("Application status", list(STATUSES), default=list(STATUSES))

jobs = read_jobs()
recent_cutoff = datetime.now(timezone.utc) - timedelta(days=7)
recent = sum(j["active"] and datetime.fromisoformat(j["first_seen"]) >= recent_cutoff for j in jobs)
active = [j for j in jobs if j["active"]]
applied = [j for j in jobs if j["status"] in {"Applied", "Interviewing", "Offer", "Rejected"}]
confirmed = [j for j in active if j["term"] == TERMS[0]]

cols = st.columns(4)
for col, label, value in zip(cols,
    ["Active matches", "First seen in last 7 days", "Summer 2027 in title", "Applications tracked"],
    [len(active), recent, len(confirmed), len(applied)]):
    col.metric(label, value)

companies = sorted({j["company"] for j in jobs})
with st.sidebar:
    selected_companies = st.multiselect("Companies", companies, default=[])
    st.caption("No company selection = all companies.")

filtered = [
    j for j in jobs
    if (not active_only or j["active"])
    and j["term"] in selected_terms
    and j["status"] in selected_statuses
    and (not selected_companies or j["company"] in selected_companies)
    and (not search or search.casefold() in
         (j["company"] + " " + j["title"] + " " + j["location"]).casefold())
]

list_tab, detail_tab, source_tab = st.tabs(["Discover", "Applications & details", "Sources"])

with list_tab:
    st.subheader(f"Matching jobs ({len(filtered)})")
    if not jobs:
        st.info("No jobs loaded yet. Click Refresh jobs to check the enabled source boards.")
    elif not filtered:
        st.info("No jobs match your filters.")
    else:
        rows = [{
            "Company": j["company"],
            "Role": j["title"],
            "Location": j["location"],
            "Term": j["term"],
            "Status": j["status"],
            "First seen": j["first_seen"][:10],
            "Availability": "Active" if j["active"] else "No longer listed / matched",
            "Posting": j["url"],
        } for j in filtered]
        st.dataframe(rows, hide_index=True, width="stretch",
                     column_config={"Posting": st.column_config.LinkColumn(
                         "Posting", display_text="Open job")})
        st.download_button("Export filtered jobs (CSV)", csv_text(filtered),
                           file_name="canada-internships.csv", mime="text/csv")
    st.caption("Term labels are inferred from the job title only. Open the original posting to verify internship dates, eligibility and work location.")

with detail_tab:
    st.subheader("Update an application")
    if jobs:
        job_by_id = {j["id"]: j for j in jobs}
        selected = st.selectbox(
            "Select a tracked job", options=[j["id"] for j in jobs],
            format_func=lambda i: f'{job_by_id[i]["company"]} — {job_by_id[i]["title"]} | {job_by_id[i]["status"]}',
        )
        j = job_by_id[selected]
        st.markdown(f"**{j['title']}** — {j['company']}")
        st.caption(f"{j['location']} · {j['term']} · {'Active' if j['active'] else 'No longer listed / matched'}")
        st.write(f"First seen: {j['first_seen'][:10]} · Last seen: {j['last_seen'][:10]}")
        a, b = st.columns(2)
        a.link_button("View posting", j["url"], width="stretch")
        b.link_button("Open application", j["apply_url"], width="stretch")
        with st.form(f"application-{selected}"):
            status = st.selectbox("Status", list(STATUSES), index=STATUSES.index(j["status"]), key=f"status-{selected}")
            notes = st.text_area("Notes / deadline / follow-up", value=j["notes"], key=f"notes-{selected}")
            if st.form_submit_button("Save application"):
                update_application(selected, status, notes)
                st.session_state.message = "Application updated."
                st.rerun()
        if j["description"]:
            with st.expander("Posting description"):
                st.text(j["description"])
    else:
        st.info("Refresh or add a posting to start tracking applications.")

    st.divider()
    st.subheader("Add a posting manually")
    with st.form("manual-job", clear_on_submit=True):
        company = st.text_input("Company")
        role = st.text_input("Job title")
        location = st.text_input("Location")
        url = st.text_input("Original posting URL")
        term = st.selectbox("Term", list(TERMS), index=3)
        if st.form_submit_button("Add job"):
            try:
                job_id = add_manual_job(company, role, location, term, url)
            except ValueError as exc:
                st.error(str(exc))
            else:
                st.session_state.message = "Job saved (or already tracked)."
                st.rerun()

with source_tab:
    st.subheader("Automated source health")
    runs = {r["source_id"]: r for r in read_source_runs()}
    rows = []
    for s in sources:
        if s["provider"] == "manual":
            continue
        r = runs.get(s["id"], {})
        rows.append({
            "Company": s["company"],
            "Provider": s["provider"],
            "State": ("Disabled" if not s.get("enabled", True) else r.get("outcome", "Not checked")),
            "Last attempt (UTC)": r.get("last_attempt", ""),
            "Last success (UTC)": r.get("last_success", ""),
            "Fetched (last success)": r.get("fetched"),
            "Matched (last success)": r.get("matched"),
            "Error": r.get("error", ""),
            "Careers page": s["careers_url"],
        })
    st.dataframe(rows, hide_index=True, width="stretch",
                 column_config={"Careers page": st.column_config.LinkColumn("Careers page", display_text="Open")})
    st.caption("A failed refresh preserves the last successful snapshot. Zero matches does not necessarily mean zero openings.")
    st.subheader("Manual careers watchlist")
    st.caption("These companies do not have an automated adapter configured; use their careers pages and add postings manually.")
    st.dataframe([{"Company": s["company"], "Careers page": s["careers_url"]}
                  for s in sources if s["provider"] == "manual"],
                 hide_index=True, width="stretch",
                 column_config={"Careers page": st.column_config.LinkColumn("Careers page", display_text="Open")})
