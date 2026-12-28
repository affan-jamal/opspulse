# Decisions

Why OpsPulse is built the way it is, and what was left out.

## The sync

**Why save the bookmark in the same transaction as the orders?**
Saved before the orders, a crash in between loses a page for good. Saved after them, a crash means
reading a page twice, which is harmless here, but for a moment the copy can hold orders without
their lines. In one transaction neither can happen, and nobody who reads the copy ever sees half a
page. `test_recovers_from_a_crash_at_every_command` fails if either is changed.

**Why a bookmark and not page numbers?**
Orders change while they are being read. With "give me page 7", one order moving up shifts all the
others, and one is skipped without anybody noticing. "Everything after this order" cannot skip.
The bookmark is the time of the last change plus the order's id, because many orders can change in
the same second. The sync never looks inside it, so the partner is free to change what is in it.
Microsoft Graph's delta links work the same way.

**What if an order changes in the middle of a sync?**
It moves to the end of the list and is read again there. Changes only ever move forward, so
nothing is missed.

**What is retried, and what is not?**
Busy (429), server errors (5xx), timeouts and cut connections are retried. Any other refusal (4xx),
such as a wrong key, is our own mistake and ends the run at once.

**Why is there chance in the waiting time?**
If a partner goes down, all its clients fail at the same moment. With fixed waits they would all
return at the same moment too, and knock it over again. The limit doubles with every attempt, up to
20 seconds, and the wait is a random time below it. A `Retry-After` from the partner comes first.

**Why is receiving an order twice harmless?**
Orders are inserted or replaced by their id, never added. A version that is older than the one we
have is ignored. Doing the same work twice gives the same result: the sync is idempotent.

**What if two syncs start at once?**
The second one leaves. It fails to get a lock that PostgreSQL holds for a connection, and that
PostgreSQL drops when the connection ends. A lock in a table or file would survive a killed
process and block every run after it.

**Why do the lines and payments come inside the order?**
Then an order is complete or absent. Three separate lists would need three bookmarks, and lines
could arrive before their order.

**Why is money sent as text?**
JSON numbers become binary fractions in most languages, and 0.1 + 0.2 is not 0.3 there. As text it
goes from `numeric` to `numeric` untouched.

## The comparison

**Why is the bookmark not enough?**
It only finds changes that carry a new date. A deleted order sends nothing. A price corrected by
hand in the shop's database keeps its old date. An order typed in late appears behind the bookmark.
And our own copy can be damaged. No bookmark can notice any of these.

**Why a fingerprint for each day?**
Fetching every order again would find everything, but it is 99,441 orders every time. A fingerprint
(an MD5 over one line per order: id, status, date, total, paid) is one short text for a whole day.
Only days that differ are fetched again. MD5 is fine here: nobody is attacking, it only has to
notice a difference. Databases such as Cassandra repair their copies with the same idea.

**Why month by month?**
The first version asked for all days at once. That took over a second, longer than the sync waited,
so it timed out again and again and never finished. It would have got worse with every new order. A
month takes the same time however old the shop is, and the place in the comparison is saved, so a
killed one continues.

**Why does it go round in a circle?**
Because `opspulse prove` found a mistake here. A killed comparison continued in May and ran to the
end, and called itself complete. But January had been compared many kills earlier, and 27 orders had
gone wrong there since. Starting from the front every time would be no better: a program that is
killed often would never reach the last month. So it continues where it was cut off, goes on from the
end to the beginning, and is complete when it is back at its own start.

**Why is an order that changed a second ago not repaired?**
The shop goes on selling while the comparison runs. The sync remembers the date of the last change
it has read. Anything later is not wrong, only still to come with the next page.

**What if the shop's system has a fault and returns almost nothing?**
Then the comparison would empty our copy. If more than 10% of all orders are suddenly gone, it stops,
removes nothing and reports it. A person has to look.

