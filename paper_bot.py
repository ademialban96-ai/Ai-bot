"""
Fomo Paper-Bot – virtuelles Trading von Solana-Coins unter 500k Market Cap.
Kein echtes Geld, keine Wallet, kein API-Key. Daten: DexScreener (kostenlos).
Läuft gratis über GitHub Actions (siehe .github/workflows/paperbot.yml).
"""
import json, time, csv, os, urllib.request

# ---------- Einstellungen ----------
START_KAPITAL   = 50.0      # $
EINSATZ_PROZENT = 0.10      # 10 % vom Kapital pro Trade (min. 2 $)
MAX_OFFEN       = 4         # max. gleichzeitig offene Positionen
MCAP_MAX        = 500_000   # nur Coins unter 500k Market Cap
MCAP_MIN        = 30_000    # alles darunter ist meist schon tot
LIQ_MIN         = 10_000    # min. Liquidität in $ – schützt vor Fake-Kursen
VOL_H1_MIN      = 5_000     # min. Volumen letzte Stunde
ALTER_MIN_MIN   = 20        # Coin muss mind. 20 Min. alt sein
STOP_LOSS       = -0.30     # -30 %
TAKE_PROFIT     = 1.00      # +100 %
MAX_HALTEDAUER  = 6 * 3600  # nach 6 h raus
GEBUEHR         = 0.005     # 0.5 % Fomo-Gebühr pro Kauf/Verkauf
SLIPPAGE        = 0.02      # 2 % schlechterer Kurs beim Ein- und Ausstieg
RUG_LIQ         = 3_000     # Liquidität darunter = Rug → Totalverlust
MAX_SPRUNG      = 20        # Kurs >20x seit letzter Prüfung = unplausibel, ignorieren
SPERRE          = 24 * 3600 # verkauften Coin 24 h nicht wieder kaufen

STATE = "state.json"
LOG   = "trades.csv"
API   = "https://api.dexscreener.com"


def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "paper-bot"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read())


def lade_state():
    if os.path.exists(STATE):
        return json.load(open(STATE))
    return {"cash": START_KAPITAL, "offen": {}, "wins": 0, "losses": 0, "gesperrt": {}}


def log(zeile):
    neu = not os.path.exists(LOG)
    with open(LOG, "a", newline="") as f:
        w = csv.writer(f)
        if neu:
            w.writerow(["zeit", "aktion", "coin", "adresse", "kurs", "betrag_usd", "pnl_usd", "grund"])
        w.writerow(zeile)


def paare(adressen):
    """Bestes Solana-Paar (höchste Liquidität) je Token-Adresse."""
    out = {}
    for i in range(0, len(adressen), 30):
        chunk = ",".join(adressen[i:i + 30])
        try:
            data = get(f"{API}/tokens/v1/solana/{chunk}")
        except Exception as e:
            print("API-Fehler:", e)
            continue
        for p in data or []:
            a = p["baseToken"]["address"]
            liq = (p.get("liquidity") or {}).get("usd") or 0
            if a not in out or liq > ((out[a].get("liquidity") or {}).get("usd") or 0):
                out[a] = p
    return out


def kandidaten():
    adr = set()
    for ep in ("/token-profiles/latest/v1", "/token-boosts/latest/v1"):
        try:
            for t in get(API + ep):
                if t.get("chainId") == "solana":
                    adr.add(t["tokenAddress"])
        except Exception as e:
            print("API-Fehler:", e)
    return list(adr)


def passt(p, jetzt):
    mcap = p.get("marketCap") or p.get("fdv") or 0
    liq = (p.get("liquidity") or {}).get("usd") or 0
    vol = (p.get("volume") or {}).get("h1") or 0
    alter = (jetzt * 1000 - (p.get("pairCreatedAt") or jetzt * 1000)) / 60000
    tx = (p.get("txns") or {}).get("h1") or {}
    kaeufe, verkaeufe = tx.get("buys", 0), tx.get("sells", 0)
    chg = (p.get("priceChange") or {}).get("h1") or 0
    return (MCAP_MIN <= mcap <= MCAP_MAX and liq >= LIQ_MIN and vol >= VOL_H1_MIN
            and alter >= ALTER_MIN_MIN and kaeufe > verkaeufe and 0 < chg < 300)


