# ruff: noqa: E501
"""My Agentic: tender work a small model can run (agents/tender_tools.py), and skills that
install anywhere (skills/folder_import.py, skills/bundle.py, use_skill parts).

Every tender, company, supplier and contact here is made up. The AI and the web are fakes."""

import base64
import io
import json
import zipfile
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from openpyxl import load_workbook
from sqlalchemy import select

from agentic.agents.tools import TOOLS, ToolContext  # first: it loads every tool module
from agentic.agents import deep_research, tender_tools  # noqa: E402
from agentic.brain import store as brain_store
from agentic.core.db import SessionLocal
from agentic.documents import storage
from agentic.models import Agent, BrainPage, DocFile, Task, Workspace
from agentic.skills import bundle, folder_import, store

from .conftest import csrf
from .test_agents import llm, new_agent, office, temporal  # noqa: F401

PROFILE = """# Bidder profile

## Contoh Teknologi Sdn Bhd (current bidder)

| Field | Value | Source |
|---|---|---|
| Legal name | CONTOH TEKNOLOGI SDN. BHD. | MOF certificate |
| Registration no. (BRN) | 200001000001 | MOF certificate |
| Registered address | 1, Jalan Contoh, 50000 Kuala Lumpur | MOF certificate |
| Official email | hq@contohtek.example | Info sheet |
| Company contact for suppliers | Encik Ali, 012-000 0000 | Info sheet |

### Active ICT kod bidang
210101 Hardware · 210102 Software

## Lain Maju Sdn Bhd (another company)

| Field | Value | Source |
|---|---|---|
| Legal name | LAIN MAJU SDN. BHD. | MOF certificate |
"""


def _tender_text() -> str:
    page1 = (
        "[page 1]\nKERAJAAN MALAYSIA\nJABATAN CONTOH NEGERI\nSEBUT HARGA NO. SH-CONTOH-01/2027\n"
        "PEMBEKALAN DAN PENYELENGGARAAN SISTEM KEHADIRAN CONTOH\n"
        "Tarikh tutup: 15/01/2027 jam 12.00 tengah hari di Peti Sebut Harga Aras 1.\n"
        "Taklimat wajib: 05/01/2027 jam 10.00 pagi di Bilik Mesyuarat Utama.\n"
        "Tempoh sah laku tawaran: 90 hari dari tarikh tutup.\n"
        "Petender mestilah berdaftar dengan MOF kod bidang 210101 DAN 210103.\n"
        "Petender tidak dibenarkan mencatat nama atau sebarang tanda pengenalan syarikat dalam dokumen teknikal.\n"
    )
    page2 = (
        "[page 2]\nSPESIFIKASI\n1. Terminal kehadiran biometrik, kuantiti 25 unit.\n"
        "2. Lesen perisian kehadiran, 1 set.\nPenyelenggaraan 24 bulan. Sokongan teknikal. Penyelenggaraan pencegahan.\n"
        "SKEMA PEMARKAHAN: Teknikal 60%, Pengalaman 30%.\n"
        "DOKUMEN: Borang Sebut Harga, Sijil MOF, Jadual Harga.\n"
        "Ganti rugi tertentu (LAD) RM500 sehari.\n" + ("Syarat am. " * 900)
    )
    page3 = "[page 3]\nTarikh tutup dipinda: 16/01/2027.\n" + ("Lampiran. " * 50)
    return page1 + page2 + page3


