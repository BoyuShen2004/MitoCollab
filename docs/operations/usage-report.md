# Usage report

`manage.py usage_report` counts how the platform was actually used: tasks,
volumes and their sizes, submission rounds, review decisions, label comments,
hard cases, measured annotation time, review waiting time and the number of
people involved, per project and in total.

It only reads. The command runs in a database transaction that PostgreSQL
itself keeps read-only (`SET TRANSACTION READ ONLY`, always rolled back), and
with `--count-instances` it opens label files read-only. Its output goes to
stdout.

Real usage lives only in a production deployment. Do **not** run the command
from, or deploy it to, the production checkout, and do not point it at the
live production database. Instead: dump the production database, restore the
dump into a separate database, and run the command from a development checkout
against that copy. The steps below do exactly that, and stop the process from
writing any file at all.

## Options

| Option | Meaning |
| --- | --- |
| `--project ID` | Only this project; repeat for several |
| `--since DATE`, `--until DATE` | Event window: `--since` inclusive, `--until` exclusive. `YYYY-MM-DD` (midnight, server time zone) or an ISO 8601 datetime |
| `--exclude-user USERNAME` | Drop a test or demo account; repeat for several. An unknown name is an error |
| `--format json\|csv` | Output format (default JSON) |
| `--count-instances` | Count distinct non-zero ids in each volume's official label. Slow: it reads every label |
| `--from-json PATH` | Convert a saved JSON report (for example to CSV) without touching the database |

What the filters apply to:

- `--exclude-user` removes tasks assigned to that account, and every
  submission, review decision, label comment, hard case, hard-case message
  and work interval the account made.
- `--since`/`--until` limit **events**: submissions, review decisions, label
  comments, hard cases, hard-case messages, and work time (clipped to the
  window). Task status counts and the volume list describe the database as it
  is at the time of the dump.

## Output

JSON has `projects` (one entry per project, including a per-volume list) and
`total` (all projects pooled). The total is computed from the pooled raw
data, so its medians and quartiles are real pooled statistics and a person
active in two projects counts once. CSV has one row per project and a `TOTAL`
row, with nested keys flattened to `a.b.c`; the per-volume list is JSON only.

| Key | Meaning |
| --- | --- |
| `period.first_submission_at`, `last_submission_at` | First and last submission in scope |
| `tasks.total`, `tasks.by_status.*` | Tasks and their current status |
| `volumes.count` | Volumes that have at least one task in scope |
| `volumes.registered` | All volumes registered in the project |
| `volumes.items[]` | Per volume: `shape_zyx`, `voxel_size_zyx_um` (µm), `instances` |
| `volumes.instances_total` | Sum of `instances` over the volumes that could be counted (`null` without `--count-instances`) |
| `submissions.total`, `rounds_per_task`, `tasks_without_submission` | Submissions, and how many tasks were submitted once, twice, … |
| `review_decisions.*` | Approve / reject / request-revision decisions |
| `label_comments` | Comments a reviewer attached to a single object |
| `hard_cases.*` | Created, resolved, open, discussion messages, and per category (`uncategorised` = no category) |
| `time.annotator_work_seconds` | Measured annotation time (the same intervals as the task timer, `annotation.timing`). Two tabs open at once count once |
| `time.work_seconds_per_task` | n, median, quartiles, min and max over tasks with recorded time |
| `time.untracked_tasks` | Tasks on volumes exempt from time tracking (legacy volumes): their time is unknown, not zero |
| `time.review_wait_hours` | Hours from a submission to its review decision: n, median, quartiles |
| `people.annotators` | Distinct people who submitted or recorded work time |
| `people.managers` | Distinct people who made a review decision or wrote a label comment |

`instances` is `null` when the volume has no official label or the file
cannot be found or read. The official label is the volume's registered label
(`Volume.label_path`): an approved result after an approval, otherwise
whatever label the volume was registered with, for example a prediction.

## Running it against a copy of production

These steps run on the lab host. Replace the names if your deployment differs.
They assume:

