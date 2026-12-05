"""Prepare the data for our evening classroom project.

Run python umn_data.py with one of these commands:
    meters      download and combine the UMN meter readings
    weather     download hourly weather
    schedule    read the saved schedule PDFs
    enrollment  read the saved TwoStop pages
    combine     make data/analysis_hourly.csv
    step2       make the Fall 2026 room and schedule inputs

The README has the steps and the files you need.
"""


from collections import defaultdict, namedtuple
import csv
import glob
import gzip
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import requests

# Settings

START = "2024-09-01"
END = "2026-11-29"
CONTACT = "schwi485@umn.edu"   # sent with every request so the U knows who is downloading
ROOMS_FILE = "data/rooms.csv"  # Room Search classrooms, with the meter building id of each room

METERS_URL = "https://meters.energy.umn.edu/dashboards/"
WEATHER_URL = "https://archive-api.open-meteo.com/v1/archive"
HEADERS = {"User-Agent": "UMN IE 5533 student project (contact: " + CONTACT + ")"}

# How to convert each utility to kBTU (same numbers the dashboard uses)
KBTU = {"elec": 3.412, "solar": 3.412, "steam": 1.112, "cw": 12.0}
UNITS = {"elec": "elec_kw", "solar": "solar_kw", "steam": "steam_lb_per_hr", "cw": "cw_tons"}


# CSV and time helpers

def read_gz(path):
    with gzip.open(path, "rt") as f:
        return json.load(f)


