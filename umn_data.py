"""
Downloads and cleans the data for our IE 5533 project.

Run these in order:
    python umn_data.py meters      building energy use, from the UMN Energy Management dashboards
    python umn_data.py weather     hourly weather, from Open-Meteo
    python umn_data.py schedule    class schedules, from the PDFs in data/schedule_pdfs/
    python umn_data.py enrollment  enrollment per section, from TwoStop pages saved in data/twostop/
    python umn_data.py combine     one table with energy, cost, weather and classes
    python umn_data.py step2       inputs for the optimization (Fall 2026 evening sections, rooms, fixed hours)

Inputs that come with the repo, in the data/ folder:
    rooms.csv             Room Search classrooms, with the meter building id of each room
    schedule_pdfs/        archived class schedule PDFs (Fall 2025, Spring 2026, Fall 2026)

Files it makes in the data/ folder:
    analysis_hourly.csv   energy + cost + weather + classes in session, one row per building per hour
    schedules.csv         classes, one row per class meeting (all terms)
    enrollment.csv        enrolled and cap for each section (from the saved TwoStop pages)
    step2/                sections.csv, rooms.csv, fixed_hours.csv for the optimization
    raw/                  saved downloads and in-between files (building_hourly.csv, weather_hourly.csv,
                          buildings.csv, meters.csv), so nothing gets downloaded twice

Needs: pip install requests pypdf
"""
import csv
import glob
import gzip
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta

import requests

# ---------------------------------------------------------------- settings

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


# ---------------------------------------------------------------- small helpers

def read_gz(path):
    f = gzip.open(path, "rt")
    data = json.load(f)
    f.close()
    return data


def read_csv(path):
    f = open(path, newline="")
    rows = list(csv.DictReader(f))
    f.close()
    return rows


def write_csv(path, columns, rows):
    f = open(path, "w", newline="")
    writer = csv.writer(f, lineterminator="\n")
    writer.writerow(columns)
    for row in rows:
        line = []
        for column in columns:
            value = row.get(column)
            if value is None:
                value = ""
            line.append(value)
        writer.writerow(line)
    f.close()


TIMES = {}


def to_time(text):
    """'2026-10-27T13:00:00' -> a datetime (remembered, because the same times come up millions of times)"""
    if text not in TIMES:
        TIMES[text] = datetime.fromisoformat(text)
    return TIMES[text]


# ================================================================ meters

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
    """Every building and its meters -> data/raw/buildings.csv and data/raw/meters.csv. Returns the meters we want."""
    path = "data/raw/buildingdata.json"   # delete this file to download the building list again
    if not os.path.exists(path):
        os.makedirs("data/raw", exist_ok=True)
        r = requests.get(METERS_URL + "api/buildingdata", headers=HEADERS, timeout=180)
        f = open(path, "w")
        json.dump(r.json(), f)
        f.close()
    f = open(path)
    buildings = json.load(f)
    f.close()

    meters = []
    for b in buildings:
        for field, resource, role, api in METER_LISTS:
            is_counter = "Consum" in field
            if is_counter and b.get(resource + "IDs"):
                continue   # the building has a regular meter for this, so skip the running total
            meter_list = b.get(field)
            if meter_list is None:
                meter_list = []
            for meter in meter_list:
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

    # building info (size, type, ...): every field that isn't a list
    columns = []
    for b in buildings:
        for key in b:
            if not isinstance(b[key], (list, dict)) and key not in columns:
                columns.append(key)
    rows = []
    for b in buildings:
        row = {}
        for key in columns:
            if key in b and not isinstance(b[key], (list, dict)):
                row[key] = b[key]
        rows.append(row)
    write_csv("data/raw/buildings.csv", columns, rows)

    # only keep the buildings that have rooms in rooms.csv
    wanted = []
    for room in read_csv(ROOMS_FILE):
        if room["meter_bldg_id"] != "":
            wanted.append(room["meter_bldg_id"])
    keep = []
    for m in meters:
        if m["building_id"] in wanted:
            keep.append(m)
    return keep


