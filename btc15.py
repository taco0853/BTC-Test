#!/usr/bin/env python3
"""BTC 15-minute tracker for Kalshi (KXBTC15M). Read-only, no API key, no trading.

Run:  python btc15.py     then open http://localhost:8000
"""
import json, math, os, time, urllib.request, webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

KALSHI = "https://external-api.kalshi.com/trade-api/v2"
COINBASE = "https://api.exchange.coinbase.com/products/BTC-USD"
CACHE = {}


def get(url, ttl):
    now = time.time()
    hit = CACHE.get(url)
    if hit and now - hit[0] < ttl:
        return hit[1]
    req = urllib.request.Request(url, headers={"User-Agent": "btc15-tracker"})
    with urllib.request.urlopen(req, timeout=8) as r:
        data = json.load(r)
    CACHE[url] = (now, data)
    return data


def ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def prob_above(spot, strike, sigma, secs):
    """Chance the final-minute average ends at or above the strike (random walk)."""
    minutes = secs / 60
    var_time = minutes - 1 + 1 / 3 if minutes >= 1 else max(minutes, 0.02) / 3
    z = math.log(spot / strike) / (sigma * math.sqrt(var_time))
    return 0.5 * (1 + math.erf(z / math.sqrt(2)))


def fee(price):
    return 0.07 * price * (1 - price)  # approximate taker fee per contract


def snapshot():
    now = time.time()
    markets = get(f"{KALSHI}/markets?series_ticker=KXBTC15M&status=open&limit=20", 1)["markets"]
    live = sorted((m for m in markets if ts(m["close_time"]) > now), key=lambda m: ts(m["close_time"]))
    spot = float(get(f"{COINBASE}/ticker", 1)["price"])
    candles = sorted(get(f"{COINBASE}/candles?granularity=60", 15))[-61:]
    closes = [c[4] for c in candles]
    rets = [math.log(b / a) for a, b in zip(closes, closes[1:])]
    sigma = max(math.sqrt(sum(r * r for r in rets) / len(rets)), 1e-5) if rets else None

    out = {"spot": spot, "chart": [[c[0], c[4]] for c in candles[-30:]], "market": None}
    if live:
        m = live[0]
        secs = ts(m["close_time"]) - now
        strike = num(m.get("floor_strike"))
        yes_bid, yes_ask = num(m.get("yes_bid_dollars")), num(m.get("yes_ask_dollars"))
        info = {"ticker": m["ticker"], "secs": secs, "strike": strike,
                "yes_bid": yes_bid, "yes_ask": yes_ask,
                "model": None, "signal": "WAIT", "why": "Waiting for the target price and quotes"}
        if strike and sigma and yes_bid is not None and yes_ask is not None:
            p = info["model"] = prob_above(spot, strike, sigma, secs)
            up = down = -1
            if 0 < yes_ask < 1:
                up = p - yes_ask - fee(yes_ask)
            if 0 < yes_bid < 1:
                down = (1 - p) - (1 - yes_bid) - fee(1 - yes_bid)
            if secs < 60:
                info["why"] = "Final minute: settlement average is already forming"
            elif max(up, down) < 0.05:
                info["signal"], info["why"] = "NO EDGE", "Kalshi's price is close to the estimate"
            else:
                info["signal"] = "LEAN UP" if up > down else "LEAN DOWN"
                info["why"] = f"Estimate beats Kalshi's price by {max(up, down) * 100:.0f}c after fees"
        out["market"] = info

    done = get(f"{KALSHI}/markets?series_ticker=KXBTC15M&status=settled&limit=40", 20)["markets"]
    done.sort(key=lambda m: ts(m["close_time"]), reverse=True)
    out["history"] = [{"ticker": m["ticker"], "close": ts(m["close_time"]), "result": m.get("result")}
                      for m in done if m.get("result") in ("yes", "no")]
    return out


