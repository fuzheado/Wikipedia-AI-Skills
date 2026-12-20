# Wikisource ProofreadPage Workflow

## The Three-Namespace System

Wikisource uses three interconnected namespaces to manage proofreading:

```
Index:     Metadata about the publication
  │         (title, author, year, publisher, scanner,
  │          progress, pages)
  │
  ├──→ Page:  One per scanned image
  │            Image + text layer
  │            Quality level: 0-4
  │
  └──→ Main:  Compiled text
               Transcludes Page: pages
               What the reader sees
```

### Index: Namespace

The `Index:` page stores metadata and defines the page range:

```wikitext
{{:MediaWiki:Proofreadpage_index_template
|Title=[[Pride and Prejudice]]
|Language=en
|Author=[[Author:Jane Austen]]
|Year=1813
|Publisher=T. Egerton
|Pages=<pagelist from=1 to=400 />
}}
```

**API access:** `prop=pageprops&titles=Index:Work.djvu`

### Page: Namespace

Each `Page:` page represents a single scanned image. The wikitext contains the
extracted text layer:

```wikitext
<noinclude><pagequality level="3" user="Example" />{{running header|1|Pride and Prejudice|Chapter 1}}</noinclude>
<pages index="Pride and Prejudice" from=1 to=1 />
It is a truth universally acknowledged, that a single man in possession
of a good fortune, must be in want of a wife.
{{c|{{smaller|CHAP. I.}}}}
{{nop}}
```

The actual text to proofread sits below the running header (`{{running header}}`,
usually wrapped in `<noinclude>` with the page-quality tag). The
`{{nop}}` template ensures paragraph breaks carry over correctly.

### Main Namespace (Compiled Work)

The main namespace page transcludes all Page: pages into a single flowing text:

```wikitext
<pages index="Pride and Prejudice" from=1 to=400 header=1 />
```

Additional content like a table of contents or notes may appear before or after
the `<pages>` tag.

---

## Quality Levels in Detail

| Level | Code | Color | Meaning | Requirements |
|-------|------|-------|---------|-------------|
| 0 | Without text | ⬜ | Raw image only | OCR or manual transcription needed |
| 1 | Not proofread | ⚪ | Text entered, unchecked | Still needs a proofreader |
| 2 | Problematic | 🟡 | Text entered but has issues | Needs human review; may have OCR errors |
| 3 | Proofread | 🟢 | Read by one person | Second reader should validate |
| 4 | Validated | 🔵 | Read by two people | Complete; pages are usually protected |

Labels are wiki-configurable: `action=query&meta=proofreadinfo&prpiprop=qualitylevels`
returns the authoritative list (id → category) for the wiki you are querying.

### Reading and Setting Quality

Quality is a property of each `Page:` page. Read it with `prop=proofread`
(`proofread.quality`) or as the page property
`prop=pageprops&ppprop=proofread_page_quality_level`:

```python
import requests

def get_page_quality(wiki: str, page_title: str, token: str) -> dict:
    """Read the proofread quality of a Page: page.

    Returns {"quality": 0-4, "quality_text": "Proofread" | ...}.
    """
    api_url = f"https://{wiki}.wikisource.org/w/api.php"
    resp = requests.get(api_url, params={
        "action": "query",
        "titles": page_title,
        "prop": "proofread",
        "format": "json",
    }, headers={
        "Authorization": f"Bearer {token}",
        "User-Agent": "WskTool/1.0 (user@example.com)",
    })
    resp.raise_for_status()
    pages = resp.json().get("query", {}).get("pages", {})
    for page in pages.values():
        return page.get("proofread", {"quality": None, "quality_text": None})
    return {"quality": None, "quality_text": None}
```

There is **no write module**: `action=proofread` does not exist — live paraminfo
lists only `prop=proofread` and `meta=proofreadinfo`, and
`api.php?action=proofread` is rejected with `badvalue: Unrecognized value for
parameter "action": proofread`. ProofreadPage sets the quality level when a
`Page:` page is saved through its proofreading edit form (which updates the
`proofread_page_quality_level` page property). Do not invent an
`action=proofread` call; automated quality changes have to go through the same
page edit path the UI uses.

---

## The Proofreading Lifecycle

```
          ┌─────────────┐
          │ DjVu/PDF    │
          │ uploaded to │
          │ Commons     │
          └──────┬──────┘
                 │
                 ▼
          ┌─────────────┐
          │ Index: page │
          │ created on  │
          │ Wikisource  │
          └──────┬──────┘
                 │
                 ▼
    ┌─────────────────────────┐
    │ Page: pages auto-created│
    │ with OCR text layer     │
    │ Quality: 0 (Without)    │
    └─────────────────────────┘
                 │
                 ▼
    ┌─────────────────────────┐
    │ Proofreader corrects    │
    │ text against scan       │
    │ Quality → 3 (Proofread) │
    └─────────────────────────┘
                 │
                 ▼
    ┌─────────────────────────┐
    │ Validator re-reads text │
    │ against scan            │
    │ Quality → 4 (Validated) │
    └─────────────────────────┘
                 │
                 ▼
    ┌─────────────────────────┐
    │ Pages transcluded into  │
    │ main namespace work     │
    │ Page protected          │
    └─────────────────────────┘
```

---

## Key Templates

| Template | Purpose | Placement |
|----------|---------|-----------|
| `{{running header}}` | Running header (page number, title) inside `<noinclude>` | Top of each Page: page |
| `{{nop}}` | No paragraph break (preserve spacing) | After paragraphs |
| `{{c|text}}` | Centered text | For chapter headings, centered text |
| `{{larger|text}}` | Larger font | Chapter titles |
| `{{smaller|text}}` | Smaller font | Footnotes, attributions |
| `{{gap}}` | Horizontal spacing | Poetry, indented text |
| `{{raw image}}` | Image that should not be cropped | Illustrations, diagrams |
| `{{missing image}}` | Placeholder for missing image | Illustrations not yet uploaded |
| `{{hwe}}` | End of hyphenation | Words split across page breaks |

---

## API Examples

### Get Quality Distribution for an Index

```
GET https://en.wikisource.org/w/api.php
  ?action=query
  &meta=proofreadinfo
  &prpiprop=namespaces
  &format=json

GET https://en.wikisource.org/w/api.php
  ?action=query
  &generator=allpages
  &gapnamespace=104
  &gapprefix=Pride_and_Prejudice.djvu/
  &gaplimit=max
  &prop=proofread
  &format=json
```

Each page in the response carries `proofread: {"quality": N, "quality_text": "..."}`;
count them client-side (following `continue.gapcontinue`).

### Get All Pages of a Specific Quality

There is no `list=proofreadpages` module. Use the generator query above and keep
only pages whose `proofread.quality` matches the level you want (for example `3`
= Proofread):

```
GET https://en.wikisource.org/w/api.php
  ?action=query
  &generator=allpages
  &gapnamespace=104
  &gapprefix=Pride_and_Prejudice.djvu/
  &gaplimit=max
  &prop=proofread
  &format=json
```

### Get the Text of a Specific Page

```
GET https://en.wikisource.org/w/api.php
  ?action=parse
  &page=Page:Pride_and_Prejudice/1
  &prop=wikitext
  &format=json
```
