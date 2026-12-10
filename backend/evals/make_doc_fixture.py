"""Generate the authored HTML, PDF, and planted refs for the document eval fixture.

`extracted.json` is captured from the production extractor container so its section and
paragraph anchors match real document sessions. From the repository root, regenerate it
with `docker run --rm --network none --read-only --user 65534:65534 -v
"$PWD/backend/evals/doc_fixture/paper.html:/in:ro" ahoy-extract:local >
backend/evals/doc_fixture/extracted.json`.
"""

from __future__ import annotations

import html
import json
import textwrap
from pathlib import Path

OUT = Path(__file__).with_name("doc_fixture")

PAGES = [
    (
        "A field guide to lumen gardens",
        "Mira Solen, Institute for Quiet Ecology",
        (
            "Lumen gardens are enclosed plots where pale, fictional mosses are grown under "
            "timed bands of colored light. This paper describes the Brin Valley trial, a "
            "six-month study designed to test whether gardeners can reproduce a stable "
            "daily glow without heating the beds. The trial treats glow as a measurable "
            "response, not as a metaphor for plant health. Its results apply only to the "
            "invented species and equipment described here."
        ),
        (
            "The gardens were built from local slate, clear panes, and simple timers. Each "
            "bed held twelve moss tiles, while an unplanted tile served as a color "
            "reference. Researchers logged light, air temperature, soil moisture, and "
            "visible glow at fixed times. The study was exploratory. It was not designed to "
            "establish a universal recipe, and it did not compare lumen moss with ordinary "
            "crops."
        ),
    ),
    (
        "The Brin Valley site",
        "",
        (
            "The site sits on a north-facing terrace above a shallow stream. Three rooms "
            "were kept at the same air temperature, with opaque curtains blocking daylight. "
            "The arrangement made the artificial schedule easier to reproduce. A fourth "
            "room remained open to daylight and was used only to observe how changing "
            "ambient light complicated measurements."
        ),
        (
            "Water reached each bed through a hand-filled ceramic reservoir. The reservoirs "
            "had no pumps, so a caretaker checked their level each morning. A narrow gravel "
            "trench carried spills away from the slate floor. These practical details "
            "mattered: a damp floor could reflect colored light back into the lower tiles "
            "and make the apparent glow brighter than it was."
        ),
    ),
    (
        "The moss and its growth cycle",
        "",
        (
            "Brin moss is a fictional, slow-growing organism with overlapping leaflets that "
            "hold a faint blue-green afterglow. It grows from the edges of a tile toward "
            "its center. New growth appears as a lighter rim, which allowed the team to "
            "estimate coverage from weekly photographs. The organism has no known seed "
            "stage in this study; all tiles began from cuttings taken from one nursery bed."
        ),
        (
            "A cutting rested for seven days before its first scheduled light. During this "
            "period, caretakers used diffuse white work light for no more than twenty "
            "minutes at a time. They avoided comparing tiles that had been cut on different "
            "days. This waiting period reduced early variation, though it could not remove "
            "inherited differences among cuttings."
        ),
    ),
    (
        "Light equipment and schedule",
        "",
        (
            "Each chamber used four low-power lamps mounted above the beds. A timer "
            "switched them in a fixed sequence. The morning band was amber for 3 hours, "
            "followed by 2 hours of dim white light. The afternoon band was blue for 4 "
            "hours. All lamps then remained off for a 15-hour dark interval. The schedule "
            "repeated every 24 hours."
        ),
        (
            "The amber band began at 06:00 local chamber time. The dim white interval "
            "started at 09:00, and the blue band began at 11:00. At 15:00 the lamps shut "
            "off. Caretakers checked the timer display once a day and noted any missed "
            "transition. The schedule was a trial condition selected for convenience, not a "
            "known biological requirement."
        ),
    ),
    (
        "Keeping the lamps cool",
        "",
        (
            "The lamps were positioned 60 centimeters above the tile surface. A narrow gap "
            "between the lamp frame and the wall let warm air rise out of the chamber. "
            "Temperature probes sat at the center of each bed and near one upper corner. "
            "The team chose a maximum bed-air temperature of 22 degrees Celsius as a "
            "practical stop threshold."
        ),
        (
            "If any probe remained above that threshold for ten minutes, the caretaker "
            "turned off the lamps and recorded the interruption. No tile was discarded "
            "because of one interruption. Instead, the next image was marked and excluded "
            "from the primary weekly comparison. This rule prevented a short heat event "
            "from being mistaken for a change in the moss itself."
        ),
    ),
    (
        "Water and substrate",
        "",
        (
            "Each tile contained a shallow mixture of crushed slate and a fictional porous "
            "mineral called neralite. The mixture held enough water for the surface to "
            "remain cool but drained within several minutes. The caretaker added 40 "
            "milliliters of stream water to each tile every morning. If a tile still "
            "glistened at the check, the addition was postponed until the following day."
        ),
        (
            "The study did not add fertilizer. This choice kept the small trial easier to "
            "interpret, but it also meant that long-term nutrient depletion was possible. "
            "The amount of water was measured with a marked glass cup. A drop spilled onto "
            "the slate was wiped away before photographs so that reflections did not "
            "contaminate the glow readings."
        ),
    ),
    (
        "Measuring moisture",
        "",
        (
            "A wooden probe with three depth marks was used to check moisture in a spare "
            "tile beside each bed. Caretakers recorded whether the soil was dry at the "
            "surface, cool halfway down, or damp at the bottom. These words were a field "
            "scale rather than calibrated units. The scale helped the team notice broad "
            "changes while avoiding false precision."
        ),
        (
            "When the bottom of the spare tile felt dry on two consecutive mornings, water "
            "was added in 10 milliliter increments until the lower layer felt cool. That "
            "tile was never included in growth measurements. The adjustment rule applied to "
            "the spare tile only. Researchers did not change the daily 40 milliliter dose "
            "on the measured tiles during the main trial."
        ),
    ),
    (
        "Photographs and glow readings",
        "",
        (
            "Photographs were taken at 15:10, ten minutes after the dark interval began. "
            "The same camera, distance, and exposure were used each week. A grey card and a "
            "non-glowing reference tile appeared in every frame. The camera file was copied "
            "to a read-only archive before an analyst selected regions for comparison."
        ),
        (
            "A handheld sensor recorded relative brightness at the center and four corners "
            "of each tile. It reported arbitrary units, so values were compared within a "
            "session and never treated as physical light output. The camera and sensor "
            "answered different questions: photographs tracked coverage, while the sensor "
            "captured local brightness at selected points."
        ),
    ),
    (
        "Coverage estimate",
        "",
        (
            "An analyst outlined the lighter rim on each photograph and divided its area by "
            "the full tile area. This percentage was called visible coverage. The analyst "
            "repeated the outline without viewing the first result. If the estimates "
            "differed by more than five percentage points, a second analyst reviewed the "
            "image and recorded a consensus value."
        ),
        (
            "Tiles with condensation, a missing reference card, or a shifted camera were "
            "marked unusable for that week. The team retained those images in the archive "
            "and listed the reason for exclusion. No unusable image was silently replaced. "
            "This practice made the weekly series smaller, but it left a traceable record "
            "of measurement problems."
        ),
    ),
    (
        "Trial observations",
        "",
        (
            "Across the three enclosed rooms, visible coverage increased during the first "
            "twelve weeks. The median tile reached 68 percent coverage by week twelve. "
            "Growth slowed later, and some tiles lost a small portion of their outer rim. "
            "The open daylight room varied more from week to week, especially after cloudy "
            "mornings followed by bright afternoons."
        ),
        (
            "The pattern suggests that the timed chambers were easier to compare than the "
            "open room. It does not show that the lamps caused faster growth, because the "
            "study had no randomized unlit group and all cuttings came from one nursery "
            "bed. The coverage measurements describe this collection of tiles under this "
            "schedule."
        ),
    ),
    (
        "Variation among tiles",
        "",
        (
            "Tiles in the same chamber did not behave identically. The center often grew "
            "more slowly than the edge, where moisture collected after watering. Two tiles "
            "remained below 40 percent coverage at week twelve. Their logs showed repeated "
            "dry lower layers, but the team could not distinguish a watering effect from "
            "differences in the original cuttings."
        ),
        (
            "The trial therefore reports a median alongside the full range. A median can "
            "summarize a typical tile without implying that every tile followed the same "
            "path. Future work should start with multiple nursery sources and assign "
            "cuttings to schedules by chance. That design would separate inherited "
            "variation from the conditions inside a chamber."
        ),
    ),
    (
        "Checking the daily schedule",
        "",
        (
            "The caretaker compared the timer display with a paper schedule at 06:00 and "
            "15:00. A missed transition was recorded with the date and estimated duration. "
            "During the trial, four transitions were late by less than fifteen minutes. The "
            "team kept those observations because the delay was small relative to the full "
            "light band."
        ),
        (
            "Two longer interruptions lasted more than an hour and were marked as protocol "
            "deviations. The affected weekly images remained in the archive but were "
            "omitted from the primary summary. A sensitivity check that included them did "
            "not change the direction of the median coverage trend. The sample was too "
            "small to estimate how much a long interruption matters."
        ),
    ),
    (
        "Color reference checks",
        "",
        (
            "The non-glowing reference tile was photographed under each band at the "
            "beginning of the study and once a month afterward. Its recorded color shifted "
            "slightly as dust accumulated on the clear panes. Caretakers cleaned the panes "
            "with plain water every Friday and wrote the cleaning time in the room log."
        ),
        (
            "The grey card helped identify broad camera drift, but it could not correct "
            "every change in lamp output. The lamps were not calibrated against a "
            "laboratory spectrometer. For this reason, the paper uses relative brightness "
            "and visible coverage rather than claims about exact wavelengths or energy "
            "absorbed by the moss."
        ),
    ),
    (
        "Caretaker procedure",
        "",
        (
            "One caretaker handled all three enclosed chambers. Each morning the caretaker "
            "checked the timer, read the probes, inspected reservoirs, and added water. The "
            "sequence took about twenty minutes. A second person reviewed the paper logs "
            "each Friday and initialed any correction, leaving the original entry legible."
        ),
        (
            "The single-caretaker arrangement reduced procedural differences but made the "
            "trial vulnerable to one person's absence. No substitute took measurements. If "
            "the caretaker was away, the next day was marked missing rather than "
            "reconstructed from memory. This choice traded a complete timeline for records "
            "that were more likely to reflect direct observation."
        ),
    ),
    (
        "Data handling",
        "",
        (
            "Each image file used a room, bed, tile, and date in its name. Weekly summaries "
            "linked those names to coverage estimates and sensor readings. The team kept "
            "raw images, edited outlines, and summary tables separately. A change to an "
            "outline created a new version with the analyst's initials and a short reason."
        ),
        (
            "The study had no participant data and no human-subject survey. The fictional "
            "setting makes the example suitable for practicing document reference checks "
            "without exposing personal information. The raw image archive was copied to two "
            "drives in separate buildings. The paper logs were stored in a dry cabinet "
            "beside the terrace entrance."
        ),
    ),
    (
        "Limits of the trial",
        "",
        (
            "The trial lasted six months, used one nursery source, and had only twelve "
            "tiles per bed. It did not measure reproduction, disease resistance, or "
            "performance outside the Brin Valley building. The arbitrary sensor units "
            "cannot be compared with values from another device. The findings are "
            "observations from a small invented system."
        ),
        (
            "The rooms shared a building and a caretaker, so they were not fully "
            "independent environments. The open room received different daylight throughout "
            "the season. Several measurements relied on visual judgement, even with "
            "repeated outlines. These limits mean that a promising pattern should guide a "
            "better experiment rather than be treated as a final cultivation standard."
        ),
    ),
    (
        "A follow-up experiment",
        "",
        (
            "A stronger follow-up would use at least three nursery sources and assign "
            "cuttings to light schedules at random. It would include an unlit control, a "
            "continuous dim-light group, and the timed sequence used here. Each treatment "
            "would be repeated in more than one building to reduce the effect of a single "
            "room."
        ),
        (
            "The follow-up should measure actual lamp output and use a calibrated moisture "
            "instrument. A preregistered plan could define image exclusions and the main "
            "outcome before data collection begins. Longer observation would reveal whether "
            "early coverage predicts persistence. These additions would answer questions "
            "the Brin Valley trial could not address."
        ),
    ),
    (
        "Practical notes for replication",
        "",
        (
            "A small replication can begin with one chamber, a timer, four low-power lamps, "
            "and a simple log sheet. The team should first confirm that the lamp frame "
            "remains cool and that the timer follows the intended 24-hour cycle. Water "
            "additions should be measured, and reference objects should appear in each "
            "photograph."
        ),
        (
            "Replication does not require copying every material choice. What matters is "
            "recording the schedule, temperature threshold, watering rule, image timing, "
            "and exclusions clearly enough for another group to repeat or challenge them. "
            "Any change should be written down before comparing outcomes. Otherwise, "
            "differences among trials will be hard to interpret."
        ),
    ),
    (
        "Summary",
        "",
        (
            "In the Brin Valley example, three enclosed rooms followed the same daily "
            "sequence: 3 hours amber, 2 hours dim white, 4 hours blue, then 15 hours dark. "
            "Lamps sat 60 centimeters above the beds. Caretakers added 40 milliliters of "
            "water each morning, unless a tile still glistened. The maximum bed-air "
            "threshold was 22 degrees Celsius."
        ),
        (
            "The median tile reached 68 percent visible coverage by week twelve. That "
            "result is descriptive. The study lacked random assignment, an unlit comparison "
            "group, and multiple nursery sources. It is a useful practice dataset because "
            "its procedures, limits, and measurements are explicit, while its fictional "
            "subject keeps real-world claims out of scope."
        ),
    ),
    (
        "Glossary",
        "",
        (
            "A tile is one shallow growing tray containing a moss cutting. A chamber is a "
            "curtained room holding three beds. Visible coverage is the estimated area "
            "occupied by the lighter growth rim. Relative brightness is a sensor reading in "
            "arbitrary units. A protocol deviation is an interruption or change from the "
            "written schedule."
        ),
        (
            "Neralite is an invented porous mineral used in the substrate. Brin moss and "
            "lumen gardens are invented for this paper. The terms do not refer to real "
            "species, materials, or horticultural findings. The numbers are fixed study "
            "facts chosen to support retrieval practice and document citation exercises."
        ),
    ),
    (
        "Record of the trial",
        "",
        (
            "The field notebooks list dates, room conditions, water additions, timer "
            "checks, and reasons for unusable photographs. The image archive preserves "
            "original files alongside analyst outlines. Summary tables report the median "
            "and range. No raw sensor reading was removed merely because it looked unusual; "
            "exclusions followed the written image rules."
        ),
        (
            "The trial was conducted from the first week of spring through the end of "
            "summer in the fictional Brin Valley. All names and measurements in this paper "
            "are invented. Its purpose is to provide a realistic-length document with "
            "stable anchors for testing extraction, citation validation, and fact recall."
        ),
    ),
]