def read_csv(path):
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def write_csv(path, columns, rows):
    with open(path, "w", newline="") as f:
        writer = csv.DictWriter(f, columns, lineterminator="\n", extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


TIMES = {}


def to_time(text):
    if text not in TIMES:
        TIMES[text] = datetime.fromisoformat(text)
    return TIMES[text]


# Meter readings

# Which lists in the dashboard's building data hold which meters (found in the dashboard's JavaScript).
#  - "add" meters get added up. "deduct" meters measure energy passed on to another building, so they get subtracted.
#  - Electricity comes from the "scada" API, steam and chilled water from the "modbus" API.
#  - "Consum" meters are running totals (like a car's odometer) instead of a rate. The dashboard only uses
#    them when a building has no regular steam/chilled water meter, and so do we.
METER_LISTS = [
    ["elecIDs", "elec", "add", "scada"],
    ["elecDeductions", "elec", "deduct", "scada"],
    ["solarIDs", "solar", "add", "scada"],
    ["steamIDs", "steam", "add", "modbus"],
    ["steamDeductions", "steam", "deduct", "modbus"],
    ["cwIDs", "cw", "add", "modbus"],
    ["cwDeductions", "cw", "deduct", "modbus"],
    ["steamConsumIDs", "steam", "add", "modbus"],
    ["steamConsumDeductions", "steam", "deduct", "modbus"],
    ["cwConsumIDs", "cw", "add", "modbus"],
    ["cwConsumDeductions", "cw", "deduct", "modbus"],
]


def get_meter_list():
    path = "data/raw/buildingdata.json"   # delete this file to download the building list again
    if not os.path.exists(path):
        os.makedirs("data/raw", exist_ok=True)
        r = requests.get(METERS_URL + "api/buildingdata", headers=HEADERS, timeout=180)
        buildings = r.json()
        with open(path, "w") as f:
            json.dump(buildings, f)
    else:
        with open(path) as f:
            buildings = json.load(f)

    meters = []
    for b in buildings:
        for field, resource, role, api in METER_LISTS:
            is_counter = "Consum" in field
            if is_counter and b.get(resource + "IDs"):
                continue   # the building has a regular meter for this, so skip the running total
            for meter in b.get(field) or []:
                # some ids come with a multiplier, like "001-CW-R01*0.5"
                parts = meter.split("*")
                scale = 1.0
                if len(parts) > 1 and parts[1].replace(".", "", 1).isdigit():
                    scale = float(parts[1])
                meters.append({"building_id": str(b["id"]), "building_name": b["name"], "resource": resource,
                               "role": role, "api": api, "is_counter": is_counter,
                               "meter_id": parts[0].strip(), "scale": scale})
    write_csv("data/raw/meters.csv", ["building_id", "building_name", "resource", "role", "api", "is_counter",
                                  "meter_id", "scale"], meters)

    rows = []
    columns = {}
    for b in buildings:
        row = {key: value for key, value in b.items() if not isinstance(value, (list, dict))}
        rows.append(row)
        columns.update(row)
    write_csv("data/raw/buildings.csv", list(columns), rows)

    wanted = {room["meter_bldg_id"] for room in read_csv(ROOMS_FILE)} - {""}
    return [m for m in meters if m["building_id"] in wanted]


def download_history(meters):
    have = defaultdict(set)
    for path in glob.glob("data/raw/history/*/*.json.gz"):
        saved = read_gz(path)
        have[saved["api"], saved["start"], saved["end"]].update(saved["ids"])

    start = datetime.fromisoformat(START).date()
    last_day = datetime.fromisoformat(END).date()
    while start <= last_day:
        end = min(start + timedelta(days=30), last_day)
        for api in ["scada", "modbus"]:
            ids = {m["meter_id"] for m in meters if m["api"] == api}
            missing = sorted(ids - have[api, str(start), str(end)])
            for i in range(0, len(missing), 20):
                download_batch(api, missing[i:i + 20], start, end)
        start = end + timedelta(days=1)


def download_batch(api, ids, start, end):
    time.sleep(2)   # be polite to the server
    url = METERS_URL + "api/gethistory/"
    if api == "scada":
        url += "scada/demand"
        id_key = "trid"
    else:
        url += "modbus"
        id_key = "meterId"
    params = [(id_key, meter_id) for meter_id in ids]
    params += [("startTime", f"{start}T00:00:00"), ("endTime", f"{end}T23:59:00"),
               ("frequencyMin", "60")]
    try:
        r = requests.get(url, params=params, headers=HEADERS, timeout=180)
        r.raise_for_status()
    except requests.RequestException as e:
        print("  " + api, start, "to", end, "failed:", e, "- run again later to retry")
        return

    folder = "data/raw/history/" + api
    os.makedirs(folder, exist_ok=True)
    n = 0
    while os.path.exists(f"{folder}/{start}_{end}_{n}.json.gz"):
        n += 1
    response = r.json()
    with gzip.open(f"{folder}/{start}_{end}_{n}.json.gz", "wt") as f:
        json.dump({"api": api, "start": str(start), "end": str(end), "ids": ids, "response": response}, f)
    print("  " + api, start, "to", end, ": got", len(response), "of", len(ids), "meters")


def meter_hours(readings, is_counter):
    times = sorted(readings)
    if is_counter:
        # Divide the change in the running total by the time between readings.
        rates = {}
        for t, next_time in zip(times, times[1:]):
            if readings[t] is None or readings[next_time] is None:
                continue
            change = readings[next_time] - readings[t]
            hours = (to_time(next_time) - to_time(t)).total_seconds() / 3600
            if change >= 0 and hours <= 2:
                rates[t] = change / hours
        readings = rates

    sums, counts = defaultdict(float), defaultdict(int)
    for t in times:
        value = readings.get(t)
        if value is not None:
            hour = t[:13] + ":00:00"
            sums[hour] += value
            counts[hour] += 1
    hourly = {hour: sums[hour] / counts[hour] for hour in sums}

    if len(hourly) > 100:
        p99 = sorted(hourly.values())[int(len(hourly) * 0.99)]
        if p99 > 0:
            for hour, value in list(hourly.items()):
                if value > 10 * p99:
                    del hourly[hour]

    # Fill gaps of up to 3 hours using the readings at both ends.
    hours = sorted(hourly)
    for first, last in zip(hours, hours[1:]):
        before, after = to_time(first), to_time(last)
        gap = int((after - before).total_seconds() / 3600) - 1
        if 1 <= gap <= 3:
            slope = (hourly[last] - hourly[first]) / (gap + 1)
            for k in range(1, gap + 1):
                hour = (before + timedelta(hours=k)).strftime("%Y-%m-%dT%H:00:00")
                hourly[hour] = slope * k + hourly[first]
    return hourly


def build_hourly_table(meters):
    wanted = {m["meter_id"] for m in meters}
    counters = {m["meter_id"] for m in meters if m["is_counter"]}
    readings = defaultdict(dict)
    for path in glob.glob("data/raw/history/*/*.json.gz"):
        for meter in read_gz(path)["response"]:
            meter_id = meter["Id"]
            if meter_id not in wanted or not meter["Values"]:
                continue
            values = readings[meter_id]
            for reading in meter["Values"]:
                t = sys.intern(reading["t"])
                if t not in values:
                    v = reading["v"]
                    values[t] = float(v) if reading["q"] == 0 and v is not None else None

    hourly = {}
    for meter_id in sorted(readings):
        hours = meter_hours(readings.pop(meter_id), meter_id in counters)
        if hours:
            hourly[meter_id] = hours
    never = wanted - hourly.keys()
    if never:
        print("Ignoring meters that never reported:", ", ".join(sorted(never)))

    last_hour = {meter_id: max(hours) for meter_id, hours in hourly.items()}
    cutoff = to_time(max(last_hour.values())) - timedelta(days=7)
    stopped = {}
    for meter_id, hour in last_hour.items():
        if to_time(hour) < cutoff:
            stopped[meter_id] = hour
            print("Meter", meter_id, "stopped reporting after", hour.replace("T", " "))

    buildings = defaultdict(list)
    for m in meters:
        if m["meter_id"] in hourly:
            buildings[m["building_id"]].append(m)
    resources = sorted({m["resource"] for links in buildings.values() for m in links})
    columns = ["building_id", "building_name", "hour"]
    columns += [UNITS[r] for r in resources] + [r + "_complete" for r in resources]
    columns += ["total_kbtu", "all_complete"]

    n_rows, coverage = 0, {}
    with open("data/raw/building_hourly.csv", "w", newline="") as f:
        writer = csv.DictWriter(f, columns, lineterminator="\n")
        writer.writeheader()
        for building, links in sorted(buildings.items()):
            links.sort(key=lambda m: m["meter_id"])
            by_resource = defaultdict(list)
            for m in links:
                by_resource[m["resource"]].append(m)

            totals = {}
            for resource, group in by_resource.items():
                meter_ids = {m["meter_id"] for m in group}
                hours = set()
                for meter_id in meter_ids:
                    hours.update(hourly[meter_id])

                totals[resource] = {}
                for hour in hours:
                    value, reported = 0.0, set()
                    for m in group:
                        reading = hourly[m["meter_id"]].get(hour)
                        if reading is not None:
                            reading *= m["scale"]
                            if m["role"] == "deduct":
                                reading *= -1
                            value += reading
                            reported.add(m["meter_id"])
                    # Meters that went silent stop counting after their last reading.
                    expected = sum(m not in stopped or hour <= stopped[m] for m in meter_ids)
                    totals[resource][hour] = (max(value, 0.0), len(reported) == expected)

            all_hours = set()
            for hours in totals.values():
                all_hours.update(hours)
            daily = defaultdict(lambda: [0, 0])
            for hour in sorted(all_hours):
                row = {"building_id": building, "building_name": links[0]["building_name"],
                       "hour": hour.replace("T", " ")}
                complete = 0
                total = 0.0
                for resource in KBTU:
                    if resource in totals and hour in totals[resource]:
                        value, reported = totals[resource][hour]
                        row[UNITS[resource]] = value
                        row[resource + "_complete"] = reported
                        complete += reported
                        total += value * KBTU[resource]
                row["total_kbtu"] = total
                row["all_complete"] = complete == len(totals)
                writer.writerow(row)
                n_rows += 1
                daily[hour[:10]][0] += row["all_complete"]
                daily[hour[:10]][1] += 1
            coverage[building] = coverage_numbers(daily, min(all_hours), max(all_hours))

    print("Saved", n_rows, "building-hours to data/raw/building_hourly.csv")
    save_coverage(coverage)


def coverage_numbers(daily, first, last):
    days = sorted(daily)
    shares = [daily[day][0] / daily[day][1] for day in days]
    # "complete since" = the earliest day from which the rest of the data is at least 95% complete
    since = None
    total = 0.0
    for i in range(len(days) - 1, -1, -1):
        total += shares[i]
        if total / (len(days) - i) >= 0.95:
            since = days[i]
    return {"data_first": first.replace("T", " "), "data_last": last.replace("T", " "),
            "pct_complete": round(sum(shares) / len(shares) * 100, 1), "complete_since": since}


def save_coverage(coverage):
    new_columns = ["data_first", "data_last", "pct_complete", "complete_since"]
    path = "data/raw/buildings.csv"
    with open(path, newline="") as f:
        reader = csv.DictReader(f)
        columns = [c for c in reader.fieldnames if c not in new_columns]
        rows = list(reader)
    low = []
    for row in rows:
        for c in new_columns:
            row[c] = coverage.get(row["id"], {}).get(c)
        if row["pct_complete"] is not None and row["pct_complete"] < 95:
            low.append(row)
    write_csv(path, columns + new_columns, rows)
    print("Buildings under 95% complete (see data/raw/buildings.csv):")
    for row in sorted(low, key=lambda row: row["pct_complete"]):
        print("  ", row["id"], row["name"], row["pct_complete"], "complete since", row["complete_since"])


# Weather

def get_weather():
    params = {"latitude": 44.974, "longitude": -93.232,   # Minneapolis East Bank
              "start_date": START, "end_date": END, "timezone": "America/Chicago",
              "hourly": "temperature_2m,relative_humidity_2m,dew_point_2m,wind_speed_10m,"
                        "shortwave_radiation,cloud_cover,precipitation",
              "temperature_unit": "fahrenheit", "wind_speed_unit": "mph", "precipitation_unit": "inch"}
    r = requests.get(WEATHER_URL, params=params, timeout=120)
    r.raise_for_status()
    data = r.json()["hourly"]
    columns = ["hour"] + [key for key in data if key != "time"]
    rows = []
    for i in range(len(data["time"])):
        row = {"hour": data["time"][i].replace("T", " ") + ":00"}   # "2024-09-01T00:00" -> "2024-09-01 00:00:00"
        for key in columns[1:]:
            row[key] = data[key][i]
        rows.append(row)
    write_csv("data/raw/weather_hourly.csv", columns, rows)
    print("Saved", len(rows), "hours to data/raw/weather_hourly.csv")


# Class schedules

# Schedule PDF building names that don't match rooms.csv, with their meter building id ("" = no meter).
BUILDING_IDS = {
    "Carlson School of Mgmt": "249", "Hubert H. Humphrey School": "216", "Civil Engineering Bldg": "156",
    "Regis Center for Art": "241", "Phillips-Wangenstn Bldg": "144", "Phillips-Wangensteen": "144",
    "Moos Health Sci Tower": "142", "Armory Building": "11", "Biological Sciences Ctr": "411",
    "Biological Science Ctr": "411", "Lrng & Environmental Sci": "426", "Mayo Bldg & Additions": "74",
    "Mayo Bldg": "74", "Health Sciences Edu Ctr": "145", "Health Sci Ed Ctr": "145",
    "Health Sciences Ed Ctr": "145", "Health Sciences Edu": "145", "Molecular Cellular Biol": "186",
    "Barbara Barker Ctr Dance": "247", "Biosystems & Ag Eng Bldg": "334", "Andrew Boss Laboratory": "413",
    "Bruininks Hal": "299", "Food Science & Nutrition": "381", "10 Church Street SE": "61",
    "Nils Hasselmo Hall": "178", "Social Sciences Building": "202", "Animal Science / Vet Med": "416",
    "Child Dev Lab School": "173", "Bierman Field Athl Bldg": "139", "Weaver-Densford Hall": "147",
    "Mondale Hall": "211", "Rapson Hall": "112", "Mechanical Engineering": "265", "Veterinary Science": "374",
    "Rarig Center Studio": "209", "Walter Library": "42", "Walter W Heller Hall": "201", "Skok Hall": "437",
    "Coffey Hall": "322", "Jones Hall": "17", "Education Sciences Bldg": "41", "Physics & Nanotechnology": "155",
    "Coffman Memorial Union": "64", "University Rec Center": "169", "U Of M Fieldhouse": "67",
    "U Of M Field House": "67", "U of M Fieldhouse": "67", "U of M Fieldhouse Track": "67",
    "Cargill Building": "439", "1425 University Ave": "127", "Ridder Arena/Baseline": "181",
    "University Aquatic Center": "167", "Kaufert Laboratory": "", "Plant Growth Facility": "",
    "Univ Ofc Plaza": "", "Huntington Bank Stad": "", "Hunting Bank Stad Room": "", "Two Discovery Square": "",
}
DAYS = ["M", "T", "W", "Th", "F", "Sa", "Su"]
SCHEDULE_COLUMNS = ["term", "subject", "catalog_nbr", "title", "class_nbr", "section", "component", "mode",
                    "instructors", "credits", "days", "start", "end", "location", "location_type", "building_pdf",
                    "room", "M", "T", "W", "Th", "F", "Sa", "Su", "meter_bldg_id", "meter_bldg_name",
                    "classroom_type", "capacity", "meeting_key"]


def pdf_to_lines(path):
    from pypdf import PdfReader
    pages = [page.extract_text() for page in PdfReader(path).pages]
    text = "\n".join(page for page in pages if page)
    term = re.search(r"Twin Cities Campus\s+(Fall|Spring|Summer),?\s+(\d{4})", text)
    lines = []
    for line in text.split("\n"):
        line = " ".join(line.split())   # squash extra spaces
        if line == "" or line == "Schedule." or line.isdigit():
            continue
        if line.startswith("University of Minnesota - Class Schedule"):
            continue
        if line.startswith("This information is accurate as of") or line.startswith("Class Schedule at https"):
            continue
        lines.append(line)
    return lines, term.group(1) + " " + term.group(2)


def find_sections(lines):
    # Sections start with a class number and finish with the credits.
    found = []
    subject = None
    course = None
    title = ""
    reading_title = False
    current = None   # lines of the section we're in the middle of
    for line in lines:
        if re.match(r"^\d{5} \S+ [A-Z]{3},", line):   # a new section starts
            if current:
                found.append([subject, course, title, " ".join(current)])
            current = [line]
            reading_title = False
        elif current and not " ".join(current).endswith("cr."):   # the section continues on this line
            current.append(line)
        else:
            if current:
                found.append([subject, course, title, " ".join(current)])
                current = None
            subject_match = re.match(r"^(.*?)\s*\(([A-Z][A-Z&]{1,5})\)$", line)
            course_match = re.match(r"^(\d{4}[A-Z]{0,2}) (.+)$", line)
            if subject_match:
                subject = subject_match.group(2)
                course = None
                title = ""
            elif course_match:
                course = course_match.group(1)
                title = course_match.group(2)
                reading_title = True
            elif reading_title and not line.startswith("("):   # long titles wrap onto the next line
                title = title + " " + line
            else:
                reading_title = False
    if current:
        found.append([subject, course, title, " ".join(current)])
    return found


def parse_section(text):
    first = re.match(r"^(\d{5}) (\S+) ([A-Z]{3}),", text)
    body = text.split(",", 1)[1].strip()
    credits = re.search(r";\s*([\d.]+(?:\s*-\s*[\d.]+)?)\s*cr\.$", body)
    if credits:
        body = body[:credits.start()]
    meetings_part, _, instructors = body.partition(";")
    pieces = [piece.strip() for piece in meetings_part.split(",")]
    meetings = []
    i = 0
    while i < len(pieces) - 1:
        time_match = re.match(r"^(\d\d:\d\d)-(\d\d:\d\d)\s*([A-Za-z]*)$", pieces[i])
        if time_match:
            location = pieces[i + 1] if i + 1 < len(pieces) - 1 else ""
            meetings.append([*time_match.groups(), location])
            i += 2
        else:
            if len(meetings) > 0:   # a location name that had a comma in it
                meetings[-1][3] = meetings[-1][3] + ", " + pieces[i]
            i += 1
    info = {"class_nbr": first.group(1), "section": first.group(2), "component": first.group(3),
            "mode": pieces[-1], "instructors": instructors.strip(" ;"), "credits": None}
    if credits:
        info["credits"] = credits.group(1).replace(" ", "")
    return info, meetings


def split_location(location):
    # For example: Health Sciences Edu Ctr 3-110.
    low = location.lower()
    if location == "":
        return ["none", "", ""]
    if low == "no room required" or low == "no print":
        return ["no room", "", ""]
    if low == "twin cities remote" or low == "blended" or low.startswith("online"):
        return ["remote", "", ""]
    if "tba" in low.split():
        return ["TBA", "", ""]
    words = location.split(" ")
    for i in range(len(words) - 1, 0, -1):
        if any(ch.isdigit() for ch in words[i]):
            return ["room", " ".join(words[:i]), " ".join(words[i:])]
    for name in sorted(BUILDING_IDS, key=len, reverse=True):   # rooms without a number, like "... Auditori"
        if location.startswith(name + " "):
            return ["room", name, location[len(name) + 1:]]
    return ["room", location, ""]


def simple_name(name):
    name = name.lower().replace("&", " and ")
    return re.sub(r"[^a-z0-9]+", " ", name).strip()


def parse_schedules():
    # building name -> meter building id: from rooms.csv, then the dashboard's names, then BUILDING_IDS
    ids = {}
    names = {}
    room_info = {}   # (meter building id, ROOM) -> [classroom type, capacity]
    for r in read_csv(ROOMS_FILE):
        names[r["meter_bldg_id"]] = r["meter_bldg_name"]
        if r["meter_bldg_id"] != "":
            ids[simple_name(r["building"])] = r["meter_bldg_id"]
            room_info[(r["meter_bldg_id"], r["room"].upper().strip())] = [r["classroom_type"], r["capacity"]]
    if os.path.exists("data/raw/buildings.csv"):
        for b in read_csv("data/raw/buildings.csv"):
            ids.setdefault(simple_name(b["name"]), b["id"])
            names.setdefault(b["id"], b["name"])
    for name in BUILDING_IDS:
        ids[simple_name(name)] = BUILDING_IDS[name]

    rows = []
    for pdf in sorted(glob.glob("data/schedule_pdfs/*.pdf")):
        lines, term = pdf_to_lines(pdf)
        term_rows = []
        for subject, course, title, text in find_sections(lines):
            info, meetings = parse_section(text)
            if len(meetings) == 0:
                meetings = [["", "", "", ""]]   # online / independent study: keep the section, no meeting
            for start, end, days, location in meetings:
                if start == "00:00" and end == "00:00":
                    start = ""
                    end = ""
                row = dict(info, term=term, subject=subject, catalog_nbr=course, title=title,
                           days=days, start=start, end=end, location=location)
                row["location_type"], row["building_pdf"], row["room"] = split_location(location)

                # one True/False column per weekday ("Th" contains "T", so split the days properly)
                day_list = re.findall(r"Th|Sa|Su|M|T|W|F", days)
                for d in DAYS:
                    row[d] = d in day_list

                meter_id = ids.get(simple_name(row["building_pdf"])) or None
                if meter_id == "241" and row["room"].upper().startswith("W"):
                    meter_id = "242"   # Regis Center rooms starting with W are in Regis West
                row["meter_bldg_id"] = meter_id
                if meter_id is not None:
                    row["meter_bldg_name"] = names.get(meter_id)

                # room type and capacity from rooms.csv (the PDF cuts "Auditorium" off at "Auditori")
                room_key = row["room"].upper().strip()
                if room_key == "AUDITORI":
                    room_key = "AUDITORIUM"
                row["classroom_type"], row["capacity"] = room_info.get((meter_id, room_key), ("", ""))

                # cross-listed sections meet together in one room; count each meeting_key once
                # when measuring room use
                row["meeting_key"] = ""
                if row["location_type"] == "room" and start != "":
                    row["meeting_key"] = row["building_pdf"] + "|" + row["room"] + "|" + days + "|" + start + "-" + end
                term_rows.append(row)
        rows += term_rows

        # short summary for this term
        sections = set()
        in_person = 0
        matched = 0
        not_matched = {}
        for row in term_rows:
            sections.add(row["class_nbr"])
            if row["meeting_key"] != "":
                in_person += 1
                if row["meter_bldg_id"] is not None:
                    matched += 1
                else:
                    not_matched[row["building_pdf"]] = not_matched.get(row["building_pdf"], 0) + 1
        print(term + ":", len(sections), "sections,", in_person, "in-person meetings,",
              round(matched / in_person * 100, 1), "% matched to a meter building")
        print("  not matched:", ", ".join(sorted(not_matched, key=not_matched.get, reverse=True)[:8]))

    write_csv("data/schedules.csv", SCHEDULE_COLUMNS, rows)
    print("Saved", len(rows), "rows to data/schedules.csv")


# Enrollment

ENROLLMENT_COLUMNS = ["term", "subject", "catalog_nbr", "section", "class_nbr", "component", "enrolled", "cap",
                      "closed", "remote", "meets_with", "schedule"]
# a meeting time on TwoStop looks like "06:10 PM-08:00 PM M Mechanical Engineering 212"
# (the dash between the times is a special non-breaking dash, so allow a few kinds)
TWOSTOP_TIME = r"^\d{1,2}:\d{2} [AP]M\s*[‑–—-]\s*\d{1,2}:\d{2} [AP]M "


def parse_enrollment():
    found, saved = {}, set()
    files = sorted(glob.glob("data/twostop/*.txt"))
    for path in files:
        with open(path, encoding="utf-8") as f:
            text = f.read().replace("\u00a0", " ")
        header = re.search(r"Search Results for (\S+) in (\w+) (\d{4})", text)
        if header is None:
            print("  skipped, not a TwoStop results page:", path)
            continue
        term = header.group(2).capitalize() + " " + header.group(3)   # e.g. "Fall 2026"
        saved.add((term, header.group(1)))

        course = None    # [subject, catalog number] of the course we're reading
        section = None   # the section we're reading, until we reach its "enrolled/cap" line
        for line in text[header.end():].split("\n"):
            line = line.rstrip("\r")
            course_match = re.match(r"^([A-Z][A-Z&]{1,5}) (\d{4}[A-Z]{0,2}) [–—-] ", line.strip())
            section_match = re.match(r"^(\d+) \((\d+)\)", line.strip())         # "1 (25823)"
            count_match = re.match(r"^(\d+)/(\d+)( \(closed\))?$", line.strip())  # "71/100" or "35/35 (closed)"
            if course_match:
                course = [course_match.group(1), course_match.group(2)]
                section = None
            elif section_match and course:
                section = {"term": term, "subject": course[0], "catalog_nbr": course[1],
                           "section": section_match.group(1), "class_nbr": section_match.group(2)}
                cells = line.split("\t")[1:]
            elif count_match and section:
                # end of this section: pick out the parts we want from its cells
                component = ""
                meets_with = ""
                times = []
                for cell in cells:
                    cell = cell.strip()
                    if component == "" and " cr" in cell:
                        component = cell.split(";")[0]          # "Lecture; 4 cr; A-F only" -> "Lecture"
                    elif cell.startswith("Meets with"):
                        meets_with = cell[len("Meets with"):].strip()
                    elif re.match(TWOSTOP_TIME, cell):
                        times.append(cell)
                schedule = " | ".join(times)
                found[term, section["class_nbr"]] = dict(
                    section, component=component, enrolled=int(count_match.group(1)), cap=int(count_match.group(2)),
                    closed=count_match.group(3) is not None, remote="Remote" in schedule,
                    meets_with=meets_with, schedule=schedule)
                section = None
            elif section:
                cells += line.split("\t")

    rows = [found[key] for key in sorted(found)]
    write_csv("data/enrollment.csv", ENROLLMENT_COLUMNS, rows)
    print("Saved", len(rows), "sections from", len(files), "saved page files to data/enrollment.csv")

    # To-do list: evening classes (5 p.m. or later) in General Purpose rooms that don't have enrollment yet.
    # These are the sections we might move, so they're the ones that need enrollment.
    if not os.path.exists("data/schedules.csv"):
        print("Run 'python umn_data.py schedule' first to see which subjects still need saving.")
        return
    evening = defaultdict(dict)
    for r in read_csv("data/schedules.csv"):
        if r["classroom_type"] == "General Purpose Classroom" and r["start"] >= "17:00":
            evening[r["term"]][r["class_nbr"]] = r["subject"]
    for term in sorted(evening):
        missing = {}   # subject -> number of evening sections without enrollment (page not saved yet)
        gone = []      # sections whose page is saved but that aren't on it (cancelled or changed after the PDF)
        for class_nbr in evening[term]:
            if (term, class_nbr) not in found:
                subject = evening[term][class_nbr]
                if (term, subject) in saved:
                    gone.append(subject + " " + class_nbr)
                else:
                    missing[subject] = missing.get(subject, 0) + 1
        done = len(evening[term]) - sum(missing.values()) - len(gone)
        print(term + ":", done, "of", len(evening[term]), "evening General Purpose sections have enrollment")
        if len(missing) > 0:
            print("  still to save (" + str(len(missing)) + " subjects):", " ".join(sorted(missing)))
        if len(gone) > 0:
            print("  not on TwoStop anymore (probably cancelled):", ", ".join(sorted(gone)))


# Build the analysis table

# The days classes meet in each term: [first day, last day, [days off]].
# Check these against the One Stop academic calendar and fix them here if they're off.
TERMS = {
    "Fall 2025": ["2025-09-02", "2025-12-10", ["2025-11-27", "2025-11-28"]],
    "Spring 2026": ["2026-01-20", "2026-05-04", ["2026-03-09", "2026-03-10", "2026-03-11", "2026-03-12", "2026-03-13"]],
    "Fall 2026": ["2026-09-08", "2026-12-16", ["2026-11-26", "2026-11-27"]],
}
RATES_FILE = "data/utility_rates.csv"   # Energy Management's internal rates by campus (from Joe Krekeler)
ELEC_FACTOR = 0.4   # Joe: evening (off-peak) savings only get about 40% of the full electric rate. 1.0 = full rate
ANALYSIS_EXTRA = ["campus", "elec_cost", "steam_cost", "cw_cost", "total_cost", "term", "class_day", "meetings",
                  "rooms_in_use", "seats_in_use", "enrolled", "meetings_missing_enrollment", "last_class_end"]


def to_hours(text):
    parts = text.split(":")
    return int(parts[0]) + int(parts[1]) / 60


def term_of(day):
    """Which term a day ('2026-10-05') is in, or '' if it's outside every term."""
    for term, (first, last, _) in TERMS.items():
        if first <= day <= last:
            return term
    return ""


def class_hours():
    enrolled = {}
    if os.path.exists("data/enrollment.csv"):
        enrolled = {(r["term"], r["class_nbr"]): int(r["enrolled"]) for r in read_csv("data/enrollment.csv")}

    # Cross-listed sections share a room and time.
    meetings, sections = {}, defaultdict(set)
    for r in read_csv("data/schedules.csv"):
        if r["term"] in TERMS and r["meeting_key"] and r["meter_bldg_id"]:
            key = r["term"], r["meeting_key"]
            meetings.setdefault(key, r)
            sections[key].add(r["class_nbr"])

    occupancy, last_end = {}, {}
    for key, r in sorted(meetings.items()):
        term = r["term"]
        counts = [enrolled.get((term, n)) for n in sections[key]]
        known = None not in counts
        students = sum(counts) if known else 0
        start, end = to_hours(r["start"]), to_hours(r["end"])
        capacity = int(float(r["capacity"] or 0))
        building = r["meter_bldg_id"]
        first, last, days_off = TERMS[term]
        day = datetime.fromisoformat(first).date()
        last_day = datetime.fromisoformat(last).date()
        while day <= last_day:
            if str(day) not in days_off and r[DAYS[day.weekday()]] == "True":
                for h in range(int(start), int(end) + 1):
                    if start < h + 1 and end > h:
                        hour_key = building, f"{day} {h:02}:00:00"
                        o = occupancy.setdefault(hour_key, {"meetings": 0, "rooms": {}, "enrolled": 0, "missing": 0})
                        o["meetings"] += 1
                        o["rooms"][r["room"]] = capacity
                        o["enrolled"] += students
                        o["missing"] += not known
                day_key = building, str(day)
                last_end[day_key] = max(last_end.get(day_key, ""), r["end"])
            day += timedelta(days=1)
    return occupancy, last_end


def combine():
    occupancy, last_end = class_hours()
    weather_rows = read_csv("data/raw/weather_hourly.csv")
    weather = {r["hour"]: r for r in weather_rows}
    weather_columns = [c for c in weather_rows[-1] if c != "hour"]
    rates = {r["campus"]: r for r in read_csv(RATES_FILE)}
    campus = {r["meter_bldg_id"]: r["location"] for r in read_csv(ROOMS_FILE) if r["meter_bldg_id"]}
    utilities = [("elec_kw", "elec_cost", "elec_per_kwh"),
                 ("steam_lb_per_hr", "steam_cost", "steam_per_lb"),
                 ("cw_tons", "cw_cost", "cw_per_ton_hr")]
    day_info, no_rates = {}, set()
    n_rows, n_class_hours = 0, 0

    with open("data/raw/building_hourly.csv", newline="") as source, open(
            "data/analysis_hourly.csv", "w", newline="") as output:
        reader = csv.DictReader(source)
        columns = reader.fieldnames + weather_columns + ANALYSIS_EXTRA
        writer = csv.DictWriter(output, columns, lineterminator="\n", extrasaction="ignore")
        writer.writeheader()
        for row in reader:
            building, hour = row["building_id"], row["hour"]
            day = hour[:10]
            row.update(weather.get(hour, {}))
            row["campus"] = campus.get(building, "")
            rate = rates.get(row["campus"])
            if rate is None:
                no_rates.add(building)
            else:
                total = 0.0
                for energy, cost, rate_name in utilities:
                    price = float(rate[rate_name])
                    if energy == "elec_kw":
                        price *= ELEC_FACTOR
                    if row.get(energy, "") != "":
                        row[cost] = float(row[energy]) * price
                        total += row[cost]
                row["total_cost"] = total

            if day not in day_info:
                term = term_of(day)
                class_day = bool(term) and day not in TERMS[term][2] and datetime.fromisoformat(day).weekday() < 5
                day_info[day] = term, class_day
            row["term"], row["class_day"] = day_info[day]

            busy = occupancy.get((building, hour))
            if busy is None:
                row.update(meetings=0, rooms_in_use=0, seats_in_use=0, enrolled=0, meetings_missing_enrollment=0)
            else:
                row.update(meetings=busy["meetings"], rooms_in_use=len(busy["rooms"]),
                           seats_in_use=sum(busy["rooms"].values()), enrolled=busy["enrolled"],
                           meetings_missing_enrollment=busy["missing"])
                n_class_hours += 1
            row["last_class_end"] = last_end.get((building, day), "")
            writer.writerow(row)
            n_rows += 1

    print("Saved", n_rows, "building-hours to data/analysis_hourly.csv,", n_class_hours, "of them with a class in session")
    if no_rates:
        print("No campus/rates for buildings:", ", ".join(sorted(no_rates)), "(their cost columns are blank)")


# Optimization inputs

STEP2_TERM = "Fall 2026"   # the term the optimization reschedules


def step2():
    os.makedirs("data/step2", exist_ok=True)
    enrolled = {(r["term"], r["class_nbr"]): int(r["enrolled"]) for r in read_csv("data/enrollment.csv")}
    schedule_rows = read_csv("data/schedules.csv")

    # 1. candidate rooms: General Purpose classrooms in a building with a meter (so not Kaufert)
    rooms = []
    seen = set()
    for r in read_csv(ROOMS_FILE):
        if r["classroom_type"] != "General Purpose Classroom" or r["meter_bldg_id"] == "":
            continue
        key = r["meter_bldg_id"], r["room"]
        if key in seen:
            continue
        seen.add(key)
        rooms.append({"building_id": r["meter_bldg_id"], "building": r["meter_bldg_name"], "room": r["room"],
                      "capacity": r["capacity"], "campus": r["location"]})
    write_csv("data/step2/rooms.csv", ["building_id", "building", "room", "capacity", "campus"], rooms)
    candidate_buildings = {room["building_id"] for room in rooms}

    # 2. movable meetings: evening (5 p.m. or later) classes in General Purpose rooms.
    #    Cross-listed sections that meet together are one meeting. The PDFs list some sections more than
    #    once (once per meeting date range), so each section is counted once per meeting.
    meetings = {}
    for r in schedule_rows:
        if r["term"] != STEP2_TERM or r["classroom_type"] != "General Purpose Classroom":
            continue
        if r["start"] < "17:00" or r["meeting_key"] == "":
            continue
        key = r["meeting_key"]
        if key not in meetings:
            meetings[key] = {"courses": set(), "class_nbrs": [], "days": r["days"], "start": r["start"],
                             "end": r["end"], "building_id": r["meter_bldg_id"], "room": r["room"],
                             "capacity": r["capacity"]}
        m = meetings[key]
        if r["class_nbr"] in m["class_nbrs"]:
            continue
        m["class_nbrs"].append(r["class_nbr"])
        m["courses"].add(r["subject"] + " " + r["catalog_nbr"])
    sections = []
    for key in sorted(meetings):
        m = meetings[key]
        counts = [enrolled.get((STEP2_TERM, n)) for n in m["class_nbrs"]]
        known = [n for n in counts if n is not None]
        if not known:
            continue
        sections.append({"meeting_key": key, "courses": " / ".join(sorted(m["courses"])),
                         "class_nbrs": " ".join(sorted(m["class_nbrs"])), "days": m["days"], "start": m["start"],
                         "end": m["end"], "enrolled": sum(known), "n_missing": len(counts) - len(known),
                         "n_sections": len(m["class_nbrs"]), "building_id": m["building_id"], "room": m["room"],
                         "capacity": m["capacity"]})
    write_csv("data/step2/sections.csv", ["meeting_key", "courses", "class_nbrs", "days", "start", "end", "enrolled",
                                          "n_missing", "n_sections", "building_id", "room", "capacity"], sections)

    # 3. fixed building-hours: weekday evening hours (5-11 p.m.) when a candidate building is open anyway,
    #    because a class that won't move (departmental room, or started before 5 p.m.) is still meeting
    fixed = set()
    done = set()
    for r in schedule_rows:
        if r["term"] != STEP2_TERM or r["location_type"] != "room" or r["meeting_key"] == "":
            continue
        if r["meter_bldg_id"] not in candidate_buildings or r["end"] <= "17:00":
            continue
        if r["meeting_key"] in meetings or r["meeting_key"] in done:
            continue   # movable meetings are decided by the optimization; count each meeting once
        done.add(r["meeting_key"])
        start = to_hours(r["start"])
        end = to_hours(r["end"])
        for day_number in range(5):   # Monday = 0 ... Friday = 4
            if r[DAYS[day_number]] != "True":
                continue
            for h in range(17, 24):
                if start < h + 1 and end > h:   # in session for at least part of this hour
                    fixed.add((r["meter_bldg_id"], day_number, h))
    columns = ["building_id", "day_of_week", "hour_of_day"]
    write_csv("data/step2/fixed_hours.csv", columns, (dict(zip(columns, slot)) for slot in sorted(fixed)))

    print("Saved", len(sections), "movable meetings,", len(rooms), "rooms in", len(candidate_buildings),
          "buildings, and", len(fixed), "fixed building-hours to data/step2/")


# Helpers for the room-assignment notebook

def read_room_inputs(folder):
    import pandas as pd

    rooms = {(int(r.building_id), r.room): r for r in
             pd.read_csv(folder / "rooms.csv", dtype={"room": str}).itertuples()}
    schedule_rows = read_csv("data/schedules.csv")
    enrollment = {(r["term"], r["class_nbr"]): r for r in read_csv("data/enrollment.csv")}
    listed = defaultdict(set)
    for path in Path("data/twostop").glob("*.txt"):
        text = path.read_text(encoding="utf-8")
        header = re.search(r"Search Results for (\S+) in (\w+ \d{4})", text)
        if header:
            listed[header[2].title(), header[1]].update(re.findall(r"^\s*\d+ \((\d+)\)", text[header.end():], re.M))
    return rooms, schedule_rows, enrollment, listed


Meeting = namedtuple("Meeting", "key room start end seats dates")

def minutes(text):
    hour, minute = map(int, text.split(":"))
    return 60 * hour + minute


def overlaps(a, b):
    return a.start < b.end and b.start < a.end and not a.dates.isdisjoint(b.dates)


def matched_dates(key, listings, regular):
    building, room, days, times = key.split("|")
    start, end = [datetime.strptime(t, "%H:%M").strftime("%I:%M %p") for t in times.split("-")]
    prefix = f"{start}-{end} {days} {building} {room}".casefold()
    dates = set()
    for text in listings:
        text = re.sub(r"[‑–—]", "-", text.casefold())
        parts = [part.strip() for part in re.split("[;|]", text)]
        matches = [p for p in parts if p == prefix or p.startswith(prefix + " (")]
        if not matches:
            return regular
        for part in matches:
            match = re.fullmatch(r"\((\d\d-[a-z]{3}-\d\d)(?: to (\d\d-[a-z]{3}-\d\d))?\)", part[len(prefix):].strip())
            if not match:
                return regular
            first, last = [datetime.strptime(s, "%d-%b-%y").date() for s in (match[1], match[2] or match[1])]
            dates.update(d for d in regular if first <= d <= last)
    return frozenset(dates)


def term_meetings(term, expanded, room_inputs):
    import pandas as pd

    rooms, schedule_rows, enrollment, listed = room_inputs
    first, last, holidays = TERMS[term]
    calendar = pd.bdate_range(first, last).difference(pd.to_datetime(holidays)).date
    buildings = {b for b, room in rooms}
    groups = defaultdict(dict)
    for r in schedule_rows:
        if r["term"] != term or r["location_type"] != "room" or not r["meeting_key"]:
            continue
        if r["meter_bldg_id"] and int(r["meter_bldg_id"]) in buildings:
            groups[r["meeting_key"]][r["class_nbr"]] = r
    moving, fixed, weekly = {}, [], {}
    for key, rows in sorted(groups.items()):
        r = next(iter(rows.values()))
        room = (int(r["meter_bldg_id"]), r["room"])
        start, end = minutes(r["start"]), minutes(r["end"])
        if end <= 17*60 and (not expanded or room not in rooms):
            continue
        regular = frozenset(d for d in calendar if r[DAYS[d.weekday()]] == "True")
        if not regular:
            continue
        base = Meeting(key, room, start, end, 0, regular)
        can_move = (room in rooms and r["classroom_type"] == "General Purpose Classroom" and end > 17*60
                    and (expanded or start >= 17*60) and r["Sa"] != "True" and r["Su"] != "True")
        if not can_move:
            fixed.append(base)
            continue
        seen = {n: enrollment[term,n] for n in rows if (term,n) in enrollment}
        absent = {n for n in rows if n not in seen and (term,rows[n]["subject"]) in listed
                  and n not in listed[term,rows[n]["subject"]]}
        if len(absent) == len(rows):
            continue
        texts = [seen[n]["schedule"] if n in seen else "" for n in rows if n not in absent]
        dates = matched_dates(key, texts, regular)
        if dates:
            seats = sum(int(s["enrolled"]) for s in seen.values())
            if len(seen) < len(rows) or seats == 0:
                seats = max(seats, rooms[room].capacity)
            moving[key], weekly[key] = base._replace(seats=seats, dates=dates), regular
    # Unresolved published room clashes stay in place and recur on their PDF weekdays.
    while True:
        by_room = defaultdict(list)
        for m in [*fixed, *moving.values()]:
            by_room[m.room].append(m)
        freeze = [k for k,m in moving.items() if any(k != other.key and overlaps(m, other) for other in by_room[m.room])]
        if not freeze:
            return list(moving.values()), fixed, calendar
        for k in freeze:
            fixed.append(moving.pop(k)._replace(dates=weekly[k]))


def fixed_closings(fixed):
    last = {}
    for m in fixed:
        if m.end <= 17*60:
            continue
        for d in m.dates:
            key = (m.room[0], d)
            last[key] = max(last.get(key, 17*60), m.end)
    return last


def price_rooms(meetings, plan, fixed_end, rates):
    import numpy as np

    last = fixed_end.copy()
    for m, room in zip(meetings, plan, strict=True):
        for d in m.dates:
            key = (room[0], d)
            last[key] = max(last.get(key, 17*60), m.end)
    total, hours = np.zeros(2), 0
    for (b, d), end in last.items():
        count = max(0, (end + 59)//60 - 17)
        total += rates[b, d.weekday()][count]
        hours += count
    return total, hours


def eligible_rooms(meetings, fixed, rooms, strict=False):
    busy = defaultdict(list)
    for m in fixed:
        busy[m.room].append(m)
    return [[r for r,info in rooms.items() if info.campus == rooms[m.room].campus
             and (info.capacity >= m.seats or (r == m.room and not strict))
             and not any(overlaps(m, other) for other in busy[r])] for m in meetings]


def check_rooms(meetings, fixed, plan, cap, rooms, strict=False):
    assert len(meetings) == len(plan) and sum(r != m.room for m,r in zip(meetings, plan)) <= cap
    used = defaultdict(list)
    for m in fixed:
        used[m.room].append(m)
    for m, r in zip(meetings, plan):
        assert rooms[r].campus == rooms[m.room].campus and (rooms[r].capacity >= m.seats or (r == m.room and not strict))
        assert not any(overlaps(m, other) for other in used[r]), (m.key, r)
        used[r].append(m)


def closing_rates(prices):
    import numpy as np

    # Row zero means the building can close at 5 p.m.
    rates = {}
    grid = prices[["cost", "sensitivity_cost"]]
    for key, group in grid.groupby(level=["building_id", "day_of_week"]):
        running_bill = group.sort_index().to_numpy().cumsum(axis=0)
        rates[key] = np.vstack((np.zeros(2), running_bill))
    return rates


def room_problem(meetings, choices, calendar, rates, cap, fixed_end):
    import numpy as np
    from scipy.optimize import LinearConstraint
    from scipy.sparse import coo_matrix

    groups = defaultdict(list)
    for d in calendar:
        active = tuple(i for i,m in enumerate(meetings) if d in m.dates)
        groups[d.weekday(), active].append(d)

    # Every eligible meeting-room pair gets one binary variable.
    pairs = [(i,r) for i,opts in enumerate(choices) for r in opts]
    x = {pair:j for j,pair in enumerate(pairs)}
    by_building = defaultdict(lambda: defaultdict(list))
    for (i,r), j in x.items():
        by_building[r[0]][i].append(j)
    row_id, col_id, coefficients, lower, upper = [], [], [], [], []
    def add(indices, low=-np.inf, high=1, switch=None):
        idx = list(indices)
        row_id.extend([len(lower)] * len(idx))
        col_id.extend(idx)
        coefficients.extend([1.] * len(idx))
        if switch is not None:
            row_id.append(len(lower))
            col_id.append(switch)
            coefficients.append(-1.)
        lower.append(low)
        upper.append(high)
    for i, opts in enumerate(choices):
        add((x[i,r] for r in opts), 1, 1)
    moved = [j for (i,r),j in x.items() if r != meetings[i].room]
    if cap < len(meetings):
        add(moved, high=cap)

    # A room can host at most one of the classes in progress at a given start time.
    simultaneous, charges = set(), defaultdict(lambda: np.zeros(2))
    for (weekday, active), dates in groups.items():
        for start in {meetings[i].start for i in active}:
            together = frozenset(i for i in active if meetings[i].start <= start < meetings[i].end)
            if len(together) > 1:
                simultaneous.add(together)
        for b, options in by_building.items():
            first_hour = (fixed_end.get((b, dates[0]), 17*60) + 59)//60
            for h in range(first_hour, 24):
                triggers = tuple(i for i in active if i in options and meetings[i].end > 60*h)
                if triggers:
                    hourly = rates[b,weekday][h-16] - rates[b,weekday][h-17]
                    charges[b,triggers] += len(dates) * hourly
    maximal = []
    for group in sorted(simultaneous, key=len, reverse=True):
        if any(group <= bigger for bigger in maximal):
            continue
        maximal.append(group)
        by_room = defaultdict(list)
        for i in group:
            for r in choices[i]:
                by_room[r].append(x[i,r])
        for variables in by_room.values():
            if len(variables) > 1:
                add(variables)

    # Hours opened by exactly the same assignments can share a single on/off variable.
    costs = [[0., 0.] for _ in pairs]
    for (b, triggers), dollars in charges.items():
        if dollars.any():
            switch = len(costs)
            for i in triggers:
                add(by_building[b][i], high=0, switch=switch)
            costs.append(dollars)
    main, alternate = np.asarray(costs).T
    moves = np.zeros(len(main))
    moves[moved] = 1
    matrix = coo_matrix((coefficients, (row_id, col_id)), shape=(len(lower), len(main))).tocsc()
    rules = [LinearConstraint(matrix, lower, upper)]
    return x, rules, main, alternate, moves


def schedule_tables(cases, rooms):
    import pandas as pd

    baseline_rows, results, room_changes = [], [], []
    for term, scope, meetings, fixed, calendar, rates, plans in cases:
        original = [m.room for m in meetings]
        last = fixed_closings(fixed)
        published, baseline_hours = price_rooms(meetings, original, last, rates)
        floor, _ = price_rooms([], [], last, rates)
        baseline_rows.append((term, scope, len(calendar), len(meetings), sum(m.start < 17*60 for m in meetings),
                      sum(m.seats > rooms[m.room].capacity for m in meetings),
                      published[0], floor[0], published[0] - floor[0]))
        for policy, plan in plans.items():
            cap = len(plan) if policy == "No move limit" else 40
            check_rooms(meetings, fixed, plan, cap, rooms, policy == "Strict-seat pilot")
            bill, hours = price_rooms(meetings, plan, last, rates)
            moves = [(m,r) for m,r in zip(meetings,plan) if m.room != r]
            results.append((term, scope, policy, len(moves), sum(m.start < 17*60 for m,r in moves),
                            sum(m.seats > rooms[r].capacity for m,r in zip(meetings, plan)), baseline_hours - hours,
                            bill[0], published[0] - bill[0], published[1] - bill[1]))
            room_changes.extend((term, scope, policy, m.key, rooms[m.room].building, m.room[1], rooms[r].building, r[1])
                                for m,r in moves)

    baselines = pd.DataFrame(baseline_rows, columns=["Term", "Scope", "Dates", "Meetings", "Afternoon",
                                                        "Published seat exceptions", "Published bill", "Fixed bill", "Savings ceiling"])
    comparison = pd.DataFrame(results, columns=["Term", "Scope", "Policy", "Moves", "Afternoon moves", "Seat exceptions",
                                              "Building-hours saved", "Modeled bill", "Setback savings", "Current-controls savings"])
    changes = pd.DataFrame(room_changes, columns=["Term", "Scope", "Policy", "Meeting",
                                                          "From building", "From room", "To building", "To room"])
    return baselines, comparison, changes


# Run from the command line

if __name__ == "__main__":
    os.makedirs("data/raw", exist_ok=True)
    what = sys.argv[1] if len(sys.argv) > 1 else ""
    if what == "meters":
        meters = get_meter_list()
        download_history(meters)
        build_hourly_table(meters)
    elif what == "weather":
        get_weather()
    elif what == "schedule":
        parse_schedules()
    elif what == "enrollment":
        parse_enrollment()
    elif what == "combine":
        combine()
    elif what == "step2":
        step2()
    else:
        print(__doc__)
