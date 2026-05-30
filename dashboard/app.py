"""
dashboard/app.py — Live Store Intelligence Dashboard (Streamlit)
Polls the API every 5 seconds and updates metrics in real time.
"""

import time
import os
import requests
import streamlit as st
import plotly.graph_objects as go
import plotly.express as px
import pandas as pd
from datetime import datetime

API_URL = os.environ.get("API_URL", "http://localhost:8000")
REFRESH_INTERVAL = 5  # seconds

st.set_page_config(
    page_title="Store Intelligence — Purplle",
    page_icon="🛍️",
    layout="wide",
)

# ── Sidebar ───────────────────────────────────────────────────────────────────
st.sidebar.image("https://via.placeholder.com/200x60?text=Store+Intelligence", width=200)
st.sidebar.title("Controls")
store_id = st.sidebar.text_input("Store ID", value="STORE_BLR_002")
hours = st.sidebar.slider("Look-back window (hours)", 1, 48, 24)
auto_refresh = st.sidebar.toggle("Auto-refresh (5s)", value=True)
st.sidebar.markdown("---")
st.sidebar.markdown(f"**API:** `{API_URL}`")

# ── API helpers ───────────────────────────────────────────────────────────────

def fetch(endpoint: str, params: dict = None):
    try:
        r = requests.get(f"{API_URL}{endpoint}", params=params, timeout=5)
        if r.status_code == 200:
            return r.json()
        return None
    except Exception:
        return None


# ── Main layout ───────────────────────────────────────────────────────────────
st.title("🛍️ Store Intelligence Dashboard")
st.caption(f"Store: **{store_id}** · Last updated: {datetime.now().strftime('%H:%M:%S')}")

placeholder = st.empty()

def render_dashboard():
    metrics = fetch(f"/stores/{store_id}/metrics", {"hours": hours})
    funnel  = fetch(f"/stores/{store_id}/funnel",  {"hours": hours})
    heatmap = fetch(f"/stores/{store_id}/heatmap", {"hours": hours})
    anomalies = fetch(f"/stores/{store_id}/anomalies")
    health  = fetch("/health")

    with placeholder.container():
        # ── Top KPI row ──────────────────────────────────────────────────
        c1, c2, c3, c4, c5 = st.columns(5)
        if metrics:
            c1.metric("👥 Unique Visitors", metrics["unique_visitors"])
            c2.metric("💳 Conversion Rate", f"{metrics['conversion_rate']*100:.1f}%")
            c3.metric("🛒 Queue Depth", metrics["queue_depth"])
            c4.metric("🚪 Abandonment Rate", f"{metrics['abandonment_rate']*100:.1f}%")
            avg_dwell = (
                metrics["avg_dwell_per_zone"][0]["avg_dwell_seconds"]
                if metrics["avg_dwell_per_zone"] else 0
            )
            c5.metric("⏱️ Top Zone Dwell", f"{avg_dwell:.0f}s")
        else:
            for c in [c1, c2, c3, c4, c5]:
                c.metric("—", "No data")

        st.markdown("---")

        col_left, col_right = st.columns([1, 1])

        # ── Conversion Funnel ────────────────────────────────────────────
        with col_left:
            st.subheader("📊 Conversion Funnel")
            if funnel and funnel.get("stages"):
                stages = funnel["stages"]
                labels = [s["stage"] for s in stages]
                values = [s["count"] for s in stages]
                fig = go.Figure(go.Funnel(
                    y=labels,
                    x=values,
                    textinfo="value+percent initial",
                    marker={"color": ["#7C3AED","#A78BFA","#C4B5FD","#EDE9FE"]},
                ))
                fig.update_layout(
                    margin=dict(l=0, r=0, t=10, b=0),
                    height=300,
                    paper_bgcolor="rgba(0,0,0,0)",
                    plot_bgcolor="rgba(0,0,0,0)",
                    font_color="white",
                )
                st.plotly_chart(fig, use_container_width=True)
            else:
                st.info("No funnel data yet. Run the detection pipeline first.")

        # ── Zone Heatmap ─────────────────────────────────────────────────
        with col_right:
            st.subheader("🔥 Zone Heatmap")
            if heatmap and heatmap.get("zones"):
                df = pd.DataFrame(heatmap["zones"])
                df = df.sort_values("normalised_score", ascending=True)
                fig = px.bar(
                    df, x="normalised_score", y="zone_id",
                    orientation="h",
                    color="normalised_score",
                    color_continuous_scale="Purples",
                    labels={"normalised_score": "Activity Score (0-100)", "zone_id": "Zone"},
                    text="visit_count",
                )
                fig.update_layout(
                    margin=dict(l=0, r=0, t=10, b=0),
                    height=300,
                    paper_bgcolor="rgba(0,0,0,0)",
                    plot_bgcolor="rgba(0,0,0,0)",
                    font_color="white",
                    showlegend=False,
                    coloraxis_showscale=False,
                )
                st.plotly_chart(fig, use_container_width=True)
            else:
                st.info("No heatmap data yet.")

        st.markdown("---")

        col_a, col_b = st.columns([1, 1])

        # ── Anomalies ────────────────────────────────────────────────────
        with col_a:
            st.subheader("⚠️ Active Anomalies")
            if anomalies and anomalies.get("anomalies"):
                for a in anomalies["anomalies"]:
                    severity = a["severity"]
                    icon = {"CRITICAL": "🔴", "WARN": "🟡", "INFO": "🔵"}.get(severity, "⚪")
                    with st.expander(f"{icon} {a['anomaly_type']} — {severity}"):
                        st.write(a["description"])
                        st.success(f"💡 {a['suggested_action']}")
            else:
                st.success("✅ No active anomalies")

        # ── System Health ─────────────────────────────────────────────────
        with col_b:
            st.subheader("🏥 System Health")
            if health:
                db_status = "✅ Healthy" if health["db_healthy"] else "❌ Unavailable"
                st.write(f"**Database:** {db_status}")
                for s in health.get("stores", []):
                    lag_str = f"{s['lag_seconds']:.0f}s lag" if s.get("lag_seconds") else "no data"
                    icon = "🔴" if s["is_stale"] else "🟢"
                    st.write(f"{icon} `{s['store_id']}` — {s['status']} ({lag_str})")
            else:
                st.error("Cannot reach API")

        # ── Dwell by zone table ──────────────────────────────────────────
        if metrics and metrics.get("avg_dwell_per_zone"):
            st.markdown("---")
            st.subheader("⏱️ Avg Dwell by Zone")
            df = pd.DataFrame(metrics["avg_dwell_per_zone"])
            df.columns = ["Zone", "Avg Dwell (sec)", "Visit Count"]
            st.dataframe(df, use_container_width=True, hide_index=True)


render_dashboard()

if auto_refresh:
    time.sleep(REFRESH_INTERVAL)
    st.rerun()
