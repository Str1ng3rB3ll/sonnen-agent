# Sonnen-Agent, arbeitet in zwei Stufen:
# 1. Preis-Kalender: holt je Ziel und Reisedauer den Flugpreis für JEDEN Abflugtag (1 Suche).
# 2. Genaue Prüfung: die billigsten Termine werden mit Handgepäck und Hotel nachgerechnet.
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
# Unterkünfte mit diesen Wörtern im Namen fallen raus (oft Schlafsaal oder Gemeinschaftsbad)
KEIN_HOTEL = ("hostel", "surf", "backpack", "albergue", "dorm", "camp", "capsule", "kapsel", "coliving")

VORLAUF = 7              # frühestens in so vielen Tagen losfliegen
TAGE_VORAUS = 180        # so viele Tage im Voraus wird jeder Tag geprüft (höchstens 200)
MERKEN = 15              # so viele billigste Termine je Ziel und Reisedauer merken
NEU_PRUEFEN = 5          # denselben Termin erst nach so vielen Tagen erneut genau prüfen
GEPAECK_SCHAETZUNG = 70  # Handgepäck-Koffer hin und zurück, falls Google keine Gebühr kennt
HOTEL_SCHAETZUNG = 50    # Hotel pro Nacht, solange für ein Ziel noch kein echter Preis da ist
# Bei diesen Airlines kostet der Handgepäck-Koffer im billigsten Tarif meist extra
BILLIGFLIEGER = ("easyjet", "ryanair", "wizz", "eurowings", "vueling", "transavia", "condor",
                 "sundair", "norwegian", "volotea", "pegasus", "tuifly", "tui fly", "corendon",
                 "sunexpress", "air cairo", "smartwings")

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
            and not any(w in hotel["name"].lower() for w in KEIN_HOTEL)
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
MAX_PRO_LAUF = 6      # so viele Schritte höchstens in einem normalen Durchlauf
RESERVE = 60          # erster Komplett-Check nur, wenn danach noch so viele Suchen übrig sind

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
    if rest < 3:   # eine genaue Prüfung braucht 3 Suchen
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

def zaehle(stand):
    """Merkt sich jede verbrauchte Suche."""
    stand["heute"]["suchen"] += 1

def flugzeiten(c):
    """Zeitfenster für Abflug und Ankunft. Google zählt die letzte Stunde mit, daher minus 1."""
    fenster = f'{c["uhrzeit_von"]},{max(c["uhrzeit_von"], c["uhrzeit_bis"] - 1)}'
    return f"{fenster},{fenster}"

def alle_kalender(c):
    """Jede Kombination aus Ziel und Reisedauer hat einen eigenen Preis-Kalender."""
    return [(ziel, tage) for tage in c["reisetage"] for ziel in c["ziele"]]

def kalender_holen(c, stand, ziel, tage):
    """Stufe 1: Flugpreis für jeden Abflugtag, nur Direktflüge in deinen Uhrzeiten."""
    heute = dt.date.today()
    antwort = suche({"engine": "google_flights_calendar", "type": 1,
                     "departure_id": c["abflug"], "arrival_id": ziel["code"],
                     "date_range_start": heute + dt.timedelta(days=VORLAUF),
                     "date_range_end": heute + dt.timedelta(days=TAGE_VORAUS),
                     "round_trip_days": tage - 1, "stops": 1,
                     "outbound_times": flugzeiten(c), "return_times": flugzeiten(c)})
    zaehle(stand)
    preise = [p for p in antwort.get("prices", []) if p.get("price") and p.get("return_date")]
    preise.sort(key=lambda p: p["price"])
    stand["kalender"][f'{ziel["code"]}-{tage}'] = {
        "am": str(heute), "ort": ziel["ort"], "tage": tage, "anzahl": len(preise),
        "billigste": [{"hin": p["outbound_date"], "zurueck": p["return_date"], "preis": p["price"]}
                      for p in preise[:MERKEN]]}
    print("Kalender", ziel["ort"], tage, "Tage:", len(preise), "Flugtage, ab",
          preise[0]["price"] if preise else "-", antwort.get("error", ""))

def bester_termin(c, stand):
    """Sucht den Termin, der zusammen mit Hotel voraussichtlich am billigsten ist."""
    heute = dt.date.today()
    frisch = str(heute - dt.timedelta(days=NEU_PRUEFEN))
    auswahl = []
    for ziel, tage in alle_kalender(c):
        nacht = stand["hotelpreise"].get(ziel["code"], HOTEL_SCHAETZUNG)
        for p in stand["kalender"].get(f'{ziel["code"]}-{tage}', {}).get("billigste", []):
            kennung = f'{ziel["code"]}-{p["hin"]}-{p["zurueck"]}'
            alt = stand["geprueft_termine"].get(kennung)
            # Überspringen, wenn kürzlich geprüft und der Flug seitdem nicht billiger wurde
            if alt and alt["am"] > frisch and p["preis"] >= alt["kalender"]:
                continue
            if p["hin"] <= str(heute + dt.timedelta(days=2)) or p["preis"] > c["budget_euro"]:
                continue
            auswahl.append((p["preis"] + nacht * (tage - 1), kennung, ziel, tage, p))
    return min(auswahl, key=lambda a: a[:2])[2:] if auswahl else None

