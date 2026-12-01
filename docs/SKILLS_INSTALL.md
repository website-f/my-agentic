# Installing skills (SKILL.md folders and zips)

My Agentic reads skills in the open Agent Skills layout, the same layout Claude Code uses:

```
<skill-name>/
  SKILL.md            frontmatter (name, description) + the instructions
  references/*.md     supporting files, subfolders allowed (references/domain/...)
  tools/*.py          scripts (listed for the person, never run by the app)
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
- For `tender-fulfillment`, a "Tools for this skill" section is put in front: the steps with
  My Agentic's own tender tools (below), so a small model knows what to call.
- The safety scan runs on everything; a blocking finding stops the import.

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

### The tender skill on My Agentic (the parent runs this)

Source: `C:\Users\mohdf\.claude\skills\tender-fulfillment` (the current copy; the
`Desktop\agentic-ai\tender-skills` repo is older). Copy it to the server outside the
repository (for example `scp -r` to `/root/skills/tender-fulfillment`), then:

```sh
cd /opt/my-agentic
docker compose -f docker-compose.yml -f docker-compose.vps.yml cp /root/skills/tender-fulfillment api:/tmp/tender-fulfillment
docker compose -f docker-compose.yml -f docker-compose.vps.yml exec api \
    python -m agentic.skills.folder_import --src /tmp/tender-fulfillment --workspace <slug> --dry-run
docker compose -f docker-compose.yml -f docker-compose.vps.yml exec api \
    python -m agentic.skills.folder_import --src /tmp/tender-fulfillment --workspace <slug> --private
```

Link it to the built-in ePerolehan skill if wanted: add `--link eperolehan-tender`.

`~/.claude/skills/eperolehan-skills` is not imported: its SKILL.md mentions the portal's
password fields, which the skill safety scan blocks, and My Agentic already has its own
`eperolehan-tender` skill and ePerolehan site playbook.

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