PART1 = {
    "reference_no": "SH-CONTOH-01/2027",
    "title": "Pembekalan dan Penyelenggaraan Sistem Kehadiran Contoh",
    "agency": "Jabatan Contoh Negeri",
    "closing": {
        "date": "15/01/2027",
        "time": "12.00 tengah hari",
        "place": "Peti Sebut Harga Aras 1",
    },
    "briefing": {
        "date": "05/01/2027",
        "time": "10.00 pagi",
        "place": "Bilik Mesyuarat Utama",
        "mandatory": True,
    },
    "validity": "90 hari",
    "submission": "Peti Sebut Harga",
    "dates": [{"what": "Briefing", "date": "05/01/2027", "time": "10.00 pagi", "page": 1}],
    "eligibility": [
        {
            "rule": "MOF kod bidang 210101 and 210103",
            "quote": "MOF kod bidang 210101 DAN 210103",
            "page": 1,
        }
    ],
    "specs": [
        {
            "item": "Biometric attendance terminal",
            "requirement": "fingerprint and face",
            "qty": "25",
            "unit": "unit",
            "page": 2,
        },
        {
            "item": "Attendance software licence",
            "requirement": "1 set",
            "qty": "40",
            "unit": "set",
            "page": 2,
        },
    ],
    "scoring": [
        {"criterion": "Technical", "marks": None, "weight": "60%", "page": 2},
        {"criterion": "Experience", "weight": "30%", "page": 2},
    ],
    "documents": [
        {"name": "Borang Sebut Harga", "mandatory": True, "page": 2},
        {"name": "Sijil MOF", "mandatory": True, "page": 2},
    ],
    "red_flags": [{"issue": "LAD RM500 per day", "page": 2}],
}
PART2 = {
    "reference_no": None,
    "closing": {"date": "16/01/2027", "time": None, "place": None},
    "dates": [{"what": "Site visit", "date": "03/01/2027", "page": 3}],  # not printed: dropped
    "documents": [{"name": "Sijil MOF", "mandatory": True}],  # a repeat: kept once
}


def test_dates_and_times_as_malaysian_documents_print_them():
    p = tender_tools.parse_date
    assert p("15/01/2027") == date(2027, 1, 15)
    assert p("15.01.2027") == date(2027, 1, 15)
    assert p("15hb Januari 2027") == date(2027, 1, 15)
    assert p("15 Disember 2026") == date(2026, 12, 15)
    assert p("January 15, 2027") == date(2027, 1, 15)
    assert p("31/02/2027") is None
    t = tender_tools.parse_time
    assert t("12.00 tengah hari") == "12:00"
    assert t("2.30 petang") == "14:30"
    assert t("10:00 AM") == "10:00"


def test_a_part_keeps_only_what_is_printed_and_the_parts_merge_with_checks():
    text = _tender_text()
    parts = tender_tools.chunks(text)
    assert len(parts) >= 2 and all(len(x) <= tender_tools.CHUNK_CHARS for x in parts)
    one = tender_tools.clean_part(PART1, parts[0] + parts[1])
    assert one["closing"]["iso"] == "2027-01-15" and one["closing"]["hhmm"] == "12:00"
    assert one["eligibility"][0]["codes"] == ["210101", "210103"]
    qty = {s["item"]: s["qty"] for s in one["specs"]}
    assert qty["Biometric attendance terminal"] == "25"
    assert qty["Attendance software licence"] is None  # "40" is not printed: never guessed
    assert any("40" in u for u in one["unverified"])
    two = tender_tools.clean_part(PART2, parts[-1])
    assert two["dates"] == [] and any("Site visit" in u for u in two["unverified"])
    a = tender_tools.merge([one, two], text)
    assert a["facts"]["closing"]["date"] == "15/01/2027"
    assert any("Two different closing dates" in c for c in a["conflicts"])
    assert [d["name"] for d in a["documents"]] == ["Borang Sebut Harga", "Sijil MOF"]
    assert a["facts"]["validity_days"] == 90
    assert a["kind"] in ("maintenance", "mixed") and a["anonymous"] is True
    bidder = tender_tools.bidder_from_profile(PROFILE)
    assert bidder["legal_name"] == "CONTOH TEKNOLOGI SDN. BHD." and bidder["codes"] == [
        "210101",
        "210102",
    ]
    tender_tools.checks(a, date(2026, 12, 2), bidder)
    assert a["days_left"] == 44
    assert a["codes_missing"] == ["210103"]
    assert any("add up to 90%" in c for c in a["checks"])
    joined = " ".join(a["checklist"])
    assert "Muat Turun Semua" in joined  # Kewangan templates are downloaded separately
    assert "serial numbers" in joined  # a maintenance tender: ask the secretariat day 1
    assert "tender_anonymity_check" in joined and "LOA goes twice" in joined
    assert "MANDATORY" in joined
    # A closing on a Friday night falls in the ePerolehan downtime.
    b = tender_tools.merge(
        [
            tender_tools.clean_part(
                {"closing": {"date": "15/01/2027", "time": "11.00 malam"}}, "15/01/2027 11.00 malam"
            )
        ],
        parts[-1],
    )
    tender_tools.checks(b, date(2026, 12, 2))
    assert any("downtime" in c for c in b["checks"])


