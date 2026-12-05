# At-risk public datasets: inventory and acquisition reports

Checked 2 December 2026. **[V]** means verified: seen that day in the publisher's or archive's own files, headers, listings or
terms. **[U]** means unconfirmed: a secondary source, a search excerpt, or an inference. Every claim, its basis, every source URL
and the per-file sizes are in [at-risk/inventory.json](at-risk/inventory.json).
`node scripts/verify/at-risk.mjs` checks this report, and `--live` asks the sources again.

**State of the work (4 December 2026):** all ten datasets are downloaded to `D:/datasites-archive` on the owner's PC [V]. The nine
fixed downloads match their recorded SHA-256 and size [V]. The Water Quality Portal finished on 4 December: it holds every result the portal
dates up to that day, in all 56 states and territories [V] (see its report). All ten are also in the production R2 archive. Eight were archived by
GitHub workflows [V, from the workflow logs; those copies were not read back]. EJScreen and the Water Quality Portal were pushed from the
owner's PC on 4 December and read back in full: every file matches its SHA-256 and size [V]. The R2
ECHO snapshot was fetched separately from the one on D: and the two were not compared. All ten are published (table below), each
checked value by value against the originals through the production API [V]. To keep storage down:
- ECHO is published as the facilities with an enforcement or compliance record, plus the case table, refreshed monthly. The full 3.2 million
  facilities are in the raw archive.
- EJScreen is published once, as each edition's EJ index percentiles. The full files are in the raw archive.
- The Water Quality Portal (5 December) is published as a site catalog and yearly summaries of 23 key measures per site, made from the
  archive by a reduce step (`archive/wqp-summary/`, derived). The 449 million individual results stay in the raw archive.

The reports' other claims date from 2 December. Licence statements marked [U]
still need the publisher's terms read before `commercial_ok` is set.

## Held

| Dataset | Files | Bytes | In R2 production |
|---|---|---|---|
| EPA EJScreen | 13 | 24,755,306,787 | yes (read back) |
| CDC EJI | 10 | 262,730,750 | yes |
| EPA TRI | 77 | 4,759,623,507 | yes |
| EPA ECHO | 44 | 16,930,207,537 | yes (own snapshot) |
| CDC SVI | 29 | 936,333,027 | yes |
| NOAA Billion-Dollar Disasters | 71 | 6,777,172 | yes |
| USDA food security | 69 | 666,380,957 | yes |
| Embassy air quality | 6,841 | 896,034,418 | yes |
| Water Quality Portal | 3,986 | 32,716,322,045 | yes (read back) |
| FEMA Future Risk Index | 4 | 8,328,300 | yes |

## Published

Each is checked by its verifier against the production API after publishing [V, 4 December 2026]. `original` values are as the
publisher released them; `derived` values are computed here from the publisher's files, and the contract says how.

| Dataset | API dataset | Version | Contents | Label |
|---|---|---|---|---|
| EPA EJScreen | `pollutiondata/ejscreen-block-groups` | 2026-12-04.52381738e5 | 2,268,720 block-group rows, 10 editions, 2015-2024 (EJ index percentiles) | original |
| CDC/ATSDR Environmental Justice Index | `pollutiondata/environmental-justice-index` | 2026-12-04.3318dd4ed2 | 157,521 tracts (2022 and 2024 editions) | original |
| EPA Toxics Release Inventory | `pollutiondata/toxic-releases` | 2026-12-02.025d558ea1 | release totals by county, state and nation, 1987-2024 | derived |
| CDC/ATSDR Social Vulnerability Index | `healthdata/svi-county` | 2026-12-04.1e885d54a8 | 21,997 county rows, 7 editions | original |
| CDC/ATSDR Social Vulnerability Index | `healthdata/svi-tract` | 2026-12-04.0682cdad7d | 525,668 tract rows, 7 editions | original |
| NOAA Billion-Dollar Weather and Climate Disasters | `climatedata/billion-dollar-disasters` | 2026-12-03.796e7a75e6 | 22 releases, 1980-2024 | original |
| USDA Household Food Security (CPS Food Security Supplement) | `healthdata/food-insecurity` | 2026-12-04.b7e2ce926d | 24 national years, 2001-2024 | original |
| USDA Household Food Security (CPS Food Security Supplement) | `healthdata/food-insecurity-states` | 2026-12-04.9db3dc6bb3 | 2,288 state and national rows, 2001-2024 | derived |
| US embassy and consulate air quality (State Department, via AirNow) | `airdata/embassy-daily` | 2026-12-04.e7e01a363a | daily values at 88 posts, 2008-2026 | derived |
| FEMA Future Risk Index | `climatedata/future-risk-index` | 2026-12-04.fcdb0b2ab5 | 119,547 rows: 3,231 counties x 37 hazard projections | original |
| EPA Enforcement and Compliance History Online | `pollutiondata/echo-facilities` | 2026-12-04.8afaa28025 | 338,715 facilities with an enforcement or compliance record | original |
| Water Quality Portal | `waterdata/water-quality-sites` | 2026-12-05.a0c87abcfa | 1,157,502 monitoring locations with results | derived |
| Water Quality Portal | `waterdata/water-quality-measures` | 2026-12-05.edf10b75f3 | 21,448,971 rows: 23 measures by site, fraction, speciation, unit and year | derived |
| EPA Enforcement and Compliance History Online | `pollutiondata/echo-cases` | 2026-12-04.46a8b3494e | 137,259 civil enforcement cases, fiscal years 1971-2027 | derived |