- the production database `mito_production_v1_1_0` is in the Docker container
  `mito-dev-postgres`, superuser `mito`;
- the development database server is the container `mito-dev-public-postgres`
  (superuser `mito_dev_public`), and the development role is `mitocollab_dev`;
- the development checkout is `/home/weidf/shenb/mitocollab-dev`, whose `.env`
  holds the `mitocollab_dev` password;
- production's `MITO_DATA_ROOT` is
  `/home/weidf/shenb/mito-data-studio-production-v1.1.5/var/data`.

1. Dump production. `pg_dump` only reads; it does not lock out the running
   service.

   ```bash
   mkdir -p ~/mitocollab_usage
   docker exec mito-dev-postgres pg_dump -U mito -d mito_production_v1_1_0 \
     --format=custom --no-owner --no-privileges \
     > ~/mitocollab_usage/mito_production_v1_1_0-$(date +%Y%m%d).dump
   ```

2. Create a separate database for the copy, owned by the development role.
   Use a name that cannot be mistaken for a live database.

   ```bash
   docker exec mito-dev-public-postgres createdb -U mito_dev_public \
     -O mitocollab_dev mitocollab_usage_snapshot
   ```

3. Restore the dump into it, then make the copy read-only by default.

   ```bash
   docker exec -i mito-dev-public-postgres pg_restore -U mito_dev_public \
     -d mitocollab_usage_snapshot --no-owner --role=mitocollab_dev --exit-on-error \
     < ~/mitocollab_usage/mito_production_v1_1_0-YYYYMMDD.dump
   docker exec mito-dev-public-postgres psql -U mito_dev_public -d postgres -c \
     "ALTER DATABASE mitocollab_usage_snapshot SET default_transaction_read_only = on"
   ```

4. Run the report. The production label files can only be read by the
   production service account, so the command runs as root, but inside a
   throwaway systemd unit whose whole file system is mounted read-only
   (`ReadOnlyPaths=/`): the kernel refuses any file write by the process. The
   database connection is redirected with environment variables for this one
   process; the development `.env` is not edited.

   ```bash
   cd /home/weidf/shenb/mitocollab-dev/backend
   sudo systemd-run --quiet --wait --pipe --collect \
     -p ReadOnlyPaths=/ -p PrivateTmp=yes \
     --working-directory=/home/weidf/shenb/mitocollab-dev/backend \
     /usr/bin/env HOME=/tmp PYTHONDONTWRITEBYTECODE=1 \
       MITO_DB_NAME=mitocollab_usage_snapshot \
       MITO_DATA_ROOT=/home/weidf/shenb/mito-data-studio-production-v1.1.5/var/data \
       MITO_EXPECTED_DATA_ROOT= MITO_EXPECTED_DB_NAME= MITO_EXPECTED_FINGERPRINT= \
       MITO_EXPECTED_CHECKOUT= MITO_EXPECTED_BIND= \
     /home/weidf/shenb/mitocollab-dev/venv/bin/python manage.py usage_report \
       --format json --count-instances \
       --exclude-user admin --exclude-user alice \
     > ~/mitocollab_reports/usage_report.json
   ```

   `--count-instances` reads every official label; for about a hundred
   2048 × 2048 × 256 volumes expect it to take hours. Run it in `tmux` or
   `screen`.

5. Make the CSV from the JSON instead of counting again (as the development
   service account, which can read the checkout's `.env`; this step does not
   touch any database):

   ```bash
   sudo -u mitocollab-dev env HOME=/tmp PYTHONDONTWRITEBYTECODE=1 \
     ../venv/bin/python manage.py usage_report \
     --from-json ~/mitocollab_reports/usage_report.json --format csv \
     > ~/mitocollab_reports/usage_report.csv
   ```

6. When the numbers are no longer needed, drop the copy and the dump:

   ```bash
   docker exec mito-dev-public-postgres dropdb -U mito_dev_public mitocollab_usage_snapshot
   rm ~/mitocollab_usage/mito_production_v1_1_0-YYYYMMDD.dump
   ```

Record the dump date with the numbers: the report describes production as it
was when it was dumped.