def test_a_reply_cut_at_the_token_limit_still_gives_its_whole_values():
    raw = (
        '{"reference_no": "X1", "specs": [{"item": "A", "requirement": "r"}, {"item": "B", "requir'
    )
    got = tender_tools._loads(raw)
    assert got["reference_no"] == "X1" and got["specs"] == [{"item": "A", "requirement": "r"}]


def test_costing_totals_in_code_match_the_sheet_formulas():
    items = [
        {
            "description": "Terminal",
            "qty": 25,
            "unit": "unit",
            "unit_cost": 1234.56,
            "supplier": "Pembekal A",
        },
        {
            "description": "Lesen",
            "qty": 1,
            "unit": "set",
            "unit_cost": 9999.99,
            "margin_pct": 20,
            "sst_pct": 0,
        },
        {"description": "Latihan", "qty": 2, "unit": "sesi"},  # no cost yet
    ]
    lines, tot = tender_tools.cost_lines(items, Decimal(15), Decimal(8))
    assert lines[0]["unit_price"] == Decimal("1419.74")  # ROUND(1234.56 x 1.15, 2)
    assert lines[0]["amount"] == Decimal("35493.50") and lines[0]["tax"] == Decimal("2839.48")
    assert lines[1]["unit_price"] == Decimal("11999.99") and lines[1]["tax"] == Decimal("0.00")
    assert "amount" not in lines[2]
    assert tot["price"] == Decimal("47493.49") and tot["grand"] == Decimal("50332.97")
    data = tender_tools.costing_xlsx({"title": "Ujian", "reference_no": "SH-1"}, lines, tot)
    wb = load_workbook(io.BytesIO(data))
    ws = wb["Costing"]
    assert ws["I5"].value == "=ROUND(F5*(1+H5),2)" and ws["L5"].value == "=ROUND(J5*K5,2)"
    assert ws["J8"].value == "=SUM(J5:J7)" and ws["M8"].value == "=SUM(M5:M7)"
    assert ws["F7"].value is None and ws["F7"].fill.fgColor.rgb.endswith("FFF2CC")  # to fill in
    assert ws["F12"].value == pytest.approx(47493.49)  # the code's check beside the formula
    js = wb["Jadual Harga"]
    assert js["E8"].value == "=Costing!I5" and js["F8"].value == "=C8*E8"
    assert js["E11"].value == "JUMLAH (RM, tanpa SST)" and js["F11"].value == "=SUM(F8:F10)"
    assert ws["A1"].font.name == "Arial"


def test_supplier_contacts_need_a_source():
    evidence = (
        "## q (why)\n[1] Alfa Distribusi Sdn Bhd is an authorised distributor. Email sales@alfa.example tel 03-1234 5678\n"
        "[2] Beta Resellers list: contact info@beta.example"
    )
    sources = [("Alfa", "https://alfa.example/partners"), ("Beta", "https://beta.example/")]
    got = [
        {
            "company": "Alfa Distribusi Sdn Bhd",
            "type": "distributor",
            "source": 1,
            "email": "sales@alfa.example",
            "phone": "03-1234 5678",
        },
        {
            "company": "Beta Resellers",
            "source": 2,
            "email": "sales@beta.example",
        },  # guessed: not on the page
        {
            "company": "Gamma Imaginary Bhd",
            "source": 1,
            "email": "x@gamma.example",
        },  # not in the notes at all
    ]
    out = tender_tools.check_suppliers(got, evidence, sources, 5)
    assert [s["company"] for s in out] == ["Alfa Distribusi Sdn Bhd", "Beta Resellers"]
    assert (
        out[0]["email"] == "sales@alfa.example"
        and out[0]["email_url"] == "https://alfa.example/partners"
    )
    assert out[0]["phone"] and out[0]["verified"]
    assert out[1]["email"] is None and "info@beta.example" in out[1]["notes"]