ECHO facilities are a filtered subset with values as EPA published them. ECHO cases join EPA's case files into one row per case, leaving out defendant names. The Water Quality Portal tables count every archived result per site and summarize 23 measures (counts, non-detects, min, median, max of detected values; units as reported); `scripts/verify/wqp.mjs` recomputes them from the original ZIPs.

## Summary

Sizes here are the 2 December estimates; what is held is above.

| Dataset | State | Proposed site | Size | Main risk |
|---|---|---|---|---|
| EPA EJScreen | Removed; full copies in archives [V] | pollutiondata | 24.8 GB | Archive is the only source |
| CDC EJI | Available, both editions [V] | pollutiondata | 0.3 GB | Removed and restored once [U] |
| EPA TRI | Available, 1987-2024 [V]; TRI Explorer offline [V] | pollutiondata | 2.3 GB | Past years are revised in place |
| EPA ECHO | Available, 44 files [V] | pollutiondata | 16.9 GB a snapshot | Files overwritten weekly; no dated history |
| CDC SVI | Available, 7 editions [V] | healthdata | 0.8 GB | Files changed after publication |
| NOAA Billion-Dollar Disasters | Frozen at 2024; 21 releases archived [V] | climatedata | about 10 MB | No successor we may copy |
| USDA food security | Ended after 2024 [U]; files still up [V] | healthdata | about 0.6 GB | 1995-2009 only from NBER's copies |
| Embassy air quality | 89 folders, some still updating [V] | airdata | 0.9 GB | Feed has shrunk by most of its posts |
| Water Quality Portal | Available [V] | waterdata | about 37 GB zipped (extrapolated) | Legacy profile lacks new USGS data |
| FEMA Future Risk Index | One archived workbook [V]; FEMA refuses our client [V] | climatedata | 4 MB | Single custodian |

Together about 84 GB. At R2's list price of $0.015 per GB-month that is about $1.25 a month, before the 10 GB free allowance and
what the bucket already uses (not measured). Keeping a weekly ECHO snapshot would add about 880 GB a year ($13 a month after one
year); a quarterly one, 68 GB a year ($1 a month).

## Where this belongs

VisualizeData.org's code is its own repository, `Eric-Ness/visualizedata.org` (Astro pages and `pipeline/`). Its topic builders
read the .dev APIs, and `scripts/sync-visualizedata.mjs` copies back which pages use each dataset. So the data goes in this
repository, and charts are separate work there. None of the ten exists here today. airdata already reads AirNow files; it covers US
counties only.

## What the platform needs first

1. **A preservation store.** `docs/PLAN.md` describes a permanent raw archive, but `retention.py` deletes raw files that no kept version
   references, and only each month's first version is kept for good. A file revised twice in one month can be lost. Proposed: originals
   under an `archive/` prefix, which `retention.py` never lists (it collects only `blobs/sha256/` and `raw/`), with a ledger per
   dataset: URL, retrieval time, Last-Modified, size, SHA-256, record count.
2. **Streaming.** `fetch.py` holds whole bodies in memory and `store.py` writes them with one `put_object`. EJScreen's 2023 ZIP is
   5.9 GB and ECHO's largest is 3.0 GB, so acquisition needs streaming downloads and multipart uploads.
