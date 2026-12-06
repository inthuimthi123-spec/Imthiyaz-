# XAU/USD (Gold spot, forex) EMA 9 / EMA 50 crossover alert bot
# 5m · 15m · 1H · live alerts (candle chalte hue) · EMA 200 sirf info · sessions
# + Entry / SL / TP / Lot plan (ATR based)

import os, io, re, math, time, json, html, queue, threading, requests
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
OANDA_TOKEN = os.environ.get("OANDA_TOKEN", "").strip()  # OANDA demo API token (best: real XAU/USD)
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

# ---- trade plan settings (entry / SL / TP / lot) ----
ACCOUNT_EQUITY = float(os.environ.get("ACCOUNT_EQUITY", "10000"))  # USD, apna account size daalo
RISK_PCT = 0.5      # har trade me account ka % risk
RR = 2              # reward : risk = 2 : 1
ATR_MULT = 1.5      # SL = ATR x 1.5
ATR_N = 14
CONTRACT_OZ = 100   # 1 lot = 100 oz (broker se confirm karo)

CATCHUP = {"5": 6, "15": 4, "60": 2}  # restart ke gap me chhuti candles
POLL = 5  # har 5 second check
RUN_SECONDS = 5 * 3600 + 45 * 60  # GitHub run ~5h45m, phir naya run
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


def atr(c, n=ATR_N):
    # Wilder ATR, c = candles list (dicts with h, l, c)
    trs = [max(c[i]["h"] - c[i]["l"],
               abs(c[i]["h"] - c[i - 1]["c"]),
               abs(c[i]["l"] - c[i - 1]["c"])) for i in range(1, len(c))]
    if len(trs) < n:
        return None
    a = sum(trs[:n]) / n
    for t in trs[n:]:
        a = (a * (n - 1) + t) / n
    return a


def trade_plan(up, px, a):
    # SL = ATR x ATR_MULT, TP = SL x RR, lot = risk$ / (SL distance x contract size)
    d = a * ATR_MULT
    if up:
        sl, tp = px - d, px + d * RR
    else:
        sl, tp = px + d, px - d * RR
    risk = ACCOUNT_EQUITY * RISK_PCT / 100
    lot = max(0.01, math.floor(risk / (d * CONTRACT_OZ) * 100) / 100)
    return sl, tp, risk, lot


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
    fig.text(0.04, 0.905, f"EMA {FAST}/{SLOW} cross · EMA {TREND} trend · Volume · MACD | "
             "shade: blue = London/NY, yellow = overlap | Dubai time", color="#9fb5a8", fontsize=9)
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
# NOTE: is file me rocket image wali lambi line nahi hai (ROCKET_B64 khali hai),
# isliye startup par rocket animation nahi chalega. Pehle wali file ki
# `ROCKET_B64 = "/9j/4AAQ..."` wali lambi line yahan paste kar do to animation wapas aa jayega.
import random
from PIL import Image

ANIM_NAME = "IMTHIYAZ BOT"
_anims = {}
ROCKET_B64 = ""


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
    # Rocket animation: upar udta rocket, jalti flame, chalte stars, naam letter by letter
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
    if not ROCKET_B64:  # image nahi hai to animation skip
        return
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
    h = (f"{'🟢' if up else '🔴'} <b>{word} CROSS · {SYMBOL}</b> <i>({lab})</i>"
         f"{' ⚡ LIVE' if live else ''}{' 🔥' if overlap else ''}\n"
         f"━━━━━━━━━━━━━━\n▶️ <b>{act}</b>\n━━━━━━━━━━━━━━\n"
         f"💰 Price: <code>{px:,.2f}</code>\n"
         f"📈 EMA {FAST}: <code>{ef:,.2f}</code>\n"
         f"📉 EMA {SLOW}: <code>{es:,.2f}</code>\n"
         f"🟡 EMA {TREND}: <code>{e2:,.2f}</code> · price {'ABOVE ⬆️' if px > e2 else 'BELOW ⬇️'}"
         f" ({(px - e2) / e2 * 100:+.2f}%)\n"
         f"━━━━━━━━━━━━━━\n🕒 <b>Session:</b> {sess}\n"
         + (f"🕰 {t_txt} (Dubai) · <i>candle still open, can change before close</i>"
            if live else f"🕰 Candle closed: {t_txt} (Dubai)"))
    # ---- entry / SL / TP / lot plan ----
    plan_txt = ""
    a_val = atr(c)
    if a_val:
        if with_tr:
            sl, tp, risk, lot = trade_plan(up, px, a_val)
            plan_txt = (f"\n━━━━━━━━━━━━━━\n🎯 <b>{'BUY' if up else 'SELL'} PLAN</b>\n"
                        f"Entry: <code>{px:,.2f}</code>\n"
                        f"SL: <code>{sl:,.2f}</code> ({abs(px - sl):.2f} USD)\n"
                        f"TP: <code>{tp:,.2f}</code> ({abs(tp - px):.2f} USD)\n"
                        f"R:R 1:{RR} · Risk {RISK_PCT}% = ${risk:,.0f} · Lot {lot}\n"
                        f"Exit: SL/TP hit ya ulta cross")
        else:
            plan_txt = "\n━━━━━━━━━━━━━━\n⛔ No trade plan (against EMA 200 trend)"
    h += plan_txt
    if late:
        h += "\n⏰ <i>Late alert: candle closed during bot restart</i>"
    try:
        png = make_chart(c, f"{SYMBOL} · {lab} · EMA {FAST}/{SLOW} {word} CROSS" + (" · LIVE" if live else ""),
                         (act, "#0ecb81" if up else "#e5484d"))
    except Exception as ex:
        print("chart error:", ex, flush=True)
        png = None
    plain_plan = html.unescape(re.sub(r"<[^>]+>", "", plan_txt)) if plan_txt else ""
    send(h, png, plain=f"{'🟢' if up else '🔴'} {word} CROSS {SYMBOL} ({lab}){' LIVE' if live else ''}: "
                       f"EMA {FAST} crossed {'above' if up else 'below'} EMA {SLOW} at {px:,.2f} · {note}"
                       f"{plain_plan}", push=True)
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
            send(f"✅ <b>CROSS CONFIRMED · {SYMBOL}</b> <i>({lab})</i>\n"
                 f"Candle closed - the {word} EMA {FAST}/{SLOW} cross held.")
        else:
            send(f"❌ <b>CROSS CANCELLED · {SYMBOL}</b> <i>({lab})</i>\n━━━━━━━━━━━━━━\n"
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
         "━━━━━━━━━━━━━━\n" + status_text() + "\n━━━━━━━━━━━━━━\n"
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