def download_history(meters):
    """Download hourly history for all meters, 31 days and 20 meters per request.
    Each response is saved, so running this again only downloads what's missing."""
    # Which meters do we already have, for which dates? Every saved file lists its meters.
    have = {}
    for path in glob.glob("data/raw/history/*/*.json.gz"):
        saved = read_gz(path)
        key = (saved["api"], saved["start"], saved["end"])
        if key not in have:
            have[key] = []
        for meter_id in saved["ids"]:
            have[key].append(meter_id)

    # split START..END into 31-day chunks
    chunks = []
    day = datetime.strptime(START, "%Y-%m-%d").date()
    last_day = datetime.strptime(END, "%Y-%m-%d").date()
    while day <= last_day:
        chunk_end = day + timedelta(days=30)
        if chunk_end > last_day:
            chunk_end = last_day
        chunks.append([day, chunk_end])
        day = chunk_end + timedelta(days=1)

    for start, end in chunks:
        for api in ["scada", "modbus"]:
            already = have.get((api, str(start), str(end)), [])
            missing = []
            for m in meters:
                if m["api"] == api and m["meter_id"] not in already and m["meter_id"] not in missing:
                    missing.append(m["meter_id"])
            missing.sort()
            for i in range(0, len(missing), 20):
                download_batch(api, missing[i:i + 20], start, end)


def download_batch(api, ids, start, end):
    time.sleep(2)   # be polite to the server
    params = []
    if api == "scada":
        url = METERS_URL + "api/gethistory/scada/demand"
        for meter_id in ids:
            params.append(("trid", meter_id))
    else:
        url = METERS_URL + "api/gethistory/modbus"
        for meter_id in ids:
            params.append(("meterId", meter_id))
    params.append(("startTime", str(start) + "T00:00:00"))
    params.append(("endTime", str(end) + "T23:59:00"))
    params.append(("frequencyMin", "60"))
    try:
        r = requests.get(url, params=params, headers=HEADERS, timeout=180)
        r.raise_for_status()
    except requests.RequestException as e:
        print("  " + api, start, "to", end, "failed:", e, "- run again later to retry")
        return

    folder = "data/raw/history/" + api
    os.makedirs(folder, exist_ok=True)
    n = 0
    while os.path.exists(folder + "/" + str(start) + "_" + str(end) + "_" + str(n) + ".json.gz"):
        n += 1
    f = gzip.open(folder + "/" + str(start) + "_" + str(end) + "_" + str(n) + ".json.gz", "wt")
    json.dump({"api": api, "start": str(start), "end": str(end), "ids": ids, "response": r.json()}, f)
    f.close()
    print("  " + api, start, "to", end, ": got", len(r.json()), "of", len(ids), "meters")


def meter_hours(readings, is_counter):
    """One meter's readings {time: value} -> {hour: value}, with gaps of 3 hours or less filled in."""
    times = sorted(readings)

    # Running-total meters: usage rate = change in the total / hours until the next reading
    if is_counter:
        rates = {}
        for i in range(len(times)):
            rates[times[i]] = None
            if i + 1 < len(times) and readings[times[i]] is not None and readings[times[i + 1]] is not None:
                change = readings[times[i + 1]] - readings[times[i]]
                hours = (to_time(times[i + 1]) - to_time(times[i])).total_seconds() / 3600
                if change >= 0 and hours <= 2:   # otherwise the counter reset, or there's a gap in the data
                    rates[times[i]] = change / hours
        readings = rates

    # average the readings in each hour (with hourly data there's usually just one)
    sums = {}
    counts = {}
    for t in times:
        if readings[t] is None:
            continue
        hour = t[:13] + ":00:00"
        if hour not in sums:
            sums[hour] = 0.0
            counts[hour] = 0
        sums[hour] += readings[t]
        counts[hour] += 1
    hourly = {}
    for hour in sums:
        hourly[hour] = sums[hour] / counts[hour]

    # drop impossible spikes (glitches like a running total jumping by billions): anything over
    # 10 times this meter's 99th percentile. Real peaks are at most a few times the 99th percentile.
    if len(hourly) > 100:
        values = sorted(hourly.values())
        p99 = values[int(len(values) * 0.99)]
        if p99 > 0:
            for hour in list(hourly):
                if hourly[hour] > 10 * p99:
                    del hourly[hour]

    # fill gaps of 3 hours or less with a straight line between the readings on each side
    hours = sorted(hourly)
    for i in range(len(hours) - 1):
        before = to_time(hours[i])
        after = to_time(hours[i + 1])
        gap = int((after - before).total_seconds() / 3600) - 1
        if 1 <= gap <= 3:
            slope = (hourly[hours[i + 1]] - hourly[hours[i]]) / (gap + 1)
            for k in range(1, gap + 1):
                hour = (before + timedelta(hours=k)).strftime("%Y-%m-%dT%H:00:00")
                hourly[hour] = slope * k + hourly[hours[i]]
    return hourly


