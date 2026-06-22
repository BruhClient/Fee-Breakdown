"""Streamlit dashboard for SP-API fee analysis.

Usage: streamlit run app.py
"""
from datetime import date, datetime
from pathlib import Path

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

DATA_DIR = Path(__file__).parent / "data"

st.set_page_config(page_title="SP-API Fee Analysis", page_icon="$", layout="wide")
st.title("Amazon Seller Fee Analysis")
st.caption("Jan 1 - Jun 22, 2026 | SP-API Finances Data")


# ── Data Loading ─────────────────────────────────────────────────────────────
@st.cache_data
def load_data():
    parquets = sorted(DATA_DIR.glob("fees_*.parquet"))
    if parquets:
        df = pd.read_parquet(parquets[-1])
        df["date"] = pd.to_datetime(df["date"], errors="coerce")
    else:
        csvs = sorted(DATA_DIR.glob("fees_*.csv"))
        if not csvs:
            return None
        df = pd.read_csv(csvs[-1], parse_dates=["date"])
    df["seller_sku"] = df["seller_sku"].fillna("").astype(str)
    df["fee_type"] = df["fee_type"].fillna("").astype(str)
    df["fee_category"] = df["fee_category"].fillna("").astype(str)
    df["charge_type"] = df["charge_type"].fillna("").astype(str)
    df["description"] = df["description"].fillna("").astype(str)
    df["event_type"] = df["event_type"].fillna("").astype(str)
    df["order_id"] = df["order_id"].fillna("").astype(str)
    df["fee_amount"] = pd.to_numeric(df["fee_amount"], errors="coerce").fillna(0)
    df["charge_amount"] = pd.to_numeric(df["charge_amount"], errors="coerce").fillna(0)
    df["abs_fee"] = df["fee_amount"].abs()
    return df


df = load_data()

if df is None:
    st.error("No fee data found. Run `python fetch_fees.py` first to fetch data from SP-API.")
    st.stop()

fees = df[df["fee_amount"] != 0].copy()
charges = df[df["charge_amount"] != 0].copy()

# ── Sidebar Filters ──────────────────────────────────────────────────────────
with st.sidebar:
    st.header("Filters")

    min_date = fees["date"].min()
    max_date = fees["date"].max()

    if pd.notna(min_date) and pd.notna(max_date):
        date_range = st.date_input(
            "Date range",
            value=(min_date.date(), max_date.date()),
            min_value=min_date.date(),
            max_value=max_date.date(),
        )
    else:
        date_range = None

    all_categories = sorted(fees["fee_category"].unique())
    selected_categories = st.multiselect(
        "Fee Categories",
        options=all_categories,
        default=all_categories,
    )

    sku_search = st.text_input("Search SKU", "")

    st.divider()
    st.caption(f"Total rows: {len(df):,}")
    st.caption(f"Fee rows: {len(fees):,}")
    st.caption(f"Charge rows: {len(charges):,}")

# ── Apply Filters ────────────────────────────────────────────────────────────
filtered = fees.copy()

if date_range and len(date_range) == 2:
    start, end = date_range
    filtered = filtered[
        (filtered["date"].dt.date >= start) & (filtered["date"].dt.date <= end)
    ]

if selected_categories:
    filtered = filtered[filtered["fee_category"].isin(selected_categories)]

if sku_search:
    filtered = filtered[filtered["seller_sku"].str.contains(sku_search, case=False, na=False)]

filtered_charges = charges.copy()
if date_range and len(date_range) == 2:
    start, end = date_range
    filtered_charges = filtered_charges[
        (filtered_charges["date"].dt.date >= start) & (filtered_charges["date"].dt.date <= end)
    ]

# ── Tabs ─────────────────────────────────────────────────────────────────────
tab_overview, tab_by_sku, tab_drill, tab_trends = st.tabs([
    "Fee Overview", "By SKU", "SKU Drill-Down", "Trends",
])


