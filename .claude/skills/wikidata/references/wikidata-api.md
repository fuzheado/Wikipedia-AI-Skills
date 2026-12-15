# Wikidata API Reference

## Action API (Wikibase)

Base: `https://www.wikidata.org/w/api.php`

### Get entities by ID
```
action=wbgetentities&ids=Q937|Q5|Q5&props=labels|descriptions|claims|sitelinks&languages=en|mul&format=json
```

> ⚠️ **Always include `mul` in the `languages` parameter.** Many Wikidata items
> (especially proper names that don't need translation) only have a "multilingual"
> label (`language: mul`). If you request `languages=en` and a QID has no English
> label, the API returns an empty labels object — the `mul` label is excluded
> because it wasn't in the filter. Pass `languages=en|mul` (or `{lang}|mul` for
> any language) so the response includes both and you can fall back client-side.
>
> Three details worth knowing (verified 2026-09-15):
> * The separator is `|`. `languages=en,mul` is rejected with a warning and the
>   API then silently returns **all** languages instead of the requested set.
> * Read the labels `mul`-before-`en`: a default value is the intended name in
>   every language, English is the last resort.
> * `languagefallback=1` does the resolution server-side: with
>   `languages=en&languagefallback=1` the `mul` default comes back **under the
>   requested key** (`"en"`), so `labels[lang]` works without a manual fallback.
>   The REST API's `labels_with_language_fallback/<lang>` endpoint redirects to
>   `/labels/mul` for the same cases.
>
> Descriptions have no `mul` default (labels and aliases only).

### Search entities
```
action=wbsearchentities&search=Einstein&language=en&limit=10&format=json
```

### Get claims for an item
```
action=wbgetclaims&entity=Q937&format=json
```

### Get entity data for a property
```
action=wbgetentities&ids=P31&props=labels|descriptions|claims&format=json
```

## SPARQL Endpoint

Base: `https://query.wikidata.org/sparql` (v1, Blazegraph)
v2 (QLever): `https://query-next.wikidata.org/sparql`
Scholarly subgraph: `query-scholarly.wikidata.org` / `query-scholarly-next.wikidata.org`

Both v1 and v2 answer until **June 2027**; v1 may degrade from **February 2027**. The API is the
same shape (`?query=…`, `format=json`), so migrating is a URL change plus a query rewrite — see
"Query compatibility" below.

### Query compatibility (v1 → v2)

| Construct | v2 (QLever) | Rewrite |
|---|---|---|
| `SERVICE wikibase:label`, named subqueries | supported | none |
| `wikibase:mwapi` | **not supported** | call the Action API, then `VALUES` the ids in |
| `wikibase:decodeURI()` | **not supported** | decode outside SPARQL |
| `bd:slice`, `bd:sample`, GAS, `hint:*` | not supported / ignored | subqueries, `LIMIT`+`OFFSET`, QLever path search |
| `"YYYY-MM-DD"^^xsd:dateTime` | **silently matches nothing** | `"YYYY-MM-DDT00:00:00"^^xsd:date` |
| `"PnD"^^xsd:duration` | not supported | `xsd:dayTimeDuration` |
| `application/x-binary-rdf-results-table` | 500, not 406 | request `application/sparql-results+json` |

Measured on the live endpoints 2026-11-30: the date-literal row is the dangerous one — v1 returned
1 row where v2 returned 0, with no error either side. (v1, Blazegraph)
v2 (QLever): `https://query-next.wikidata.org/sparql`
Scholarly subgraph: `query-scholarly.wikidata.org` / `query-scholarly-next.wikidata.org`

Both v1 and v2 answer until **June 2027**; v1 may degrade from **February 2027**. The API is the
same shape (`?query=…`, `format=json`), so migrating is a URL change plus a query rewrite — see
"Query compatibility" below.

### Query compatibility (v1 → v2)

| Construct | v2 (QLever) | Rewrite |
|---|---|---|
| `SERVICE wikibase:label`, named subqueries | supported | none |
| `wikibase:mwapi` | **not supported** | call the Action API, then `VALUES` the ids in |
| `wikibase:decodeURI()` | **not supported** | decode outside SPARQL |
| `bd:slice`, `bd:sample`, GAS, `hint:*` | not supported / ignored | subqueries, `LIMIT`+`OFFSET`, QLever path search |
| `"YYYY-MM-DD"^^xsd:dateTime` | **silently matches nothing** | `"YYYY-MM-DDT00:00:00"^^xsd:date` |
| `"PnD"^^xsd:duration` | not supported | `xsd:dayTimeDuration` |
| `application/x-binary-rdf-results-table` | 500, not 406 | request `application/sparql-results+json` |

