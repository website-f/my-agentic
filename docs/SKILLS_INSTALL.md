# Installing skills (SKILL.md folders and zips)

My Agentic reads skills in the open Agent Skills layout, the same layout Claude Code uses:

```
<skill-name>/
  SKILL.md            frontmatter (name, description) + the instructions
  references/*.md     supporting files, subfolders allowed (references/domain/...)
  tools/*.py          scripts (listed for the person, never run by the app)
  scripts/*.js        page scripts for the browser (brought in; run in the task's browser page)
```

A skill lives in the workspace database, never in this repository. This repository is
public: company data (bidder profiles, supplier contacts, quotes, per-tender folders) must
never be committed here.

## 1. From a folder on the server (operator)

Copy the folder into the api container and run the importer there. Always run it with
`--dry-run` first: it lists what comes in (names and sizes only) and what is left out.

```sh
# on the server, from the app's folder (e.g. /opt/my-agentic)
docker compose cp ./tender-fulfillment api:/tmp/tender-fulfillment
docker compose exec api python -m agentic.skills.folder_import \
    --src /tmp/tender-fulfillment --workspace <workspace id or slug> --dry-run
docker compose exec api python -m agentic.skills.folder_import \
    --src /tmp/tender-fulfillment --workspace <workspace id or slug> --private
docker compose exec api rm -rf /tmp/tender-fulfillment
```

(Use the same `-f` files as the deploy, e.g. `-f docker-compose.yml -f docker-compose.vps.yml`.)

What happens:

- SKILL.md becomes an official skill (versioned; a second run with no change does nothing;
  a skill changed on the Skills page is not overwritten without `--force`).
- Instructions longer than 12,000 characters keep their first sections; the rest becomes
  the supporting file `instructions-continued.md`, which the instructions point to.
- Every markdown file under `references/` (subfolders too) becomes a supporting file. An
  agent loads one with `use_skill(name, file=...)`; a long file comes in parts
  (`part=2`, ...) or just its sections about some words (`find='LOA template'`).
- `tools/` scripts are listed in a generated `tools.md` (their first docstring line); no
  code is brought in. `tools/build_company_profiles.py` is never listed (private paths).
- `scripts/*.js` are page scripts (code that runs inside a web page, as Claude Code ran them
  with `evaluate_script`). They come in as supporting files `scripts/<name>.js.md` (the code
  in a js fence). `browser_run_script` runs a read-only one in the task's browser page; the
  ePerolehan flow tools run the rest in order (docs/EPEROLEHAN_FROM_MY_AGENTIC.md). They never
  run on the server. Other files in `scripts/` (e.g. `launch_edge.ps1`) are listed in
  `tools.md`. A skill zip download gives them back as `.js` files.
- For `tender-fulfillment`, a "Tools for this skill" section is put in front: the steps with
  My Agentic's own tender tools (below), so a small model knows what to call.
- The safety scan runs on everything; a blocking finding stops the import.
- `--reviewed` (operator only): you read the folder yourself. A "secret" finding that is only
  words about passwords (a rule "never store the eP password", a "Kata Laluan" field name)
  becomes a warning. A real value still stops it: a key (`sk-...`, a private key), an
  assignment like `password: xyz`, an IC or a card number.

### Running it again (updates)

The same command again updates in place and says what changed:
`Done: update <skill> (version N); files written W, unchanged U, removed R.` Changed files are
rewritten, unchanged ones left alone, files gone from the folder removed; unchanged
instructions make no new version. Use `--dry-run` with `--workspace` first: it prints
`Would update ...` with the same counts and writes nothing.

### Private data

Without `--private`, these stay out (so the method can be shared, and a dry run shows it):

| Left out | Why |
|---|---|
| `references/bidder-profile.md` | the bidding companies: registration, MOF, addresses, signatories |
| `references/suppliers.md` | supplier contacts and outcomes |
| `references/lessons-learned.md` | names agencies, companies and prices |
| section 8 of `references/corpus-notes.md` | hardware models with principal contacts |
| `tenders/` | per-tender costing, quotes and drafts (refused even with `--include`) |

`--private` brings them in, for the owner's own workspace only. A later run without
`--private` removes the private files it brought in before.

### The tender skills on My Agentic (the operator runs this)

Two skills, both from `C:\Users\mohdf\.claude\skills` on the laptop (the current copies):

| Skill | What it is | Import flags |
|---|---|---|
| `tender-fulfillment` | the content: analysis, Seksyen A/B, scoring, suppliers, LOA, eP SOP | `--private` |
| `eperolehan-skills` | the hands on the portal: hard rules, flow fingerprints, page scripts | `--reviewed --link eperolehan-tender` |

The api container's root filesystem is read-only; `/tmp` is writable. Copy the folders to
the server outside the repository (never into `/opt/my-agentic`), then stream each into the
container. Leave `tender-fulfillment/tenders/` behind (per-tender data, browser profiles):
the import does not bring it in anyway.

