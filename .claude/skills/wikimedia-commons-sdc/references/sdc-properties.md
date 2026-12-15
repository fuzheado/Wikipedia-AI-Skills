# SDC Properties Reference

> Structured Data on Commons uses Wikidata properties on MediaInfo entities. This reference lists the most commonly used properties, their data types, constraint rules, and Commons-specific usage patterns.

---

## Item-Type Properties

These properties link a Commons file to a Wikidata item.

| Property | Label | Value Type | Single Value? | Notes |
|----------|-------|------------|:-------------:|-------|
| P180 | depicts | `wikibase-item` | No | The most-used SDC property. Can have qualifiers: P462 (color), P6022 (expression/gesture), P518 (applies to part). |
| P6243 | digital representation of | `wikibase-item` | **Yes** | A file should represent at most one Wikidata item. Use depicts (P180) for additional subjects. |
| P170 | creator | `wikibase-item` | No | Use `somevalue` + qualifier P2093 (author name string) for unknown Wikidata creators. |
| P6216 | copyright status | `wikibase-item` | No | Common values: Q50423863 (copyrighted), Q19652 (public domain), Q88088423 (copyrighted, dedicated to the public domain). |
| P275 | copyright license | `wikibase-item` | No | Common values: Q6938433 (CC0), Q18199165 (CC BY-SA 4.0), Q20007257 (CC BY 4.0). |
| P7482 | source of file | `wikibase-item` | No | Common values: Q74228490 (file available on the internet), Q66458942 (original creation by uploader). |
| P4082 | captured with | `wikibase-item` | No | Camera model as a Wikidata item (e.g., Q64955 for Canon EOS 5D). |
| P1071 | location of creation | `wikibase-item` | No | Place where the file was created (e.g., Q90 for Paris). |
| P136 | genre | `wikibase-item` | No | Genre of the work (e.g., Q615498 for documentary photography). |
| P921 | main subject | `wikibase-item` | No | Primary topic of the work. |
| P31 | instance of | `wikibase-item` | No | What type of thing the file is (e.g., Q125191 for photograph). |
| P2079 | fabrication method | `wikibase-item` | No | How the image was created (e.g., Q173095 for digital photography). |
| P180/P462 | depicts + color | qualifier | — | Color of the depicted subject (e.g., Q1088 for blue). |
| P180/P6022 | depicts + expression | qualifier | — | Expression, gesture or body pose (e.g., Q487 for smile). |
| P180/P518 | depicts + applies to part | qualifier | — | Specific part of the depicted item (e.g., Q7363 for nose). |
| P170/P2093 | creator + author string | qualifier | — | Text string for creator name when no Wikidata item exists. |

### Common Q IDs for Copyright Status (P6216)

| Q ID | Label | When to Use |
|------|-------|-------------|
| Q50423863 | copyrighted | File is under copyright |
| Q19652 | public domain | File is in the public domain (copyright expired, not copyrighted, or government work) |
| Q88088423 | copyrighted, dedicated to the public domain by copyright holder | Copyright holder released the work into the public domain |
| Q99263261 | no known copyright restrictions | Institution states no known copyright restrictions apply |

### Common Q IDs for License (P275)

| Q ID | Label | SPDX |
|------|-------|------|
| Q6938433 | Creative Commons CC0 1.0 Universal | CC0-1.0 |
| Q18199165 | Creative Commons Attribution-ShareAlike 4.0 International | CC-BY-SA-4.0 |
| Q20007257 | Creative Commons Attribution 4.0 International | CC-BY-4.0 |
| Q14946043 | Creative Commons Attribution-ShareAlike 3.0 Unported | CC-BY-SA-3.0 |
| Q19125117 | Creative Commons Attribution 2.0 Generic | CC-BY-2.0 |
| Q63241773 | Creative Commons Attribution 2.0 UK | CC-BY-2.0-UK |
| Q19068220 | Creative Commons Attribution-ShareAlike 2.0 Generic | CC-BY-SA-2.0 |
| Q152332 | Free Art License (FAL) | FAL-1.3 |
| Q7257361 | Public Domain Mark 1.0 Universal | PDM-1.0 (not a license, but a mark) |

### Common Q IDs for Source of File (P7482)

| Q ID | Label | Notes |
|------|-------|-------|
| Q74228490 | file available on the internet | Used with P973 (described at URL) to link to the original source |
| Q66458942 | original creation by uploader | Uploader created the file themselves |

### Finding the legitimate values for a property

Do not guess item ids for a property's "common values" — ask the data which
values are actually used. A histogram of the property gives the answer:

```sparql
PREFIX wdt: <http://www.wikidata.org/prop/direct/>
SELECT ?q (COUNT(?q) AS ?count) WHERE {
    ?item wdt:P6216 ?q .
}
GROUP BY ?q
ORDER BY DESC (?count)
LIMIT 100
```

or run the helper, which picks the right endpoint and adds labels:
`python3 scripts/property-histogram.py --property P6216 --dataset commons`.

