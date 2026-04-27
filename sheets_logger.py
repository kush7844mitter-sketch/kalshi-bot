import gspread
import os
from datetime import datetime, timezone
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

SHEET_ID = "1vRtAikbVlR19Ce8N1-xDIvRfbqLxZoqPyxMktEvC6OQ"
CREDS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "google_credentials.json")

TRADE_HEADERS = [
    "Date", "Time", "Ticker", "Market Title", "Side", "Contracts",
    "Entry Price", "Total Cost", "Order Status", "Exit Price", "P&L", "Exit Reason"
]

DAILY_HEADERS = [
    "Date", "Total Bets", "Total Spent", "Total Recovered",
    "Realized P&L", "Take Profits", "Stop Losses", "Expired"
]

def _client():
    gc = gspread.service_account(filename=CREDS_FILE)
    return gc.open_by_key(SHEET_ID)

def _ensure_sheet(workbook, name, headers):
    try:
        ws = workbook.worksheet(name)
    except gspread.WorksheetNotFound:
        ws = workbook.add_worksheet(title=name, rows=1000, cols=len(headers))
        ws.append_row(headers, value_input_option="USER_ENTERED")
    # Add headers if sheet is empty
    if ws.row_count == 0 or ws.cell(1, 1).value != headers[0]:
        ws.insert_row(headers, 1)
    return ws

def log_trade(ticker, title, side, contracts, entry_price, order_status, order_id=""):
    try:
        wb = _client()
        ws = _ensure_sheet(wb, "Trades", TRADE_HEADERS)
        now = datetime.now(timezone.utc)
        ws.append_row([
            now.strftime("%Y-%m-%d"),
            now.strftime("%H:%M:%S UTC"),
            ticker,
            title[:80],
            side.upper(),
            contracts,
            round(entry_price, 4),
            round(contracts * entry_price, 2),
            order_status,
            "",   # Exit Price (filled later)
            "",   # P&L (filled later)
            "",   # Exit Reason (filled later)
        ], value_input_option="USER_ENTERED")
    except Exception as e:
        print(f"  [sheets] log_trade failed: {e}")

def log_exit(ticker, exit_price, pnl, reason):
    try:
        wb = _client()
        ws = _ensure_sheet(wb, "Trades", TRADE_HEADERS)
        # Find the most recent row for this ticker with no exit price
        records = ws.get_all_values()
        for i in range(len(records) - 1, 0, -1):
            row = records[i]
            if row[2] == ticker and row[9] == "":
                row_num = i + 1
                ws.update_cell(row_num, 10, round(exit_price, 4))
                ws.update_cell(row_num, 11, round(pnl, 2))
                ws.update_cell(row_num, 12, reason)
                break
    except Exception as e:
        print(f"  [sheets] log_exit failed: {e}")

def update_pnl_chart(wb):
    """Rebuild P&L History sheet from all trades and ensure a cumulative line chart exists."""
    try:
        trades_ws = wb.worksheet("Trades")
        records = trades_ws.get_all_values()
    except Exception as e:
        print(f"  [sheets] update_pnl_chart: couldn't read trades: {e}")
        return

    if not records or len(records) < 2:
        return

    headers = records[0]
    try:
        date_col = headers.index("Date")
        pnl_col = headers.index("P&L")
    except ValueError:
        return

    # Aggregate daily P&L
    daily_pnl = {}
    for row in records[1:]:
        if not row or not row[date_col] or not row[pnl_col]:
            continue
        try:
            pnl = float(row[pnl_col])
            daily_pnl[row[date_col]] = daily_pnl.get(row[date_col], 0) + pnl
        except ValueError:
            continue

    if not daily_pnl:
        return

    # Build cumulative rows
    rows = [["Date", "Daily P&L", "Cumulative P&L"]]
    cumulative = 0.0
    for date in sorted(daily_pnl):
        cumulative += daily_pnl[date]
        rows.append([date, round(daily_pnl[date], 2), round(cumulative, 2)])

    # Write to P&L History sheet
    try:
        ws = wb.worksheet("P&L History")
    except gspread.WorksheetNotFound:
        ws = wb.add_worksheet(title="P&L History", rows=500, cols=10)

    ws.clear()
    ws.update(values=rows, range_name="A1")
    sheet_id = ws.id

    # Check if chart already exists on this sheet
    try:
        meta = wb.client.request(
            "get",
            f"https://sheets.googleapis.com/v4/spreadsheets/{wb.id}",
            params={"fields": "sheets(properties(sheetId),charts)"},
        ).json()
        sheet_meta = next(
            (s for s in meta.get("sheets", []) if s["properties"]["sheetId"] == sheet_id), {}
        )
        if sheet_meta.get("charts"):
            return  # chart already exists, data was updated above
    except Exception:
        pass  # if check fails, try to add chart anyway

    # Create line chart
    num_rows = len(rows)
    try:
        wb.batch_update({"requests": [{
            "addChart": {
                "chart": {
                    "spec": {
                        "title": "Cumulative P&L Over Time",
                        "basicChart": {
                            "chartType": "LINE",
                            "legendPosition": "BOTTOM_LEGEND",
                            "axis": [
                                {"position": "BOTTOM_AXIS", "title": "Date"},
                                {"position": "LEFT_AXIS", "title": "Profit / Loss ($)"},
                            ],
                            "domains": [{
                                "domain": {"sourceRange": {"sources": [{
                                    "sheetId": sheet_id,
                                    "startRowIndex": 0, "endRowIndex": num_rows,
                                    "startColumnIndex": 0, "endColumnIndex": 1,
                                }]}}
                            }],
                            "series": [{
                                "series": {"sourceRange": {"sources": [{
                                    "sheetId": sheet_id,
                                    "startRowIndex": 0, "endRowIndex": num_rows,
                                    "startColumnIndex": 2, "endColumnIndex": 3,
                                }]}},
                                "targetAxis": "LEFT_AXIS",
                            }],
                            "headerCount": 1,
                        },
                    },
                    "position": {
                        "overlayPosition": {
                            "anchorCell": {"sheetId": sheet_id, "rowIndex": 1, "columnIndex": 4},
                            "widthPixels": 640,
                            "heightPixels": 400,
                        }
                    },
                }
            }
        }]})
        print("  [sheets] P&L chart created.")
    except Exception as e:
        print(f"  [sheets] Chart creation failed (data still updated): {e}")

def log_daily_summary(total_bets, total_spent, total_recovered, realized_pnl,
                      take_profits, stop_losses, expired):
    try:
        wb = _client()
        ws = _ensure_sheet(wb, "Daily Summary", DAILY_HEADERS)
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        # Update today's row if it exists, else append
        records = ws.get_all_values()
        for i in range(1, len(records)):
            if records[i][0] == today:
                ws.update(f"A{i+1}:H{i+1}", [[
                    today, total_bets, round(total_spent, 2), round(total_recovered, 2),
                    round(realized_pnl, 2), take_profits, stop_losses, expired
                ]])
                return
        ws.append_row([
            today, total_bets, round(total_spent, 2), round(total_recovered, 2),
            round(realized_pnl, 2), take_profits, stop_losses, expired
        ], value_input_option="USER_ENTERED")
    except Exception as e:
        print(f"  [sheets] log_daily_summary failed: {e}")