3. **A one-time acquisition workflow** with a time budget and progress log, run by hand, apart from the scheduled ingests.
4. **Minutes.** Scheduled ingests are budgeted at 1,573 of 1,800 a month, and some entries are already low (a water run took 26 minutes
   on 2026-12-02 against 11 listed; a wildfire run 7 against 2). Weekly checks for this group would cost roughly 60-100 a month
   (estimate), so re-measure the table first.

Every published row carries a `status` of `original`, `revised`, `derived` or `reconstructed`. Copies whose publisher is gone are
`original` only where an archive's checksum ties them to a capture of the publisher; PEDP's rebuilt tool and any recalculated index are
`reconstructed`.

## Reports

<a id="ejscreen"></a>
### 1. EPA EJScreen

- **Sources:** EPA `epa.gov/ejscreen` and `gaftp.epa.gov/EJScreen` (404 [V]). Archives: Zenodo 14767363 (one ZIP per year, MD5 per file [V]); Wayback captures, 311 files [V]; Harvard Dataverse JISNPL (17.1 GB, CC0 label [V]) and RLR5AX, which is mostly the EJAM software (7.5 GB [V]); Internet Archive `fed-archive-epa-combined-2026` [V].
- **Availability:** removed by EPA; a 404 today does not show it is permanent. PEDP runs a rebuilt v2.3 tool [V], which is a reconstruction. Removal date 5 February 2025 [U].
- **Coverage and gaps:** annual, 2015-2024, block group, and tract in later years [V]. The Internet Archive item claims 2015-2024 but has no 2019 [V]. No 2025 release located [U].
- **Acquisition and storage:** stream the ten ZIPs from Zenodo and check MD5, then compare members with Wayback captures. 24.8 GB; the CSVs alone would be a small fraction of it, since the geodatabases dominate [U].
- **Quality and verification:** Zenodo and Internet Archive MD5s match for the nine years both have [V], so the archive.org copy (faster) is fetched and checked against Zenodo; all ten yearly ZIPs held here match Zenodo's MD5s [V]. Contents not opened. Variables and formulas change between years (demographic index, supplemental indexes in 2022), so years must not be joined as one series without the column files [U].
- **License:** EPA work, public domain in origin [U]; Zenodo labels its deposit CC BY 4.0 and Dataverse CC0 [V]. Credit the depositor either way.
- **Integration and open issues:** published once (PR 82) as each edition's 15 EJ index percentiles by block group, read by HTTP range requests from the archive.org and Zenodo ZIPs with each member's CRC-32 checked [V]. The ten editions use three column layouts, mapped to one schema; indexes an edition lacks are empty. Every value equals EPA's national CSVs in the ten ZIPs on D: (`scripts/verify/ejscreen.mjs`, through the production API) [V]. The full files stay in the archive only.

<a id="eji"></a>
### 2. CDC/ATSDR Environmental Justice Index

- **Sources:** ATSDR download page; `eji.cdc.gov` CSV and geodatabase for 2022 and 2024 [V]. Archives: Zenodo 14675861 (2024 edition, CC0 [V]); Wayback state files [V]; University of Chicago, listed as metadata-only [V].
- **Availability:** available [V]. Removed in early 2025 and restored under a court order [U].
- **Coverage and gaps:** two editions, 2022 and 2024 [V]. The 2024 edition adds a climate burden module (map services named `OverallEnvironmentalJusticeIndexAndClimate_2024` [V]). County map PDFs (15.7 GB on Zenodo [V]) are derived products.
- **Acquisition and storage:** plain GETs; 0.34 GB including the Zenodo copy. The county PDFs are left out.
- **Quality and verification:** the official 2024 geodatabase and the Zenodo copy are the same file (same SHA-256) [V]. The official 2024 CSV is a 24.9 MB ZIP and the Zenodo CSV is 79.4 MB unzipped [V], so compare contents, not sizes.
- **License:** US federal work [U]; Zenodo copy CC0 [V].
- **Integration and open issues:** one `table` per edition on pollutiondata; ranks are relative to the edition, so no cross-edition changes. Weekly conditional check.

<a id="tri"></a>
### 3. EPA Toxics Release Inventory

