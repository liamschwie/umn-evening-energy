# Energy-Aware Evening Class Scheduling

IE 5533 (Operations Research for Data Science), Fall 2026. Liam Schwie and Carter Andreasen.

We study whether moving evening classes into fewer University of Minnesota buildings would let the other buildings go into their nighttime heating and cooling setback earlier, and how much energy and money that could save.

## What's in this repo

| File | What it does |
|---|---|
| `umn_data.py` | Downloads and cleans all the data, and builds the inputs for the optimization |
| `analysis.ipynb` | Calculates building-hour costs, compares Spring and Fall room assignments, and displays the pilot moves and savings |
| `data/rooms.csv` | 535 classrooms from UMN Room Search, with type, capacity and meter building ID |
| `data/schedule_pdfs/` | Archived class schedule PDFs (Fall 2025, Spring 2026, Fall 2026) |
| `data/raw/building_hourly.csv` | Hourly building meter readings, stored with Git LFS |
| `data/*.xlsx` | Three Xcel workbooks with campus electricity readings |

Run `git lfs pull` to get the building meter readings. The steps below generate or collect the remaining inputs.

## Data sources

| Data | Source | How to get it |
|---|---|---|
| Hourly electricity, steam and chilled water for 75 classroom buildings | [UMN Energy Management Building Energy Dashboards](https://meters.energy.umn.edu/dashboards/) | `python3 umn_data.py meters` |
| Classrooms | [UMN Room Search](https://roomsearch.umn.edu) | Already in `data/rooms.csv` |
| Class schedules | Archived class schedule PDFs, [University Digital Conservancy](https://conservancy.umn.edu) | Already in `data/schedule_pdfs/` |
| Enrollment for each section | [TwoStop class schedules](https://www.advising.cse.umn.edu/twostop) (UMN login required) | Save the pages by hand (step 4) |
| Hourly campus weather | [Open-Meteo historical weather API](https://open-meteo.com) | `python3 umn_data.py weather` |
| Utility rates by campus | UMN Energy Management internal rates (email, Nov 30, 2026) | Typed by hand (step 5) |

## Setup

```
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

## Steps, in order

1. **Energy:** Use the included `data/raw/building_hourly.csv`. To rebuild it from individual meters, run `python3 umn_data.py meters`.
   The command downloads every meter between `START` and `END` (settings at the top of `umn_data.py`) and adds them up per building. Readings more than 10 times a meter's 99th percentile are treated as glitches and dropped before gaps of 3 hours or less are filled. Downloads are saved in `data/raw/`, so running it again only fetches what's missing.
2. **Weather:** `python3 umn_data.py weather`
3. **Schedules:** `python3 umn_data.py schedule`
4. **Enrollment:** `python3 umn_data.py enrollment`
   Run it once to see which subjects still need saving. Then, logged into TwoStop, open each subject for the term and save the page with this bookmarklet (a bookmark whose URL is the code below). Move the downloaded `twostop_*.txt` files into `data/twostop/` and run the command again. Enrollment is as of the day the pages were saved (ours: November 30, 2026).
   ```
   javascript:(()=>{const t=document.body.innerText;const m=t.match(/Search Results for (\S+) in (\w+) (\d{4})/);if(!m){alert('No TwoStop results on this page');return;}const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([t],{type:'text/plain'}));a.download='twostop_'+m[1]+'_'+m[2]+'_'+m[3]+'.txt';document.body.appendChild(a);a.click();a.remove();})();
   ```
5. **Utility rates:** create `data/utility_rates.csv` with the columns `campus,elec_per_kwh,cw_per_ton_hr,steam_per_lb,gas_per_ccf` and one row per campus, using the campus names in the `location` column of `data/rooms.csv`.
6. **Combine:** `python3 umn_data.py combine`
   Builds `data/analysis_hourly.csv`. Class days come from `TERMS` in `umn_data.py` (from the One Stop academic calendar). Electric cost uses 40% of the full rate (`ELEC_FACTOR`), because evening savings don't lower the daytime demand peak.
7. **Optimization inputs:** `python3 umn_data.py step2`
   Saves the Fall 2026 evening sections, candidate rooms and fixed building-hours to `data/step2/`.
8. **Run the notebook.** Open `analysis.ipynb` from the project folder with a Python 3.10+ kernel using `requirements.txt`, then choose **Run All**. It compares three cost models, builds prices for Spring and Fall 2026, and solves the evening, expanded and strict-seat schedules in Python. The final figure and the `changes` room-assignment table are in the notebook. Reproducing the reported results uses the saved TwoStop listings and utility rates from steps 4–5.

## Files in `data/`

| File | What's in it |
|---|---|
| `analysis_hourly.csv` | One row per building per hour: energy, cost, weather and the classes in session |
| `schedules.csv` | One row per class meeting (all terms) |
| `enrollment.csv` | Enrolled and cap for each saved section |
| `step2/` | `sections.csv`, `rooms.csv`, `fixed_hours.csv` and `building_cost.csv` for the optimization |
| `raw/` | Saved downloads and in-between files |
| `twostop/` | The saved TwoStop pages |

## Known limitations of the data

- The schedule PDFs are pre-term snapshots: a few sections were cancelled later, and events booked in 25Live are not included.
- The schedules don't say which sections meet for only 7 weeks, so every section is counted for the whole term.
- Steam and chilled-water history for ten buildings starts on November 21, 2025, and some buildings have no steam meter.

## AI use

The notebook’s AI acknowledgement describes Codex’s contributions to the modeling and verification.