def build_hourly_table(meters):
    """Meter readings -> data/raw/building_hourly.csv: one row per building per hour."""
    wanted = set()
    counters = set()
    for m in meters:
        wanted.add(m["meter_id"])
        if m["is_counter"]:
            counters.add(m["meter_id"])

    # 1. every saved reading: readings[meter][time] = value (None for a bad reading)
    readings = {}
    for path in glob.glob("data/raw/history/*/*.json.gz"):
        for meter in read_gz(path)["response"]:
            meter_id = meter["Id"]
            if meter_id not in wanted or len(meter["Values"]) == 0:
                continue
            if meter_id not in readings:
                readings[meter_id] = {}
            for reading in meter["Values"]:
                t = sys.intern(reading["t"])   # intern = store each time text once, saves a lot of memory
                if t in readings[meter_id]:
                    continue   # overlapping downloads repeat some readings
                if reading["q"] != 0 or reading["v"] is None:
                    readings[meter_id][t] = None   # q is a quality flag: anything other than 0 is a bad reading
                else:
                    readings[meter_id][t] = float(reading["v"])

    # 2. one value per meter per hour
    hourly = {}
    for meter_id in sorted(readings):
        hours = meter_hours(readings[meter_id], meter_id in counters)
        if len(hours) > 0:
            hourly[meter_id] = hours
        readings[meter_id] = None   # done with this meter, free the memory

    # 3. Meters that never reported anything are left out (the dashboard skips them too).
    never = []
    for m in meters:
        if m["meter_id"] not in hourly and m["meter_id"] not in never:
            never.append(m["meter_id"])
    if len(never) > 0:
        print("Ignoring meters that never reported:", ", ".join(sorted(never)))
    links = []
    for m in meters:
        if m["meter_id"] not in never:
            links.append(m)

    # 4. A meter that went silent for good (nothing in the final week) stops counting after its last reading.
    last_hour = {}
    for meter_id in hourly:
        last_hour[meter_id] = max(hourly[meter_id])
    data_end = to_time(max(last_hour.values()))
    stopped = {}
    for meter_id in sorted(last_hour):
        if to_time(last_hour[meter_id]) < data_end - timedelta(days=7):
            stopped[meter_id] = last_hour[meter_id]
            print("Meter", meter_id, "stopped reporting after", last_hour[meter_id].replace("T", " "))

    # 5. add up each building's meters, one building at a time
    all_resources = []
    for link in links:
        if link["resource"] not in all_resources:
            all_resources.append(link["resource"])
    all_resources.sort()
    columns = ["building_id", "building_name", "hour"]
    for r in all_resources:
        columns.append(UNITS[r])
    for r in all_resources:
        columns.append(r + "_complete")
    columns.append("total_kbtu")
    columns.append("all_complete")

    building_ids = []
    for link in links:
        if link["building_id"] not in building_ids:
            building_ids.append(link["building_id"])
    building_ids.sort()

    # rows get written to the file as we go (holding all 1.4 million at once would use a lot of memory)
    out_file = open("data/raw/building_hourly.csv", "w", newline="")
    writer = csv.writer(out_file, lineterminator="\n")
    writer.writerow(columns)
    n_rows = 0
    coverage = {}
    for building_id in building_ids:
        my_links = []
        for link in links:
            if link["building_id"] == building_id:
                my_links.append(link)
        my_links.sort(key=lambda link: link["meter_id"])
        name = my_links[0]["building_name"]

        # totals[resource][hour] = [value, complete]
        totals = {}
        my_resources = []
        for link in my_links:
            if link["resource"] not in my_resources:
                my_resources.append(link["resource"])
        for resource in my_resources:
            res_links = []
            meter_ids = []
            for link in my_links:
                if link["resource"] == resource:
                    res_links.append(link)
                    if link["meter_id"] not in meter_ids:
                        meter_ids.append(link["meter_id"])
            hours = set()
            for meter_id in meter_ids:
                for hour in hourly[meter_id]:
                    hours.add(hour)

            totals[resource] = {}
            for hour in hours:
                value = 0.0
                reported = set()
                for link in res_links:
                    v = hourly[link["meter_id"]].get(hour)
                    if v is not None:
                        v = v * link["scale"]       # meter multiplier
                        if link["role"] == "deduct":
                            v = v * -1              # energy passed on to another building
                        value += v
                        reported.add(link["meter_id"])
                # an hour is complete when every meter of this building and utility reported
                expected = len(meter_ids)
                for meter_id in meter_ids:
                    if meter_id in stopped and hour > stopped[meter_id]:
                        expected -= 1
                if value < 0:
                    value = 0.0   # the dashboard doesn't allow negative totals either
                totals[resource][hour] = [value, len(reported) == expected]

        # one row per hour
        all_hours = set()
        for resource in totals:
            for hour in totals[resource]:
                all_hours.add(hour)
        daily = {}   # day -> [complete hours, all hours], for the coverage numbers
        for hour in sorted(all_hours):
            row = {"building_id": building_id, "building_name": name, "hour": hour.replace("T", " ")}
            n_complete = 0
            for resource in all_resources:
                if resource in totals and hour in totals[resource]:
                    row[UNITS[resource]] = totals[resource][hour][0]
                    row[resource + "_complete"] = totals[resource][hour][1]
                    if totals[resource][hour][1]:
                        n_complete += 1
            total = 0.0
            for resource in ["elec", "solar", "steam", "cw"]:
                if resource in all_resources:
                    value = row.get(UNITS[resource])
                    if value is None:
                        value = 0
                    total += value * KBTU[resource]
            row["total_kbtu"] = total
            row["all_complete"] = n_complete == len(my_resources)   # every utility this building has was complete
            line = []
            for column in columns:
                line.append(row.get(column, ""))
            writer.writerow(line)
            n_rows += 1

            day = hour[:10]
            if day not in daily:
                daily[day] = [0, 0]
            if row["all_complete"]:
                daily[day][0] += 1
            daily[day][1] += 1
        coverage[building_id] = coverage_numbers(daily, min(all_hours), max(all_hours))

    out_file.close()
    print("Saved", n_rows, "building-hours to data/raw/building_hourly.csv")
    save_coverage(coverage)


