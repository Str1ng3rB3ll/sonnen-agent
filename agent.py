# Sonnen-Agent: prüft pro Durchlauf ein oder mehrere Ziele mit je einem Termin.
# Die Kontingent-Automatik verteilt die restlichen Gratis-Suchen auf den Monat.
import json, math, os, datetime as dt, urllib.parse, urllib.request

KEY = os.environ["SERPAPI_KEY"]       # geheimer Zugangsschlüssel (GitHub Secret)
TOPIC = os.environ["NTFY_TOPIC"]      # dein geheimer ntfy-Kanalname

# Stadtzentren (Breite, Länge) je Flughafen-Code, hier änderbar
ZENTREN = {"TFS": ("Los Cristianos", 28.052, -16.717), "LPA": ("Las Palmas", 28.135, -15.436),
           "FUE": ("Corralejo", 28.730, -13.867), "ACE": ("Puerto del Carmen", 28.921, -13.664),
           "HRG": ("Hurghada Sekalla", 27.229, 33.843), "SSH": ("Naama Bay", 27.912, 34.329),
           "RMF": ("Marsa Alam Stadt", 25.069, 34.900), "AGA": ("Agadir Zentrum", 30.420, -9.598),
           "SPC": ("Santa Cruz de La Palma", 28.683, -17.765), "RAK": ("Marrakesch Medina", 31.626, -7.989),
           "FNC": ("Funchal", 32.649, -16.908), "SID": ("Santa Maria, Sal", 16.599, -22.905),
           "BVC": ("Sal Rei", 16.176, -22.917), "DXB": ("Dubai Marina", 25.080, 55.140),
           "AUH": ("Abu Dhabi Zentrum", 24.487, 54.357), "PMI": ("Palma de Mallorca", 39.570, 2.650),
           "HER": ("Heraklion", 35.339, 25.133), "RHO": ("Rhodos Stadt", 36.444, 28.224),
           "AYT": ("Antalya Zentrum", 36.886, 30.704)}
MAX_KM = 3               # höchstens so weit vom Zentrum (Luftlinie)
MIN_NOTE = 4.2           # Google-Bewertung von 5
MIN_BEWERTUNGEN = 200    # so viele Gäste müssen bewertet haben

def km_zum_zentrum(hotel, code):
    """Entfernung in km, oder None wenn die Lage unbekannt ist."""
    g = hotel.get("gps_coordinates")
    if code not in ZENTREN or not g:
        return None
    _, breite, laenge = ZENTREN[code]
    x = (g["longitude"] - laenge) * math.cos(math.radians(breite))
    return round(math.hypot(x, g["latitude"] - breite) * 111, 1)

def passt(hotel, code):
    """Zentral, gut und oft bewertet, kein Hostel."""
    km = km_zum_zentrum(hotel, code)
    return (hotel.get("total_rate", {}).get("extracted_lowest") is not None
            and hotel.get("overall_rating", 0) >= MIN_NOTE
            and hotel.get("reviews", 0) >= MIN_BEWERTUNGEN
            and "hostel" not in hotel["name"].lower()
            and (code not in ZENTREN or (km is not None and km <= MAX_KM)))

def suche(params):
    """Fragt SerpApi (Daten von Google) ab."""
    params.update(api_key=KEY, currency="EUR", hl="de", gl="de")
    url = "https://serpapi.com/search.json?" + urllib.parse.urlencode(params)
    with urllib.request.urlopen(url, timeout=90) as antwort:
        return json.load(antwort)

def push(titel, text, link=None):
    """Schickt eine Push-Nachricht über ntfy."""
    daten = {"topic": TOPIC, "title": titel, "message": text}
    if link:
        daten["click"] = link
    urllib.request.urlopen(urllib.request.Request(
        "https://ntfy.sh/", data=json.dumps(daten).encode()), timeout=30)

ERNEUERUNGSTAG = 24   # nur Notlösung, falls SerpApi kein Datum nennt
LAEUFE_PRO_TAG = 8    # passt zum Zeitplan in suche.yml
MAX_PRO_LAUF = 6      # so viele Ziele höchstens in einem Durchlauf

