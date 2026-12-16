# Create the pga-best-ball repo (for Eric)

This is a first-time setup. The zip `pga-best-ball-2027.zip` is the whole tool, including the 2027 Underdog ADP you sent. You create the GitHub repo and upload the files yourself.

Unzip `pga-best-ball-2027.zip` first. Everything below is a file or folder inside that unzipped folder.

---

## Part 1: Create the repo (about 15 minutes)

### Step 1: Create the repo
1. Go to https://github.com/organizations/925Sports/repositories/new (or click **New** on the 925Sports page).
2. Repository name: **pga-best-ball**
3. Set it to **Public**. GitHub Pages is free for public repos, and your other tools repos are public too.
4. Leave "Add a README" **unchecked**, because the folder already has one.
5. Click **Create repository**.

### Step 2: Upload the files
1. On the new empty repo page, click **uploading an existing file**.
2. Open the unzipped folder, select **everything inside it** except the hidden `.github` folder, and drag it onto the upload page. That is:
   - `index.html`
   - `README.md`
   - `SETUP_GUIDE.md`
   - `requirements.txt`
   - `.gitignore`
   - the `data` folder (this includes `data/underdog_adp.csv`, the 2027 ADP)
   - the `scripts` folder
3. Commit message: `Initial 2027 Scramble tool`. Click **Commit changes**.
4. Check that the repo shows `index.html`, `data/projections.json`, `data/underdog_adp.csv`, `data/config/` with 6 files, and `scripts/build_projections.py`.

### Step 3: Add the workflow file
Drag-and-drop often skips folders that start with a dot, so add this file by hand:
1. In the repo, click **Add file**, then **Create new file**.
2. In the name box type exactly: `.github/workflows/refresh.yml` (typing the slashes creates the folders).
3. Open `.github/workflows/refresh.yml` from the unzipped folder, copy everything, and paste it in.
4. Click **Commit changes**.

### Step 4: Let the workflow save its results
1. Go to **Settings**, then **Actions**, then **General**.
2. Under **Workflow permissions**, choose **Read and write permissions** and click **Save**.

### Step 5: Turn on GitHub Pages
1. Go to **Settings**, then **Pages**.
2. Under **Build and deployment**, set Source to **Deploy from a branch**, Branch to **main**, and folder to **/ (root)**. Click **Save**.
3. After a minute or two the page is live. If your `tools.ninetofivesports.com` domain is set on the 925Sports Pages site (the way `/golf/` and `/pga-tour-data/` work), it will be at **https://tools.ninetofivesports.com/pga-best-ball/**. Otherwise it is at https://925sports.github.io/pga-best-ball/.

### Step 6: Run the workflow once and check the page
1. Go to the **Actions** tab and click **Refresh projections**, then **Run workflow**, then **Run workflow**.
2. It takes about 1-2 minutes. A green check means it pulled the latest logs and committed a new `data/projections.json`. It does not touch your ADP file. If nothing changed, it says "No data changes", which is fine.
3. Open the live page and check:
   - The subtitle under the title ends with **ADP: Underdog export (data/underdog_adp.csv)**.
   - Scottie Scheffler is ADP 1.0, Si Woo Kim 2.1, Chris Gotterup 3.8, and Jacob Bridgeman 4.6.

---

## Part 2: Where the ADP lives

The tool does not read the old Google Sheet. That sheet still has the 2026 Scramble ADP.

It reads **`data/underdog_adp.csv`**, which is the 2027 Underdog rankings export you sent on Dec 15, 2026. 125 golfers have an ADP so far, running from 1.0 to 72.0. The Export CSV button uses the `id` column from that file, so the ids match Underdog's 2027 drafts.

Golfers with no ADP yet show a dash for suggested pick and are left out of the CSV export. That fills in as you replace the file with a newer export.

---

## Part 3: Weekly updates (until the draft closes Jan 21, 2027, then as needed)

The Scramble and Little Scramble close at the first tee time of The American Express (listed as 4:23 AM Central, Thursday, Jan 21, 2027). After that, rosters are locked, and updates only matter for checking coverage on teams you already have.

You edit files on the GitHub website. Every commit under `data/config/`, and a replacement of `data/underdog_adp.csv`, rebuilds the projections automatically. Check the Actions tab for the green check.

| What | When | Where | How |
|---|---|---|---|
| **ADP** | Weekly (more often near the close) | `data/underdog_adp.csv` | Download the latest Underdog rankings CSV, rename it to exactly `underdog_adp.csv`, open the `data` folder, click **Add file**, then **Upload files**, drop it in, and commit. The workflow does not overwrite it. |
| **Logs** | Automatic | `pga-tour-data` | The Action downloads the latest logs on Mondays and Thursdays. |
| **Qualification** | Weekly | `data/config/qualification_2027.csv` | Compare with PGA TOUR's "Qualifiers for all 2027 Signature Events, The Players and majors" page. Put a `1` in SE / TPC / MAS / PGA / US / OPEN for anyone newly in. Add a row for a new golfer. |
| **Commitments / WDs / injuries** | When news breaks | `data/config/overrides.csv` | Add a line: `player,event,prob,source`. Example: `Rory McIlroy,The American Express,0.02,"Committed to Dubai"`. Use 0 for a confirmed skip and 0.98 for a confirmed commitment. Event names must match the tool exactly. |
| **Fields** | Automatic during the season | `pga-tour-data/data/upcoming_field.csv` | When that file holds a 2027 Scramble event's field, the tool locks the field (98% in, 0% out). No work needed. |
| **Status changes** | Rare | `data/config/status_2027.csv` | For example, a reinstated LIV player or a medical extension: add or change his row. |
| **OWGR** | Every few weeks / before majors | `data/config/owgr.csv` | Paste the current top 200 (rank, player, country, avg_points). It drives the major-championship estimates. |

After any edit, open the live page and check:
- The subtitle shows the new build time.
- No yellow notice about missing golfers. If Underdog spells a name differently from the logs, add a line to `data/config/player_aliases.csv` (`Underdog name,Name in the logs`) and the same pair to `playerAliases` near the top of the script block in `index.html`. Already matched: Benjamin James to Ben James, Zachary Bauchou to Zach Bauchou, Kris Ventura to Kristoffer Ventura, and John Keefer to Johnny Keefer.
- Spot-check a golfer you changed: click his + row to see the new play chance and the reason in the "Why" column.

### If the Action fails (red X)
- Click the failed run and open the step with the error.
- "override player not in pool" or "override event not found" is only a warning. Check the spelling in `overrides.csv`.
- A download error usually means GitHub raw had a hiccup. Click **Re-run jobs**.
- A Python error after you edited a CSV usually means a stray comma. Wrap names or notes that contain commas in "double quotes".

---

## Part 4: Changing the model (optional)
Settings are at the top of `scripts/build_projections.py` (season weights, skip-risk strength, injury haircut, and the play-chance limits for each status tier).
Field sizes and spots for limited events are in `data/config/schedule_2027.json`. Edit, commit, and the Action rebuilds.
The page settings (coverage thresholds, R1 weight, event-filter cutoff) are at the top of the script block in `index.html`.

For 2028, copy `schedule_2027.json` to a new season file, update the rounds and events, refresh the status and qualification CSVs, and change `HISTORY_YEARS` / `YEAR_WEIGHT` to 2025-2027.