def test_rfq_texts_keep_the_reference_inside_the_loa_wording_only():
    t = {
        "reference_no": "SH-CONTOH-01/2027",
        "title": "Sistem Contoh",
        "agency": "Jabatan Contoh",
        "closing": "15/01/2027 12.00",
    }
    bidder = tender_tools.bidder_from_profile(PROFILE)
    items = [{"description": "Terminal", "requirement": "biometrik", "qty": "25", "unit": "unit"}]
    for lang in ("en", "ms"):
        x = tender_tools.rfq_texts(
            t,
            {"name": "Alfa", "phone": "012-345 6789"},
            items,
            bidder,
            reply_by="12/01/2027",
            valid_until="15/04/2027",
            loa=True,
            anonymous=False,
            on_behalf=True,
            lang=lang,
        )
        assert "SH-CONTOH-01/2027" not in x["subject"] and "SH-CONTOH-01/2027" not in x["whatsapp"]
        assert x["body"].count("SH-CONTOH-01/2027") == 1
        loa_line = next(ln for ln in x["body"].splitlines() if "SH-CONTOH-01/2027" in ln)
        assert loa_line.startswith("2.")
        assert "CONTOH TEKNOLOGI SDN. BHD." in x["body"] and "15/04/2027" in x["body"]
        assert x["wa_link"].startswith("https://wa.me/60123456789?text=")
        assert "SST" in x["body"]
    anon = tender_tools.rfq_texts(
        t,
        {"name": "Alfa"},
        items,
        bidder,
        reply_by="d",
        valid_until="v",
        loa=True,
        anonymous=True,
        on_behalf=False,
        lang="en",
    )
    assert "our authorised business partner" in anon["body"] and "200001000001" not in anon["body"]


def test_anonymity_finds_names_domains_and_file_properties():
    from docx import Document

    d = Document()
    d.add_paragraph("Cadangan teknikal oleh Contoh Teknologi.")
    d.core_properties.author = "Encik Ali"
    buf = io.BytesIO()
    d.save(buf)
    text = "[page 1]\nRingkasan.\n[page 3]\nDisediakan oleh Contoh Teknologi, emel ali@contohtek.example"
    found = tender_tools.anonymity_findings(
        text,
        buf.getvalue(),
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ["CONTOH TEKNOLOGI SDN. BHD."],
        ["contohtek.example"],
    )
    joined = " ".join(found)
    assert "'CONTOH TEKNOLOGI' appears 1 time(s) (p.3)" in joined
    assert "contohtek.example" in joined and "creator: 'Encik Ali'" in joined
    assert (
        tender_tools.anonymity_findings(
            "[page 1]\nRingkasan sahaja.",
            b"",
            "text/plain",
            ["Contoh Teknologi Sdn Bhd"],
            ["contohtek.example"],
        )
        == []
    )


def test_bid_rigging_is_refused_in_code():
    desk = {"sh-1": {"title": "SH 1", "ref": "SH-1/2027", "bidder": "CONTOH TEKNOLOGI SDN. BHD."}}
    assert (
        tender_tools.bidder_clash(desk, "sh-1", None, "LAIN MAJU SDN. BHD.")
        == "CONTOH TEKNOLOGI SDN. BHD."
    )
    assert tender_tools.bidder_clash(
        desk, "other-key", "SH 1/2027", "LAIN MAJU SDN. BHD."
    )  # same QT by its ref
    assert tender_tools.bidder_clash(desk, "sh-1", None, "Contoh Teknologi Sdn. Bhd.") is None
    assert tender_tools.several_bidders("Contoh Teknologi Sdn Bhd / Lain Maju Sdn Bhd")
    assert not tender_tools.several_bidders("Contoh Teknologi Sdn Bhd")