- **Sources:** EPA Basic Plus ZIPs (38 URLs in the inventory [V]) and Basic CSVs from `data.epa.gov/efservice` [V]. Archive: the Internet Archive EPA item says it includes TRI [U].
- **Availability:** available [V]. TRI Explorer offline since 4 November 2026 for extended maintenance [V]; its return in 2027 is [U].
- **Coverage and gaps:** reporting years 1987-2024 [V], processed through 5 November 2025 [V]. No 2025 data found [U]. Chemicals and industries were added over time, so totals across years are not comparable without a core list [U].
- **Acquisition and storage:** 38 conditional GETs, 2.27 GB [V]. Use GET, not HEAD, on efservice: HEAD answers 500 and GET 200 [V].
- **Quality and verification:** EPA says past years are revised in place [V], so each refresh is kept as a new release. Dioxins are in grams, everything else in pounds [V].
- **License:** US federal work [U].
- **Integration and open issues:** facility and county-by-year release totals as tables, original ZIPs as files. On pollutiondata.

<a id="echo"></a>
### 4. EPA Enforcement and Compliance History Online

- **Sources:** 44 ZIPs on EPA's data downloads page [V]. Archive: the Internet Archive EPA item says it includes ECHO [U].
- **Availability:** available; most files rewritten within the week before 2 December [V]. The demographics file is unchanged since 12 May 2025, and AFS, the older air system, since 22 May 2019 [V].
- **Coverage and gaps:** discharge reports from before FY2009 through FY2026 [V]; air, hazardous waste, drinking water, enforcement cases and facility registry are current-state files. No dated past snapshots are published [V].
- **Acquisition and storage:** all 44 ZIPs retrieved from 22:15 UTC on 2 December to 00:29 UTC on 3 December 2026: 16,930,207,537 bytes [V]. SHA-256, member count and record count per file are in the inventory. `archive-echo` takes a snapshot monthly, and the first production one stored 44 files on 3 December [V]. The largest is NPDES effluent violations (3.0 GB), then pre-2009 discharge reports (1.4 GB) [V].
- **Quality and verification:** all 44 match their SHA-256 and size, and no ZIP member fails its CRC [V]. Every member was read: 173 CSVs and 2 PDFs, 199.4 GB unzipped, 624,147,595 records without headers [V]. Line counts overstate this: 20 CSVs have line breaks inside fields (`CASE_ENFORCEMENTS` has 252,276 lines and 137,259 records), so a parser must honour quotes [V]. Two CSVs have only a header [V]. Records are counted, not checked for meaning, duplicates or agreement between files. No EPA checksums were found to compare [U]. Files are rewritten even when years are old, so compare contents before calling something a revision.
- **License:** US federal work [U]. `SDWA_PUB_WATER_SYSTEMS` has e-mail and telephone columns and `CASE_DEFENDANTS` has defendant names [V]; leave out or review those before publishing tables. Whether they identify individuals was not checked [U].
- **Integration and open issues:** monthly full snapshots (decided 2026-12-02), with a small served subset (exporter, drinking water, cases) proposed.

<a id="svi"></a>
### 5. CDC/ATSDR Social Vulnerability Index

- **Sources:** `svi.cdc.gov` CSV and geodatabase, tract and county, plus ZCTA for 2022 [V]. Archives: Zenodo 14848086 (2022, CC0 [V]), Wayback [V]. Zenodo 14812525 (2012-2021) is recalculated with findSVI [V], so it is `reconstructed`.
- **Availability:** available [V]. Zenodo's deposit says it was removed on 31 January 2025 [U].
- **Coverage and gaps:** 2000, 2010, 2014, 2016, 2018, 2020, 2022 [V]. No 2024 edition at the expected URL [V]; absence of one is [U]. Puerto Rico is separate [V].
- **Acquisition and storage:** conditional GETs, about 0.8 GB [V].
- **Quality and verification:** today's `SVI_2022_US.csv` is 61,102,059 bytes, modified 25 November 2024; the copy taken on 28 October 2024 is 76,542,263 [V]. Cause unknown: keep both and diff them. The 2000 files were rewritten on 10 December 2025 [V].
- **License:** US federal work [U]; Zenodo copy CC0 [V].
- **Integration and open issues:** one `table` per edition on healthdata. Variables and missing-value codes change by edition, and CDC advises against comparing versions.

<a id="billion-dollar-disasters"></a>
### 6. NOAA Billion-Dollar Weather and Climate Disasters