# ═══════════════════════════════════════════════════════════════════════════════
# TAB 1: Fee Overview
# ═══════════════════════════════════════════════════════════════════════════════
with tab_overview:
    total_fees = filtered["fee_amount"].sum()
    total_revenue = filtered_charges["charge_amount"].sum()
    n_skus = filtered[filtered["seller_sku"] != ""]["seller_sku"].nunique()
    n_events = len(filtered)
    n_days = filtered["date"].dt.date.nunique() if not filtered.empty else 0
    avg_daily = total_fees / n_days if n_days > 0 else 0

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Total Fees", f"${abs(total_fees):,.2f}")
    c2.metric("Unique SKUs", f"{n_skus:,}")
    c3.metric("Fee Events", f"{n_events:,}")
    c4.metric("Avg Daily Fee", f"${abs(avg_daily):,.2f}")

    if total_revenue != 0:
        fee_pct = abs(total_fees / total_revenue) * 100
        st.metric("Fee % of Revenue", f"{fee_pct:.1f}%")

    st.divider()

    col_left, col_right = st.columns(2)

    with col_left:
        st.subheader("Fees by Category")
        by_cat = (
            filtered.groupby("fee_category")["fee_amount"]
            .sum()
            .reset_index()
            .sort_values("fee_amount")
        )
        by_cat["display_amount"] = by_cat["fee_amount"].abs()
        fig = px.bar(
            by_cat, x="display_amount", y="fee_category",
            orientation="h",
            labels={"display_amount": "Amount ($)", "fee_category": ""},
            color="fee_category",
            color_discrete_sequence=px.colors.qualitative.Set2,
        )
        fig.update_layout(showlegend=False, height=max(300, len(by_cat) * 30 + 100))
        st.plotly_chart(fig, use_container_width=True)

    with col_right:
        st.subheader("All Fee Types (Granular)")
        by_type = (
            filtered.groupby("fee_type")["fee_amount"]
            .sum()
            .reset_index()
            .sort_values("fee_amount")
        )
        by_type["display_amount"] = by_type["fee_amount"].abs()
        by_type = by_type.sort_values("display_amount")
        fig2 = px.bar(
            by_type, x="display_amount", y="fee_type",
            orientation="h",
            labels={"display_amount": "Amount ($)", "fee_type": ""},
            color="fee_type",
            color_discrete_sequence=px.colors.qualitative.Pastel,
        )
        fig2.update_layout(showlegend=False, height=max(300, len(by_type) * 30 + 100))
        st.plotly_chart(fig2, use_container_width=True)

    st.subheader("Fee Hierarchy (Treemap)")
    tree_data = (
        filtered[filtered["fee_type"] != ""]
        .groupby(["fee_category", "fee_type"])["fee_amount"]
        .sum()
        .reset_index()
    )
    tree_data["abs_amount"] = tree_data["fee_amount"].abs()
    tree_data = tree_data[tree_data["abs_amount"] > 0]

    if not tree_data.empty:
        fig3 = px.treemap(
            tree_data,
            path=["fee_category", "fee_type"],
            values="abs_amount",
            color="fee_category",
            color_discrete_sequence=px.colors.qualitative.Set2,
        )
        fig3.update_layout(height=600)
        fig3.update_traces(textinfo="label+value+percent parent")
        st.plotly_chart(fig3, use_container_width=True)

    with st.expander("Full Fee Summary Table"):
        summary = (
            filtered.groupby(["fee_category", "fee_type"])
            .agg(count=("fee_amount", "size"), total=("fee_amount", "sum"), avg=("fee_amount", "mean"))
            .sort_values("total")
            .reset_index()
        )
        summary["total"] = summary["total"].map("${:,.2f}".format)
        summary["avg"] = summary["avg"].map("${:,.2f}".format)
        st.dataframe(summary, use_container_width=True, hide_index=True)