def test_use_skill_gives_a_long_file_in_parts_or_just_the_sections_asked():
    body = "".join(f"## Section {i}\n" + ("word " * 600) + f"\nunique{i}\n\n" for i in range(12))
    first = store.file_part("s", "references/big.md", body, None, None)
    assert first.startswith("references/big.md: part 1 of ")
    assert "part=2" in first and len(first) < store.PART_CHARS + 2_000
    last = store.file_part("s", "references/big.md", body, 99, None)
    assert "unique11" in last and "Next:" not in last
    found = store.file_part("s", "references/big.md", body, None, "unique7")
    assert "## Section 7" in found and "## Section 3" not in found
    assert store.file_part("s", "small.md", "short", None, None) == "short"


# ---------------------------------------------------------------- skill folders and zips

LONG_SKILL = """---
name: {name}
description: Prepare a made-up quotation bid from the notice to the submission checklist.
---

# Bid helper

## Workflow

### 1. Intake
{a}

### 2. Analysis
{b}

### 3. Fill the forms
{c}
"""


def _skill_folder(root: Path, name: str = "fake-bid") -> Path:
    src = root / name
    files = {
        "SKILL.md": LONG_SKILL.format(
            name=name,
            a="Read the notice. " * 250,
            b="Build the analysis. " * 200,
            c="Fill the forms last. " * 150,
        ),
        "references/guide.md": "# Guide\n\nSearch by the number first.\n",
        "references/domain/glossary.md": "# Glossary\n\nSebut harga: a quotation.\n",
        "references/bidder-profile.md": PROFILE,
        "references/suppliers.md": "# Suppliers\n\n- Alfa Distribusi: replied fast\n",
        "references/corpus-notes.md": "# Notes\n\n## 7. Patterns\nKeep.\n\n## 8. Hardware and contacts\nPrivate phone 012-000 1111.\n\n## 9. Red flags\nKeep too.\n",
        "tools/build.py": '"""Build the attachment PDF."""\n',
        "tools/build_company_profiles.py": '"""Uses C:/private/paths."""\n',
        "tenders/T-1/analysis.md": "# per-tender data\n",
    }
    for rel, text in files.items():
        p = src / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return src


def test_folder_import_splits_long_instructions_and_keeps_private_data_out(tmp_path):
    plan = folder_import.read_folder(_skill_folder(tmp_path))
    paths = [f.path for f in plan.files]
    assert paths == [
        "instructions-continued.md",
        "references/corpus-notes.md",
        "references/domain/glossary.md",
        "references/guide.md",
        "tools.md",
    ]
    assert len(plan.body) <= 12_000
    assert "file='instructions-continued.md'" in plan.body and "### 1. Intake" in plan.body
    rest = next(f for f in plan.files if f.path == "instructions-continued.md").text
    assert "## Workflow (continued)" in rest and "### 3. Fill the forms" in rest
    notes = next(f for f in plan.files if f.path == "references/corpus-notes.md").text
    assert "## 7. Patterns" in notes and "## 9. Red flags" in notes and "012-000 1111" not in notes
    tools = next(f for f in plan.files if f.path == "tools.md").text
    assert "build.py" in tools and "build_company_profiles" not in tools
    skipped = dict(plan.skipped)
    assert skipped["references/bidder-profile.md"].startswith("private")
    with pytest.raises(folder_import.FolderImportError, match="private"):
        folder_import.read_folder(_skill_folder(tmp_path / "b"), include=("tenders",))
    mine = folder_import.read_folder(_skill_folder(tmp_path / "c"), private=True)
    assert "references/bidder-profile.md" in [f.path for f in mine.files]
    # The tender skill gets the steps with the app's own tender tools in front.
    plan2 = folder_import.read_folder(_skill_folder(tmp_path / "d", "tender-fulfillment"))
    assert "## Tools for this skill" in plan2.body and "tender_analyze(file_id=...)" in plan2.body