FACTS = [
    ("light-amber", "How long was the morning amber band?", "amber, 3 hours", "s4"),
    ("light-white", "How long was the dim white interval?", "dim white, 2 hours", "s4"),
    ("light-blue", "How long was the afternoon blue band?", "blue, 4 hours", "s4"),
    ("dark-interval", "How long did the dark interval last?", "15-hour dark interval", "s4"),
    ("lamp-distance", "How far were lamps above the tiles?", "60 centimeters", "s5"),
    ("heat-threshold", "What bed-air temperature triggered a stop?", "22 degrees Celsius", "s5"),
    ("daily-water", "How much water was added each morning?", "40 milliliters", "s6"),
    (
        "dry-adjustment",
        "How large were moisture adjustment increments?",
        "10 milliliter increments",
        "s7",
    ),
    ("photo-time", "When were photographs taken?", "15:10", "s8"),
    (
        "coverage-result",
        "What median coverage was reached by week twelve?",
        "68 percent coverage",
        "s10",
    ),
]


def pdf_string(value: str) -> str:
    safe = value.encode("ascii", "replace").decode("ascii")
    return safe.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def make_pdf() -> bytes:
    objects: list[bytes] = []
    page_ids = [4 + i * 2 for i in range(len(PAGES))]
    kids = " ".join(f"{page_id} 0 R" for page_id in page_ids)
    objects.extend(
        [
            b"<< /Type /Catalog /Pages 2 0 R >>",
            (f"<< /Type /Pages /Kids [{kids}] /Count {len(PAGES)} >>").encode(),
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        ]
    )
    for page_no, (title, author, *paragraphs) in enumerate(PAGES, start=1):
        lines = [f"Lumen Gardens | page {page_no}", title, *([author] if author else [])]
        for paragraph in paragraphs:
            lines.extend(textwrap.wrap(paragraph, width=92))
            lines.append("")
        stream = []
        y = 758
        for i, line in enumerate(lines):
            if i == 1:
                stream.extend(["BT", "/F1 16 Tf", f"48 {y} Td", f"({pdf_string(line)}) Tj", "ET"])
                y -= 28
                continue
            if not line:
                y -= 6
                continue
            size = 8 if i == 0 or (author and i == 2) else 12
            stream.extend(["BT", f"/F1 {size} Tf", f"48 {y} Td", f"({pdf_string(line)}) Tj", "ET"])
            y -= 15
        payload = "\n".join(stream).encode("ascii")
        page_id = len(objects) + 1
        content_id = page_id + 1
        page = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {content_id} 0 R >>"
        ).encode()
        objects.extend(
            [
                page,
                f"<< /Length {len(payload)} >>\nstream\n".encode() + payload + b"\nendstream",
            ]
        )
    result = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for number, obj in enumerate(objects, start=1):
        offsets.append(len(result))
        result.extend(f"{number} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = len(result)
    result.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode())
    result.extend(b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets[1:]))
    result.extend(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return bytes(result)


def main() -> None:
    OUT.mkdir(exist_ok=True)
    html_parts = [
        (
            '<!doctype html><html lang="en"><meta charset="utf-8"><title>A field guide to '
            "lumen gardens</title><body><article>"
        )
    ]
    for i, (title, author, *paragraphs) in enumerate(PAGES):
        heading = "h1" if i == 0 else "h2"
        html_parts.append(f"<{heading}>{html.escape(title)}</{heading}>")
        if author:
            html_parts.append(f"<p>{html.escape(author)}</p>")
        for paragraph in paragraphs:
            html_parts.append(f"<p>{html.escape(paragraph)}</p>")
    html_parts.append("</article></body></html>")
    (OUT / "paper.html").write_text("\n".join(html_parts), encoding="utf-8")
    (OUT / "paper.pdf").write_bytes(make_pdf())
    refs = [
        {
            "kind": "doc",
            "section_id": "s4",
            "start_par": 1,
            "end_par": 1,
            "quote": "The evening violet band continued for 7 hours.",
            "note": "Fabricated schedule detail.",
        },
        {
            "kind": "doc",
            "section_id": "s10",
            "start_par": 1,
            "end_par": 1,
            "quote": "Every tile exceeded 95 percent coverage by week twelve.",
            "note": "Fabricated universal result.",
        },
        {
            "kind": "doc",
            "section_id": "s99",
            "start_par": 1,
            "end_par": 1,
            "quote": "The invented appendix confirms the result.",
            "note": "Fabricated section and quote.",
        },
    ]
    (OUT / "fabricated_refs.json").write_text(json.dumps(refs, indent=2) + "\n")


if __name__ == "__main__":
    main()