# ═══════════════════════════════════════════════════════════════════════════════
# TAB 2: By SKU
# ═══════════════════════════════════════════════════════════════════════════════
with tab_by_sku:
    st.subheader("Fee Breakdown by SKU")

    sku_fees = filtered[filtered["seller_sku"] != ""].copy()

    if sku_fees.empty:
        st.info("No SKU-attributed fees found with current filters.")
    else:
        sku_total = (
            sku_fees.groupby("seller_sku")
            .agg(
                total_fees=("fee_amount", "sum"),
                fee_events=("fee_amount", "size"),
                categories=("fee_category", "nunique"),
            )
            .sort_values("total_fees")
            .reset_index()
        )
        sku_total["abs_total"] = sku_total["total_fees"].abs()

        sku_revenue = (
            filtered_charges[filtered_charges["seller_sku"] != ""]
            .groupby("seller_sku")["charge_amount"]
            .sum()
            .reset_index()
            .rename(columns={"charge_amount": "revenue"})
        )
        sku_total = sku_total.merge(sku_revenue, on="seller_sku", how="left")
        sku_total["revenue"] = sku_total["revenue"].fillna(0)
        sku_total["fee_pct"] = (
            (sku_total["total_fees"].abs() / sku_total["revenue"].abs() * 100)
            .replace([float("inf"), float("-inf")], 0)
            .fillna(0)
        )

        pivot = (
            sku_fees.groupby(["seller_sku", "fee_category"])["fee_amount"]
            .sum()
            .unstack(fill_value=0)
        )
        pivot["Total Fees"] = pivot.sum(axis=1)
        pivot = pivot.sort_values("Total Fees")

        st.dataframe(
            pivot.style.format("${:,.2f}"),
            use_container_width=True,
            height=min(600, len(pivot) * 35 + 50),
        )

        st.divider()
        st.subheader("All SKUs by Total Fees")
        all_skus_sorted = sku_total.sort_values("abs_total")
        fig4 = px.bar(
            all_skus_sorted, x="abs_total", y="seller_sku",
            orientation="h",
            labels={"abs_total": "Total Fees ($)", "seller_sku": "SKU"},
            color="abs_total",
            color_continuous_scale="Reds",
        )
        fig4.update_layout(height=max(400, len(all_skus_sorted) * 30 + 100), showlegend=False)
        st.plotly_chart(fig4, use_container_width=True)

        with st.expander("SKU Summary with Revenue"):
            display_df = sku_total.sort_values("total_fees")[
                ["seller_sku", "total_fees", "revenue", "fee_pct", "fee_events", "categories"]
            ].copy()
            display_df.columns = ["SKU", "Total Fees", "Revenue", "Fee %", "Events", "Categories"]
            st.dataframe(
                display_df.style.format({
                    "Total Fees": "${:,.2f}",
                    "Revenue": "${:,.2f}",
                    "Fee %": "{:.1f}%",
                }),
                use_container_width=True,
                hide_index=True,
            )


# ═══════════════════════════════════════════════════════════════════════════════
# TAB 3: SKU Drill-Down
# ═══════════════════════════════════════════════════════════════════════════════
with tab_drill:
    st.subheader("SKU Drill-Down")

    all_skus = sorted(filtered[filtered["seller_sku"] != ""]["seller_sku"].unique())

    if not all_skus:
        st.info("No SKUs found with current filters.")
    else:
        selected_sku = st.selectbox("Select SKU", options=all_skus)
        sku_data = filtered[filtered["seller_sku"] == selected_sku]
        sku_charges = filtered_charges[filtered_charges["seller_sku"] == selected_sku]

        sku_total_fee = sku_data["fee_amount"].sum()
        sku_total_rev = sku_charges["charge_amount"].sum()
        sku_orders = sku_data["order_id"].nunique()
        sku_avg = sku_total_fee / sku_orders if sku_orders > 0 else 0

        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Total Fees", f"${abs(sku_total_fee):,.2f}")
        c2.metric("Revenue", f"${sku_total_rev:,.2f}")
        c3.metric("Orders", f"{sku_orders:,}")
        c4.metric("Avg Fee/Order", f"${abs(sku_avg):,.2f}")

        col_pie, col_bar = st.columns(2)

        with col_pie:
            st.subheader("Fee Categories")
            cat_breakdown = (
                sku_data.groupby("fee_category")["fee_amount"]
                .sum()
                .reset_index()
            )
            cat_breakdown["abs_amount"] = cat_breakdown["fee_amount"].abs()
            cat_breakdown = cat_breakdown[cat_breakdown["abs_amount"] > 0]

            if not cat_breakdown.empty:
                fig5 = px.pie(
                    cat_breakdown, values="abs_amount", names="fee_category",
                    color_discrete_sequence=px.colors.qualitative.Set2,
                )
                fig5.update_traces(textposition="inside", textinfo="percent+label")
                fig5.update_layout(height=400)
                st.plotly_chart(fig5, use_container_width=True)

        with col_bar:
            st.subheader("Fee Types (Granular)")
            type_breakdown = (
                sku_data[sku_data["fee_type"] != ""]
                .groupby("fee_type")["fee_amount"]
                .sum()
                .reset_index()
                .sort_values("fee_amount")
            )
            type_breakdown["abs_amount"] = type_breakdown["fee_amount"].abs()

            if not type_breakdown.empty:
                fig6 = px.bar(
                    type_breakdown, x="abs_amount", y="fee_type",
                    orientation="h",
                    labels={"abs_amount": "Amount ($)", "fee_type": ""},
                    color="fee_type",
                    color_discrete_sequence=px.colors.qualitative.Pastel,
                )
                fig6.update_layout(showlegend=False, height=max(300, len(type_breakdown) * 30 + 100))
                st.plotly_chart(fig6, use_container_width=True)

        st.divider()
        st.subheader("All Fee Events")
        detail = sku_data[
            ["date", "event_type", "order_id", "fee_type", "fee_category", "fee_amount", "description"]
        ].sort_values("date", ascending=False).copy()
        detail["fee_amount"] = detail["fee_amount"].map("${:,.2f}".format)
        detail["date"] = detail["date"].dt.strftime("%Y-%m-%d %H:%M")
        st.dataframe(detail, use_container_width=True, hide_index=True, height=500)