def test_a_zip_with_a_path_outside_its_folder_is_refused(tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(
            "s/SKILL.md", "---\nname: s\ndescription: a made-up skill for the test.\n---\nx\n"
        )
        z.writestr("../evil.md", "x")
    with pytest.raises(bundle.BundleError, match="outside"):
        bundle.unpack(buf.getvalue(), tmp_path / "out")
    with pytest.raises(bundle.BundleError, match="not a zip"):
        bundle.unpack(b"plain text", tmp_path / "out2")


async def test_skill_zip_export_and_import_round_trip(client, llm, temporal, tmp_path):  # noqa: F811
    o = await office(client)
    await new_agent(client, o, "Tender Desk", "Operations")
    await client.get("/api/skills")
    plan = folder_import.read_folder(_skill_folder(tmp_path), private=True)
    async with SessionLocal() as db:
        ws = await db.scalar(select(Workspace))
        await folder_import.apply(db, ws, plan, link=None, force=False, dry_run=False)
        skill = await store.find(db, ws.id, "fake-bid")
    r = await client.get(f"/api/skills/{skill.id}/export.zip")
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    z = zipfile.ZipFile(io.BytesIO(r.content))
    names = sorted(z.namelist())
    assert names == [
        "fake-bid/SKILL.md",
        "fake-bid/references/corpus-notes.md",
        "fake-bid/references/domain/glossary.md",
        "fake-bid/references/guide.md",
    ]  # no private files, no generated tools.md, the continued part back in SKILL.md
    md = z.read("fake-bid/SKILL.md").decode()
    assert md.startswith("---\nname: fake-bid\n")
    assert "In this office" not in md and "The rest of this skill" not in md
    assert md.index("### 1. Intake") < md.index("### 3. Fill the forms")
    assert "(continued)" not in md
    full = await client.get(f"/api/skills/{skill.id}/export.zip?private=true")
    assert (
        "fake-bid/references/bidder-profile.md"
        in zipfile.ZipFile(io.BytesIO(full.content)).namelist()
    )
    # Install the zip again (the owner): the same skill, files intact, private ones dropped.
    body = {"filename": "fake-bid.zip", "data": base64.b64encode(r.content).decode(), "force": True}
    up = await client.post("/api/skills/import-zip", json=body, headers=csrf(client))
    assert up.status_code == 201, up.text
    assert up.json()["skill"]["name"] == "fake-bid"
    assert "references/bidder-profile.md" in up.json()["result"]["files_removed"]
    async with SessionLocal() as db:
        ws = await db.scalar(select(Workspace))
        paths = set(
            (
                await db.scalars(
                    select(BrainPage.path).where(BrainPage.path.like("skills/fake-bid/%"))
                )
            ).all()
        )
    assert "skills/fake-bid/references/domain/glossary.md" in paths
    assert "skills/fake-bid/instructions-continued.md" in paths
    bad = await client.post(
        "/api/skills/import-zip",
        json={"filename": "x.zip", "data": "bm90IGEgemlw"},
        headers=csrf(client),
    )
    assert bad.status_code == 422


# ---------------------------------------------------------------- the tools on a real database


async def _ctx(db, agent_id: str) -> ToolContext:
    ws = await db.scalar(select(Workspace))
    agent = await db.get(Agent, agent_id)
    return ToolContext(db=db, agent=agent, workspace=ws, task=None)


async def _profile(db, ws) -> None:
    await brain_store.save_page(
        db, ws, "skills/fake-tender/references/bidder-profile.md", PROFILE, brain_store.SYSTEM
    )


async def test_analyze_saves_the_summary_and_costing_uses_it(client, llm, temporal, monkeypatch):  # noqa: F811
    o = await office(client)
    a = await new_agent(client, o, "Tender Desk", "Operations")
    asked: list[str] = []

    async def fake_ask(ctx, system, user, task, max_tokens):
        asked.append(task)
        assert "<<<" in user  # the document is fenced data
        return json.dumps(PART1 if "Part 1 of" in user else PART2)

    monkeypatch.setattr(tender_tools, "_ask", fake_ask)
    async with SessionLocal() as db:
        ws = await db.scalar(select(Workspace))
        await _profile(db, ws)
        ctx = await _ctx(db, a["id"])
        out = await TOOLS["tender_analyze"].handler(ctx, {"text": _tender_text()})
        assert "Closing: 15/01/2027 12.00 tengah hari" in out
        assert "Tender key: sh-contoh-01-2027" in out
        assert "MANDATORY" in out and "210103" in out
        assert set(asked) == {"tender.extract"}
        f = await db.scalar(select(DocFile).where(DocFile.name.like("Tender summary%")))
        wb = load_workbook(io.BytesIO(await storage.read(db, f)))
        assert {"Summary", "Checklist", "Specs", "Unverified"} <= set(wb.sheetnames)
        page = await db.scalar(
            select(BrainPage).where(BrainPage.path == "wiki/tenders/sh-contoh-01-2027.md")
        )
        assert page is not None and "```json" in page.body
        cost = await TOOLS["tender_costing"].handler(
            ctx, {"tender": "sh-contoh-01-2027", "margin_pct": 10}
        )
        assert "Lines: 2; priced: 0" in cost and "Yellow cells" in cost
        priced = await TOOLS["tender_costing"].handler(
            ctx,
            {
                "items": [{"description": "Terminal", "qty": 25, "unit_cost": 1000}],
                "sst_rate": 0,
                "margin_pct": 10,
            },
        )
        assert "price excl. SST RM 27,500.00" in priced


async def test_rfq_drafts_need_sources_and_one_bidder(client, llm, temporal):  # noqa: F811
    o = await office(client)
    a = await new_agent(client, o, "Tender Desk", "Operations")
    async with SessionLocal() as db:
        ws = await db.scalar(select(Workspace))
        await _profile(db, ws)
        ctx = await _ctx(db, a["id"])
        args = {
            "tender_info": {
                "reference_no": "SH-CONTOH-02/2027",
                "title": "Sistem Contoh",
                "agency": "Jabatan Contoh",
                "closing": "20/01/2027",
            },
            "items": [
                {"description": "Terminal", "requirement": "biometrik", "qty": 10, "unit": "unit"}
            ],
            "suppliers": [
                {
                    "name": "Alfa Distribusi",
                    "email": "sales@alfa.example",
                    "source": "https://alfa.example/contact",
                    "phone": "012-345 6789",
                },
                {"name": "Beta Resellers", "email": "sales@beta.example"},  # no source: a guess
            ],
        }
        out = await TOOLS["tender_rfq_drafts"].handler(ctx, args)
        assert "for CONTOH TEKNOLOGI SDN. BHD." in out
        assert (
            "Emails left out because no public source shows them" in out
            and "sales@beta.example" in out
        )
        assert "Nothing was sent" in out
        assert "https://wa.me/60123456789" in out
        f = await db.scalar(select(DocFile).where(DocFile.name.like("RFQ drafts%")))
        ws_ = load_workbook(io.BytesIO(await storage.read(db, f)))["RFQ"]
        assert (
            ws_["C2"].value == "sales@alfa.example"
            and ws_["D2"].value == "https://alfa.example/contact"
        )
        assert ws_["C3"].value is None
        assert "SH-CONTOH-02/2027" not in ws_["G2"].value  # the subject never carries the QT number
        await db.refresh(ws)
        assert (
            ws.settings["tender_desk"]["sh-contoh-02-2027"]["bidder"]
            == "CONTOH TEKNOLOGI SDN. BHD."
        )
        # A second company on the same QT is refused (bid rigging).
        again = await TOOLS["tender_rfq_drafts"].handler(ctx, {**args, "bidder_name": "Lain Maju"})
        assert again.startswith("Error: one tender, one bidding company")
        both = await TOOLS["tender_rfq_drafts"].handler(
            ctx, {**args, "bidders": ["Contoh Teknologi Sdn Bhd", "Lain Maju Sdn Bhd"]}
        )
        assert both.startswith("Error: one tender, one bidding company")


async def test_desk_starts_one_job_per_tender_and_shows_them(client, llm, temporal):  # noqa: F811
    o = await office(client)
    a = await new_agent(client, o, "Tender Desk", "Operations")
    async with SessionLocal() as db:
        ctx = await _ctx(db, a["id"])
        out = await TOOLS["tender_desk"].handler(
            ctx,
            {
                "action": "start",
                "tenders": [
                    {
                        "name": "SH Contoh A",
                        "file_id": "fl_a",
                        "bidder": "Contoh Teknologi Sdn Bhd",
                    },
                    {"name": "SH Contoh B", "file_ids": ["fl_b", "fl_b2"]},
                ],
            },
        )
        assert "Started 2 tender jobs" in out
        tasks = (await db.scalars(select(Task).where(Task.labels.contains(["tender-desk"])))).all()
        assert len(tasks) == 2
        a_task = next(t for t in tasks if t.title == "Tender: SH Contoh A")
        assert "tender:sh-contoh-a" in a_task.labels and "fl_a" in a_task.brief
        assert "bidder_name='Contoh Teknologi Sdn Bhd'" in a_task.brief
        assert len(temporal["start"]) == 2
        status = await TOOLS["tender_desk"].handler(ctx, {"action": "status"})
        assert "Tender: SH Contoh A" in status and "Tender: SH Contoh B" in status
        clash = await TOOLS["tender_desk"].handler(
            ctx,
            {
                "action": "start",
                "tenders": [{"name": "SH Contoh A", "bidder": "Lain Maju Sdn Bhd"}],
            },
        )
        assert clash.startswith("Error: one tender, one bidding company")
        logged = await TOOLS["tender_desk"].handler(
            ctx,
            {
                "action": "log_reply",
                "tender": "sh-contoh-a",
                "supplier": "Alfa Distribusi",
                "status": "quoted",
                "note": "RM 1,000 seunit",
            },
        )
        assert logged.startswith("Recorded: Alfa Distribusi - quoted")
        status = await TOOLS["tender_desk"].handler(ctx, {"action": "status"})
        assert "Alfa Distribusi: quoted - RM 1,000 seunit" in status


async def test_suppliers_tool_keeps_sourced_contacts_for_the_rfq(
    client, llm, temporal, monkeypatch
):  # noqa: F811
    o = await office(client)
    a = await new_agent(client, o, "Tender Desk", "Operations")

    async def fake_round(ctx, subs):
        return [
            {
                "sub": subs[0],
                "passages": [
                    (
                        "Alfa",
                        "https://alfa.example/partners",
                        "Alfa Distribusi Sdn Bhd authorised distributor. sales@alfa.example",
                    )
                ],
            }
        ]

    async def fake_ask(ctx, system, user, task, max_tokens):
        assert task == "tender.suppliers" and "<<<" in user
        return json.dumps(
            {
                "suppliers": [
                    {
                        "company": "Alfa Distribusi Sdn Bhd",
                        "type": "distributor",
                        "source": 1,
                        "email": "sales@alfa.example",
                        "offers": "terminals",
                    }
                ]
            }
        )

    monkeypatch.setattr(deep_research, "_round", fake_round)
    monkeypatch.setattr(tender_tools, "_ask", fake_ask)
    async with SessionLocal() as db:
        ws = await db.scalar(select(Workspace))
        await brain_store.save_page(
            db,
            ws,
            "skills/fake-tender/references/suppliers.md",
            "# Suppliers\n\n- Alfa Distribusi: terminal quotes in 2 days\n",
            brain_store.SYSTEM,
        )
        ctx = await _ctx(db, a["id"])
        out = await TOOLS["tender_suppliers"].handler(
            ctx, {"item": "attendance terminal", "brand": "Alfa"}
        )
        assert "Alfa Distribusi Sdn Bhd (distributor): terminals | sales@alfa.example [1]" in out
        assert "https://alfa.example/partners" in out and "From past tenders" in out
        await db.refresh(ws)
        assert (
            ws.settings["tender_contacts"]["sales@alfa.example"] == "https://alfa.example/partners"
        )
        rfq = await TOOLS["tender_rfq_drafts"].handler(
            ctx,
            {
                "tender_info": {"reference_no": "SH-3", "title": "T", "agency": "J"},
                "items": [{"description": "Terminal"}],
                "suppliers": [
                    {"name": "Alfa Distribusi", "email": "sales@alfa.example"}
                ],  # known from the research
            },
        )
        assert "Emails left out" not in rfq