def konto():
    """Fragt das Restkontingent ab (kostet keine Suche)."""
    url = "https://serpapi.com/account.json?" + urllib.parse.urlencode({"api_key": KEY})
    with urllib.request.urlopen(url, timeout=60) as antwort:
        return json.load(antwort)

def tage_bis_erneuerung(info, heute):
    """So viele Tage muss das Restkontingent noch reichen."""
    try:
        datum = dt.date.fromisoformat(str(info.get("plan_renewal_date"))[:10])
    except ValueError:
        datum = heute.replace(day=ERNEUERUNGSTAG)
        if datum <= heute:
            datum = (heute.replace(day=1) + dt.timedelta(days=32)).replace(day=ERNEUERUNGSTAG)
    return max(1, (datum - heute).days)

def darf_suchen(stand):
    """Entscheidet, ob dieser Durchlauf suchen darf."""
    info = konto()
    rest = info["total_searches_left"]
    jetzt = dt.datetime.now(dt.timezone.utc)
    heute = jetzt.date()
    t = stand.get("heute", {})
    if t.get("datum") != str(heute):   # neuer Tag: Zähler auf null
        t = {"datum": str(heute), "suchen": 0}
    # Tagesbudget: alle restlichen Gratis-Suchen gleichmäßig auf die Tage verteilen
    t["limit"] = max(1, (rest + t["suchen"]) // tage_bis_erneuerung(info, heute))
    stand["heute"] = t
    print("Übrig:", rest, "Heute:", t["suchen"], "von", t["limit"])
    if rest < 2:
        if not t.get("gemeldet"):      # nur einmal am Tag melden
            push("Sonnen-Agent pausiert", "Gratis-Kontingent aufgebraucht. Weiter nach der Erneuerung.")
            t["gemeldet"] = True
        return False
    # Gleichmäßig über den Tag verteilen (ein Zeitfenster alle 3 Stunden)
    bisher_erlaubt = math.ceil(t["limit"] * (jetzt.hour // 3 + 1) / LAEUFE_PRO_TAG)
    return t["suchen"] < bisher_erlaubt

def speichern(stand):
    with open("deals.json", "w", encoding="utf-8") as f:
        json.dump(stand, f, ensure_ascii=False, indent=1)

def ein_ziel_pruefen(c, stand):
    """Prüft ein Ziel mit einem Termin: erst Flug, dann Hotel."""
    # Reihum Ziel, Termin und Dauer wählen
    # Eigener Zähler: übersprungene Läufe lassen so kein Ziel aus
    nr = stand.get("nr", int(os.environ.get("GITHUB_RUN_NUMBER", "0")))
    stand["nr"] = nr + 1
    z, a, d = len(c["ziele"]), len(c["abflug_in_tagen"]), len(c["reisetage"])
    ziel = c["ziele"][nr % z]
    hin = dt.date.today() + dt.timedelta(days=c["abflug_in_tagen"][(nr // z) % a])
    tage = c["reisetage"][(nr // (z * a)) % d]
    zurueck = hin + dt.timedelta(days=tage - 1)

    # Flug: stops=1 heißt bei Google "nur Direktflug"
    zeit = f'{c["uhrzeit_von"]},{c["uhrzeit_bis"]}'
    zeiten = f"{zeit},{zeit}"   # Abflug- und Ankunftsfenster
    fluege = suche({"engine": "google_flights", "departure_id": c["abflug"],
                    "arrival_id": ziel["code"], "outbound_date": hin, "return_date": zurueck,
                    "type": 1, "stops": 1, "outbound_times": zeiten, "return_times": zeiten})
    stand["heute"]["suchen"] += 1
    angebote = [f for f in fluege.get("best_flights", []) + fluege.get("other_flights", [])
                if f.get("price")]
    flug = min(angebote, key=lambda f: f["price"], default=None)
    print(ziel["ort"], hin, zurueck, "Flug:", flug and flug["price"], fluege.get("error", ""))

    # Hotel nur suchen, wenn der Flug allein nicht schon über dem Budget liegt
    if flug and flug["price"] <= c["budget_euro"]:
        hotels = suche({"engine": "google_hotels", "q": f'Hotels {ZENTREN.get(ziel["code"], [ziel["ort"]])[0]}',
                        "hotel_class": "3,4,5",   # ab 3 Sterne: meist eigenes Zimmer mit Bad
                        "check_in_date": hin, "check_out_date": zurueck,
                        "adults": 1, "rating": 8, "sort_by": 3})   # billigste zuerst
        stand["heute"]["suchen"] += 1
        passend = [h for h in hotels.get("properties", [])
                   if passt(h, ziel["code"])]
        hotel = min(passend, key=lambda h: h["total_rate"]["extracted_lowest"], default=None)
        if hotel:
            preis = flug["price"] + hotel["total_rate"]["extracted_lowest"]
            print("Hotel:", hotel["name"], "Gesamt:", preis)
            # Alle Infos und Links zu diesem Fund (nur seriöse Seiten)
            kennung = f'{ziel["code"]}-{hin}-{zurueck}'
            start = flug["flights"][0].get("departure_airport", {}).get("time", "")
            fund = {
                "id": kennung, "ort": ziel["ort"], "hin": str(hin), "zurueck": str(zurueck),
                "preis": preis, "flug": flug["price"], "airline": flug["flights"][0]["airline"],
                "abflug": start[-5:],   # Uhrzeit des Hinflugs
                "hotel": hotel["name"], "note": hotel.get("overall_rating"),
                "bewertungen": hotel.get("reviews"), "km": km_zum_zentrum(hotel, ziel["code"]),
                "flug_link": fluege["search_metadata"]["google_flights_url"],
                "hotel_link": "https://www.booking.com/searchresults.de.html?" + urllib.parse.urlencode(
                    {"ss": f'{hotel["name"]} {ziel["ort"]}', "checkin": hin,
                     "checkout": zurueck, "group_adults": 1}),
                "gefunden": str(dt.date.today()), "filter": 2}
            # Günstigsten Fund merken, auch über Budget
            b = stand.get("bester")
            gestern_alt = str(dt.date.today() - dt.timedelta(days=14))
            if (not b or "flug_link" not in b or preis < b["preis"]
                    or b["id"] == kennung or b["gefunden"] < gestern_alt):
                stand["bester"] = fund
            if preis <= c["budget_euro"]:
                deal = fund
                alt = next((x for x in stand["deals"] if x["id"] == deal["id"]), None)
                # Nur melden, wenn neu oder billiger
                if not alt or preis < alt["preis"]:
                    stand["deals"] = [x for x in stand["deals"] if x["id"] != deal["id"]] + [deal]
                    push(f'{ziel["ort"]} für {preis} €',
                         f'{hin:%d.%m.} bis {zurueck:%d.%m.}, {hotel["name"]}', deal["flug_link"])

    # Abgelaufene Angebote entfernen und speichern
    stand["deals"] = [x for x in stand["deals"] if x["hin"] > str(dt.date.today())]
    if stand.get("bester") and stand["bester"]["hin"] <= str(dt.date.today()):
        del stand["bester"]
    stand["geprueft"] = dt.datetime.now(dt.timezone.utc).isoformat()

def main():
    if os.environ.get("TEST") == "true":   # nur Test-Nachricht, kostet keine Suche
        push("Sonnen-Agent", "Test erfolgreich. Push funktioniert!")
        return
    with open("config.json", encoding="utf-8") as f:
        c = json.load(f)
    try:
        with open("deals.json", encoding="utf-8") as f:
            stand = json.load(f)
    except FileNotFoundError:
        stand = {"deals": []}

    # Alte Funde ohne die neuen Hotel-Filter verwerfen
    stand["deals"] = [x for x in stand["deals"] if "bewertungen" in x]
    if stand.get("bester", {}).get("filter") != 2:
        stand.pop("bester", None)

    # Verpasste Suchen nachholen: GitHub lässt manchmal Durchläufe aus
    for runde in range(MAX_PRO_LAUF):
        if not darf_suchen(stand):
            print("Genug gesucht für jetzt, der Rest wird aufgespart.")
            break
        ein_ziel_pruefen(c, stand)
    speichern(stand)

if __name__ == "__main__":
    main()
