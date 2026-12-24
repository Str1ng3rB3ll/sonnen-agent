# Sonnen-Agent: prüft pro Durchlauf EIN Ziel mit EINEM Termin (spart Gratis-Suchen).
import json, os, datetime as dt, urllib.parse, urllib.request

KEY = os.environ["SERPAPI_KEY"]       # geheimer Zugangsschlüssel (GitHub Secret)
TOPIC = os.environ["NTFY_TOPIC"]      # dein geheimer ntfy-Kanalname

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

    # Reihum Ziel, Termin und Dauer wählen
    nr = int(os.environ.get("GITHUB_RUN_NUMBER", "0"))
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
    angebote = [f for f in fluege.get("best_flights", []) + fluege.get("other_flights", [])
                if f.get("price")]
    flug = min(angebote, key=lambda f: f["price"], default=None)
    print(ziel["ort"], hin, zurueck, "Flug:", flug and flug["price"], fluege.get("error", ""))

    # Hotel nur suchen, wenn der Flug allein nicht schon über dem Budget liegt
    if flug and flug["price"] <= c["budget_euro"]:
        hotels = suche({"engine": "google_hotels", "q": f'Hotels {ziel["ort"]}',
                        "check_in_date": hin, "check_out_date": zurueck,
                        "adults": 1, "rating": 8, "sort_by": 3})   # ab 4,0 Sterne Bewertung, billigste zuerst
        passend = [h for h in hotels.get("properties", [])
                   if h.get("total_rate", {}).get("extracted_lowest")]
        hotel = min(passend, key=lambda h: h["total_rate"]["extracted_lowest"], default=None)
        if hotel:
            preis = flug["price"] + hotel["total_rate"]["extracted_lowest"]
            print("Hotel:", hotel["name"], "Gesamt:", preis)
            # Günstigsten Fund merken, auch über Budget
            kennung = f'{ziel["code"]}-{hin}-{zurueck}'
            b = stand.get("bester")
            gestern_alt = str(dt.date.today() - dt.timedelta(days=14))
            if not b or preis < b["preis"] or b["id"] == kennung or b["gefunden"] < gestern_alt:
                stand["bester"] = {"id": kennung, "ort": ziel["ort"], "hin": str(hin),
                                   "zurueck": str(zurueck), "preis": preis,
                                   "gefunden": str(dt.date.today())}
            if preis <= c["budget_euro"]:
                deal = {
                    "id": f'{ziel["code"]}-{hin}-{zurueck}', "ort": ziel["ort"],
                    "hin": str(hin), "zurueck": str(zurueck), "preis": preis,
                    "flug": flug["price"], "airline": flug["flights"][0]["airline"],
                    "hotel": hotel["name"], "note": hotel.get("overall_rating"),
                    # Nur Links zu seriösen Seiten
                    "flug_link": fluege["search_metadata"]["google_flights_url"],
                    "hotel_link": "https://www.booking.com/searchresults.de.html?" + urllib.parse.urlencode(
                        {"ss": f'{hotel["name"]} {ziel["ort"]}', "checkin": hin,
                         "checkout": zurueck, "group_adults": 1})}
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
    with open("deals.json", "w", encoding="utf-8") as f:
        json.dump(stand, f, ensure_ascii=False, indent=1)

if __name__ == "__main__":
    main()