def coverage_numbers(daily, first, last):
    days = sorted(daily)
    shares = []
    for day in days:
        shares.append(daily[day][0] / daily[day][1])   # share of complete hours that day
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
    """Add the coverage numbers as columns of data/raw/buildings.csv"""
    new_columns = ["data_first", "data_last", "pct_complete", "complete_since"]
    f = open("data/raw/buildings.csv", newline="")
    reader = csv.DictReader(f)
    columns = []
    for column in reader.fieldnames:
        if column not in new_columns:
            columns.append(column)
    rows = list(reader)
    f.close()
    for row in rows:
        for column in new_columns:
            row[column] = None
            if row["id"] in coverage:
                row[column] = coverage[row["id"]][column]
    write_csv("data/raw/buildings.csv", columns + new_columns, rows)

    print("Buildings under 95% complete (see data/raw/buildings.csv):")
    low = []
    for row in rows:
        if row["pct_complete"] is not None and row["pct_complete"] < 95:
            low.append(row)
    low.sort(key=lambda row: row["pct_complete"])
    for row in low:
        print("  ", row["id"], row["name"], row["pct_complete"], "complete since", row["complete_since"])


# ================================================================ weather

def get_weather():
    params = {"latitude": 44.974, "longitude": -93.232,   # Minneapolis East Bank
              "start_date": START, "end_date": END, "timezone": "America/Chicago",
              "hourly": "temperature_2m,relative_humidity_2m,dew_point_2m,wind_speed_10m,"
                        "shortwave_radiation,cloud_cover,precipitation",
              "temperature_unit": "fahrenheit", "wind_speed_unit": "mph", "precipitation_unit": "inch"}
    r = requests.get(WEATHER_URL, params=params, timeout=120)
    r.raise_for_status()
    data = r.json()["hourly"]
    columns = ["hour"]
    for key in data:
        if key != "time":
            columns.append(key)
    rows = []
    for i in range(len(data["time"])):
        row = {"hour": data["time"][i].replace("T", " ") + ":00"}   # "2024-09-01T00:00" -> "2024-09-01 00:00:00"
        for key in columns[1:]:
            row[key] = data[key][i]
        rows.append(row)
    write_csv("data/raw/weather_hourly.csv", columns, rows)
    print("Saved", len(rows), "hours to data/raw/weather_hourly.csv")