# ═══════════════════════════════════════════════════════════════════════════════
# TAB 4: Trends
# ═══════════════════════════════════════════════════════════════════════════════
with tab_trends:
    st.subheader("Daily Fee Trends")

    if filtered.empty:
        st.info("No data with current filters.")
    else:
        daily = (
            filtered.groupby(filtered["date"].dt.date)["fee_amount"]
            .sum()
            .reset_index()
        )
        daily.columns = ["date", "total_fees"]
        daily["abs_fees"] = daily["total_fees"].abs()
        daily["cumulative"] = daily["abs_fees"].cumsum()

        fig7 = px.bar(
            daily, x="date", y="abs_fees",
            labels={"date": "Date", "abs_fees": "Fees ($)"},
            title="Daily Total Fees",
        )
        fig7.update_layout(height=400)
        st.plotly_chart(fig7, use_container_width=True)

        st.divider()
        st.subheader("Daily Fees by Category")
        daily_cat = (
            filtered.groupby([filtered["date"].dt.date, "fee_category"])["fee_amount"]
            .sum()
            .reset_index()
        )
        daily_cat.columns = ["date", "fee_category", "fee_amount"]
        daily_cat["abs_amount"] = daily_cat["fee_amount"].abs()

        fig8 = px.area(
            daily_cat, x="date", y="abs_amount", color="fee_category",
            labels={"date": "Date", "abs_amount": "Fees ($)", "fee_category": "Category"},
            title="Daily Fees by Category (Stacked)",
            color_discrete_sequence=px.colors.qualitative.Set2,
        )
        fig8.update_layout(height=500)
        st.plotly_chart(fig8, use_container_width=True)

        st.divider()
        st.subheader("Cumulative Fees Over Time")
        fig9 = px.line(
            daily, x="date", y="cumulative",
            labels={"date": "Date", "cumulative": "Cumulative Fees ($)"},
            title="Cumulative Fees",
        )
        fig9.update_layout(height=400)
        fig9.update_traces(fill="tozeroy", fillcolor="rgba(255, 0, 0, 0.1)")
        st.plotly_chart(fig9, use_container_width=True)

        with st.expander("Daily Breakdown Table"):
            daily_display = daily.copy()
            daily_display["total_fees"] = daily_display["total_fees"].map("${:,.2f}".format)
            daily_display["abs_fees"] = daily_display["abs_fees"].map("${:,.2f}".format)
            daily_display["cumulative"] = daily_display["cumulative"].map("${:,.2f}".format)
            st.dataframe(daily_display, use_container_width=True, hide_index=True)
