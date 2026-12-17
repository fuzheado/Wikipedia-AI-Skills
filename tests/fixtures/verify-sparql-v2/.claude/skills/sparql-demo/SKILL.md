---
name: sparql-demo
description: Fixture with a Blazegraph-only SPARQL construct.
---

```sparql
SELECT ?item WHERE {
  SERVICE wikibase:mwapi { bd:serviceParam wikibase:api "EntitySearch" . }
}
```