```sh
# on the laptop (Git Bash): pack both skills without tenders/ and caches, copy to the server
cd ~/.claude/skills
tar -czf /tmp/skills.tgz --exclude='tender-fulfillment/tenders' --exclude='__pycache__' \
    tender-fulfillment eperolehan-skills
scp /tmp/skills.tgz <server>:/root/skills.tgz

# on the server
mkdir -p /root/skills && tar -xzf /root/skills.tgz -C /root/skills
cd /opt/my-agentic
for s in tender-fulfillment eperolehan-skills; do
  tar -czf - -C /root/skills "$s" | docker compose -p my-agentic exec -T api \
      sh -c "rm -rf /tmp/sk/$s && mkdir -p /tmp/sk && tar -xzf - -C /tmp/sk"
done

# tender-fulfillment: the same command as on 2 Dec (dry run first, it prints the counts)
docker compose -p my-agentic exec -T api python -m agentic.skills.folder_import \
    --src /tmp/sk/tender-fulfillment --workspace <slug> --private --dry-run
docker compose -p my-agentic exec -T api python -m agentic.skills.folder_import \
    --src /tmp/sk/tender-fulfillment --workspace <slug> --private

# eperolehan-skills: --reviewed (its SKILL.md only mentions password fields)
docker compose -p my-agentic exec -T api python -m agentic.skills.folder_import \
    --src /tmp/sk/eperolehan-skills --workspace <slug> --reviewed --link eperolehan-tender --dry-run
docker compose -p my-agentic exec -T api python -m agentic.skills.folder_import \
    --src /tmp/sk/eperolehan-skills --workspace <slug> --reviewed --link eperolehan-tender

docker compose -p my-agentic exec -T api rm -rf /tmp/sk
rm -rf /root/skills /root/skills.tgz
```

What to expect: `eperolehan-skills` brings in about 22 files (`references/flow-fingerprints.md`,
the page scripts as `scripts/*.js.md`, `instructions-continued.md`, `tools.md` listing
`launch_edge.ps1`); its scan shows `warn: secret_mention` instead of a block.
`tender-fulfillment` reports which reference files changed since the last import
(`lessons-learned.md`, `suppliers.md`, `eperolehan-guide.md` changed since 2 Dec) and a new
version when its instructions or its "Tools for this skill" section changed.

## 2. Download a skill as a zip

On the Skills page, open a skill and press **Download** (owner, admin). The zip has
`<name>/SKILL.md` and `<name>/references/...`:

- the sections My Agentic added ("In this office", "Tools for this skill", the pointer to
  the continued part) are taken out, and `instructions-continued.md` goes back at the end of
  SKILL.md, so it is the skill as written;
- the generated `tools.md` is left out;
- private files are left out unless `?private=true` is added to the address
  (`GET /api/skills/{id}/export.zip?private=true`).

Install it:

- **Claude Code**: unzip into `~/.claude/skills/` (it becomes `~/.claude/skills/<name>/`).
- **Another My Agentic**: Skills page > Import a skill > Zip file (below).
- **Other agents** that read SKILL.md folders (Codex `AGENTS.md`, Hermes...): unzip where they
  look for skills, or point them at SKILL.md.

## 3. Install a zip on the Skills page (owner only)

Skills page > **Import a skill** > **Zip file**. The zip (up to 5 MB) needs a SKILL.md at its
top or in one folder. It is unpacked with limits (no paths outside the folder, no links,
only markdown and script files), then brought in exactly like a folder (section 1), and
published at once. Tick "Also bring in its company and supplier files" for `--private`.

API: `POST /api/skills/import-zip` with JSON
`{"filename": "x.zip", "data": "<base64>", "force": false, "private": false}`.

A link or pasted SKILL.md (Import a skill > Link / Paste text) still arrives as a proposal
for review, as before.

## 4. The tender tools the skill drives

These carry the method in code, so DeepSeek, gpt-4.1-mini or a local Qwen only orchestrate:

| Tool | What it does |
|---|---|
| `tender_analyze(file_id \| file_ids \| text)` | reads the whole document part by part with a strict JSON prompt; every date, time, number, code and reference is checked against the document text (what is not printed is dropped and listed, never guessed); parts merged, conflicts flagged (two closing dates), countdown, eP downtime, weights that do not add up, kod bidang against the bidder profile, purchase vs maintenance, anonymity rule; short summary + checklist; Excel summary; analysis page `wiki/tenders/<key>.md` |
| `tender_costing(tender \| items, margin_pct, sst_rate)` | costing sheet with formulas (qty x cost, margin, SST, totals, profit) and a Jadual Harga draft (RM, excluding SST); totals computed in code with the sheet's rounding |
| `tender_suppliers(item, brand, spec, region)` | principals, distributors, resellers from public pages; a contact is kept only when a read page shows it (with that page's URL); past suppliers from suppliers.md |
| `tender_rfq_drafts(tender, suppliers, ...)` | RFQ + LOA request per supplier (email draft in the mailbox, else in the Excel file) and a WhatsApp text with a wa.me link; the QT number only inside the LOA wording; emails without a source are dropped; one bidding company per tender (a second one is refused) |
| `tender_desk(action=start \| status \| log_reply)` | one background job per tender (results back to the same WhatsApp chat), an overview with RFQ replies, bounces and auto-replies read from the mailbox, replies logged |
| `tender_anonymity_check(file_id)` | a technical-envelope file checked for the bidder's names and email domains (with pages) and identifying file properties (PDF author/creator, Word/Excel creator and company) |

Nothing is ever sent or submitted by these tools: email drafts only; in ePerolehan a
person saves as draft (Simpan) and submits.

## 5. The ePerolehan tools the eperolehan-skills skill drives

| Tool | What it does |
|---|---|
| `browser_run_script(skill, script, args)` | one read-only page script of an installed skill, in the task's browser page |
| `eperolehan_flow(step, ...)` | the recorded click path: plan, login, whoami, find_qt, open, documents, download, rows, sedia_open, sedia_status, price_form, handover, logout |
| `eperolehan_fill(step, ...)` | the changes, each approved by a person: fill_sedia (one Simpan), upload, delete_upload |

Details, safety rules and limits: `docs/EPEROLEHAN_FROM_MY_AGENTIC.md`.