- **Sources:** NCEI events CSV, and accession 0209268 (DOI 10.25921/stkw-7w73) with 21 releases [V].
- **Availability:** files still served; NCEI ceased support in May 2025 [V]. Climate Central continues the series [V].
- **Coverage and gaps:** 403 events, 1980-2024 [V]; releases from 17 March 2020 to 21 January 2025, plus yearly CSVs ending 2017 onward [V]. Nothing after 2024 from NOAA [V].
- **Acquisition and storage:** plain GETs, under 10 MB.
- **Quality and verification:** SHA-256 recorded for the last CSV [V]. Comparing the releases shows which costs were revised. Costs are in millions of dollars, CPI-adjusted to the release year, so releases are not directly comparable.
- **License:** NOAA product; its accession lists citation and liability terms and no reuse limit [V]. Some inputs are proprietary (ISO PCS), but only event totals are published. Climate Central forbids bulk downloading and automated use, and commercial use without permission [V], so its updates are not ingested.
- **Integration and open issues:** `table` of events with a `release` column on climatedata. Status: discontinued upstream. Writing to Climate Central for permission is the owner's call.

<a id="food-security"></a>
### 7. USDA Household Food Security

- **Sources:** ERS pages and chart workbooks [V]; Census CPS December supplement microdata [V].
- **Availability:** files up [V]. USDA ended the report and the supplement in September 2025, and December 2025 was not fielded [U]. ERS still describes the survey as annual [V].
- **Coverage and gaps:** microdata listed for 2010-2024 [V]; the 2025 folder has none [V]. 1995-2009 not located at Census [U]: year pages answer but list only newer files, and the guessed file names 404 [V]. NBER hosts all of 1995-2009 (16 files: April 1995, September 1996, April 1997, August 1998, April 1999, September 2000, April and December 2001, then December 2002-2009), with documentation and programs [V, 4 December]. These are staged at `D:/datasites-archive/food-security-1995-2009` (108 files, 282,342,176 bytes, every ZIP's CRC checked) [V]. Whether NBER's copies are unaltered from Census's is unconfirmed [U]. ICPSR also lists some years [U], behind a login.
- **Acquisition and storage:** conditional GETs, about 0.6 GB for 2010-2024 with replicate weights (estimate from listings).
- **Quality and verification:** recompute a published national rate from microdata and compare it with ERS's workbook before publishing any derived table. Survey methods changed in the early years [U].
- **License:** US federal work [U]. IPUMS copies cannot be redistributed freely [U], so do not use them. Publish aggregates; keep household records as the public-use originals only.
- **Integration and open issues:** ERS series as published (`original`), and state rates computed from microdata (`derived`), on healthdata. December 2001-2009 are now derived from NBER's copies (PR 83), read in CI from the R2 archive because NBER answers GitHub's runners with 403 [V]. There are no margins of error for those years, since no replicate weights were released [V]. Pooled 2007-2009 equals ERS's printed state table in all 52 rows [V]; 2001-2003 and 2004-2006 come within 0.17 points of ERS's printed averages, cause unknown [U]. The 1995-2000 and April 2001 supplements stay archived only: they were fielded in other months with a different screen, and ERS's series starts in 2001.

<a id="embassy-air"></a>
### 8. US embassy and consulate air quality

- **Sources:** AirNow's `EmbassyHistorical` folder [V]; the AirNow hourly files [V]; the EPA embassy map [V].
- **Availability:** history available and the feed much reduced, not ended: State Department rows in one hourly file went 70, 19, 7 (February 2025, April 2025, December 2026) [V], and 19 posts have 2026 files [V]. `dosairnowdata.org` did not respond [V]; that does not show it is gone for good.
- **Coverage and gaps:** 89 folders, 88 with yearly files, 2008 (Beijing) to 2026 [V]. 5,975 PM2.5, 828 ozone and 38 PM10 files [V]. 69 of the 88 have no 2026 file [V].
- **Acquisition and storage:** list the bucket and fetch changed files; 896 MB, or 485 MB for yearly files alone [V].
- **Quality and verification:** -999 for missing, with QC flags [V]. 486 files are in a folder for another year [V]: reconcile against the yearly files. Times are local, so convert with a named time zone. Check that recent rows really are US-operated [U].
- **License:** US State Department data through AirNow. AirNow asks that values not be altered and calls them preliminary; terms for this folder not read [U].
- **Integration and open issues:** daily means per post (`derived`) with hourly originals, on airdata. Acquire early: files are still being rewritten.

<a id="wqp"></a>
### 9. Water Quality Portal

- **Sources:** waterqualitydata.us, WQX 2.2 (legacy) and WQX 3.0 (beta) [V]; EPA modernization guide [V]. `waterdata.usgs.gov` refused our client with a 403, so its blog was not read [V].
- **Availability:** available [V].
- **Coverage and gaps:** 451,058,260 results at 1,159,221 sites [V]. The legacy profile has no USGS results after 11 March 2024 [V]; they are in the beta profile [V], whose counts were not measured.
- **Acquisition and storage:** by state and year with pauses. About 37 GB zipped and 410 GB as CSV, extrapolated from one county-year [U]. EPA says the system is past its design capacity [V], so a full pull takes many days of polite requests. `datasites_core.wqp` collects it one request at a time.
- **Quality and verification:** check each chunk against the portal's result-count header. Units, fractions and detection limits vary by provider, so do not harmonize silently.
- **License:** federal data are public domain [U]; records come from more than 400 organizations, so per-organization terms need checking.
- **Integration and open issues:** the owner chose everything (2026-12-02). **Acquired 2-4 December** [V]: 3,986 files, 32,716,322,045 bytes. Each state was split into date windows, each ZIP's rows were counted after its CRC was read through, and the rows were reconciled with the portal's result-count header. The archive holds 448,985,465 of the portal's 449,003,811 results. In every state the portal's count of results dated 1800-01-01 to 2026-12-04 equals what is held. The other 18,346 are 588 future-dated and 17,758 that no date filter matches (undated, or before 1800), counted per state on 4 December [V]. A Montana 2026 window that failed on 3 December was fetched on 4 December [V]. In R2 production and read back on 4 December [V]. **Published 5 December** as `waterdata/water-quality-sites` (1,157,502 sites) and `water-quality-measures` (21,448,971 yearly rows for 23 measures, chosen from a tally of all 4,839 characteristic names) [V]. A reduce step read all 448,985,465 results into per-state summaries (178 MB, `archive/wqp-summary/`), and the portal's station list (2,900,430 locations, 92 MB) was archived as `wqp-stations` for coordinates [V]. Delaware and Rhode Island were recomputed from the original ZIPs and match the production API row for row, as did DC and Vermont against a local build [V]. Unit conversion and licences of non-federal contributors remain open [U].

<a id="future-risk-index"></a>
### 10. FEMA Future Risk Index

- **Sources:** Fulton Ring's copy on GitHub, workbook and dictionary [V]; technical document at Harvard [V]. The repository is under the Unlicense [V].
- **Availability:** FEMA answered 403 to our client on three pages [V], so its state is not known from here. Removal in February 2025 is [U].
- **Coverage and gaps:** 3,231 counties, 191 columns: coastal flood, drought, extreme heat, hurricane and wildfire, mid- and late-century, two warming levels [V]. One release (5 December 2024 in its file name). No tract version located [U].
- **Acquisition and storage:** 4 MB, pinned by commit and SHA-256 [V]. The parent National Risk Index is archived in the Wayback Machine for v117, v118.0, v118.1 and later (6.35 GB [V]); it is outside the request unless the owner wants it.
- **Quality and verification:** dictionary and workbook both have 191 fields [V]. One custodian: look for a second copy to compare before calling it verified against FEMA.
- **License:** FEMA work, public domain in origin [U].
- **Integration and open issues:** `table` on climatedata. These are projections (`derived`), not observations. Label it as an archived copy of a withdrawn dataset.

## Decisions

Made by the owner on 2 December 2026:

1. **Placement:** EJScreen, EJI, TRI and ECHO go on a new site, `pollutiondata.dev`, which the owner has since bought. The others go to the
   sites proposed above.
2. **Storage:** all ten datasets, staged at `D:\datasites-archive` on the owner's PC first.
3. **Water Quality Portal:** everything.

4. **ECHO:** one full snapshot a month (about 203 GB a year).

Still open: whether to ask Climate Central for permission to carry its
post-2024 events.

## Not acquired, and why

Everything held on D: is also in R2 production. Not obtained: post-2024 billion-dollar events (terms), FEMA's own pages (403), USGS's blog (403), usda.gov's
announcement (403), DataLumos (403) and the University of Chicago's EJI files (metadata-only) were not obtained. Refused hosts were not
retried with another User-Agent.