Measured on the live endpoints 2026-11-30: the date-literal row is the dangerous one — v1 returned
1 row where v2 returned 0, with no error either side.

### Rate Limits

| Limit | Value |
|-------|-------|
| Query timeout | 60 seconds hard deadline |
| Processing time | 60s per 60s window per client (user-agent + IP) |
| Error rate | 30 per minute (burst 60) |
| 429 response | Respect `Retry-After` header; ignoring leads to ban |
| SLO | 95% availability |

**Required headers:** `User-Agent`, `Accept: application/sparql-results+json`, `Accept-Encoding: gzip, deflate`

**Large queries:** Use POST with `query=` prefix in the body. POST body must be `query=SELECT...` (not just the raw SPARQL).

**See also:**
- [Official User Manual](https://www.mediawiki.org/wiki/Wikidata_Query_Service/User_Manual)
- [Query optimization guide](https://www.wikidata.org/wiki/Wikidata:SPARQL_query_service/query_optimization)
- [Service limits discussion](https://www.wikidata.org/wiki/Wikidata:SPARQL_query_service/query_limits)

### Common pattern: Items matching a class
```sparql
SELECT ?item ?itemLabel WHERE {
  ?item wdt:P31 wd:Q5.    # instance of human
  SERVICE wikibase:label { bd:serviceParam wikibase:language "[AUTO_LANGUAGE],mul,en". }
}
LIMIT 100
```

### Transitive subclass (all subclasses recursively)
```sparql
SELECT ?item ?itemLabel WHERE {
  ?item wdt:P279* wd:Q729.   # subclass of* animal (transitive)
  SERVICE wikibase:label { bd:serviceParam wikibase:language "[AUTO_LANGUAGE],mul,en". }
}
```

### With qualifiers
```sparql
SELECT ?item ?itemLabel ?population ?pointInTime WHERE {
  ?item wdt:P31 wd:Q515;        # instance of city
         p:P1082 ?popStmt.      # population statement (property path)
  ?popStmt ps:P1082 ?population;  # population value
           pq:P585 ?pointInTime.  # point in time qualifier
  SERVICE wikibase:label { bd:serviceParam wikibase:language "[AUTO_LANGUAGE],mul,en". }
}
LIMIT 20
```

## Common Q and P ID Reference

### Frequently used Q IDs (items)
| Q ID | Label | Note |
|------|-------|------|
| Q5 | human | Most basic item type |
| Q2 | Earth | |
| Q30 | United States of America | |
| Q90 | Paris | |
| Q25173 | Titanic | |
| Q937 | Albert Einstein | |
| Q33506 | museum | |
| Q11424 | motion picture | Film |
| Q28865 | Python (programming language) | |
| Q3305213 | painting | |
| Q4167410 | Wikimedia disambiguation page | For disambiguation items |
| Q13442814 | Wikimedia list article | For list articles |

### Frequently used P IDs (properties)
| P ID | Label | Data Type | When to Use |
|------|-------|-----------|-------------|
| P31 | instance of | Item | What class this *specific thing* belongs to |
| P279 | subclass of | Item | Hierarchy: one class is a subtype of another |
| P21 | sex or gender | Item | Male/female/other |
| P106 | occupation | Item | What a person does for work |
| P569 | date of birth | Time | When someone was born |
| P570 | date of death | Time | When someone died |
| P19 | place of birth | Item | Where someone was born |
| P20 | place of death | Item | Where someone died |
| P69 | educated at | Item | School, university |
| P108 | employer | Item | Organization employing a person |
| P166 | award received | Item | Awards and honors |
| P800 | notable work | Item | Famous works by a person |
| P856 | official website | URL | Website URL |
| P625 | coordinate location | Coordinate | Lat/lon of a place |
| P18 | image | Commons Media | Representative image file name |
| P373 | Commons category | String | Category name on Commons |
| P50 | author | Item | Creator of a written work |
| P170 | creator | Item | Creator of a creative/artistic work |
| P180 | depicts | Item | What a Commons file shows |
| P571 | inception | Time | Date of creation/founding |
| P576 | dissolved, abolished or demolished date | Time | Date of dissolution |
| P1082 | population | Quantity | Population number |
| P856 | official website | URL | Website |
| P10283 | OpenAlex ID | External ID | Linked open data |
| P214 | VIAF ID | External ID | Authority control |
| P213 | ISNI | External ID | Authority control |
| P244 | Library of Congress authority ID | External ID | Authority control |
