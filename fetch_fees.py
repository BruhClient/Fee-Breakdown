"""Fetch all Amazon seller fees via SP-API Finances API.

Pulls every financial event from a date range, parses each event type
into a flat per-fee row, classifies fees, and saves to CSV.

Usage: python fetch_fees.py
"""
import json
import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd
import requests
from dotenv import load_dotenv

# ── Config ───────────────────────────────────────────────────────────────────
load_dotenv()

CLIENT_ID     = os.getenv("CLIENT_ID")
CLIENT_SECRET = os.getenv("CLIENT_SECRET")
REFRESH_TOKEN = os.getenv("REFRESH_TOKEN")

BASE_URL       = "https://sellingpartnerapi-na.amazon.com"
MARKETPLACE_ID = "ATVPDKIKX0DER"

POSTED_AFTER  = "2026-01-01T00:00:00Z"
POSTED_BEFORE = (datetime.utcnow() - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")

DATA_DIR = Path(__file__).parent / "data"
RAW_DIR  = DATA_DIR / "raw_events"
CSV_PATH = DATA_DIR / f"fees_{POSTED_AFTER[:10]}_to_{POSTED_BEFORE[:10]}.csv"

THROTTLE_SECONDS = 0.6


# ── Auth ─────────────────────────────────────────────────────────────────────
def get_access_token():
    resp = requests.post(
        "https://api.amazon.com/auth/o2/token",
        data={
            "grant_type":    "refresh_token",
            "refresh_token": REFRESH_TOKEN,
            "client_id":     CLIENT_ID,
            "client_secret": CLIENT_SECRET,
        },
    )
    resp.raise_for_status()
    return resp.json()["access_token"]


# ── Rate-limited API caller ─────────────────────────────────────────────────
def call_api(url, params, access_token):
    attempt = 0
    while True:
        resp = requests.get(
            url,
            headers={"x-amz-access-token": access_token},
            params=params,
        )
        if resp.status_code in (429, 503):
            wait = min(10 * (attempt + 1), 30)
            print(f"  [RATE LIMIT] waiting {wait}s (attempt {attempt + 1})")
            time.sleep(wait)
            attempt += 1
            continue
        if resp.status_code == 401:
            return None  # signal to re-auth
        if resp.status_code >= 400:
            print(f"  [API ERROR] {resp.status_code}: {resp.text[:300]}")
            resp.raise_for_status()
        return resp.json()


# ── Monthly date chunks ──────────────────────────────────────────────────────
def generate_monthly_chunks(start_str, end_str):
    start = datetime.fromisoformat(start_str.replace("Z", "+00:00"))
    end = datetime.fromisoformat(end_str.replace("Z", "+00:00"))
    chunks = []
    cursor = start
    while cursor < end:
        if cursor.month == 12:
            next_month = cursor.replace(year=cursor.year + 1, month=1)
        else:
            next_month = cursor.replace(month=cursor.month + 1)
        chunk_end = min(next_month, end)
        chunks.append((cursor.strftime("%Y-%m-%dT%H:%M:%SZ"), chunk_end.strftime("%Y-%m-%dT%H:%M:%SZ")))
        cursor = chunk_end
    return chunks


# ── Paginated fetcher ────────────────────────────────────────────────────────
def fetch_all_financial_events(access_token):
    RAW_DIR.mkdir(parents=True, exist_ok=True)

    chunks = generate_monthly_chunks(POSTED_AFTER, POSTED_BEFORE)
    all_events = []
    global_page = 0

    for chunk_idx, (chunk_start, chunk_end) in enumerate(chunks):
        print(f"\n  Chunk {chunk_idx + 1}/{len(chunks)}: {chunk_start[:10]} to {chunk_end[:10]}")
        next_token = None

        while True:
            global_page += 1
            cache_path = RAW_DIR / f"page_{global_page:04d}.json"

            if cache_path.exists():
                print(f"    Page {global_page}: cached")
                data = json.loads(cache_path.read_text(encoding="utf-8"))
            else:
                if next_token:
                    params = {"NextToken": next_token, "MaxResultsPerPage": 100}
                else:
                    params = {
                        "PostedAfter": chunk_start,
                        "PostedBefore": chunk_end,
                        "MaxResultsPerPage": 100,
                    }

                data = call_api(f"{BASE_URL}/finances/v0/financialEvents", params, access_token)

                if data is None:
                    print("    Token expired, re-authenticating...")
                    access_token = get_access_token()
                    data = call_api(f"{BASE_URL}/finances/v0/financialEvents", params, access_token)
                    if data is None:
                        print("    [ERROR] Auth failed after retry, stopping chunk.")
                        break

                cache_path.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")
                time.sleep(THROTTLE_SECONDS)

            payload = data.get("payload", data)
            events = payload.get("FinancialEvents", {})
            all_events.append(events)

            event_counts = {k: len(v) for k, v in events.items() if isinstance(v, list) and v}
            if event_counts:
                print(f"    Page {global_page}: {event_counts}")
            else:
                print(f"    Page {global_page}: (empty)")

            next_token = payload.get("NextToken")
            if not next_token:
                break

    print(f"\nFetched {global_page} pages total across {len(chunks)} monthly chunks.")
    return all_events, access_token


# ── Amount helper ────────────────────────────────────────────────────────────
def get_amount(obj):
    if not obj or not isinstance(obj, dict):
        return 0.0, ""
    return float(obj.get("CurrencyAmount", 0) or 0), obj.get("CurrencyCode", "USD")


# ── Event Parsers ────────────────────────────────────────────────────────────
def parse_shipment_or_refund(event, event_type):
    rows = []
    order_id = event.get("AmazonOrderId", "")
    date = event.get("PostedDate", "")

    for item in event.get("ShipmentItemList", []):
        sku = item.get("SellerSKU", "")
        qty = item.get("QuantityShipped", 0)

        for fee in item.get("ItemFeeList", []):
            amount, currency = get_amount(fee.get("FeeAmount"))
            rows.append({
                "date": date, "event_type": event_type, "order_id": order_id,
                "seller_sku": sku, "quantity": qty,
                "fee_type": fee.get("FeeType", ""),
                "fee_amount": amount, "currency": currency,
                "charge_type": "", "charge_amount": 0.0, "description": "",
            })

        for fee in item.get("ItemFeeAdjustmentList", []):
            amount, currency = get_amount(fee.get("FeeAmount"))
            rows.append({
                "date": date, "event_type": event_type, "order_id": order_id,
                "seller_sku": sku, "quantity": qty,
                "fee_type": fee.get("FeeType", "") + " (Adjustment)",
                "fee_amount": amount, "currency": currency,
                "charge_type": "", "charge_amount": 0.0, "description": "",
            })

        for charge in item.get("ItemChargeList", []):
            amount, currency = get_amount(charge.get("ChargeAmount"))
            rows.append({
                "date": date, "event_type": event_type, "order_id": order_id,
                "seller_sku": sku, "quantity": qty,
                "fee_type": "", "fee_amount": 0.0,
                "charge_type": charge.get("ChargeType", ""),
                "charge_amount": amount, "currency": currency, "description": "",
            })

        for charge in item.get("ItemChargeAdjustmentList", []):
            amount, currency = get_amount(charge.get("ChargeAmount"))
            rows.append({
                "date": date, "event_type": event_type, "order_id": order_id,
                "seller_sku": sku, "quantity": qty,
                "fee_type": "", "fee_amount": 0.0,
                "charge_type": charge.get("ChargeType", "") + " (Adjustment)",
                "charge_amount": amount, "currency": currency, "description": "",
            })

        for promo in item.get("PromotionList", []):
            amount, currency = get_amount(promo.get("PromotionAmount"))
            rows.append({
                "date": date, "event_type": event_type, "order_id": order_id,
                "seller_sku": sku, "quantity": qty,
                "fee_type": "Promotion",
                "fee_amount": amount, "currency": currency,
                "charge_type": "", "charge_amount": 0.0,
                "description": promo.get("PromotionType", ""),
            })

    return rows


def parse_service_fee_event(event):
    rows = []
    order_id = event.get("AmazonOrderId", "")
    sku = event.get("SellerSKU", "")
    reason = event.get("FeeReason", "")
    asin = event.get("ASIN", "")
    desc = f"{reason} (ASIN: {asin})" if asin else reason

    for fee in event.get("FeeList", []):
        amount, currency = get_amount(fee.get("FeeAmount"))
        rows.append({
            "date": "", "event_type": "ServiceFee", "order_id": order_id,
            "seller_sku": sku, "quantity": 0,
            "fee_type": fee.get("FeeType", ""),
            "fee_amount": amount, "currency": currency,
            "charge_type": "", "charge_amount": 0.0, "description": desc,
        })
    return rows


def parse_adjustment_event(event):
    rows = []
    adj_type = event.get("AdjustmentType", "")
    date = event.get("PostedDate", "")

    for item in event.get("AdjustmentItemList", []):
        sku = item.get("SellerSKU", "")
        qty = item.get("Quantity", 0)

        total_amt, currency = get_amount(item.get("TotalAmount"))
        per_unit, _ = get_amount(item.get("PerUnitAmount"))

        rows.append({
            "date": date, "event_type": "Adjustment", "order_id": "",
            "seller_sku": sku, "quantity": qty,
            "fee_type": adj_type,
            "fee_amount": total_amt, "currency": currency,
            "charge_type": "", "charge_amount": 0.0,
            "description": f"Per unit: {per_unit:.2f}" if per_unit else "",
        })

    if not event.get("AdjustmentItemList"):
        amount, currency = get_amount(event.get("AdjustmentAmount"))
        rows.append({
            "date": date, "event_type": "Adjustment", "order_id": "",
            "seller_sku": "", "quantity": 0,
            "fee_type": adj_type,
            "fee_amount": amount, "currency": currency,
            "charge_type": "", "charge_amount": 0.0, "description": "",
        })

    return rows


def parse_removal_shipment_event(event):
    rows = []
    order_id = event.get("OrderId", "")
    txn_type = event.get("TransactionType", "Removal")
    date = event.get("PostedDate", "")

    for item in event.get("RemovalShipmentItemList", []):
        sku = item.get("FulfillmentNetworkSKU", "") or item.get("SellerSKU", "")
        fee_amt, currency = get_amount(item.get("FeeAmount"))
        qty = item.get("Quantity", 0)

        rows.append({
            "date": date, "event_type": "Removal", "order_id": order_id,
            "seller_sku": sku, "quantity": qty,
            "fee_type": txn_type,
            "fee_amount": fee_amt, "currency": currency,
            "charge_type": "", "charge_amount": 0.0, "description": "",
        })

        revenue, _ = get_amount(item.get("Revenue"))
        rows.append({
            "date": date, "event_type": "Removal", "order_id": order_id,
            "seller_sku": sku, "quantity": qty,
            "fee_type": "", "fee_amount": 0.0,
            "charge_type": f"{txn_type}Revenue",
            "charge_amount": revenue, "currency": currency, "description": "",
        })

    return rows


def parse_coupon_payment_event(event):
    rows = []
    date = event.get("PostedDate", "")
    coupon_id = event.get("CouponId", "")
    seller_sku = event.get("SellerSKU", "")
    desc = event.get("SellerCouponDescription", coupon_id)

    fee_comp = event.get("FeeComponent", {})
    if fee_comp:
        amount, currency = get_amount(fee_comp.get("FeeAmount"))
        rows.append({
            "date": date, "event_type": "CouponPayment", "order_id": "",
            "seller_sku": seller_sku, "quantity": 0,
            "fee_type": fee_comp.get("FeeType", "CouponFee"),
            "fee_amount": amount, "currency": currency,
            "charge_type": "", "charge_amount": 0.0, "description": desc,
        })

    charge_comp = event.get("ChargeComponent", {})
    if charge_comp:
        amount, currency = get_amount(charge_comp.get("ChargeAmount"))
        rows.append({
            "date": date, "event_type": "CouponPayment", "order_id": "",
            "seller_sku": seller_sku, "quantity": 0,
            "fee_type": "", "fee_amount": 0.0,
            "charge_type": charge_comp.get("ChargeType", "CouponCharge"),
            "charge_amount": amount, "currency": currency, "description": desc,
        })

    total = event.get("TotalAmount", {})
    if total and not fee_comp and not charge_comp:
        amount, currency = get_amount(total)
        rows.append({
            "date": date, "event_type": "CouponPayment", "order_id": "",
            "seller_sku": seller_sku, "quantity": 0,
            "fee_type": "CouponTotal",
            "fee_amount": amount, "currency": currency,
            "charge_type": "", "charge_amount": 0.0, "description": desc,
        })

    return rows


def parse_retrocharge_event(event):
    rows = []
    date = event.get("PostedDate", "")
    order_id = event.get("AmazonOrderId", "")

    base_tax, currency = get_amount(event.get("BaseTax"))
    rows.append({
        "date": date, "event_type": "Retrocharge", "order_id": order_id,
        "seller_sku": "", "quantity": 0,
        "fee_type": "RetrochargeBaseTax",
        "fee_amount": base_tax, "currency": currency,
        "charge_type": "", "charge_amount": 0.0,
        "description": event.get("MarketplaceName", ""),
    })

    shipping_tax, _ = get_amount(event.get("ShippingTax"))
    rows.append({
        "date": date, "event_type": "Retrocharge", "order_id": order_id,
        "seller_sku": "", "quantity": 0,
        "fee_type": "RetrochargeShippingTax",
        "fee_amount": shipping_tax, "currency": currency,
        "charge_type": "", "charge_amount": 0.0,
        "description": event.get("MarketplaceName", ""),
    })

    for withheld in event.get("RetrochargeTaxWithheldList", []):
        model = withheld.get("TaxCollectionModel", "")
        for tax in withheld.get("TaxesWithheld", []):
            amount, cur = get_amount(tax.get("ChargeAmount"))
            rows.append({
                "date": date, "event_type": "Retrocharge", "order_id": order_id,
                "seller_sku": "", "quantity": 0,
                "fee_type": tax.get("ChargeType", ""),
                "fee_amount": amount, "currency": cur,
                "charge_type": "", "charge_amount": 0.0,
                "description": model,
            })

    return rows


def parse_safet_reimbursement_event(event):
    rows = []
    date = event.get("PostedDate", "")
    reason = event.get("ReasonCode", "")

    for item in event.get("SAFETReimbursementItemList", []):
        for charge in item.get("ItemChargeList", []):
            amount, currency = get_amount(charge.get("ChargeAmount"))
            rows.append({
                "date": date, "event_type": "SAFETReimbursement", "order_id": "",
                "seller_sku": "", "quantity": 0,
                "fee_type": f"SAFET_{reason}",
                "fee_amount": amount, "currency": currency,
                "charge_type": "", "charge_amount": 0.0,
                "description": charge.get("ChargeType", ""),
            })

    return rows


def parse_fba_liquidation_event(event):
    rows = []
    date = event.get("PostedDate", "")
    order_id = event.get("OriginalRemovalOrderId", "")
    sku = event.get("SellerSKU", "")

    liq_fee, currency = get_amount(event.get("LiquidationFeeAmount"))
    rows.append({
        "date": date, "event_type": "FBALiquidation", "order_id": order_id,
        "seller_sku": sku, "quantity": 0,
        "fee_type": "LiquidationFee",
        "fee_amount": liq_fee, "currency": currency,
        "charge_type": "", "charge_amount": 0.0, "description": "",
    })

    proceeds, _ = get_amount(event.get("LiquidationProceedsAmount"))
    rows.append({
        "date": date, "event_type": "FBALiquidation", "order_id": order_id,
        "seller_sku": sku, "quantity": 0,
        "fee_type": "", "fee_amount": 0.0,
        "charge_type": "LiquidationProceeds",
        "charge_amount": proceeds, "currency": currency, "description": "",
    })

    return rows


def parse_debt_recovery_event(event):
    rows = []
    date = event.get("PostedDate", "")
    dtype = event.get("DebtRecoveryType", "")

    recovery, currency = get_amount(event.get("RecoveryAmount"))
    rows.append({
        "date": date, "event_type": "DebtRecovery", "order_id": "",
        "seller_sku": "", "quantity": 0,
        "fee_type": dtype,
        "fee_amount": recovery, "currency": currency,
        "charge_type": "", "charge_amount": 0.0, "description": "",
    })

    over_payment, _ = get_amount(event.get("OverPaymentCredit"))
    rows.append({
        "date": date, "event_type": "DebtRecovery", "order_id": "",
        "seller_sku": "", "quantity": 0,
        "fee_type": "", "fee_amount": 0.0,
        "charge_type": "OverPaymentCredit",
        "charge_amount": over_payment, "currency": currency, "description": "",
    })

    for item in event.get("DebtRecoveryItemList", []):
        amt, cur = get_amount(item.get("RecoveryAmount"))
        if amt != 0:
            rows.append({
                "date": date, "event_type": "DebtRecovery",
                "order_id": item.get("GroupBeginDate", ""),
                "seller_sku": "", "quantity": 0,
                "fee_type": f"DebtRecoveryItem_{dtype}",
                "fee_amount": amt, "currency": cur,
                "charge_type": "", "charge_amount": 0.0, "description": "",
            })

    return rows


def parse_generic_event(event, event_type):
    """Walk an event dict looking for nested Amount/FeeAmount fields."""
    rows = []
    date = event.get("PostedDate", "")
    order_id = event.get("AmazonOrderId", "") or event.get("OrderId", "")
    sku = event.get("SellerSKU", "") or event.get("FnSKU", "")

    def walk(obj, prefix=""):
        if isinstance(obj, dict):
            if "CurrencyAmount" in obj and "CurrencyCode" in obj:
                amount, currency = get_amount(obj)
                if amount != 0:
                    rows.append({
                        "date": date, "event_type": event_type, "order_id": order_id,
                        "seller_sku": sku, "quantity": 0,
                        "fee_type": prefix.rstrip("."),
                        "fee_amount": amount, "currency": currency,
                        "charge_type": "", "charge_amount": 0.0, "description": "",
                    })
            else:
                for k, v in obj.items():
                    if k in ("PostedDate", "AmazonOrderId", "OrderId", "SellerSKU", "FnSKU"):
                        continue
                    walk(v, f"{prefix}{k}.")
        elif isinstance(obj, list):
            for item in obj:
                walk(item, prefix)

    walk(event)
    return rows


# ── Fee Category Classification ──────────────────────────────────────────────
FEE_CATEGORY_MAP = {
    # ── FBA Fulfillment ──
    "FBAPerUnitFulfillmentFee": "FBA Fulfillment",
    "FBAPerOrderFulfillmentFee": "FBA Fulfillment",
    "FBAPickAndPack": "FBA Fulfillment",
    "FBAWeightHandling": "FBA Fulfillment",
    "FBAWeightBasedFee": "FBA Fulfillment",
    "FBADeliveryServicesFee": "FBA Fulfillment",
    "FulfillmentFee": "FBA Fulfillment",
    "FBAFees": "FBA Fulfillment",
    # ── Referral / Commission ──
    "Commission": "Referral Fee",
    "RefundCommission": "Referral Fee",
    # ── Closing Fee ──
    "FixedClosingFee": "Closing Fee",
    "VariableClosingFee": "Closing Fee",
    # ── Shipping / Gift Wrap ──
    "GiftwrapChargeback": "Gift Wrap",
    "ShippingChargeback": "Shipping",
    "ShippingHB": "Shipping",
    "PanAmericasChargebackFee": "PanAmericas",
    # ── Digital Services / Tax ──
    "DigitalServicesFee": "Digital Services",
    "SalesTaxCollectionFee": "Tax Collection",
    # ── FBA Storage ──
    "FBAStorageFee": "FBA Storage",
    "STARStorageFee": "FBA Storage",
    # ── FBA Inbound Placement ──
    "FBAInboundConvenienceFee": "FBA Inbound Placement",
    # ── AWD (Amazon Warehousing & Distribution) ──
    "AmazonUpstreamProcessingFee": "AWD",
    "AmazonUpstreamStorageTransportationFee": "AWD",
    # ── Removal / Disposal ──
    "FBADisposalFee": "Removal/Disposal",
    "Removal": "Removal/Disposal",
    "Disposal": "Removal/Disposal",
    # ── Liquidation ──
    "LiquidationFee": "Liquidation",
    "CUSTOMER_RETURN_BASED_WHOLESALE_LIQUIDATION": "Liquidation",
    "WHOLESALE_LIQUIDATION": "Liquidation",
    # ── Grade & Resell ──
    "ReCommerceGradingAndListingCharge": "Grade & Resell",
    # ── Customer Returns ──
    "CustomerReturnHRRUnitFee": "Customer Returns",
    # ── Vine ──
    "VineFee": "Vine",
    # ── Coupon ──
    "CouponFee": "Coupon",
    "CouponRedemptionFee": "Coupon",
    "CouponParticipationFee": "Coupon",
    "CouponPerformanceFee": "Coupon",
    # ── Deals ──
    "DealParticipationFee": "Deals",
    "DealPerformanceFee": "Deals",
    # ── Premium Services ──
    "PaidServicesFee": "Premium Services",
    # ── Subscription ──
    "Subscription": "Subscription",
    # ── Advertising ──
    "CostOfAdvertising": "Advertising",
    # ── Promotion ──
    "Promotion": "Promotion",
    # ── Retrocharge ──
    "RetrochargeBaseTax": "Retrocharge",
    "RetrochargeShippingTax": "Retrocharge",
    "MarketplaceFacilitatorTax-Principal": "Retrocharge",
    "MarketplaceFacilitatorTax-Shipping": "Retrocharge",
    "MarketplaceFacilitatorTax-GiftWrap": "Retrocharge",
    "MarketplaceFacilitatorTax-Other": "Retrocharge",
    # ── Reimbursement ──
    "REVERSAL_REIMBURSEMENT": "Reimbursement",
    "WAREHOUSE_DAMAGE": "Reimbursement",
    "WAREHOUSE_LOST": "Reimbursement",
    "MISSING_FROM_INBOUND": "Reimbursement",
    "FREE_REPLACEMENT_REFUND_ITEMS": "Reimbursement",
    "CS_ERROR_ITEMS": "Reimbursement",
    "MiscAdjustment": "Misc Adjustment",
    # ── Clawback ──
    "COMPENSATED_CLAWBACK": "Clawback",
    "MISSING_FROM_INBOUND_CLAWBACK": "Clawback",
}


def classify_fee(row):
    fee_type = row.get("fee_type", "")
    event_type = row.get("event_type", "")

    if fee_type in FEE_CATEGORY_MAP:
        return FEE_CATEGORY_MAP[fee_type]

    if fee_type.endswith("(Adjustment)"):
        base = fee_type.replace(" (Adjustment)", "")
        if base in FEE_CATEGORY_MAP:
            return FEE_CATEGORY_MAP[base] + " (Adj)"
        return "Fee Adjustment"

    if event_type == "ServiceFee":
        return "Service Fee"
    if event_type == "Adjustment":
        return "Adjustment"
    if event_type == "Removal":
        return "Removal/Disposal"
    if event_type == "SAFETReimbursement":
        return "SAFET Reimbursement"
    if event_type == "DebtRecovery":
        return "Debt Recovery"
    if event_type == "FBALiquidation":
        return "Liquidation"
    if event_type == "CouponPayment":
        return "Coupon"
    if event_type == "Retrocharge":
        return "Retrocharge"

    if fee_type:
        return "Other"

    return ""


# ── Main processing ──────────────────────────────────────────────────────────
EVENT_PARSERS = {
    "ShipmentEventList":                    lambda e: parse_shipment_or_refund(e, "Shipment"),
    "ShipmentSettleEventList":              lambda e: parse_shipment_or_refund(e, "ShipmentSettle"),
    "RefundEventList":                      lambda e: parse_shipment_or_refund(e, "Refund"),
    "GuaranteeClaimEventList":              lambda e: parse_shipment_or_refund(e, "GuaranteeClaim"),
    "ChargebackEventList":                  lambda e: parse_shipment_or_refund(e, "Chargeback"),
    "ChargeRefundEventList":                lambda e: parse_shipment_or_refund(e, "ChargeRefund"),
    "ServiceFeeEventList":                  parse_service_fee_event,
    "AdjustmentEventList":                  parse_adjustment_event,
    "RemovalShipmentEventList":             parse_removal_shipment_event,
    "RemovalShipmentAdjustmentEventList":   parse_removal_shipment_event,
    "CouponPaymentEventList":              parse_coupon_payment_event,
    "RetrochargeEventList":                 parse_retrocharge_event,
    "SAFETReimbursementEventList":          parse_safet_reimbursement_event,
    "FBALiquidationEventList":              parse_fba_liquidation_event,
    "DebtRecoveryEventList":                parse_debt_recovery_event,
}


def parse_all_events(all_pages):
    rows = []
    event_counts = {}

    for page_events in all_pages:
        for key, events in page_events.items():
            if not isinstance(events, list) or not events:
                continue

            parser = EVENT_PARSERS.get(key)
            for event in events:
                if parser:
                    parsed = parser(event)
                else:
                    cleaned_key = key.replace("EventList", "").replace("List", "")
                    parsed = parse_generic_event(event, cleaned_key)

                rows.extend(parsed)
                event_counts[key] = event_counts.get(key, 0) + 1

    return rows, event_counts


def main():
    if not all([CLIENT_ID, CLIENT_SECRET, REFRESH_TOKEN]):
        print("ERROR: Missing SP-API credentials in .env")
        sys.exit(1)

    DATA_DIR.mkdir(parents=True, exist_ok=True)

    if CSV_PATH.exists():
        print(f"CSV already exists: {CSV_PATH}")
        resp = input("Re-fetch from API? (y/N): ").strip().lower()
        if resp != "y":
            df = pd.read_csv(CSV_PATH)
            print(f"Loaded {len(df):,} rows from cache.")
            return

    print(f"Fetching financial events: {POSTED_AFTER[:10]} to {POSTED_BEFORE[:10]}")
    print("Authenticating...")
    access_token = get_access_token()
    print("Token acquired.\n")

    print("Fetching events (paginated)...")
    all_pages, access_token = fetch_all_financial_events(access_token)

    print("\nParsing events...")
    rows, event_counts = parse_all_events(all_pages)

    print("\nEvent counts by type:")
    for key, count in sorted(event_counts.items(), key=lambda x: -x[1]):
        print(f"  {key}: {count:,}")

    if not rows:
        print("\nNo fee/charge rows found.")
        return

    df = pd.DataFrame(rows)
    df["date"] = pd.to_datetime(df["date"], errors="coerce", utc=True)
    df["fee_category"] = df.apply(classify_fee, axis=1)

    fee_rows = df[df["fee_amount"] != 0]
    charge_rows = df[df["charge_amount"] != 0]

    print(f"\nTotal rows: {len(df):,}")
    print(f"  Fee rows: {len(fee_rows):,}")
    print(f"  Charge/revenue rows: {len(charge_rows):,}")
    print(f"  Total fees: ${fee_rows['fee_amount'].sum():,.2f}")
    print(f"  Total charges: ${charge_rows['charge_amount'].sum():,.2f}")

    print(f"\nFee breakdown by category:")
    if not fee_rows.empty:
        by_cat = fee_rows.groupby("fee_category")["fee_amount"].sum().sort_values()
        for cat, amount in by_cat.items():
            print(f"  {cat:<30s} ${amount:>12,.2f}")

    print(f"\nUnique SKUs with fees: {fee_rows[fee_rows['seller_sku'] != '']['seller_sku'].nunique()}")

    df.to_csv(CSV_PATH, index=False)
    parquet_path = CSV_PATH.with_suffix(".parquet")
    df.to_parquet(parquet_path, compression="zstd", index=False)
    print(f"\nSaved to: {CSV_PATH}")
    print(f"Saved to: {parquet_path}")


if __name__ == "__main__":
    main()
