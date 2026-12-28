# OpsPulse

**A shop takes orders, and a warehouse needs the same list. OpsPulse keeps the two lists equal, even
when the shop's system fails, the copying program is killed, or orders are changed in secret.**

![The live page: every stitch is one order. Some were just pulled out and fall down.](docs/page.png)

Every stitch is one order. Pull some out, kill the program, make the shop fail, and watch it put
everything right. Then switch to an ordinary script and see what stays broken.

## What it can take

| What goes wrong | What a simple copy does | What OpsPulse does |
|---|---|---|
| The program dies in the middle | Loses orders, or leaves half ones | Continues at exactly the same place |
| The shop is busy, down, slow or cut off | Stops, or asks a hundred times a second | Asks again, more and more slowly |
| An order is deleted, or changed without a new date | Never notices | Compares both sides and fetches what differs |
| One order is broken | Stops until somebody repairs it, or loses the whole page | Sets it aside and goes on, and asks for it again |
| The shop suddenly has almost no orders | Deletes its own copy too | Stops, removes nothing and says why |
| The copy is old | Shows old orders as if they were true | Closes the list, and refuses to answer an AI agent |

## The proof

`opspulse prove` kills the real process again and again while all of this happens, then compares
every row. The last run, with 99,441 real orders and 100 rounds:

| | Orders wrong at the end | Kills after which half orders were in the copy |
|---|---:|---:|
| Saves its place first, then the orders | 6,294 | 64 of 65 |
| Saves the orders first, then its place | 165 | 31 of 33 |
| **OpsPulse** | **0** | **0 of 100** |

The shop failed 172 times during OpsPulse's run, and 497 orders had to be repaired by
comparing. The page plays the recording.

## Run it

You need Docker, and the nine CSV files of the
[Olist dataset](https://www.kaggle.com/datasets/olistbr/brazilian-ecommerce) in `data/raw/olist/`:

```bash
kaggle datasets download -d olistbr/brazilian-ecommerce -p data/raw/olist --unzip

docker compose run --rm etl      # check the files and build the tables
docker compose run --rm load     # give them to the shop
docker compose up -d             # the shop's system, and the page with the real sync
```

Open http://localhost:8000. Only want to look? The same page also works without a server, with a
small model of the program in the browser: `python -m http.server -d src/opspulse/page`.

<details>
<summary>All commands, and running it without Docker</summary>

You need Python 3.12+, [uv](https://docs.astral.sh/uv/), a PostgreSQL database and the settings from
`.env.example`.

| Command | What it does |
|---|---|
| `uv run opspulse-etl run` | Checks the raw files and builds the tables (about 50 s) |
| `uv run opspulse load --now 2017-03-01` | Fills the shop's database, sets its date and empties our copy |
| `uv run opspulse provider` | Starts the shop's API on port 8001 |
| `uv run opspulse desk` | Starts the live page on port 8000, with a sync that it can kill |
| `uv run opspulse sync --every 30` | The sync by itself, as it would run in production |
| `uv run opspulse check` | Compares both sides, row by row |
| `uv run opspulse agent` | Lets an AI agent ask about orders |
| `uv run opspulse prove --kills 100` | Runs the proof. It empties the copy first |

</details>

## How it works

```text
raw CSV files ──► ETL with quality checks ──► shop's API ──HTTP──► sync ──► our copy ──► page, agent
                  (pandas, Parquet)           (FastAPI)            (httpx)  (PostgreSQL)
```

1. **Pages.** The shop sends changed orders in pages, and a bookmark with each. Orders and bookmark
   are saved in one transaction, so the copy is always exactly as far as the bookmark says.
2. **The comparison.** Some changes come without any message. So both sides work out a fingerprint
   of each day's orders, month by month, and a day that differs is fetched again.
3. **The rule for using it.** Whoever reads the copy first asks how old it is. `/health` reports it
   to a monitor.

Read [sync.py](src/opspulse/sync.py) first. Why it is built this way, what it cannot do and what was
left out: [docs/DECISIONS.md](docs/DECISIONS.md).

## Ask it from an AI assistant

`opspulse agent` speaks the Model Context Protocol (MCP) and offers three read-only tools:
`summary`, `next_to_ship` and `find_order`. For Claude Code, in this folder:

```bash
claude mcp add opspulse -- docker compose run --rm -T agent
```

An assistant cannot see that a list is old. So if the copy is older than two minutes, every tool
refuses and says so.

## Tests

```bash
uv run pytest        # needs no raw data
```

The tests of the sync, the page and the agent use a real PostgreSQL and a real HTTP server. They run
when `TEST_DATABASE_URL` names a server where databases may be created and dropped, as in CI. Two of
them stop the sync in front of every single database command, one after the other, and check each
time that no half order was saved and that the next run ends with an exact copy.

## What the first step produces

```text
data/staging/olist/*.parquet          typed, renamed, source grain (+ _source_row_number)
data/processed/core/*.parquet         canonical model + derived fields (delivery, lateness, ...)
data/processed/analytics/*.parquet    order_financial_summary, daily_sales
data/processed/quality/warnings.parquet  every WARNING, per record
data/rejected/olist/*.parquet         rejected rows: raw text untouched + run, file, row, reasons
reports/data_quality/latest_report.md gates, counts, every issue code with its meaning
```

Outputs are written to a scratch directory and promoted only if every check passes, so a
failed run never replaces good data. Re-running replaces outputs instead of appending.

## Layout

```text
src/opspulse/sync.py       the sync: pages, comparison, repairs
src/opspulse/provider/     the shop: its data, its API and its misbehaviour
src/opspulse/db.py         connection, tables (schema.sql) and comparisons
src/opspulse/warehouse.py  what the copy is for, and how old it may be
src/opspulse/desk.py       the server of the live page
src/opspulse/page/         the page, with the recording of the last proof
src/opspulse/agent.py      the door for AI agents
src/opspulse/prove.py      kills the sync on purpose and records what happens
src/opspulse/ordinary.py   the same sync without its safety nets, to compare
src/opspulse/etl/          raw files to checked tables
docs/                      DECISIONS.md, data/data_dictionary.md (generated)
reports/data_quality/      the reports of the last ETL run
```

## Data provenance

- All customers, orders, payments, products, sellers and reviews come from the Olist dataset
  (CC BY-NC-SA 4.0). Nothing in them is synthetic.
- Raw CSVs are never modified (they are mounted read-only in Docker) and never committed.
  Every run records their SHA-256 in `reports/data_quality/source_manifest.json`.
- The shop's system, its clock, its failures and its secret changes are simulated. Its orders are not.

## Licence

The code is under the [MIT licence](LICENSE). The Olist data, including the small samples in
`tests/fixtures/olist` and `src/opspulse/page`, stays under CC BY-NC-SA 4.0. The typeface Besley is
under the [SIL Open Font License](src/opspulse/page/besley-LICENSE.txt).
