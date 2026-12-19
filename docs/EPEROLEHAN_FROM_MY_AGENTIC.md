# ePerolehan from My Agentic

Tenders end to end from My Agentic: the tender tools (analysis, costing, suppliers, RFQs,
anonymity check) and now the ePerolehan (eP) supplier portal itself, the way Claude Code did
it. Claude Code used two skills: `tender-fulfillment` (what to write) and `eperolehan-skills`
(the hands on the portal: hard rules, `references/flow-fingerprints.md` with the exact URLs,
element ids, texts and timings, and page scripts in `scripts/*.js`). Both are imported into
My Agentic (docs/SKILLS_INSTALL.md), and three tools run the same click path.

## What works

| Tool | What it does | Approval |
|---|---|---|
| `eperolehan_flow(step='plan')` | the click path and today's rules (no browser) | none |
| `eperolehan_flow(step='login', login=...)` | opens `/web/epapp/dashboard` (it redirects to `/ssologin`), finds "ID Log Masuk :", "Kata Laluan:" and "Log Masuk", types a **saved login** with `browser_login` (the AI never sees it), then whoami. `switch=true` logs out first (another company) | the agent's browser_login setting |
| `eperolehan_flow(step='whoami', company=...)` | runs `whoami.js`: "Akaun Saya NAME" and the proposal header; stops when another company is signed in | none |
| `eperolehan_flow(step='find_qt', qt='QT...')` | Pemberitahuan: Subjek search (select = 3, a real click on "Cari"), the subject link, then the qtId from "supplier-proposal?qtId=" | none |
| `eperolehan_flow(step='open', qt_id=...)` | `/web/epapp/supplier-proposal?qtId=<n>` (a navigation timeout is harmless), then whoami: No. Cadangan, status | none |
| `eperolehan_flow(step='documents')` / `step='download', name=...` | reloads the proposal (eP blocks repeat downloads otherwise), tab "Dokumen Sebut Harga / Tender", lists or downloads one document into the company's files | none |
| `eperolehan_flow(step='rows', tab=tech/fin/both)` | `list_rows.js` on Cadangan Teknikal and Cadangan Kewangan: T<n>/K<n>, [DONE], files, upload buttons | none |
| `eperolehan_flow(step='sedia_open', tab, row)` | clicks the row's "Sedia", then polls `wait_sedia.js` (never `wait_for`: its snapshot is huge) | none |
| `eperolehan_flow(step='sedia_status')` | `sedia_status.js`: notes filled, Ya count, "Teks" rows (note only, no Ya/Tidak by design) | none |
| `eperolehan_flow(step='price_form')` | opens K0's Sedia if needed and reads it with `read_price_form.js` (read only) | none |
| `eperolehan_flow(step='handover')` | reloads the proposal, whoami, rows of both tabs, and asks for the open-items table | none |
| `eperolehan_fill(step='fill_sedia', page=...)` | the Sedia table the person approved (a page with `\| row \| ya \| note \| expect \|`, inline `answers`, or a csv/xlsx `file_id`): checks the rows exist and that each `expect` matches the row's own label, refuses notes naming the bidder (bidder profile), sets the values **silently** (no change events: one ajax per field took 30+ minutes), then ONE "Simpan" and waits for exactly "Rekod berjaya dikemas kini." | a person, every call |
| `eperolehan_fill(step='upload', kind, row, file_id)` | a Teknikal file must pass `tender_anonymity_check` first (in code); then `open_upload.js`, the "Pilih" file chooser, `confirm_upload.js`; the row shows the file name | a person, every call |
| `eperolehan_fill(step='delete_upload', kind, row)` | `delete_upload.js` (Del, then "Ya"); "PrimeFaces not ready" reloads and tries once more | a person, every call |
| `browser_run_script(skill, script, args)` | one **read-only** page script of an installed skill (whoami, sedia_status, verify_sedia, read_price_form, check_alignment, wait_sedia) with JSON args; its result comes back as page data | follows browser clicks |

The tender desk checklist and the tender skill's tool guide now end with the eP step, and the
site playbook `wiki/sites/eperolehan.gov.my.md` (rev 3) names the flow tools.

## How to run it

1. Install both skills (docs/SKILLS_INSTALL.md), and save one login per bidding company on
   the **Logins** page (hosts `eperolehan.gov.my`), e.g. `eP Syarikat A`.
2. Link the laptop: **My computers**, install the PC app, press **Allow** for
   `eperolehan.gov.my` (see "Where the browser runs").