# ================================================================ class schedules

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
    """Text of the PDF, one line per list item, without the header/footer printed on every page."""
    from pypdf import PdfReader
    text = ""
    for page in PdfReader(path).pages:
        page_text = page.extract_text()
        if page_text:
            text += page_text + "\n"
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
    """Group the lines into sections. A section starts like '28632 001 LEC,' and ends with '<credits> cr.'
    Subject lines look like 'Accounting (ACCT)' and course lines like '2051 Introduction to Financial Reporting'."""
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
    """'28632 001 LEC, 15:35-16:25 M, Health Sciences Edu Ctr 3-110, In Person; Scott Simpson ; 1 cr.'
    -> section info + a list of meetings [start, end, days, location]."""
    first = re.match(r"^(\d{5}) (\S+) ([A-Z]{3}),", text)
    body = text.split(",", 1)[1].strip()
    credits = re.search(r";\s*([\d.]+(?:\s*-\s*[\d.]+)?)\s*cr\.$", body)
    if credits:
        body = body[:credits.start()]
    meetings_part, _, instructors = body.partition(";")
    pieces = []   # time+days, location, time+days, location, ..., mode
    for piece in meetings_part.split(","):
        pieces.append(piece.strip())
    meetings = []
    i = 0
    while i < len(pieces) - 1:
        time_match = re.match(r"^(\d\d:\d\d)-(\d\d:\d\d)\s*([A-Za-z]*)$", pieces[i])
        if time_match:
            location = ""
            if i + 1 < len(pieces) - 1:
                location = pieces[i + 1]
            meetings.append([time_match.group(1), time_match.group(2), time_match.group(3), location])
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
    """'Health Sciences Edu Ctr 3-110' -> ['room', 'Health Sciences Edu Ctr', '3-110'].
    The room is the last word with a number in it; everything before it is the building."""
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
        has_number = False
        for ch in words[i]:
            if ch.isdigit():
                has_number = True
        if has_number:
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
            if simple_name(b["name"]) not in ids:
                ids[simple_name(b["name"])] = b["id"]
            if b["id"] not in names:
                names[b["id"]] = b["name"]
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
                row = {"term": term, "subject": subject, "catalog_nbr": course, "title": title,
                       "class_nbr": info["class_nbr"], "section": info["section"], "component": info["component"],
                       "mode": info["mode"], "instructors": info["instructors"], "credits": info["credits"],
                       "days": days, "start": start, "end": end, "location": location}
                row["location_type"], row["building_pdf"], row["room"] = split_location(location)

                # one True/False column per weekday ("Th" contains "T", so split the days properly)
                day_list = re.findall(r"Th|Sa|Su|M|T|W|F", days)
                for d in DAYS:
                    row[d] = d in day_list

                meter_id = ids.get(simple_name(row["building_pdf"]))
                if meter_id == "":
                    meter_id = None
                if meter_id == "241" and row["room"].upper().startswith("W"):
                    meter_id = "242"   # Regis Center rooms starting with W are in Regis West
                row["meter_bldg_id"] = meter_id
                if meter_id is not None:
                    row["meter_bldg_name"] = names.get(meter_id)

                # room type and capacity from rooms.csv (the PDF cuts "Auditorium" off at "Auditori")
                room_key = row["room"].upper().strip()
                if room_key == "AUDITORI":
                    room_key = "AUDITORIUM"
                if (meter_id, room_key) in room_info:
                    row["classroom_type"] = room_info[(meter_id, room_key)][0]
                    row["capacity"] = room_info[(meter_id, room_key)][1]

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


