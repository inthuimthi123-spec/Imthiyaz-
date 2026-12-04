# XAU/USD (Gold spot, forex) EMA 9 / EMA 50 crossover alert bot
# 5m · 15m · 1H · live alerts (candle chalte hue) · EMA 200 sirf info · sessions
import os, io, time, json, html, queue, threading, requests
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import matplotlib
matplotlib.use("Agg")
import matplotlib.ticker
from matplotlib.figure import Figure
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.patches import Rectangle
from matplotlib.colors import LinearSegmentedColormap

# ---------------- settings ----------------
TOKEN = os.environ["TELEGRAM_TOKEN"].strip()
CHAT = os.environ["TELEGRAM_CHAT_ID"].strip()
NTFY = os.environ.get("NTFY_TOPIC", "").strip()
OANDA_TOKEN = os.environ.get("OANDA_TOKEN", "").strip()   # OANDA demo API token (best: real XAU/USD)
OANDA_HOST = ("https://api-fxtrade.oanda.com" if os.environ.get("OANDA_ENV", "").strip() == "live"
              else "https://api-fxpractice.oanda.com")
BOT_NAME = os.environ.get("BOT_NAME", "").strip() or "Imthiyaz Bot"

SYMBOL = "XAU/USD"
TFS = {"5": 300, "15": 900, "60": 3600}
TF_LABEL = {"5": "5m", "15": "15m", "60": "1H"}
OANDA_G = {"5": "M5", "15": "M15", "60": "H1"}
YAHOO_I = {"5": ("5m", "5d"), "15": ("15m", "1mo"), "60": ("60m", "3mo")}
FAST, SLOW, TREND = 9, 50, 200
MACD_FAST, MACD_SLOW, MACD_SIG = 12, 26, 9
CATCHUP = {"5": 6, "15": 4, "60": 2}   # restart ke gap me chhuti candles
POLL = 5                               # har 5 second check
RUN_SECONDS = 5 * 3600 + 45 * 60       # GitHub run ~5h45m, phir naya run
STATE_FILE = "gold_state.json"
DXB = timezone(timedelta(hours=4))
NY = ZoneInfo("America/New_York")
SESSIONS = [("Tokyo", "Asia/Tokyo", 9, 18),
            ("London", "Europe/London", 8, 17),
            ("New York", "America/New_York", 8, 17)]
SESS_FLAG = {"Tokyo": "🇯🇵", "London": "🇬🇧", "New York": "🇺🇸"}
FOOT = f"\n━━━━━━━━━━━━━━\n⚡ <i>{html.escape(BOT_NAME)}</i>"
SOURCE = "OANDA (spot XAU/USD, live)" if OANDA_TOKEN else "Yahoo GC=F (gold futures, ~10 min delay)"