**What happens to a broken order?**
Everything in one transaction means one bad order fails the whole page. So the page is halved until
the bad order is alone: 9 steps for 500 orders. It goes into `ops.set_aside` with the reason, and the
last good version stays. The comparison asks for it again every time, until the shop has repaired it.

## Using the copy

**Why refuse an answer?**
Shipping a cancelled order costs more than waiting a minute. A person might notice that a list is
old. An AI agent does not: it takes what it gets for the truth. So the age is checked in front of
every answer, in one place, and the agent gets an error that says why.

**What counts as fresh?**
The start of the last run that finished, not its end. Whatever changed after that start may be
missing.

## Known limits

- **The fingerprint does not contain every field.** A secret change that only touches a delivery
  date or a product's id is not noticed. Add the field to `LINES` in `db.py`, on both sides.
- **The shop has to offer fingerprints.** Many real systems do not. Then compare the number of orders
  and their total for each day, which most can report, and fetch the days that differ.
- **The check and the page look into both databases.** That works because the shop is simulated. The
  sync itself only ever uses the API.
- **One shop.** With many, each would need a bookmark and a lock of its own.

## Left out on purpose

- **Celery and Redis.** One job that repeats does not need a queue. `opspulse sync --every 30` is a
  loop, and a failed round continues at the bookmark. Many shops at once would change that.
- **Machine learning and a cloud server.** They would add much code and prove nothing about the sync.
- **PostgreSQL's JIT** is switched off for our connections. Compiling these queries took longer than
  running them.
- **Alembic.** The tables are created when missing. The first change to a deployed database is the
  time to add migrations.

## The data

Every rule is enforced in code and listed in the [data dictionary](data/data_dictionary.md). The
numbers are from `reports/data_quality/`.

| Found in the data | Assumed at first | Decision |
|---|---|---|
| 789 `review_id`s repeat across 1,603 rows, always on different orders; 547 orders have >1 review | grain = one `review_id` | Key (`review_id`, `order_id`); no dedup |
| 278 customer + 7 seller rows have a zip prefix with no geolocation | missing FK → ERROR | WARNING: geo is enrichment; rejecting would orphan orders |
| 1,359 orders reached the carrier before approval, 23 the customer before the carrier | quarantine | WARNING + `has_lifecycle_anomaly` (1,396 orders); rejecting would orphan items, payments, reviews |
| 8 delivered orders have no delivery date; 6 undelivered have one | — | WARNING; such orders are not `is_delivered` |
| 2 zero-installment card payments, 9 zero-value payments, 3 `not_defined` | `installments >= 1` | WARNING, kept |
| Reconciliation: 98,362 MATCHED · 54 MINOR · 249 SIGNIFICANT · 775 NO_ITEMS · 1 NO_PAYMENT | tolerance TBD | ≤ R$0.01 / ≤ R$1 / more; NO_ITEMS bucket added |
| Geolocation: 261,831 exact-duplicate rows; 31 points outside Brazil | mean per prefix | Distinct in-Brazil points, **median** per prefix (19,011 prefixes) |
| 2016 holds 329 orders; Sep–Oct 2018 holds 20 | `analysis_date` = max purchase | Analysis window 2017-01-01 → 2018-08-31 (`in_analysis_window`) |
| 3.1% of real customers ordered more than once | RFM as a foundation | RFM left out |
| Zip prefixes are quoted 5-digit text; one file has a UTF-8 BOM | `zfill(5)`; try UTF-8 | Read everything as text with `utf-8-sig`; pattern checks instead of repair |
| Nothing fails a hard rule | big quarantine machinery | 0 rows rejected; the reject path is proven on fixtures instead |

A run fails if a table loses more than 1% of its rows, or if a key is missing or doubled. Outputs
replace the old ones only after every check has passed.

**An order's history** comes from its dates: bought, approved, handed to the carrier, delivered. The
source has no date for a cancellation, so a final status counts from the last date that is known.