# ---------------------------------------------------------------- enrollment (saved TwoStop pages)

ENROLLMENT_COLUMNS = ["term", "subject", "catalog_nbr", "section", "class_nbr", "component", "enrolled", "cap",
                      "closed", "remote", "meets_with", "schedule"]
# a meeting time on TwoStop looks like "06:10 PM-08:00 PM M Mechanical Engineering 212"
# (the dash between the times is a special non-breaking dash, so allow a few kinds)
TWOSTOP_TIME = r"^\d{1,2}:\d{2} [AP]M\s*[‑–—-]\s*\d{1,2}:\d{2} [AP]M "


def parse_enrollment():
    """Reads the TwoStop pages saved in data/twostop/ (one .txt file per subject and term) and writes
    data/enrollment.csv. Then shows which subjects still need to be saved for each term."""
    found = {}   # (term, class_nbr) -> row, so a page saved twice only counts once
    saved = set()   # (term, subject) pages we have
    files = sorted(glob.glob("data/twostop/*.txt"))
    for path in files:
        text = open(path, encoding="utf-8").read().replace("\u00a0", " ")   # some pages use non-breaking spaces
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
                           "section": section_match.group(1), "class_nbr": section_match.group(2),
                           "cells": line.split("\t")[1:]}
            elif count_match and section:
                # end of this section: pick out the parts we want from its cells
                component = ""
                meets_with = ""
                times = []
                for cell in section["cells"]:
                    cell = cell.strip()
                    if cell == "":
                        continue
                    if component == "" and " cr" in cell:
                        component = cell.split(";")[0]          # "Lecture; 4 cr; A-F only" -> "Lecture"
                    elif cell.startswith("Meets with"):
                        meets_with = cell[len("Meets with"):].strip()
                    elif re.match(TWOSTOP_TIME, cell):
                        times.append(cell)
                schedule = " | ".join(times)
                row = {"term": term, "subject": section["subject"], "catalog_nbr": section["catalog_nbr"],
                       "section": section["section"], "class_nbr": section["class_nbr"], "component": component,
                       "enrolled": int(count_match.group(1)), "cap": int(count_match.group(2)),
                       "closed": count_match.group(3) is not None, "remote": "Remote" in schedule,
                       "meets_with": meets_with, "schedule": schedule}
                found[(term, section["class_nbr"])] = row
                section = None
            elif section:
                section["cells"] += line.split("\t")   # the section continues on this line

    rows = []
    for key in sorted(found):
        rows.append(found[key])
    write_csv("data/enrollment.csv", ENROLLMENT_COLUMNS, rows)
    print("Saved", len(rows), "sections from", len(files), "saved page files to data/enrollment.csv")

    # To-do list: evening classes (5 p.m. or later) in General Purpose rooms that don't have enrollment yet.
    # These are the sections we might move, so they're the ones that need enrollment.
    if not os.path.exists("data/schedules.csv"):
        print("Run 'python umn_data.py schedule' first to see which subjects still need saving.")
        return
    evening = {}   # term -> {class_nbr: subject}
    for r in read_csv("data/schedules.csv"):
        if r["classroom_type"] == "General Purpose Classroom" and r["start"] >= "17:00":
            if r["term"] not in evening:
                evening[r["term"]] = {}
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


# ================================================================ one table for the analysis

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
    """'17:45' -> 17.75"""
    parts = text.split(":")
    return int(parts[0]) + int(parts[1]) / 60


def term_of(day):
    """Which term a day ('2026-10-05') is in, or '' if it's outside every term."""
    for term in TERMS:
        if TERMS[term][0] <= day <= TERMS[term][1]:
            return term
    return ""