3. Ask in a task (eP work runs inside a task: in chat say "do it in the background", or use
   Browse for me in tender mode), for example: "Prepare QT260000000012345 on ePerolehan as
   Syarikat A: download the documents, list the rows, fill the Sedia from
   wiki/tenders/qt12345-sedia.md, upload the LOA (Kewangan row 12). Save as draft only."
4. Approve each `eperolehan_fill` card after reading what it changes.
5. Read the hand-over table, check the proposal yourself, and press Serah yourself.

The exact order the AI follows (from the fingerprints "Exact click path"):
login -> whoami -> open (qtId from the Pemberitahuan link) -> rows (both tabs) -> uploads
(open_upload -> Pilih -> confirm_upload; replace = delete_upload first) -> Sedia
(sedia_open -> fill_sedia -> one Simpan -> open -> sedia_open -> sedia_status) -> handover.
Timings: login 3-8 s, proposal 5-20 s, upload 5-15 s (large brochures longer), Sedia 5-15 s,
Simpan 3-10 s.

## Safety rules (in code, not only in the prompt)

- **Never Serah / Hantar / Selesai / sign.** No flow step presses them. `browser_submit` (a
  person approves every call) still cannot press them on eperolehan.gov.my unless the
  person's own latest message asks for it ("sila serah sekarang"; "jangan serah" does not
  count; text the AI read in a page or an email never counts): the browser service refuses
  them otherwise (`FINAL_BLOCKED`). "Simpan" (save as draft) is the end state.
- **Passwords:** only saved logins, typed by the browser service into the password field;
  never in chat, memory, a script or a page. `login.js` is never run. No saved login: the AI
  asks you to add one, or to sign in yourself in the browser window.
- **One tender, one bidding company.** whoami before every change; the company that made the
  first change to a QT is remembered, and another company is refused for that QT (bidder
  switch protocol: the old drafts are checked empty first, by your screenshots or a read-only
  login).
- **Technical envelope anonymous:** uploads to Cadangan Teknikal pass
  `tender_anonymity_check` first; Sedia notes naming a bidder company are refused.
- **Only the skill's own scripts.** `browser_run_script` runs only scripts shipped in an
  installed skill, never code the AI wrote; scripts that click or fill run only inside the
  flow tools; scripts touching cookies, storage, the network or eval are never run; they run
  only on eperolehan.gov.my pages.
- **Downtime:** every Friday 10:00 pm to Saturday 6:00 am (Malaysia time) every eP step is
  refused (eP is down; a half-saved Sedia would be lost).
- **One session per account:** eP drops the older session when the same account signs in
  elsewhere; do not use the account on your own browser while the AI works with it.

## Where the browser runs

ePerolehan work for a person always goes through that person's **own linked PC** (P92,
`devices/tunnel.py`): the AI's browser opens as a visible Chrome/Edge window on the laptop
(its own profile), on the laptop's own internet line (a Malaysian IP), and you can watch it or
sign in yourself in that window. If the laptop is not linked, off, or has not allowed
`eperolehan.gov.my`, the task is refused with the next step (My computers); it never falls
back to the server's browser. Only the office's own work with no person behind it uses the
server's browser (headless, a datacenter IP): eP may refuse or slow such sessions, so tender
work should always be a person's task.

## Limits

- The fingerprints and scripts were recorded on eP in Nov-Dec 2026. eP's JSF ids
  (`j_idtNNN`) and texts change between releases; the scripts use the `[id$=...]` suffixes
  and texts. If a step reports "row not found" or "no Sedia", look with `browser_snapshot`
  and update the skill (on the laptop, then re-import).
- Prices are never typed: the price form is read only (a person types confirmed figures).
- One upload is at most 20 MB (the browser tools' limit). eP rows that take 50 MB brochure
  packs (KKM JADUAL 5) must be split or compressed first, or uploaded by the person.
- Signing, the digital certificate PIN, OTPs and captchas are always a person.
- The Sedia table is the person's: the AI drafts it (tender-fulfillment's method), the
  person approves it, then `fill_sedia` writes it. Very large tables (300+ rows) go in a page
  or a csv/xlsx file, not inline.
- `find_qt` follows the 2026 notification layout; if it finds no proposal link, open the
  notification and copy the qtId from "Sila klik sini untuk menyedia cadangan tawaran".
- The browser service must be the new build (the `script` action and the final-button
  guard): deploy `apps/browser` together with the api.

## For Fitri

- Save each company's eP login on the Logins page (never paste a password in chat).
- Change the eP password that was once pasted into a chat, then update the saved login.
- Link the laptop on My computers and allow `eperolehan.gov.my` before the first eP task.