def main():
    jetzt = int(time.time())
    zeit = time.strftime("%Y-%m-%d %H:%M", time.gmtime(jetzt)) + " UTC"
    s = lade_state()
    s.setdefault("gesperrt", {})
    s["gesperrt"] = {a: t for a, t in s["gesperrt"].items() if jetzt - t < SPERRE}

    # 1) Offene Positionen prüfen
    if s["offen"]:
        akt = paare(list(s["offen"]))
        for adr, pos in list(s["offen"].items()):
            p = akt.get(adr)
            liq = ((p or {}).get("liquidity") or {}).get("usd") or 0
            kurs = float(p["priceUsd"]) if p and p.get("priceUsd") else 0
            grund = None
            if not p or liq < RUG_LIQ:
                kurs, grund = 0.0, "Rug/keine Liquidität"
            elif kurs > pos["letzter"] * MAX_SPRUNG:
                print(f"{pos['name']}: unplausibler Sprung, übersprungen")
                continue
            else:
                pos["letzter"] = kurs
                perf = kurs / pos["einstieg"] - 1
                if perf <= STOP_LOSS: grund = "Stop-Loss"
                elif perf >= TAKE_PROFIT: grund = "Take-Profit"
                elif jetzt - pos["seit"] > MAX_HALTEDAUER: grund = "Zeit-Stop"
            if grund:
                erloes = pos["menge"] * kurs * (1 - SLIPPAGE) * (1 - GEBUEHR)
                pnl = erloes - pos["einsatz"]
                s["cash"] += erloes
                s["wins" if pnl > 0 else "losses"] += 1
                log([zeit, "VERKAUF", pos["name"], adr, kurs, round(erloes, 2), round(pnl, 2), grund])
                del s["offen"][adr]
                s["gesperrt"][adr] = jetzt

    # 2) Neue Einstiege
    frei = MAX_OFFEN - len(s["offen"])
    if frei > 0:
        kand = [a for a in kandidaten() if a not in s["offen"] and a not in s["gesperrt"]]
        treffer = [p for p in paare(kand).values() if passt(p, jetzt)]
        treffer.sort(key=lambda p: (p.get("volume") or {}).get("h1") or 0, reverse=True)
        for p in treffer[:frei]:
            einsatz = max(2.0, s["cash"] * EINSATZ_PROZENT)
            if s["cash"] < einsatz:
                break
            kurs = float(p["priceUsd"])
            fill = kurs * (1 + SLIPPAGE)
            menge = einsatz * (1 - GEBUEHR) / fill
            adr = p["baseToken"]["address"]
            s["cash"] -= einsatz
            s["offen"][adr] = {"name": p["baseToken"]["symbol"], "einstieg": fill, "letzter": kurs,
                               "menge": menge, "einsatz": einsatz, "seit": jetzt}
            log([zeit, "KAUF", p["baseToken"]["symbol"], adr, kurs, round(einsatz, 2), "",
                 f"MCap {int(p.get('marketCap') or 0)}"])

    # 3) Speichern + Zusammenfassung
    json.dump(s, open(STATE, "w"), indent=1)
    offen_wert = sum(p["menge"] * p["letzter"] for p in s["offen"].values())
    total = s["cash"] + offen_wert
    txt = (f"## Paper-Bot · {zeit}\n\n"
           f"**Wert: ${total:.2f}** (Start ${START_KAPITAL:.0f}, {total / START_KAPITAL * 100 - 100:+.1f} %)  \n"
           f"Cash ${s['cash']:.2f} · {len(s['offen'])} offen · {s['wins']}W/{s['losses']}L\n")
    print(txt)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        open(os.environ["GITHUB_STEP_SUMMARY"], "a").write(txt)


if __name__ == "__main__":
    main()