Run it against the **Commons SDC** dataset on QLever:
<https://qlever.dev/api/wikimedia-commons> (web UI:
<https://qlever.dev/wikimedia-commons>). Two endpoints to avoid:
`commons-query.wikimedia.org` needs OAuth and times out easily, and
`query.wikidata.org` / `query-next.wikidata.org` do **not** contain Commons
MediaInfo entities — a histogram there counts Wikidata items instead, which is
why a value like `Q24238356` "unknown" looks popular (86K there, **0** on
Commons).

Measured on Commons SDC, 2026-12-15:

| Property | Top values |
|---|---|
| P6216 copyright status | Q50423863 (87.4M), Q19652 (33.8M), Q88088423 (13.0M), Q99263261 (759K) |
| P7482 source of file | Q66458942 (47.8M), Q74228490 (43.3M) |
| P275 copyright license | Q18199165 (36.9M), Q19068220 (16.0M), Q14946043 (13.5M), Q6938433 (10.5M), Q20007257 (8.8M) |

An id that never appears in the histogram is a guess, not a value — which is how
the bad ids above got in.

---

## Date/Time Properties

| Property | Label | Value Type | Precision | Notes |
|----------|-------|------------|:---------:|-------|
| P571 | inception | `time` | day (11) | Date of creation. Use Gregorian calendar by default. |

**Time value format:**
```json
{
  "time": "+2023-01-15T00:00:00Z",
  "timezone": 0,
  "before": 0,
  "after": 0,
  "precision": 11,
  "calendarmodel": "http://www.wikidata.org/entity/Q1985727"
}
```

**Calendar models:**
- `http://www.wikidata.org/entity/Q1985727` — Gregorian calendar (default)
- `http://www.wikidata.org/entity/Q1985786` — Julian calendar

**Precision values:**
| Precision | Meaning | Example |
|:---------:|---------|---------|
| 9 | year | "2023" |
| 10 | month | "2023-01" |
| 11 | day | "2023-01-15" |

---

## Coordinate Properties

| Property | Label | Globe | Notes |
|----------|-------|:-----:|-------|
| P1259 | coordinates of point of view | Earth (Q2) | Where the photographer/camera was positioned |
| P9149 | coordinates of depicted place | Earth (Q2) | Coordinates of the subject being photographed |

**Coordinate value format:**
```json
{
  "latitude": 48.8566,
  "longitude": 2.3522,
  "precision": 0.0001,
  "globe": "http://www.wikidata.org/entity/Q2"
}
```

---

## String/URL Properties

| Property | Label | Value Type | Notes |
|----------|-------|------------|-------|
| P973 | described at URL | `string` | URL to the source or description page for the file. Used together with P7482. |

---

## Qualifier-Only Properties

These properties are **qualifiers** — they modify a parent statement and should not be used as standalone claims on Commons.

| Property | Label | Applies To | Example |
|----------|-------|------------|---------|
| P462 | color | P180 (depicts) | `M12345 P180 Q102231` with qualifier `P462 Q1088` (rose + blue) |
| P6022 | expression, gesture or body pose | P180 (depicts) | `M12345 P180 Q5` with qualifier `P6022 Q487` (human + smiling) |
| P518 | applies to part | P180 (depicts) | `M12345 P180 Q7725634` with qualifier `P518 Q7363` (literary work + specific part) |
| P2093 | author name string | P170 (creator) | `M12345 P170 somevalue` with qualifier `P2093 "John Smith"` |
| P580 | start time | Various | Time when something started |
| P582 | end time | Various | Time when something ended |
| P1545 | series ordinal | Various | Position in a series |
| P3831 | object has role | Various | Role of the value in the statement |

---

## Statement Ranks

| Rank | Meaning | Commons Use |
|------|---------|-------------|
| `preferred` | Most important / key statements | Mark the main subject of a file as preferred. SPARQL queries can filter by rank. |
| `normal` | Standard statements (default) | Most depicts, copyright, license statements. |
| `deprecated` | Known to be incorrect | Used when correcting errors — the incorrect statement is marked deprecated rather than deleted. |

---

## Snak Types

| Type | Meaning | JSON |
|------|---------|------|
| `value` | Normal value | `{"snaktype": "value", "datavalue": {...}}` |
| `somevalue` | Known to exist but unknown | `{"snaktype": "somevalue"}` |
| `novalue` | Does not exist | `{"snaktype": "novalue"}` |

Use `somevalue` when the value is known to exist but the specific value is unknown (e.g., "we know this file has a creator but their identity is unknown"). Use `novalue` to assert that something does not exist (e.g., "this file has no creator in the copyright sense").

---

## Constraint Rules

### Single-Value Constraints

Properties that should appear at most once on a file:
- P6243 — digital representation of

### Commons-Specific Constraints

- P462 (color) — should only be used as a qualifier on Commons, never as a main claim
- P6022 (expression/gesture) — same, qualifier-only
- P2093 (author name string) — same, qualifier-only
- P180 (depicts) — should link to valid Wikidata items only
- P6216 (copyright status) — should link to valid copyright status items only
- P571 (inception) — must use a valid date with proper calendar model
