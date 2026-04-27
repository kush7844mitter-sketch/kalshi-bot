"""
Kalshi bot dashboard. Run with: python3 dashboard.py
Access at http://<server-ip>:8888
"""
import json
import os
import sys
import base64
import subprocess
from http.server import HTTPServer, BaseHTTPRequestHandler
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo

EASTERN = ZoneInfo("America/New_York")
from dotenv import load_dotenv

EC2_HOST = "ubuntu@3.144.163.89"
SSH_KEY = os.path.expanduser("~/Downloads/kalshi-bot-key.pem")

DASHBOARD_PASSWORD = os.getenv("DASHBOARD_PASSWORD", "kalshi2026")

def get_bot_status():
    # If running locally, SSH into EC2 to get the real bot status
    if os.path.exists(SSH_KEY):
        try:
            r = subprocess.run(
                ["ssh", "-i", SSH_KEY, "-o", "StrictHostKeyChecking=no",
                 "-o", "ConnectTimeout=5", EC2_HOST,
                 "crontab -l && echo '---' && tail -1 /home/ubuntu/kalshi_bot/bot_15m.log"],
                capture_output=True, text=True, timeout=10
            )
            live = "bot_15m" in r.stdout
            last_log = ""
            if "---" in r.stdout:
                last_log = r.stdout.split("---")[-1].strip()
            return {"live": live, "last_log": last_log}
        except Exception as e:
            return {"live": False, "last_log": str(e)}
    # Running directly on EC2 — check local crontab and log
    try:
        r = subprocess.run(
            ["crontab", "-l"], capture_output=True, text=True, timeout=5
        )
        live = "bot_15m" in r.stdout
        log_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bot_15m.log")
        last_log = ""
        if os.path.exists(log_file):
            lines = open(log_file).readlines()
            last_log = lines[-1].strip() if lines else ""
        return {"live": live, "last_log": last_log}
    except Exception as e:
        return {"live": False, "last_log": str(e)}

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import kalshi_client as kalshi

BACKTEST_RESULTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "backtest_results.json")

def get_backtest_data():
    if not os.path.exists(BACKTEST_RESULTS):
        return {"error": "no data"}
    with open(BACKTEST_RESULTS) as f:
        return json.load(f)

PORT = 8888

HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Kalshi Bot Dashboard</title>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.0/dist/chart.umd.min.js"></script>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body { background: #0d1117; color: #e6edf3; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif; }
  .header { background: #161b22; border-bottom: 1px solid #30363d; padding: 16px 24px; display: flex; align-items: center; gap: 12px; }
  .header h1 { font-size: 18px; font-weight: 600; }
  .dot { width: 10px; height: 10px; border-radius: 50%; background: #3fb950; box-shadow: 0 0 6px #3fb950; animation: pulse 2s infinite; }
  @keyframes pulse { 0%,100%{opacity:1} 50%{opacity:.4} }
  .grid { display: grid; grid-template-columns: repeat(4, 1fr); gap: 16px; padding: 24px; }
  .card { background: #161b22; border: 1px solid #30363d; border-radius: 8px; padding: 20px; }
  .card h3 { font-size: 12px; color: #8b949e; text-transform: uppercase; letter-spacing: .05em; margin-bottom: 8px; }
  .card .val { font-size: 28px; font-weight: 700; }
  .green { color: #3fb950; }
  .red { color: #f85149; }
  .gray { color: #8b949e; }
  .charts { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; padding: 0 24px 24px; }
  .chart-card { background: #161b22; border: 1px solid #30363d; border-radius: 8px; padding: 20px; }
  .chart-card h2 { font-size: 14px; font-weight: 600; margin-bottom: 16px; color: #8b949e; }
  .full-width { grid-column: 1 / -1; }
  .trades { padding: 0 24px 24px; }
  .trades-card { background: #161b22; border: 1px solid #30363d; border-radius: 8px; overflow: hidden; }
  .trades-card h2 { font-size: 14px; font-weight: 600; padding: 16px 20px; color: #8b949e; border-bottom: 1px solid #30363d; }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  th { padding: 10px 16px; text-align: left; color: #8b949e; font-weight: 500; border-bottom: 1px solid #30363d; }
  td { padding: 10px 16px; border-bottom: 1px solid #21262d; }
  tr:last-child td { border-bottom: none; }
  tr:hover td { background: #1c2128; }
  .badge { display: inline-block; padding: 2px 8px; border-radius: 12px; font-size: 11px; font-weight: 600; }
  .badge-yes { background: #1f4a2e; color: #3fb950; }
  .badge-no { background: #4a1f1f; color: #f85149; }
  .positions { padding: 0 24px 24px; }
  .pos-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(280px, 1fr)); gap: 12px; }
  .pos-card { background: #161b22; border: 1px solid #30363d; border-radius: 8px; padding: 16px; }
  .pos-card .ticker { font-size: 12px; color: #8b949e; margin-bottom: 4px; }
  .pos-card .side { font-size: 16px; font-weight: 700; margin-bottom: 8px; }
  .pos-card .meta { font-size: 12px; color: #8b949e; display: flex; justify-content: space-between; }
  .section-label { font-size: 13px; font-weight: 600; color: #8b949e; padding: 0 24px 12px; text-transform: uppercase; letter-spacing: .05em; }
  .empty { padding: 24px; color: #8b949e; font-size: 13px; text-align: center; }
  .refresh { background: #21262d; border: 1px solid #30363d; color: #e6edf3; padding: 6px 14px; border-radius: 6px; cursor: pointer; font-size: 13px; }
  .refresh:hover { background: #30363d; }
  .header-right { margin-left: auto; display: flex; align-items: center; gap: 8px; }
  .period-btn { background: #21262d; border: 1px solid #30363d; color: #8b949e; padding: 6px 12px; border-radius: 6px; cursor: pointer; font-size: 12px; font-weight: 600; }
  .period-btn:hover { color: #e6edf3; background: #30363d; }
  .period-btn.active { background: #1f3a5f; border-color: #58a6ff; color: #58a6ff; }
  .status-bar { background: #0d1117; border-bottom: 1px solid #30363d; padding: 8px 24px; display: flex; align-items: center; gap: 10px; font-size: 12px; color: #8b949e; }
  .status-dot { width: 8px; height: 8px; border-radius: 50%; flex-shrink: 0; }
  .status-dot.live { background: #3fb950; box-shadow: 0 0 5px #3fb950; }
  .status-dot.offline { background: #f85149; }
  .status-dot.checking { background: #e3b341; }
  .status-label { font-weight: 600; }
  .status-label.live { color: #3fb950; }
  .status-label.offline { color: #f85149; }
  .status-log { color: #6e7681; font-family: monospace; font-size: 11px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; max-width: 600px; }
  canvas { max-height: 260px; }
  .tabs { background: #161b22; border-bottom: 1px solid #30363d; display: flex; padding: 0 24px; gap: 4px; }
  .tab-btn { padding: 12px 20px; font-size: 13px; font-weight: 600; color: #8b949e; background: none; border: none; border-bottom: 2px solid transparent; cursor: pointer; }
  .tab-btn.active { color: #e6edf3; border-bottom-color: #58a6ff; }
  .tab-btn:hover { color: #e6edf3; }
  .tab-panel { display: none; }
  .tab-panel.active { display: block; }
  .review-card { background: #161b22; border: 1px solid #30363d; border-radius: 8px; padding: 20px; margin: 0 24px 24px; }
  .review-card h2 { font-size: 14px; font-weight: 600; color: #8b949e; margin-bottom: 12px; }
  .review-verdict { font-size: 20px; font-weight: 700; margin-bottom: 8px; }
  .review-text { font-size: 13px; color: #8b949e; line-height: 1.6; }
  .review-insight { margin-top: 10px; font-size: 13px; color: #58a6ff; }
  .param-change { display: inline-block; background: #1c2128; border: 1px solid #30363d; border-radius: 6px; padding: 4px 10px; font-size: 12px; font-family: monospace; margin: 4px; }
  .badge-win  { background: #1f4a2e; color: #3fb950; }
  .badge-loss { background: #4a1f1f; color: #f85149; }
</style>
</head>
<body>
<div class="header">
  <div class="dot"></div>
  <h1>Kalshi Bot</h1>
  <div class="header-right">
    <button class="period-btn" onclick="setPeriod('today', this)">Today</button>
    <button class="period-btn" onclick="setPeriod('week', this)">This Week</button>
    <button class="period-btn" onclick="setPeriod('month', this)">This Month</button>
    <button class="period-btn active" onclick="setPeriod('all', this)">All Time</button>
    <button class="refresh" onclick="loadAll()">Refresh</button>
  </div>
</div>
<div class="status-bar" id="status-bar">
  <div class="status-dot checking" id="status-dot"></div>
  <span class="status-label" id="status-label">Checking bot...</span>
  <span class="status-log" id="status-log"></span>
</div>

<div class="tabs">
  <button class="tab-btn active" onclick="switchTab('live', this)">Live Trading</button>
  <button class="tab-btn" onclick="switchTab('backtest', this)">Backtest</button>
</div>

<!-- LIVE TAB -->
<div id="tab-live" class="tab-panel active">
  <div class="grid" id="stats"></div>
  <div class="section-label">Open Positions</div>
  <div class="positions"><div class="pos-grid" id="positions"><div class="empty">Loading...</div></div></div>
  <div class="charts">
    <div class="chart-card"><h2>Daily P&L</h2><canvas id="dailyChart"></canvas></div>
    <div class="chart-card"><h2>Cumulative P&L</h2><canvas id="cumulChart"></canvas></div>
  </div>
  <div class="trades">
    <div class="trades-card">
      <h2>Recent Settlements</h2>
      <div id="trades-body"></div>
    </div>
  </div>
</div>

<!-- BACKTEST TAB -->
<div id="tab-backtest" class="tab-panel">
  <div class="grid" id="bt-stats"></div>
  <div class="charts">
    <div class="chart-card"><h2>Backtest Balance Over Time</h2><canvas id="bt-balanceChart"></canvas></div>
    <div class="chart-card"><h2>Daily P&L (Backtest)</h2><canvas id="bt-dailyChart"></canvas></div>
  </div>
  <div class="review-card" id="bt-review" style="display:none">
    <h2>AI Self-Review</h2>
    <div class="review-verdict" id="bt-verdict"></div>
    <div class="review-text" id="bt-reasoning"></div>
    <div class="review-insight" id="bt-insight"></div>
    <div style="margin-top:12px" id="bt-params"></div>
  </div>
  <div class="trades">
    <div class="trades-card">
      <h2>Backtest Trades</h2>
      <div id="bt-trades-body"><div class="empty">Run <code>python3 backtest.py</code> to generate backtest data.</div></div>
    </div>
  </div>
</div>

<script>
let dailyChart, cumulChart;
let activePeriod = 'all';

function fmt(n) {
  const abs = Math.abs(n).toFixed(2);
  return (n >= 0 ? '+$' : '-$') + abs;
}

function colorClass(n) { return n > 0 ? 'green' : n < 0 ? 'red' : 'gray'; }

function setPeriod(period, btn) {
  activePeriod = period;
  document.querySelectorAll('.period-btn').forEach(b => b.classList.remove('active'));
  btn.classList.add('active');
  loadAll();
}

async function loadAll() {
  const data = await fetch('/api/data?period=' + activePeriod).then(r => r.json());
  renderStats(data);
  renderPositions(data.positions);
  renderCharts(data.daily_pnl);
  renderTrades(data.settlements);
}

function renderStats(d) {
  const total = (d.wins || 0) + (d.losses || 0);
  const wrLabel = total > 0 ? `${d.win_rate}% <span style="font-size:14px;color:#8b949e">(${d.wins}W / ${d.losses}L)</span>` : 'No trades';
  const stats = [
    { label: 'Balance', val: '$' + (d.balance || 0).toFixed(2), cls: '' },
    { label: 'Today P&L', val: fmt(d.today_pnl), cls: colorClass(d.today_pnl) },
    { label: 'Win Rate', val: wrLabel, cls: d.win_rate >= 50 ? 'green' : 'red', html: true },
    { label: 'Total P&L', val: fmt(d.total_pnl), cls: colorClass(d.total_pnl) },
  ];
  document.getElementById('stats').innerHTML = stats.map(s =>
    `<div class="card"><h3>${s.label}</h3><div class="val ${s.cls}">${s.val}</div></div>`
  ).join('');
}

function renderPositions(positions) {
  if (!positions.length) {
    document.getElementById('positions').innerHTML = '<div class="empty">No open positions</div>';
    return;
  }
  document.getElementById('positions').innerHTML = positions.map(p => {
    const cls = p.side === 'yes' ? 'green' : 'red';
    return `<div class="pos-card">
      <div class="ticker">${p.ticker}</div>
      <div class="side ${cls}">${p.side.toUpperCase()} × ${p.contracts}</div>
      <div class="meta">
        <span>Entry $${p.entry_price.toFixed(3)}</span>
        <span>Current $${p.current_price.toFixed(3)}</span>
        <span class="${colorClass(p.pnl)}">${fmt(p.pnl)}</span>
      </div>
    </div>`;
  }).join('');
}

function renderCharts(daily) {
  const labels = daily.map(d => d.date);
  const pnls = daily.map(d => d.pnl);
  const cumul = pnls.reduce((acc, v) => { acc.push((acc[acc.length-1]||0) + v); return acc; }, []);

  const colors = pnls.map(v => v >= 0 ? 'rgba(63,185,80,0.8)' : 'rgba(248,81,73,0.8)');
  const borderColors = pnls.map(v => v >= 0 ? '#3fb950' : '#f85149');

  if (dailyChart) dailyChart.destroy();
  if (cumulChart) cumulChart.destroy();

  const opts = { responsive: true, plugins: { legend: { display: false } }, scales: {
    x: { ticks: { color: '#8b949e', font: { size: 11 } }, grid: { color: '#21262d' } },
    y: { ticks: { color: '#8b949e', font: { size: 11 }, callback: v => '$'+v.toFixed(2) }, grid: { color: '#21262d' } }
  }};

  dailyChart = new Chart(document.getElementById('dailyChart'), {
    type: 'bar',
    data: { labels, datasets: [{ data: pnls, backgroundColor: colors, borderColor: borderColors, borderWidth: 1, borderRadius: 3 }] },
    options: opts
  });

  cumulChart = new Chart(document.getElementById('cumulChart'), {
    type: 'line',
    data: { labels, datasets: [{ data: cumul, borderColor: '#58a6ff', backgroundColor: 'rgba(88,166,255,0.1)', fill: true, tension: 0.3, pointRadius: 3, pointBackgroundColor: '#58a6ff' }] },
    options: opts
  });
}

function renderTrades(trades) {
  if (!trades.length) {
    document.getElementById('trades-body').innerHTML = '<div class="empty">No recent settlements</div>';
    return;
  }
  const rows = trades.map(t => {
    const cls = t.profit >= 0 ? 'green' : 'red';
    const badge = t.side === 'yes' ? '<span class="badge badge-yes">YES</span>' : '<span class="badge badge-no">NO</span>';
    return `<tr>
      <td>${t.time}</td>
      <td style="font-family:monospace;font-size:12px">${t.ticker}</td>
      <td>${badge}</td>
      <td>${t.contracts}</td>
      <td>$${t.entry.toFixed(3)}</td>
      <td>$${t.exit.toFixed(3)}</td>
      <td class="${cls}">${fmt(t.profit)}</td>
    </tr>`;
  }).join('');
  document.getElementById('trades-body').innerHTML = `
    <table>
      <thead><tr><th>Time</th><th>Market</th><th>Side</th><th>Qty</th><th>Entry</th><th>Exit</th><th>P&L</th></tr></thead>
      <tbody>${rows}</tbody>
    </table>`;
}

async function loadStatus() {
  try {
    const s = await fetch('/api/status').then(r => r.json());
    const dot = document.getElementById('status-dot');
    const label = document.getElementById('status-label');
    const log = document.getElementById('status-log');
    dot.className = 'status-dot ' + (s.live ? 'live' : 'offline');
    label.className = 'status-label ' + (s.live ? 'live' : 'offline');
    label.textContent = s.live ? 'Bot Live' : 'Bot Offline';
    log.textContent = s.last_log || '';
  } catch(e) {}
}

function switchTab(name, btn) {
  document.querySelectorAll('.tab-panel').forEach(p => p.classList.remove('active'));
  document.querySelectorAll('.tab-btn').forEach(b => b.classList.remove('active'));
  document.getElementById('tab-' + name).classList.add('active');
  btn.classList.add('active');
  if (name === 'backtest') loadBacktest();
}

let btBalanceChart, btDailyChart;

async function loadBacktest() {
  try {
    const d = await fetch('/api/backtest').then(r => r.json());
    if (d.error) {
      document.getElementById('bt-trades-body').innerHTML =
        '<div class="empty">Run <code>python3 backtest.py</code> to generate backtest data.</div>';
      return;
    }
    renderBtStats(d);
    renderBtCharts(d);
    renderBtReview(d);
    renderBtTrades(d);
  } catch(e) {}
}

function renderBtStats(d) {
  const s = d.stats;
  const cards = [
    { label: 'Start Balance', val: '$' + s.starting_balance.toFixed(2), cls: '' },
    { label: 'End Balance',   val: '$' + s.final_balance.toFixed(2),    cls: colorClass(s.final_balance - s.starting_balance) },
    { label: 'Win Rate',      val: s.win_rate + '%',                     cls: s.win_rate >= 50 ? 'green' : 'red' },
    { label: 'Total P&L',     val: fmt(s.total_pnl),                     cls: colorClass(s.total_pnl) },
  ];
  document.getElementById('bt-stats').innerHTML = cards.map(c =>
    `<div class="card"><h3>${c.label}</h3><div class="val ${c.cls}">${c.val}</div></div>`
  ).join('');
}

function renderBtCharts(d) {
  if (!d.trades.length) return;

  // Balance over time
  const balLabels = d.trades.map(t => t.time);
  const balData   = d.trades.map(t => t.balance_after);

  // Daily P&L
  const daily = {};
  d.trades.forEach(t => {
    const day = t.time.slice(0,5);
    daily[day] = (daily[day] || 0) + t.pnl;
  });
  const dLabels = Object.keys(daily).sort();
  const dData   = dLabels.map(k => parseFloat(daily[k].toFixed(4)));
  const dColors = dData.map(v => v >= 0 ? 'rgba(63,185,80,0.8)' : 'rgba(248,81,73,0.8)');

  if (btBalanceChart) btBalanceChart.destroy();
  if (btDailyChart)   btDailyChart.destroy();

  const scaleOpts = {
    x: { ticks: { color: '#8b949e', font: { size: 10 }, maxTicksLimit: 10 }, grid: { color: '#21262d' } },
    y: { ticks: { color: '#8b949e', font: { size: 11 }, callback: v => '$'+v.toFixed(2) }, grid: { color: '#21262d' } }
  };

  btBalanceChart = new Chart(document.getElementById('bt-balanceChart'), {
    type: 'line',
    data: { labels: balLabels, datasets: [{ data: balData, borderColor: '#58a6ff',
      backgroundColor: 'rgba(88,166,255,0.1)', fill: true, tension: 0.2, pointRadius: 2 }] },
    options: { responsive: true, plugins: { legend: { display: false } }, scales: scaleOpts }
  });

  btDailyChart = new Chart(document.getElementById('bt-dailyChart'), {
    type: 'bar',
    data: { labels: dLabels, datasets: [{ data: dData, backgroundColor: dColors, borderRadius: 3 }] },
    options: { responsive: true, plugins: { legend: { display: false } }, scales: scaleOpts }
  });
}

function renderBtReview(d) {
  const r = d.review;
  if (!r) return;
  const card = document.getElementById('bt-review');
  card.style.display = 'block';
  const vColors = { keep: 'gray', loosen: 'green', tighten: '#e3b341' };
  document.getElementById('bt-verdict').innerHTML =
    `<span style="color:${vColors[r.verdict]||'#8b949e'}">${(r.verdict||'').toUpperCase()}</span>`;
  document.getElementById('bt-reasoning').textContent = r.reasoning || '';
  document.getElementById('bt-insight').textContent = r.key_insight ? '💡 ' + r.key_insight : '';
  const params = r.suggested_params || {};
  const paramHtml = Object.entries(params).filter(([,v])=>v!==null)
    .map(([k,v]) => `<span class="param-change">${k}: ${v}</span>`).join('');
  document.getElementById('bt-params').innerHTML = paramHtml ?
    '<div style="font-size:12px;color:#8b949e;margin-bottom:6px">Suggested changes:</div>' + paramHtml : '';
}

function renderBtTrades(d) {
  if (!d.trades.length) {
    document.getElementById('bt-trades-body').innerHTML = '<div class="empty">No bets placed in backtest.</div>';
    return;
  }
  const rows = d.trades.map(t => {
    const sideBadge = t.side === 'yes'
      ? '<span class="badge badge-yes">YES</span>'
      : '<span class="badge badge-no">NO</span>';
    const outcomeBadge = t.won
      ? '<span class="badge badge-win">WIN</span>'
      : '<span class="badge badge-loss">LOSS</span>';
    const pnlCls = t.pnl >= 0 ? 'green' : 'red';
    return `<tr>
      <td>${t.time}</td>
      <td style="font-family:monospace;font-size:11px">${t.ticker}</td>
      <td>${sideBadge}</td>
      <td>${(t.confidence*100).toFixed(0)}%</td>
      <td>$${t.strike.toLocaleString()}</td>
      <td>$${t.btc_at_entry.toLocaleString()}</td>
      <td>$${t.entry_price.toFixed(3)}</td>
      <td>${outcomeBadge}</td>
      <td class="${pnlCls}">${fmt(t.pnl)}</td>
      <td>$${t.balance_after.toFixed(2)}</td>
    </tr>`;
  }).join('');
  document.getElementById('bt-trades-body').innerHTML = `
    <table>
      <thead><tr><th>Time</th><th>Market</th><th>Side</th><th>Conf</th><th>Strike</th><th>BTC</th><th>Entry</th><th>Result</th><th>P&L</th><th>Balance</th></tr></thead>
      <tbody>${rows}</tbody>
    </table>`;
}

loadAll();
loadStatus();
setInterval(loadAll, 30000);
setInterval(loadStatus, 60000);
</script>
</body>
</html>"""


def get_period_start(period):
    now_et = datetime.now(EASTERN)
    if period == "today":
        return now_et.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    if period == "week":
        return (now_et - timedelta(days=now_et.weekday())).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    if period == "month":
        return now_et.replace(day=1, hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    return datetime(2026, 4, 24, 22, 39, tzinfo=timezone.utc)  # bot start date


def get_dashboard_data(period="all"):
    data = {
        "balance": 0.0,
        "today_pnl": 0.0,
        "total_pnl": 0.0,
        "win_rate": 0,
        "wins": 0,
        "losses": 0,
        "positions": [],
        "settlements": [],
        "daily_pnl": [],
    }

    # Balance
    try:
        bal = kalshi.get("/portfolio/balance")
        data["balance"] = float(bal.get("balance", 0)) / 100
    except Exception:
        pass

    # Settlements
    settlements = []
    try:
        resp = kalshi.get("/portfolio/settlements", params={"limit": 200})
        settlements = resp.get("settlements", [])
    except Exception:
        pass

    wins = losses = 0
    daily: dict = {}
    trade_rows = []

    start_date = get_period_start(period)

    for s in settlements:
        settled_str = s.get("settled_time", "")
        try:
            settled_dt = datetime.fromisoformat(settled_str.replace("Z", "+00:00"))
            if settled_dt < start_date:
                continue
        except Exception:
            continue
        value = float(s.get("value", 0))
        yes_count = float(s.get("yes_count_fp", 0))
        no_count = float(s.get("no_count_fp", 0))
        yes_cost = float(s.get("yes_total_cost_dollars", 0))
        no_cost = float(s.get("no_total_cost_dollars", 0))
        fee = float(s.get("fee_cost", 0))
        yes_payout = yes_count * (value / 100)
        no_payout = no_count * (1 - value / 100)
        revenue = yes_payout + no_payout
        profit = revenue - yes_cost - no_cost - fee

        yes_count = float(s.get("yes_count_fp", 0))
        no_count = float(s.get("no_count_fp", 0))
        total_contracts = yes_count + no_count
        # Determine side from which had a cost
        if yes_cost > 0 and yes_cost >= no_cost:
            side = "yes"
            cost = yes_cost
            contracts_for_entry = yes_count if yes_count > 0 else total_contracts
        else:
            side = "no"
            cost = no_cost
            contracts_for_entry = no_count if no_count > 0 else total_contracts
        entry = round(cost / max(contracts_for_entry, 1), 3)
        exit_price = round(revenue / max(contracts_for_entry, 1), 3)

        try:
            dt = settled_dt.astimezone(EASTERN)
            day = dt.strftime("%m/%d")
            time_str = dt.strftime("%m/%d %I:%M %p ET")
        except Exception:
            day = "?"
            time_str = "?"

        daily[day] = daily.get(day, 0) + profit
        data["total_pnl"] += profit

        if profit >= 0:
            wins += 1
        else:
            losses += 1

        trade_rows.append({
            "time": time_str,
            "ticker": s.get("ticker", ""),
            "side": side,
            "contracts": int(contracts_for_entry),
            "entry": entry,
            "exit": exit_price,
            "profit": round(profit, 4),
        })

    # Today P&L
    today_label = datetime.now(EASTERN).strftime("%m/%d")
    data["today_pnl"] = round(daily.get(today_label, 0.0), 4)
    data["total_pnl"] = round(data["total_pnl"], 4)

    total = wins + losses
    data["win_rate"] = round(wins / total * 100) if total else 0
    data["wins"] = wins
    data["losses"] = losses
    # Sort settlements most recent first
    trade_rows.sort(key=lambda t: t["time"], reverse=True)
    data["settlements"] = trade_rows[:50]

    # Build daily P&L array sorted by date
    sorted_days = sorted(daily.keys(), key=lambda d: datetime.strptime(d + "/2026", "%m/%d/%Y") if d != "?" else datetime.min)
    data["daily_pnl"] = [{"date": d, "pnl": round(daily[d], 4)} for d in sorted_days if d != "?"]

    # Open positions
    try:
        resp = kalshi.get("/portfolio/positions")
        for p in resp.get("market_positions", []):
            fp = float(p.get("position_fp", 0))
            if fp == 0:
                continue
            side = "yes" if fp > 0 else "no"
            contracts = abs(fp)
            total_traded = float(p.get("total_traded_dollars", 0))
            entry = round(total_traded / contracts, 3) if contracts else 0

            ticker = p["ticker"]
            current = 0.0
            try:
                m = kalshi.get_market(ticker).get("market", {})
                if side == "yes":
                    current = float(m.get("yes_bid_dollars") or 0)
                else:
                    current = float(m.get("no_bid_dollars") or 0)
                    if not current:
                        current = round(1 - float(m.get("yes_ask_dollars") or 1), 3)
            except Exception:
                pass

            pnl = round((current - entry) * contracts, 4)
            data["positions"].append({
                "ticker": ticker,
                "side": side,
                "contracts": int(contracts),
                "entry_price": entry,
                "current_price": current,
                "pnl": pnl,
            })
    except Exception:
        pass

    return data


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def _check_auth(self):
        auth = self.headers.get("Authorization", "")
        if auth.startswith("Basic "):
            try:
                decoded = base64.b64decode(auth[6:]).decode()
                _, pwd = decoded.split(":", 1)
                if pwd == DASHBOARD_PASSWORD:
                    return True
            except Exception:
                pass
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="Kalshi Dashboard"')
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(b"Unauthorized")
        return False

    def do_GET(self):
        if not self._check_auth():
            return
        if self.path == "/":
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(HTML.encode())
        elif self.path == "/api/status":
            try:
                body = json.dumps(get_bot_status()).encode()
            except Exception as e:
                body = json.dumps({"live": False, "last_log": str(e)}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)
        elif self.path.startswith("/api/data"):
            try:
                period = "all"
                if "?" in self.path:
                    qs = self.path.split("?", 1)[1]
                    for part in qs.split("&"):
                        if part.startswith("period="):
                            period = part.split("=", 1)[1]
                data = get_dashboard_data(period)
                body = json.dumps(data).encode()
            except Exception as e:
                body = json.dumps({"error": str(e)}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/api/backtest":
            try:
                body = json.dumps(get_backtest_data()).encode()
            except Exception as e:
                body = json.dumps({"error": str(e)}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()


if __name__ == "__main__":
    server = HTTPServer(("0.0.0.0", PORT), Handler)
    print(f"Dashboard running at http://localhost:{PORT}")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