def flug_suchen(c, stand, ziel, p, koffer):
    """Billigster Direktflug an diesem Termin. koffer=1: Preis inklusive Handgepäck-Koffer."""
    antwort = suche({"engine": "google_flights", "departure_id": c["abflug"],
                     "arrival_id": ziel["code"], "outbound_date": p["hin"],
                     "return_date": p["zurueck"], "type": 1, "stops": 1, "bags": koffer,
                     "outbound_times": flugzeiten(c), "return_times": flugzeiten(c)})
    zaehle(stand)
    liste = [f for f in antwort.get("best_flights", []) + antwort.get("other_flights", [])
             if f.get("price")]
    return liste, antwort.get("search_metadata", {}).get("google_flights_url")

def flug_kennung(flug):
    """Erkennt denselben Flug in zwei Suchen wieder."""
    teil = flug["flights"][0]
    return teil.get("airline"), teil.get("departure_airport", {}).get("time")

def termin_pruefen(c, stand, ziel, tage, p):
    """Stufe 2: rechnet einen Termin mit Handgepäck und Hotel genau nach."""
    heute = dt.date.today()
    hin, zurueck = dt.date.fromisoformat(p["hin"]), dt.date.fromisoformat(p["zurueck"])
    naechte = (zurueck - hin).days
    kennung = f'{ziel["code"]}-{hin}-{zurueck}'
    stand["geprueft_termine"][kennung] = {"am": str(heute), "kalender": p["preis"]}

    mit_koffer, link = flug_suchen(c, stand, ziel, p, 1)
    if not mit_koffer:
        print("Kein Flug mehr:", kennung)
        return
    # Dieselbe Suche ohne Koffer zeigt, wie viel das Gepäck kostet
    ohne = {flug_kennung(f): f["price"] for f in flug_suchen(c, stand, ziel, p, 0)[0]}

    def gepaeck(f):
        """Kosten für den Handgepäck-Koffer: (Aufschlag auf den Preis, Kosten, geschätzt?)."""
        unterschied = f["price"] - ohne.get(flug_kennung(f), f["price"])
        airline = (f["flights"][0].get("airline") or "").lower()
        if unterschied <= 0 and any(b in airline for b in BILLIGFLIEGER):
            return GEPAECK_SCHAETZUNG, GEPAECK_SCHAETZUNG, True
        return 0, max(0, unterschied), False

    flug = min(mit_koffer, key=lambda f: f["price"] + gepaeck(f)[0])
    aufschlag, koffer, geschaetzt = gepaeck(flug)
    flugpreis = flug["price"] + aufschlag
    print(ziel["ort"], hin, zurueck, "Flug mit Gepäck:", flugpreis, "davon Gepäck:", koffer)
    if flugpreis > c["budget_euro"]:
        return

    hotels = suche({"engine": "google_hotels",
                    "q": f'Hotels {ZENTREN.get(ziel["code"], [ziel["ort"]])[0]}',
                    "hotel_class": "3,4,5",   # ab 3 Sterne: meist eigenes Zimmer mit Bad
                    "check_in_date": hin, "check_out_date": zurueck,
                    "adults": 1, "rating": 8, "sort_by": 3})   # billigste zuerst
    zaehle(stand)
    passend = [h for h in hotels.get("properties", []) if passt(h, ziel["code"])]
    hotel = min(passend, key=lambda h: h["total_rate"]["extracted_lowest"], default=None)
    if not hotel:
        print("Kein passendes Hotel")
        return
    hotelpreis = hotel["total_rate"]["extracted_lowest"]
    stand["hotelpreise"][ziel["code"]] = round(hotelpreis / naechte)   # für bessere Schätzungen
    preis = flugpreis + hotelpreis
    print("Hotel:", hotel["name"], "Gesamt:", preis)

    start = flug["flights"][0].get("departure_airport", {}).get("time", "")
    fund = {
        "id": kennung, "ort": ziel["ort"], "hin": str(hin), "zurueck": str(zurueck),
        "preis": preis, "flug": flugpreis - koffer, "gepaeck": koffer,
        "gepaeck_geschaetzt": geschaetzt, "hotelpreis": hotelpreis,
        "airline": flug["flights"][0]["airline"], "abflug": start[-5:],
        "hotel": hotel["name"], "note": hotel.get("overall_rating"),
        "bewertungen": hotel.get("reviews"), "km": km_zum_zentrum(hotel, ziel["code"]),
        "flug_link": link,
        "hotel_link": "https://www.booking.com/searchresults.de.html?" + urllib.parse.urlencode(
            {"ss": f'{hotel["name"]} {ziel["ort"]}', "checkin": hin,
             "checkout": zurueck, "group_adults": 1}),
        "gefunden": str(heute), "filter": 3}
    alt = next((x for x in stand["deals"] if x["id"] == kennung), None)
    stand["deals"] = [x for x in stand["deals"] if x["id"] != kennung]
    # Günstigsten Fund merken, auch über Budget
    b = stand.get("bester")
    if (not b or preis <= b["preis"] or b["id"] == kennung
            or b["gefunden"] < str(heute - dt.timedelta(days=NEU_PRUEFEN))):
        stand["bester"] = fund
    if preis <= c["budget_euro"]:
        # Nur melden, wenn es das bisher billigste Angebot für dieses Ziel ist
        andere = [x["preis"] for x in stand["deals"] if x["ort"] == ziel["ort"]]
        stand["deals"] = sorted(stand["deals"] + [fund], key=lambda x: x["preis"])[:8]
        if preis < min(andere + ([alt["preis"]] if alt else []), default=preis + 1):
            push(f'{ziel["ort"]} für {preis} €',
                 f'{hin:%d.%m.} bis {zurueck:%d.%m.} mit Handgepäck, {hotel["name"]}', link)