PAGE = """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>BTC 15</title><style>
body{margin:0;background:#0d1117;color:#e6edf3;font:16px system-ui,sans-serif}
main{max-width:720px;margin:auto;padding:16px}
.card{background:#161b22;border:1px solid #30363d;border-radius:12px;padding:16px;margin-bottom:12px}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:12px}.grid .card{margin:0}
small{color:#8b949e}b.big{display:block;font-size:28px}
#signal{font-size:44px;font-weight:800}.up{color:#3fb950}.down{color:#f85149}
svg{width:100%;height:160px}
.dot{display:inline-block;width:16px;height:16px;border-radius:4px;margin:2px}
</style></head><body><main>
<h2>Bitcoin 15-minute tracker</h2><div id="err" class="down"></div>
<div class="card"><small id="ticker">Loading...</small><div id="signal">...</div><div id="why"></div></div>
<div class="grid">
<div class="card"><small>Time left</small><b class="big" id="left">-</b></div>
<div class="card"><small>BTC now (Coinbase)</small><b class="big" id="spot">-</b></div>
<div class="card"><small>Target price</small><b class="big" id="strike">-</b></div>
<div class="card"><small>Distance from target</small><b class="big" id="gap">-</b></div>
<div class="card"><small>Kalshi odds of UP</small><b class="big" id="kal">-</b></div>
<div class="card"><small>Estimated odds of UP</small><b class="big" id="model">-</b></div>
</div><br>
<div class="card"><small>Last 30 minutes (dashed line = target)</small><svg id="chart" viewBox="0 0 600 160" preserveAspectRatio="none"></svg></div>
<div class="card"><small>Recent results, newest first (green = up, red = down)</small><div id="hist"></div></div>
<div class="card"><small>Signal scorecard (first lean in each round, saved in this browser)</small><div id="score"></div></div>
<small>An estimate, not advice. Kalshi settles on the CF Benchmarks index, not Coinbase, so close rounds can differ. This page never places orders.</small>
</main><script>
const $=id=>document.getElementById(id);
const usd=v=>'$'+v.toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2});
const pct=v=>v==null?'-':Math.round(v*100)+'%';
let calls={};try{calls=JSON.parse(localStorage.getItem('calls'))||{}}catch(e){}
function draw(pts,k){
  const v=pts.map(p=>p[1]).concat(k?[k]:[]),lo=Math.min(...v),hi=Math.max(...v);
  const y=n=>150-(n-lo)/((hi-lo)||1)*140;
  const line=pts.map((p,i)=>(i/(pts.length-1||1)*600)+','+y(p[1])).join(' ');
  $('chart').innerHTML='<polyline fill="none" stroke="#f7931a" stroke-width="2" points="'+line+'"/>'+
   (k?'<line x1="0" x2="600" y1="'+y(k)+'" y2="'+y(k)+'" stroke="#8b949e" stroke-dasharray="6"/>':'');
}
async function tick(){
 try{
  const r=await fetch('/api');const d=await r.json();if(!r.ok)throw Error(d.error);
  $('err').textContent='';$('spot').textContent=usd(d.spot);
  const m=d.market;draw(d.chart,m&&m.strike);
  if(m){
   $('ticker').textContent=m.ticker;$('signal').textContent=m.signal;
   $('signal').className=m.signal=='LEAN UP'?'up':m.signal=='LEAN DOWN'?'down':'';
   $('why').textContent=m.why;
   const s=Math.max(0,Math.floor(m.secs));$('left').textContent=Math.floor(s/60)+':'+String(s%60).padStart(2,'0');
   $('strike').textContent=m.strike?usd(m.strike):'-';
   const g=m.strike?d.spot-m.strike:null;
   $('gap').textContent=g==null?'-':(g>=0?'+':'-')+usd(Math.abs(g));$('gap').className='big '+(g>=0?'up':'down');
   $('kal').textContent=m.yes_bid==null||m.yes_ask==null?'-':pct((m.yes_bid+m.yes_ask)/2);
   $('model').textContent=pct(m.model);
   if(m.signal.startsWith('LEAN')&&!calls[m.ticker]){calls[m.ticker]={side:m.signal=='LEAN UP'?'yes':'no'};
     try{localStorage.setItem('calls',JSON.stringify(calls))}catch(e){}}
  }else{$('signal').textContent='NO OPEN ROUND';$('why').textContent='';}
  let changed=false;
  d.history.forEach(h=>{const c=calls[h.ticker];if(c&&c.won==null){c.won=c.side==h.result;changed=true}});
  if(changed){try{localStorage.setItem('calls',JSON.stringify(calls))}catch(e){}}
  $('hist').innerHTML=d.history.map(h=>'<span class="dot" style="background:'+(h.result=='yes'?'#3fb950':'#f85149')+'"></span>').join('');
  const g=Object.values(calls).filter(c=>c.won!=null),w=g.filter(c=>c.won).length;
  $('score').textContent=g.length?w+' right out of '+g.length+' ('+pct(w/g.length)+'). Win rate alone does not show profit.':'No finished calls yet. Leave the page open.';
 }catch(e){$('err').textContent='Data problem: '+e.message}
 setTimeout(tick,2000);
}
tick();
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        code, kind = 200, "application/json"
        if self.path == "/":
            body, kind = PAGE, "text/html; charset=utf-8"
        elif self.path == "/api":
            try:
                body = json.dumps(snapshot())
            except Exception as e:
                code, body = 502, json.dumps({"error": str(e)})
        else:
            code, body = 404, "{}"
        data = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8000))
    host = "0.0.0.0" if "PORT" in os.environ else "127.0.0.1"
    server = ThreadingHTTPServer((host, port), Handler)
    print(f"Open http://localhost:{port}  (Ctrl+C to stop)")
    if "PORT" not in os.environ:
        webbrowser.open(f"http://localhost:{port}")
    server.serve_forever()