# ---------------- data ----------------
def _oanda(tf):
    r = requests.get(f"{OANDA_HOST}/v3/instruments/XAU_USD/candles",
                     params={"granularity": OANDA_G[tf], "count": 400, "price": "M"},
                     headers={"Authorization": f"Bearer {OANDA_TOKEN}"}, timeout=15)
    r.raise_for_status()
    out = []
    for x in r.json()["candles"]:
        t = datetime.strptime(x["time"][:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
        m = x["mid"]
        out.append({"t": int(t.timestamp()), "o": float(m["o"]), "h": float(m["h"]),
                    "l": float(m["l"]), "c": float(m["c"]), "v": float(x.get("volume", 0)),
                    "closed": bool(x["complete"])})
    return out

def _yahoo(tf):
    iv, rng = YAHOO_I[tf]
    r = requests.get("https://query1.finance.yahoo.com/v8/finance/chart/GC=F",
                     params={"interval": iv, "range": rng},
                     headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
    r.raise_for_status()
    res = r.json()["chart"]["result"][0]
    q = res["indicators"]["quote"][0]
    now = time.time()
    out = []
    for i, t in enumerate(res.get("timestamp") or []):
        o, h, l, c = q["open"][i], q["high"][i], q["low"][i], q["close"][i]
        if None in (o, h, l, c):
            continue
        out.append({"t": int(t), "o": o, "h": h, "l": l, "c": c, "v": q["volume"][i] or 0,
                    "closed": t + TFS[tf] <= now})
    return out[-400:]

def get_candles(tf):
    # (closed candles, live candle ya None)
    out = _oanda(tf) if OANDA_TOKEN else _yahoo(tf)
    closed = [x for x in out if x["closed"]]
    live = out[-1] if out and not out[-1]["closed"] else None
    return closed, live

def ema(vals, n):
    if len(vals) < n:
        k = 2 / (n + 1)
        e = [vals[0]]
        for v in vals[1:]:
            e.append(v * k + e[-1] * (1 - k))
        return e
    k = 2 / (n + 1)
    seed = sum(vals[:n]) / n
    e = [seed] * n
    for v in vals[n:]:
        e.append(v * k + e[-1] * (1 - k))
    return e

def macd(cl):
    f, s = ema(cl, MACD_FAST), ema(cl, MACD_SLOW)
    m = [a - b for a, b in zip(f, s)]
    sg = ema(m, MACD_SIG)
    return m, sg, [a - b for a, b in zip(m, sg)]

def market_open(now=None):
    # Gold: Sunday 18:00 New York se Friday 17:00 tak, roz 17-18 NY break
    t = (now or datetime.now(timezone.utc)).astimezone(NY)
    wd, h = t.weekday(), t.hour
    if wd == 5:
        return False
    if wd == 4 and h >= 17:
        return False
    if wd == 6 and h < 18:
        return False
    return h != 17

# ---------------- sessions ----------------
def sess_times(tzname, oh, ch, now):
    loc = now.astimezone(ZoneInfo(tzname))
    return (loc.replace(hour=oh, minute=0, second=0, microsecond=0),
            loc.replace(hour=ch, minute=0, second=0, microsecond=0))

def active_sessions(now=None):
    now = now or datetime.now(timezone.utc)
    act = []
    for name, tz, oh, ch in SESSIONS:
        op, cl = sess_times(tz, oh, ch, now)
        if op.weekday() < 5 and op <= now < cl:
            act.append(name)
    return act

def session_label(when=None):
    act = active_sessions(when)
    if "London" in act and "New York" in act:
        return "🔥 London + New York overlap (high volume)", True
    if act:
        return " + ".join(f"{SESS_FLAG[a]} {a}" for a in act), False
    return "🌙 No major session (low volume, be careful)", False

def dxb(t):
    return t.astimezone(DXB).strftime("%I:%M %p").lstrip("0")

def sessions_text():
    now = datetime.now(timezone.utc)
    lines = ["🕒 Sessions (Dubai time)"]
    for name, tz, oh, ch in SESSIONS:
        op, cl = sess_times(tz, oh, ch, now)
        on = "🟢 OPEN" if name in active_sessions(now) else "⚪ CLOSED"
        lines.append(f"{SESS_FLAG[name]} {name}: {dxb(op)} - {dxb(cl)}  {on}")
    return "\n".join(lines)

def session_alerts(st):
    now = datetime.now(timezone.utc)
    sent = st.setdefault("sess_sent", [])
    for name, tz, oh, ch in SESSIONS:
        op, cl = sess_times(tz, oh, ch, now)
        if op.weekday() >= 5:
            continue
        day = op.strftime("%Y-%m-%d")
        for kind, t in (("open", op), ("close", cl)):
            k = f"{name}|{day}|{kind}"
            if k in sent or not (t <= now < t + timedelta(minutes=20)):
                continue
            sent.append(k)
            if kind == "open":
                act = [a for a in active_sessions(now) if a != name]
                ov = f"\nOverlap: {name} + {', '.join(act)} (high volume)" if act else ""
                send(f"🔔 {SESS_FLAG[name]} <b>{name} session OPEN</b>\n"
                     f"Time: {dxb(op)} (Dubai)\nCloses at: {dxb(cl)}{ov}")
            else:
                act = active_sessions(now)
                nx = f"\nOpen now: {', '.join(act)}" if act else "\nNo major session open now"
                send(f"🔕 {SESS_FLAG[name]} <b>{name} session CLOSED</b>\nTime: {dxb(cl)} (Dubai){nx}")
    st["sess_sent"] = sent[-30:]

# ---------------- chart ----------------
def make_chart(full, title, action=None, n=70):
    N = len(full)
    n = min(N, n)
    off = N - n
    c = full[off:]
    G_UP, G_DN = "#8fe36b", "#e5484d"
    RX = n + 4
    fig = Figure(figsize=(10, 9), dpi=200, facecolor="#06120b")
    FigureCanvasAgg(fig)
    bgx = fig.add_axes([0, 0, 1, 1])
    bgx.axis("off")
    cmap = LinearSegmentedColormap.from_list("g", ["#0f2e1d", "#071510", "#040a07"])
    bgx.imshow([[0], [0.5], [1]], aspect="auto", cmap=cmap, extent=[0, 1, 0, 1], interpolation="bicubic")
    bot = 0.19 if action else 0.06
    hh = 0.86 - bot
    axp = fig.add_axes([0.04, bot + hh * 0.42, 0.84, hh * 0.58])
    axv = fig.add_axes([0.04, bot + hh * 0.24, 0.84, hh * 0.16], sharex=axp)
    axm = fig.add_axes([0.04, bot, 0.84, hh * 0.22], sharex=axp)
    for a in (axp, axv, axm):
        a.patch.set_alpha(0)
        for sp in ("top", "left", "bottom"):
            a.spines[sp].set_visible(False)
        a.spines["right"].set_color("#8a9a90")
        a.spines["right"].set_position(("data", RX))
        a.yaxis.tick_right()
        a.tick_params(axis="y", colors="#cfd8d3", labelsize=8, length=0)
        a.tick_params(axis="x", length=0, labelbottom=False)
        a.grid(color="#16301f", linewidth=0.5)
    axp.set_xlim(-1, RX)
    cl = [x["c"] for x in full]
    elines = [(ema(cl, FAST)[off:], "#ff4fa3", f"EMA {FAST}"),
              (ema(cl, SLOW)[off:], "#4f8dff", f"EMA {SLOW}"),
              (ema(cl, TREND)[off:], "#ffd400", f"EMA {TREND}")]
    ys = [x["h"] for x in c] + [x["l"] for x in c] + list(elines[0][0]) + list(elines[1][0])
    lo_y, hi_y = min(ys), max(ys)
    e2 = elines[2][0]
    if min(e2) > lo_y - (hi_y - lo_y) * 0.6 and max(e2) < hi_y + (hi_y - lo_y) * 0.6:
        lo_y, hi_y = min(lo_y, min(e2)), max(hi_y, max(e2))
    pad = (hi_y - lo_y) * 0.08 or 1
    axp.set_ylim(lo_y - pad, hi_y + pad)
    for i, x in enumerate(c):
        col = G_UP if x["c"] >= x["o"] else G_DN
        axp.vlines(i, x["l"], x["h"], color=col, linewidth=1.1, zorder=3)
        lo, hi = sorted((x["o"], x["c"]))
        axp.add_patch(Rectangle((i - 0.33, lo), 0.66, max(hi - lo, (hi_y - lo_y) * 0.002),
                                facecolor=col, edgecolor="#1a1a1a", linewidth=0.5, zorder=4))
    for ev, col, lab in elines:
        axp.plot(range(n), ev, color=col, lw=1.6, label=lab, zorder=2)
    a_, b_ = elines[0][0], elines[1][0]
    for i in range(1, n):
        if (a_[i - 1] <= b_[i - 1]) != (a_[i] <= b_[i]):
            up = a_[i] > b_[i]
            axp.scatter([i], [a_[i]], s=120, color=G_UP if up else G_DN, edgecolor="white", lw=1.5, zorder=9)
            axp.annotate("CROSS ▲" if up else "CROSS ▼", (i, a_[i]), xytext=(0, 14 if up else -18),
                         textcoords="offset points", color=G_UP if up else G_DN, fontsize=8,
                         ha="center", fontweight="bold", zorder=9)
    lcol = "#0ecb81" if c[-1]["c"] >= c[-1]["o"] else "#f6465d"
    axp.axhline(c[-1]["c"], color="#8a9a90", lw=0.7, ls=":")
    axp.text(RX + 0.2, c[-1]["c"], f" {c[-1]['c']:,.2f} ", color="white", fontsize=8.5, fontweight="bold",
             va="center", ha="left", clip_on=False, zorder=10,
             bbox=dict(boxstyle="square,pad=0.3", fc=lcol, ec="none"))
    axp.text(0.5, 0.5, "IMTHIYAZ", transform=axp.transAxes, fontsize=60, color="white",
             alpha=0.06, ha="center", va="center", fontweight="bold", zorder=1)
    leg = axp.legend(loc="upper left", fontsize=8, frameon=False, ncol=3)
    for t in leg.get_texts():
        t.set_color("#cfd8d3")
    vols = [x.get("v", 0) for x in c]
    for i, x in enumerate(c):
        axv.bar(i, vols[i], width=0.66, color=G_UP if x["c"] >= x["o"] else G_DN, alpha=0.6, zorder=3)
    axv.text(0, max(vols or [1]), " VOLUME (tick)", color="#cfd8d3", fontsize=7.5, va="top")
    axv.set_ylim(0, max(max(vols or [1]), 1e-9) * 1.15)
    axv.yaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(
        lambda v, _: f"{v / 1e3:.0f}K" if v >= 1e3 else f"{v:.0f}"))
    m, s, h = macd(cl)
    m, s, h = m[off:], s[off:], h[off:]
    axm.bar(range(n), h, width=0.66, color=[G_UP if v >= 0 else G_DN for v in h], alpha=0.7, zorder=2)
    axm.plot(range(n), m, color="#4fc3ff", lw=1.4, zorder=3, label="MACD")
    axm.plot(range(n), s, color="#ff9f1c", lw=1.4, zorder=3, label="Signal")
    axm.axhline(0, color="#8a9a90", lw=0.8)
    lg = axm.legend(loc="upper left", fontsize=7.5, frameon=False, ncol=2)
    for t in lg.get_texts():
        t.set_color("#cfd8d3")
    step = max(1, n // 8)
    ticks = list(range(0, n, step))
    axm.set_xticks(ticks)
    axm.tick_params(axis="x", labelbottom=True, colors="#cfd8d3", labelsize=8.5)
    axm.set_xticklabels([datetime.fromtimestamp(c[i]["t"], DXB).strftime("%H:%M") for i in ticks])
    for i, x in enumerate(c):
        a = active_sessions(datetime.fromtimestamp(x["t"], timezone.utc))
        if "London" in a and "New York" in a:
            axp.axvspan(i - 0.5, i + 0.5, color="#ffd400", alpha=0.05, lw=0, zorder=0)
        elif "London" in a or "New York" in a:
            axp.axvspan(i - 0.5, i + 0.5, color="#4f8dff", alpha=0.04, lw=0, zorder=0)
    fig.text(0.04, 0.935, title, color="white", fontsize=17, fontweight="bold")
    fig.text(0.04, 0.905, f"EMA {FAST}/{SLOW} cross · EMA {TREND} trend · Volume · MACD  |  "
             "shade: blue = London/NY, yellow = overlap  |  Dubai time", color="#9fb5a8", fontsize=9)
    if action:
        atxt, acol = action
        words, lines_, cur = atxt.split(" - "), [], ""
        for w in words:
            nxt = (cur + " - " + w) if cur else w
            if len(nxt) > 52 and cur:
                lines_.append(cur)
                cur = w
            else:
                cur = nxt
        lines_.append(cur)
        fig.text(0.46, 0.075, "\n".join(lines_), color="#06120b" if acol == "#0ecb81" else "white",
                 fontsize=13, fontweight="bold", ha="center", va="center", linespacing=1.25,
                 bbox=dict(boxstyle="round,pad=0.6", fc=acol, ec="white", lw=1.5))
    fig.text(0.96, 0.02, "IMTHIYAZ", color="#8fe36b", fontsize=15, fontweight="bold", ha="right")
    buf = io.BytesIO()
    fig.savefig(buf, format="png", facecolor=fig.get_facecolor())
    return buf.getvalue()

# ---------------- rocket animation ----------------
import math, random
from PIL import Image
ANIM_NAME = "IMTHIYAZ BOT"
_anims = {}
ROCKET_B64 = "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"

def _font(size):
    from PIL import ImageFont
    try:
        path = os.path.join(matplotlib.get_data_path(), "fonts", "ttf", "DejaVuSans-Bold.ttf")
        return ImageFont.truetype(path, size)
    except Exception:
        return ImageFont.load_default()

def _rocket_img():
    # rocket + mask: dark background hata ke sirf rocket
    import base64
    from PIL import ImageFilter
    im = Image.open(io.BytesIO(base64.b64decode(ROCKET_B64))).convert("RGB")
    lum = im.convert("L")
    mask = lum.point(lambda v: 0 if v < 38 else min(255, (v - 38) * 6))
    mask = mask.filter(ImageFilter.GaussianBlur(1.2))
    return im, mask

def make_sticker_anim(kind):
    # Rocket animation (aapki rocket image): upar udta rocket, jalti flame, chalte stars,
    # SHAUSHAB naam letter by letter
    if kind in _anims:
        return _anims[kind]
    from PIL import ImageDraw, ImageChops, ImageFilter
    top = "TO THE MOON"
    W = H = 480
    rk, rmask = _rocket_img()
    rnd = random.Random(5)
    stars = [(rnd.uniform(0, W), rnd.uniform(0, H), rnd.uniform(1, 2.6), rnd.uniform(4, 11),
              rnd.choice([(255, 255, 255), (180, 120, 255), (140, 90, 255)])) for _ in range(70)]
    bg = Image.new("RGB", (W, H))
    bd = ImageDraw.Draw(bg)
    for y in range(H):  # dark purple gradient
        f = y / H
        bd.line([(0, y), (W, y)], fill=(int(14 - 10 * f), int(6 - 4 * f), int(28 - 20 * f)))
    f_big, f_top = _font(46), _font(30)
    nf = 24
    frames = []
    for i in range(nf):
        t = i / (nf - 1)
        im = bg.copy()
        d = ImageDraw.Draw(im)
        for sx, sy, r, sp, col in stars:  # stars neeche-left jaate hain = rocket upar
            x = (sx - i * sp * 0.45) % W
            y = (sy + i * sp) % H
            d.ellipse([x - r, y - r, x + r, y + r], fill=col)
        ease = 1 - (1 - min(1, t * 1.5)) ** 3
        ox = int(-60 + 60 * ease + rnd.uniform(-2, 2))
        oy = int(140 - 110 * ease + rnd.uniform(-2, 2))

        # flame glow (flicker)
        glow = Image.new("RGB", (W, H))
        gd = ImageDraw.Draw(glow)
        fx, fy = 90 + ox + 112, 20 + oy + 330
        fl = 1 + 0.35 * abs(math.sin(i * 1.9))
        gd.ellipse([fx - 34 * fl, fy - 20, fx + 34 * fl, fy + 70 * fl], fill=(255, 120, 30))
        gd.ellipse([fx - 16 * fl, fy - 8, fx + 16 * fl, fy + 40 * fl], fill=(255, 220, 90))
        glow = glow.filter(ImageFilter.GaussianBlur(14))
        im = ImageChops.screen(im, glow)
        im.paste(rk, (90 + ox, 20 + oy), rmask)  # sirf rocket, background nahi
        d = ImageDraw.Draw(im)
        if t > 0.35:
            a = min(1, (t - 0.35) * 3)
            col = (int(255 * a), int(212 * a), 0)
            w = d.textlength(top, font=f_top)
            d.text(((W - w) / 2, 18), top, font=f_top, fill=col)
        d.rounded_rectangle([40, 392, 440, 462], radius=18, fill=(14, 203, 129))
        k = min(len(ANIM_NAME), int(t * 2.4 * len(ANIM_NAME)) + 1)
        txt = ANIM_NAME[:k]
        w = d.textlength(ANIM_NAME, font=f_big)
        d.text(((W - w) / 2, 400), txt, font=f_big, fill=(255, 255, 255))
        frames.append(im.resize((400, 400), Image.LANCZOS)
                      .quantize(colors=96, method=Image.Quantize.FASTOCTREE))
    durs = [70] * nf
    durs[-1] = 1200
    buf = io.BytesIO()
    frames[0].save(buf, format="GIF", save_all=True, append_images=frames[1:],
                   duration=durs, loop=0, optimize=True)
    _anims[kind] = buf.getvalue()
    _anims["last_" + kind] = frames[-1].convert("RGB")
    return _anims[kind]


# ---------------- Telegram / ntfy ----------------
_q = queue.Queue()

def _tg(method, data, files=None):
    for attempt in range(1, 7):
        try:
            r = requests.post(f"https://api.telegram.org/bot{TOKEN}/{method}",
                              data=data, files=files, timeout=60)
            if r.status_code == 200:
                print("Telegram OK", method, flush=True)
                return True
            print("Telegram error:", r.status_code, r.text[:300], flush=True)
            if r.status_code == 429:
                try:
                    wait = int(r.json().get("parameters", {}).get("retry_after", 10))
                except Exception:
                    wait = 10
                time.sleep(wait + 1)
                continue
            if r.status_code in (400, 401, 403, 404):
                return False
        except Exception as ex:
            print("Telegram error:", ex, flush=True)
        time.sleep(min(5 * attempt, 20))
    return False

def _worker():
    while True:
        h, png, chat, plain, push = _q.get()
        try:
            if h == "__ROCKET__":
                try:
                    _tg("sendAnimation", {"chat_id": chat or CHAT},
                        {"animation": ("rocket.gif", make_sticker_anim("rocket"), "image/gif")})
                except Exception as ex:
                    print("rocket error:", ex, flush=True)
                continue
            chat = chat or CHAT
            if png and len(h) <= 1024:
                ok = _tg("sendPhoto", {"chat_id": chat, "caption": h, "parse_mode": "HTML"},
                         {"photo": ("chart.png", png)})
            else:
                if png:
                    _tg("sendPhoto", {"chat_id": chat}, {"photo": ("chart.png", png)})
                ok = _tg("sendMessage", {"chat_id": chat, "text": h, "parse_mode": "HTML",
                                         "disable_web_page_preview": "true"})
            if not ok:  # HTML me problem ho to plain text
                _tg("sendMessage", {"chat_id": chat, "text": plain or html.unescape(h)})
            if NTFY and push:
                try:
                    requests.post(f"https://ntfy.sh/{NTFY}", data=plain.encode("utf-8"), timeout=15)
                except Exception as ex:
                    print("ntfy error:", ex, flush=True)
            time.sleep(1.2)
        finally:
            _q.task_done()

def rocket(chat=None):
    _q.put(("__ROCKET__", None, chat, None, False))

def send(h, png=None, chat=None, plain=None, push=False):
    import re
    _q.put((h + FOOT, png, chat, plain or html.unescape(re.sub(r"<[^>]+>", "", h)), push))

threading.Thread(target=_worker, daemon=True).start()

# ---------------- state ----------------
def load_state():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except Exception:
        return {}

def save_state(st):
    try:
        with open(STATE_FILE, "w") as f:
            json.dump(st, f)
    except Exception as ex:
        print("state save error:", ex, flush=True)

def bump(st, tf):
    day = datetime.now(DXB).strftime("%Y-%m-%d")
    s = st.setdefault("stats", {}).setdefault(day, {})
    s[tf] = s.get(tf, 0) + 1

def check_day(st):
    day = datetime.now(DXB).strftime("%Y-%m-%d")
    prev = st.get("day")
    st["day"] = day
    if prev and prev != day:
        s = st.get("stats", {}).get(prev, {})
        rows = "\n".join(f"  {TF_LABEL[tf]}: {s.get(tf, 0)} cross" for tf in TFS)
        send(f"📅 <b>Daily summary · {prev}</b>\n{SYMBOL} EMA {FAST}/{SLOW} crosses:\n{rows}")
        st["stats"] = {k: v for k, v in st.get("stats", {}).items() if k >= prev}

# ---------------- signals ----------------
def cross_at(cl):
    ef, es = ema(cl, FAST), ema(cl, SLOW)
    up = ef[-2] <= es[-2] and ef[-1] > es[-1]
    dn = ef[-2] >= es[-2] and ef[-1] < es[-1]
    return up, dn, ef, es

def x_alert(st, tf, c, up, live, late=False):
    cl = [x["c"] for x in c]
    ef, es, e2 = ema(cl, FAST)[-1], ema(cl, SLOW)[-1], ema(cl, TREND)[-1]
    px = cl[-1]
    lab = TF_LABEL[tf]
    when = datetime.now(timezone.utc) if live else datetime.fromtimestamp(c[-1]["t"] + TFS[tf], timezone.utc)
    sess, overlap = session_label(when)
    t_txt = when.astimezone(DXB).strftime("%d %b %I:%M %p")
    with_tr = (px > e2) == up
    note = "WITH THE EMA 200 TREND" if with_tr else "AGAINST THE EMA 200 TREND - BE CAREFUL"
    word = "BULLISH" if up else "BEARISH"
    act = f"EMA {FAST} CROSSED {'ABOVE' if up else 'BELOW'} EMA {SLOW} - {word} MOMENTUM - {note}"
    h = (f"{'🟢' if up else '🔴'} <b>{word} CROSS · {SYMBOL}</b>  <i>({lab})</i>"
         f"{'  ⚡ LIVE' if live else ''}{'  🔥' if overlap else ''}\n"
         f"━━━━━━━━━━━━━━\n▶️ <b>{act}</b>\n━━━━━━━━━━━━━━\n"
         f"💰 Price: <code>{px:,.2f}</code>\n"
         f"📈 EMA {FAST}: <code>{ef:,.2f}</code>\n"
         f"📉 EMA {SLOW}: <code>{es:,.2f}</code>\n"
         f"🟡 EMA {TREND}: <code>{e2:,.2f}</code> · price {'ABOVE ⬆️' if px > e2 else 'BELOW ⬇️'}"
         f" ({(px - e2) / e2 * 100:+.2f}%)\n"
         f"━━━━━━━━━━━━━━\n🕒 <b>Session:</b> {sess}\n"
         + (f"🕰 {t_txt} (Dubai) · <i>candle still open, can change before close</i>"
            if live else f"🕰 Candle closed: {t_txt} (Dubai)"))
    if late:
        h += "\n⏰ <i>Late alert: candle closed during bot restart</i>"
    try:
        png = make_chart(c, f"{SYMBOL} · {lab} · EMA {FAST}/{SLOW} {word} CROSS" + (" · LIVE" if live else ""),
                         (act, "#0ecb81" if up else "#e5484d"))
    except Exception as ex:
        print("chart error:", ex, flush=True)
        png = None
    send(h, png, plain=f"{'🟢' if up else '🔴'} {word} CROSS {SYMBOL} ({lab}){' LIVE' if live else ''}: "
                       f"EMA {FAST} crossed {'above' if up else 'below'} EMA {SLOW} at {px:,.2f} · {note}", push=True)
    bump(st, tf)

def live_check(st, tf, c, lv):
    # candle chalte hue cross hote hi alert
    return  # DISABLED: sirf candle close par ek alert
    if not lv or len(c) < SLOW + 5:
        return
    cc = c + [lv]
    up, dn, _, _ = cross_at([x["c"] for x in cc])
    if not (up or dn):
        return
    side = "BUY" if up else "SELL"
    xl = st.setdefault("xlive", {})
    if xl.get(tf) == [lv["t"], side]:
        return
    xl[tf] = [lv["t"], side]
    x_alert(st, tf, cc, up, live=True)

def close_check(st, tf, c, late=False):
    # candle close: live alert hold hua ya cancel; live alert nahi gaya tha to ab bhejo
    up, dn, ef, es = cross_at([x["c"] for x in c])
    xl = st.setdefault("xlive", {})
    pend = xl.get(tf)
    lab = TF_LABEL[tf]
    if pend and pend[0] == c[-1]["t"]:
        xl.pop(tf, None)
        ok = (pend[1] == "BUY" and up) or (pend[1] == "SELL" and dn)
        word = "bullish" if pend[1] == "BUY" else "bearish"
        if ok:
            send(f"✅ <b>CROSS CONFIRMED · {SYMBOL}</b>  <i>({lab})</i>\n"
                 f"Candle closed - the {word} EMA {FAST}/{SLOW} cross held.")
        else:
            send(f"❌ <b>CROSS CANCELLED · {SYMBOL}</b>  <i>({lab})</i>\n━━━━━━━━━━━━━━\n"
                 f"The live {word} EMA {FAST}/{SLOW} cross did not hold - candle closed with EMA {FAST} "
                 f"{'above' if ef[-1] > es[-1] else 'below'} EMA {SLOW}.\n▶️ <b>IGNORE THE EARLIER ALERT</b>")
        return
    if up or dn:
        x_alert(st, tf, c, up, live=False, late=late)

def status_text():
    lines = [f"<b>📊 {SYMBOL} · EMA {FAST}/{SLOW} status</b>"]
    for tf, sec in TFS.items():
        try:
            c, lv = get_candles(tf)
            cc = c + ([lv] if lv else [])
            cl = [x["c"] for x in cc]
            ef, es, e2 = ema(cl, FAST), ema(cl, SLOW), ema(cl, TREND)
            last = None
            for i in range(len(cc) - 1, SLOW, -1):
                if (ef[i - 1] <= es[i - 1]) != (ef[i] <= es[i]):
                    last = (i, ef[i] > es[i])
                    break
            txt = f"<b>{TF_LABEL[tf]}</b>: EMA {FAST} {'🟢 above' if ef[-1] > es[-1] else '🔴 below'} EMA {SLOW}"
            if last:
                ts = datetime.fromtimestamp(cc[last[0]]["t"], DXB).strftime("%d %b %I:%M %p")
                txt += f" · last cross {'▲' if last[1] else '▼'} {ts}"
            txt += f" · price {'above' if cl[-1] > e2[-1] else 'below'} EMA {TREND}"
            lines.append(txt)
        except Exception as ex:
            lines.append(f"{TF_LABEL[tf]}: error {html.escape(str(ex)[:120])}")
    return "\n".join(lines)

# ---------------- commands ----------------
def cmd(text, chat):
    parts = text.strip().split()
    name = parts[0][1:].split("@")[0].lower()
    if name in ("status", "start"):
        send(status_text() + "\n━━━━━━━━━━━━━━\n" + html.escape(sessions_text()), chat=chat)
    elif name == "price":
        c, lv = get_candles("5")
        px = (lv or c[-1])["c"]
        send(f"💰 <b>{SYMBOL}</b>: <code>{px:,.2f}</code>\nSource: {SOURCE}", chat=chat)
    elif name == "chart":
        tf = {"5m": "5", "5": "5", "15m": "15", "15": "15", "1h": "60", "60": "60"}.get(
            (parts[1].lower() if len(parts) > 1 else "15m"), "15")
        c, lv = get_candles(tf)
        cc = c + ([lv] if lv else [])
        send(f"📈 <b>{SYMBOL} · {TF_LABEL[tf]}</b>", make_chart(cc, f"{SYMBOL} · {TF_LABEL[tf]} · LIVE"), chat=chat)
    elif name == "help":
        send("<b>Commands</b>\n/status - EMA 9/50 on 5m, 15m, 1H + sessions\n"
             "/price - gold price\n/chart 15m - live chart (5m / 15m / 1h)", chat=chat)

def _cmd_worker():
    try:
        requests.post(f"https://api.telegram.org/bot{TOKEN}/setMyCommands", timeout=20, json={"commands": [
            {"command": "status", "description": "EMA 9/50 status"},
            {"command": "price", "description": "Gold price"},
            {"command": "chart", "description": "Live chart (5m/15m/1h)"},
            {"command": "help", "description": "Commands"}]})
    except Exception as ex:
        print("setMyCommands error:", ex, flush=True)
    offset = None
    while True:
        try:
            r = requests.get(f"https://api.telegram.org/bot{TOKEN}/getUpdates",
                             params={"timeout": 25, "offset": offset}, timeout=40)
            for u in r.json().get("result", []):
                offset = u["update_id"] + 1
                m = u.get("message") or u.get("channel_post") or {}
                text = m.get("text") or ""
                chat = str(m.get("chat", {}).get("id", ""))
                if text.startswith("/") and chat == CHAT and time.time() - m.get("date", 0) < 600:
                    try:
                        cmd(text, chat)
                    except Exception as ex:
                        print("command error:", ex, flush=True)
                        send("⚠️ Command failed, try again in a minute.", chat=chat)
        except Exception as ex:
            print("command loop error:", ex, flush=True)
            time.sleep(5)

# ---------------- main ----------------
def main():
    start = time.time()
    st = load_state()
    last = st.setdefault("last", {})
    threading.Thread(target=_cmd_worker, daemon=True).start()
    is_open = market_open()
    st["mkt"] = is_open
    send(f"<b>✅ {html.escape(BOT_NAME)} ONLINE</b>\n{SYMBOL} · EMA {FAST}/{SLOW} live crossover · "
         f"EMA {TREND} trend\n5m · 15m · 1H\nData: {SOURCE}\nMarket: {'🟢 OPEN' if is_open else '🔒 CLOSED'}\n"
         "━━━━━━━━━━━━━━\n" + (status_text() if is_open else "") + "\n━━━━━━━━━━━━━━\n"
         + html.escape(sessions_text()))
    rocket()
    last_save = time.time()
    while time.time() - start < RUN_SECONDS:
        try:
            check_day(st)
            session_alerts(st)
        except Exception as ex:
            print("day/session error:", ex, flush=True)
        now_open = market_open()
        if now_open != st.get("mkt"):
            st["mkt"] = now_open
            if now_open:
                send(f"🔓 <b>{SYMBOL} market OPEN</b> · alerts are back on")
            elif datetime.now(NY).hour == 17 and datetime.now(NY).weekday() < 4:
                send(f"⏸ <b>{SYMBOL} daily break</b> · 1 hour, market reopens at "
                     f"{dxb(datetime.now(timezone.utc) + timedelta(hours=1))} (Dubai)")
            else:
                send(f"🔒 <b>{SYMBOL} market CLOSED for the weekend</b>\n"
                     "Opens Sunday 6:00 PM New York time (Monday early morning Dubai). No alerts till then.")
        if not now_open:
            time.sleep(60)
            continue
        for tf in TFS:
            c, lv = None, None
            try:
                c, lv = get_candles(tf)
                prev = last.get(tf, 0)
                if c and c[-1]["t"] > prev:
                    idx = [i for i in range(len(c)) if c[i]["t"] > prev]
                    idx = idx[-1:] if prev == 0 else idx[-(CATCHUP[tf] + 1):]
                    for i in idx:
                        if i >= SLOW + 5:
                            close_check(st, tf, c[:i + 1], late=(i != len(c) - 1))
                    last[tf] = c[-1]["t"]
            except Exception as ex:
                print(tf, "error:", ex, flush=True)
            try:
                if c:
                    live_check(st, tf, c, lv)
            except Exception as ex:
                print(tf, "live error:", ex, flush=True)
        if time.time() - last_save > 60:
            save_state(st)
            last_save = time.time()
        time.sleep(POLL)
    save_state(st)

if __name__ == "__main__":
    main()
    end = time.time() + 120
    while _q.unfinished_tasks and time.time() < end:
        time.sleep(1)