def class_hours():
    """Spread each class meeting in schedules.csv over the real class days of its term.
    occupancy[(building id, hour)] = what's in session that hour, last_end[(building id, day)] = when the last class ends."""
    enrolled = {}
    if os.path.exists("data/enrollment.csv"):
        for r in read_csv("data/enrollment.csv"):
            enrolled[(r["term"], r["class_nbr"])] = int(r["enrolled"])

    # cross-listed sections meet together, so group the rows by meeting_key
    meetings = {}
    for r in read_csv("data/schedules.csv"):
        if r["term"] not in TERMS or r["meeting_key"] == "" or r["meter_bldg_id"] == "":
            continue
        key = (r["term"], r["meeting_key"])
        if key not in meetings:
            days = []
            for d in DAYS:
                if r[d] == "True":
                    days.append(d)
            capacity = 0
            if r["capacity"] != "":
                capacity = int(float(r["capacity"]))
            meetings[key] = {"building": r["meter_bldg_id"], "room": r["room"], "start": r["start"], "end": r["end"],
                             "days": days, "capacity": capacity, "class_nbrs": []}
        if r["class_nbr"] not in meetings[key]["class_nbrs"]:
            meetings[key]["class_nbrs"].append(r["class_nbr"])

    occupancy = {}
    last_end = {}
    for key in sorted(meetings):
        term = key[0]
        m = meetings[key]
        students = 0
        known = True   # do we know the enrollment of every section in this meeting?
        for class_nbr in m["class_nbrs"]:
            if (term, class_nbr) in enrolled:
                students += enrolled[(term, class_nbr)]
            else:
                known = False
        start = to_hours(m["start"])
        end = to_hours(m["end"])
        first, last, days_off = TERMS[term]
        day = datetime.strptime(first, "%Y-%m-%d").date()
        last_day = datetime.strptime(last, "%Y-%m-%d").date()
        while day <= last_day:
            if str(day) not in days_off and DAYS[day.weekday()] in m["days"]:
                for h in range(int(start), int(end) + 1):
                    if start < h + 1 and end > h:   # the class is in session for at least part of this hour
                        hour_key = (m["building"], str(day) + " " + str(h).zfill(2) + ":00:00")
                        if hour_key not in occupancy:
                            occupancy[hour_key] = {"meetings": 0, "rooms": {}, "enrolled": 0, "missing": 0}
                        o = occupancy[hour_key]
                        o["meetings"] += 1
                        o["rooms"][m["room"]] = m["capacity"]
                        if known:
                            o["enrolled"] += students
                        else:
                            o["missing"] += 1
                day_key = (m["building"], str(day))
                if day_key not in last_end or m["end"] > last_end[day_key]:
                    last_end[day_key] = m["end"]
            day += timedelta(days=1)
    return occupancy, last_end


def combine():
    """building_hourly.csv + cost + weather + classes in session -> data/analysis_hourly.csv"""
    occupancy, last_end = class_hours()

    weather = {}
    weather_columns = []
    for r in read_csv("data/raw/weather_hourly.csv"):
        weather[r["hour"]] = r
    for column in r:
        if column != "hour":
            weather_columns.append(column)

    rates = {}
    for r in read_csv(RATES_FILE):
        rates[r["campus"]] = r
    campus = {}
    for r in read_csv(ROOMS_FILE):
        if r["meter_bldg_id"] != "":
            campus[r["meter_bldg_id"]] = r["location"]

    in_file = open("data/raw/building_hourly.csv", newline="")
    reader = csv.DictReader(in_file)
    columns = reader.fieldnames + weather_columns + ANALYSIS_EXTRA
    out_file = open("data/analysis_hourly.csv", "w", newline="")
    writer = csv.writer(out_file, lineterminator="\n")
    writer.writerow(columns)
    n_rows = 0
    n_class_hours = 0
    no_rates = set()
    day_info = {}   # day -> [term, is it a class day]
    for row in reader:
        building = row["building_id"]
        hour = row["hour"]
        day = hour[:10]
        if hour in weather:
            for column in weather_columns:
                row[column] = weather[hour][column]

        # cost of the energy used this hour (kW for one hour = kWh; tons for one hour = ton-hours)
        row["campus"] = campus.get(building, "")
        rate = rates.get(row["campus"])
        if rate is None:
            no_rates.add(building)
        else:
            total = 0.0
            pieces = [["elec_kw", "elec_cost", float(rate["elec_per_kwh"]) * ELEC_FACTOR],
                      ["steam_lb_per_hr", "steam_cost", float(rate["steam_per_lb"])],
                      ["cw_tons", "cw_cost", float(rate["cw_per_ton_hr"])]]
            for energy_column, cost_column, price in pieces:
                if row.get(energy_column, "") != "":
                    row[cost_column] = float(row[energy_column]) * price
                    total += row[cost_column]
            row["total_cost"] = total

        # classes in session this hour (term and class day are worked out once per day, then remembered)
        if day not in day_info:
            term = term_of(day)
            weekday = datetime.strptime(day, "%Y-%m-%d").weekday()
            is_class_day = term != "" and day not in TERMS.get(term, ["", "", []])[2] and weekday < 5
            day_info[day] = [term, is_class_day]
        row["term"] = day_info[day][0]
        row["class_day"] = day_info[day][1]
        o = occupancy.get((building, hour))
        row["meetings"] = 0
        row["rooms_in_use"] = 0
        row["seats_in_use"] = 0
        row["enrolled"] = 0
        row["meetings_missing_enrollment"] = 0
        if o is not None:
            row["meetings"] = o["meetings"]
            row["rooms_in_use"] = len(o["rooms"])
            row["seats_in_use"] = sum(o["rooms"].values())
            row["enrolled"] = o["enrolled"]
            row["meetings_missing_enrollment"] = o["missing"]
            n_class_hours += 1
        row["last_class_end"] = last_end.get((building, day), "")

        line = []
        for column in columns:
            line.append(row.get(column, ""))
        writer.writerow(line)
        n_rows += 1
    in_file.close()
    out_file.close()
    print("Saved", n_rows, "building-hours to data/analysis_hourly.csv,", n_class_hours, "of them with a class in session")
    if len(no_rates) > 0:
        print("No campus/rates for buildings:", ", ".join(sorted(no_rates)), "(their cost columns are blank)")