def naechster_schritt(c, stand):
    """Entscheidet: Kalender auffrischen oder einen Termin genau prüfen?"""
    heute = dt.date.today()
    alle = alle_kalender(c)
    abstand = max(4, math.ceil(len(alle) / 3.75))   # so oft (Tage) wird jeder Kalender neu geholt
    faellig = [(stand["kalender"].get(f'{z["code"]}-{t}', {}).get("am", ""), i)
               for i, (z, t) in enumerate(alle)]
    faellig = [x for x in faellig if x[0] <= str(heute - dt.timedelta(days=abstand))]
    termin = bester_termin(c, stand)
    stand["nr"] = stand.get("nr", 0) + 1
    # Fehlende Kalender zuerst, danach abwechselnd
    if faellig and (min(faellig)[0] == "" or not termin or stand["nr"] % 2):
        kalender_holen(c, stand, *alle[min(faellig)[1]])
    elif termin:
        termin_pruefen(c, stand, *termin)
    else:
        return False
    return True

def aufraeumen(c, stand):
    """Löscht Vergangenes und Kalender von abgewählten Zielen."""
    heute = dt.date.today()
    gueltig = {f'{z["code"]}-{t}' for z, t in alle_kalender(c)}
    stand["kalender"] = {k: v for k, v in stand["kalender"].items() if k in gueltig}
    grenze = str(heute - dt.timedelta(days=NEU_PRUEFEN))
    stand["geprueft_termine"] = {k: v for k, v in stand["geprueft_termine"].items()
                                 if v["am"] > grenze}
    # Angebote älter als 14 Tage sind nicht mehr verlässlich
    alt = str(heute - dt.timedelta(days=14))
    stand["deals"] = [x for x in stand["deals"] if x["hin"] > str(heute) and x["gefunden"] > alt]
    if stand.get("bester") and stand["bester"]["hin"] <= str(heute):
        del stand["bester"]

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
    for feld in ("kalender", "hotelpreise", "geprueft_termine"):
        stand.setdefault(feld, {})
    # Alte Funde ohne Gepäck und mit altem Hotel-Filter verwerfen
    stand["deals"] = [x for x in stand["deals"] if x.get("filter") == 3]
    if stand.get("bester", {}).get("filter") != 3:
        stand.pop("bester", None)
    aufraeumen(c, stand)

    # Erster Komplett-Check: fehlende Kalender sofort holen und die 3 besten Termine prüfen
    fehlend = [x for x in alle_kalender(c)
               if f'{x[0]["code"]}-{x[1]}' not in stand["kalender"]]
    erlaubt = darf_suchen(stand)   # setzt auch das Tagesbudget
    if fehlend and konto()["total_searches_left"] - len(fehlend) - 9 >= RESERVE:
        for ziel, tage in fehlend:
            kalender_holen(c, stand, ziel, tage)
        for _ in range(3):
            termin = bester_termin(c, stand)
            if termin:
                termin_pruefen(c, stand, *termin)
        stand["geprueft"] = dt.datetime.now(dt.timezone.utc).isoformat()
    elif erlaubt:
        # Verpasste Suchen nachholen: GitHub lässt manchmal Durchläufe aus
        for _ in range(MAX_PRO_LAUF):
            if not naechster_schritt(c, stand):
                break
            stand["geprueft"] = dt.datetime.now(dt.timezone.utc).isoformat()
            if not darf_suchen(stand):
                break
    else:
        print("Genug gesucht für jetzt, der Rest wird aufgespart.")
    speichern(stand)

if __name__ == "__main__":
    main()