# ================================================================ inputs for the optimization

STEP2_TERM = "Fall 2026"   # the term the optimization reschedules


def step2():
    """Fall 2026 evening sections, candidate rooms and fixed building-hours -> data/step2/"""
    os.makedirs("data/step2", exist_ok=True)
    enrolled = {}
    for r in read_csv("data/enrollment.csv"):
        enrolled[(r["term"], r["class_nbr"])] = int(r["enrolled"])
    schedule_rows = read_csv("data/schedules.csv")

    # 1. candidate rooms: General Purpose classrooms in a building with a meter (so not Kaufert)
    rooms = []
    seen = set()
    for r in read_csv(ROOMS_FILE):
        if r["classroom_type"] != "General Purpose Classroom" or r["meter_bldg_id"] == "":
            continue
        if (r["meter_bldg_id"], r["room"]) in seen:
            continue   # a few rooms are listed twice
        seen.add((r["meter_bldg_id"], r["room"]))
        rooms.append({"building_id": r["meter_bldg_id"], "building": r["meter_bldg_name"], "room": r["room"],
                      "capacity": r["capacity"], "campus": r["location"]})
    write_csv("data/step2/rooms.csv", ["building_id", "building", "room", "capacity", "campus"], rooms)
    candidate_buildings = set()
    for room in rooms:
        candidate_buildings.add(room["building_id"])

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
        total = 0
        missing = 0
        for class_nbr in m["class_nbrs"]:
            if (STEP2_TERM, class_nbr) in enrolled:
                total += enrolled[(STEP2_TERM, class_nbr)]
            else:
                missing += 1
        if missing == len(m["class_nbrs"]):
            continue   # every section in this meeting was cancelled (not on TwoStop)
        sections.append({"meeting_key": key, "courses": " / ".join(sorted(m["courses"])),
                         "class_nbrs": " ".join(sorted(m["class_nbrs"])), "days": m["days"], "start": m["start"],
                         "end": m["end"], "enrolled": total, "n_missing": missing,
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
    fixed_rows = []
    for building_id, day_number, h in sorted(fixed):
        fixed_rows.append({"building_id": building_id, "day_of_week": day_number, "hour_of_day": h})
    write_csv("data/step2/fixed_hours.csv", ["building_id", "day_of_week", "hour_of_day"], fixed_rows)

    print("Saved", len(sections), "movable meetings,", len(rooms), "rooms in", len(candidate_buildings),
          "buildings, and", len(fixed_rows), "fixed building-hours to data/step2/")


# ================================================================ run

if __name__ == "__main__":
    os.makedirs("data/raw", exist_ok=True)
    what = ""
    if len(sys.argv) > 1:
        what = sys.argv[1]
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
